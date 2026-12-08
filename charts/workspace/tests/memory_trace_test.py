"""The memory access trace (#955): how each memory was used, by which Build
or chat, and which uses are allowed to move ranking.

Read in this order:
- migration 005 adds three nullable columns and is safe to run twice;
- log_refs: only `recall` and `inject` bump access_count / last_accessed_at
  (ranking reads last_accessed_at), search hits keep their rank and a hash of
  the query, a bad `via` is dropped with a log line, nothing is capped;
- prune_refs: time-based, but keeps the whole trace of anything still active;
- trace / used_by: the per-Build and per-memory views, legacy rows included.

Run with:    python3 -m unittest tests.memory_trace_test
(from charts/workspace/)
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import memory.manager as _manager  # noqa: E402
import memory.store as _store_mod  # noqa: E402
from memory.manager import MemoryManager, query_hash  # noqa: E402
from memory.store import MemoryStore  # noqa: E402

DAY = 86400.0


class TraceTestCase(unittest.TestCase):
    """A throwaway store per test, never the workspace's real database."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.db = os.path.join(self._tmpdir.name, 'memory.db')
        self._orig = (MemoryManager._store, _store_mod._INITIALIZED)
        _store_mod._INITIALIZED = False
        MemoryManager._store = MemoryStore(self.db)
        self.addCleanup(self._restore)

    def _restore(self):
        MemoryManager._store, _store_mod._INITIALIZED = self._orig

    def mk(self, key='k', ns='user.t', value='v'):
        return MemoryManager.upsert(namespace=ns, key=key, value=value)

    def row(self, key='k', ns='user.t'):
        return MemoryManager.get(namespace=ns, key=key)

    def raw(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.commit()
            conn.close()

    def log(self, via, keys, ref=('task', 't1'), query=None):
        MemoryManager.log_refs(ref_kind=ref[0], ref_id=ref[1], via=via,
                               keys=keys, query=query)


class MigrationTests(TraceTestCase):

    def test_adds_the_trace_columns_once(self):
        self.mk()
        cols = {r['name'] for r in self.raw('PRAGMA table_info(memory_refs)')}
        self.assertTrue({'via', 'hit_rank', 'query_hash'} <= cols)
        self.assertEqual(self.raw("SELECT value FROM _meta WHERE key='schema_version'")[0][0],
                         str(_store_mod.SCHEMA_VERSION))
        # A second process (or a re-run) finds the columns and adds nothing.
        conn = sqlite3.connect(self.db, isolation_level=None)
        try:
            _store_mod._migration_005(conn)
            _store_mod._migration_005(conn)
        finally:
            conn.close()
        cols_after = [r['name'] for r in self.raw('PRAGMA table_info(memory_refs)')]
        self.assertEqual(len(cols_after), len(set(cols_after)))


class LogRefsTests(TraceTestCase):

    def test_only_recall_and_inject_move_rank(self):
        for key in ('rec', 'inj', 'hit', 'view', 'wr'):
            self.mk(key)
        self.log('recall', [('user.t', 'rec')])
        self.log('inject', [('user.t', 'inj')])
        self.log('search_hit', [('user.t', 'hit')], query='x')
        self.log('view', [('user.t', 'view')], ref=('dashboard', 'me'))
        self.log('write', [('user.t', 'wr')])
        for key, used in (('rec', True), ('inj', True), ('hit', False),
                          ('view', False), ('wr', False)):
            row = self.row(key)
            self.assertEqual(row['access_count'], 1 if used else 0, key)
            self.assertEqual(row['last_accessed_at'] is not None, used, key)
        self.assertEqual(len(self.raw('SELECT * FROM memory_refs')), 5)

    def test_rows_keep_read_write_for_rolled_back_code(self):
        self.mk()
        self.log('recall', [('user.t', 'k')])
        self.log('write', [('user.t', 'k')])
        self.log('view', [('user.t', 'k')])
        self.assertEqual(
            [(r['via'], r['access_kind']) for r in
             self.raw('SELECT via, access_kind FROM memory_refs ORDER BY id')],
            [('recall', 'read'), ('write', 'write'), ('view', 'read')])

    def test_search_hits_keep_their_rank_and_a_hash_not_the_text(self):
        self.mk('a'), self.mk('b'), self.mk('c')
        self.log('search_hit', [('user.t', 'b'), ('user.t', 'a'), ('user.t', 'gone')],
                 query='  Deploy   TARGET ')
        rows = self.raw('SELECT m.key, r.hit_rank, r.query_hash FROM memory_refs r '
                        'JOIN memories m ON m.id = r.memory_id ORDER BY r.hit_rank')
        self.assertEqual([(r['key'], r['hit_rank']) for r in rows], [('b', 1), ('a', 2)])
        self.assertEqual({r['query_hash'] for r in rows}, {query_hash('deploy target')})
        self.assertEqual(len(query_hash('anything')), 12)
        # Rank and hash belong to search hits only.
        self.log('recall', [('user.t', 'c')], query='ignored')
        last = self.raw('SELECT hit_rank, query_hash FROM memory_refs ORDER BY id DESC')[0]
        self.assertEqual((last['hit_rank'], last['query_hash']), (None, None))

    def test_a_bad_via_is_dropped_and_logged(self):
        self.mk()
        with mock.patch.object(_manager, '_log') as log:
            self.log('read', [('user.t', 'k')])
        self.assertEqual(self.raw('SELECT * FROM memory_refs'), [])
        self.assertIn("unknown via 'read'", log.call_args.args[0])

    def test_a_database_error_is_logged_never_raised(self):
        self.mk()
        with mock.patch.object(MemoryManager, 'store', side_effect=sqlite3.OperationalError('locked')), \
                mock.patch.object(_manager, '_log') as log:
            self.log('recall', [('user.t', 'k')])
        self.assertIn('log_refs failed (recall task:t1', log.call_args.args[0])

    def test_nothing_is_capped_per_memory(self):
        self.mk()
        for i in range(250):
            self.log('recall', [('user.t', 'k')], ref=('task', f't{i}'))
        self.assertEqual(len(self.raw('SELECT * FROM memory_refs')), 250)


class PruneTests(TraceTestCase):

    def _age(self, ref_id, days):
        self.raw('UPDATE memory_refs SET at = ? WHERE ref_id = ?',
                 (time.time() - days * DAY, ref_id))

    def test_drops_old_rows_but_keeps_anything_still_active(self):
        self.mk()
        self.log('recall', [('user.t', 'k')], ref=('task', 'old'))
        self.log('recall', [('user.t', 'k')], ref=('task', 'busy'))
        self.log('search_hit', [('user.t', 'k')], ref=('task', 'busy'), query='q')
        self.log('view', [('user.t', 'k')], ref=('dashboard', 'me'))
        self._age('old', 120)
        self._age('me', 120)
        # The busy Build's first row is old, its latest one is recent.
        self.raw("UPDATE memory_refs SET at = ? WHERE ref_id = 'busy' AND via = 'recall'",
                 (time.time() - 120 * DAY,))

        self.assertEqual(MemoryManager.prune_refs(), 2)

        left = {(r['ref_id'], r['via']) for r in
                self.raw('SELECT ref_id, via FROM memory_refs')}
        self.assertEqual(left, {('busy', 'recall'), ('busy', 'search_hit')})
        self.assertEqual(MemoryManager.prune_refs(), 0)


class TraceViewTests(TraceTestCase):

    def test_a_builds_trace_lists_each_memory_once_by_its_main_use(self):
        for key in ('given', 'looked', 'saved', 'seen'):
            self.mk(key)
        self.log('inject', [('user.t', 'given')])
        self.log('search_hit', [('user.t', 'looked'), ('user.t', 'seen')], query='q')
        self.log('recall', [('user.t', 'looked')])
        self.log('recall', [('user.t', 'looked')])
        self.log('write', [('user.t', 'saved')])
        self.log('recall', [('user.t', 'given')], ref=('thread', 'other'))

        trace = MemoryManager.trace(ref_kind='task', ref_id='t1')

        self.assertEqual([(m['key'], m['via']) for m in trace],
                         [('given', 'inject'), ('looked', 'recall'),
                          ('saved', 'write'), ('seen', 'search_hit')])
        looked = trace[1]
        self.assertEqual(looked['uses'], {'recall': 2, 'search_hit': 1})
        self.assertFalse(looked['deleted'])
        self.assertGreater(looked['last_at'], 0)

    def test_legacy_rows_and_deleted_memories(self):
        old = self.mk('old')
        self.mk('gone')
        # A row written before #955 (or by rolled-back code): no via.
        self.raw('INSERT INTO memory_refs (memory_id, ref_kind, ref_id, access_kind, at) '
                 "VALUES (?, 'task', 't1', 'read', ?)", (old['id'], time.time()))
        self.log('recall', [('user.t', 'gone')])
        MemoryManager.soft_delete(namespace='user.t', key='gone')

        trace = {m['key']: m for m in MemoryManager.trace(ref_kind='task', ref_id='t1')}

        self.assertEqual(trace['old']['via'], 'read')
        self.assertTrue(trace['gone']['deleted'])
        self.assertEqual(MemoryManager.trace(ref_kind='task', ref_id='nobody'), [])

    def test_used_by_groups_one_memory_by_who_used_it(self):
        self.mk()
        self.log('recall', [('user.t', 'k')], ref=('task', 'b1'))
        self.log('search_hit', [('user.t', 'k')], ref=('task', 'b1'), query='q')
        self.log('write', [('user.t', 'k')], ref=('thread', 'c1'))
        self.log('view', [('user.t', 'k')], ref=('dashboard', 'me'))
        self.log('view', [('user.t', 'k')], ref=('dashboard', 'me'))

        by_ref = {(u['ref_kind'], u['ref_id']): u for u in
                  MemoryManager.used_by(namespace='user.t', key='k')}

        self.assertEqual(by_ref[('task', 'b1')]['via'], 'recall')
        self.assertEqual(by_ref[('task', 'b1')]['uses'], {'recall': 1, 'search_hit': 1})
        self.assertEqual(by_ref[('thread', 'c1')]['via'], 'write')
        self.assertEqual(by_ref[('dashboard', 'me')]['uses'], {'view': 2})
        self.assertEqual(MemoryManager.used_by(namespace='user.t', key='nope'), [])


if __name__ == '__main__':
    unittest.main()
