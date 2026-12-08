"""Replacing a memory with a newer one, atomically (#956).

`supersede` writes the new memory, links it to the old one as `supersedes`
and soft-deletes the old one, in one transaction (acceptance 3). Read in
this order: the happy path; what relations() and replaced_by() show
afterwards; the refusals; and the all-or-nothing guarantee.

Run with:    python3 -m unittest tests.memory_supersede_test
(from charts/workspace/)
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import memory.store as _store_mod  # noqa: E402
from memory.manager import (  # noqa: E402
    MemoryManager, NotFound, ValidationError, SUPERSEDES)
from memory.store import MemoryStore  # noqa: E402

NS = 'project.kc'


class SupersedeTestCase(unittest.TestCase):
    """A throwaway store per test, never the workspace's real database."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.db = os.path.join(self._tmpdir.name, 'memory.db')
        self._orig = (MemoryManager._store, _store_mod._INITIALIZED)
        _store_mod._INITIALIZED = False
        MemoryManager._store = MemoryStore(self.db)
        self.addCleanup(self._restore)
        MemoryManager.upsert(namespace=NS, key='old', value='deploy with kubectl apply')

    def _restore(self):
        MemoryManager._store, _store_mod._INITIALIZED = self._orig

    def replace(self, key='new', old=(NS, 'old'), **kw):
        kw.setdefault('value', 'deploy with helm upgrade')
        return MemoryManager.supersede(old_namespace=old[0], old_key=old[1],
                                       namespace=NS, key=key, source='task:t1', **kw)

    def get(self, key, include_deleted=False):
        return MemoryManager.get(namespace=NS, key=key, include_deleted=include_deleted)

    def raw(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def relation_count(self):
        return self.raw('SELECT COUNT(*) FROM relations')[0][0]


class SupersedeTests(SupersedeTestCase):

    def test_writes_new_links_and_retires_old(self):
        row = self.replace()
        self.assertEqual(row['key'], 'new')
        self.assertEqual(row['superseded'], {'namespace': NS, 'key': 'old'})
        self.assertIsNone(self.get('old'))
        self.assertIsNotNone(self.get('old', include_deleted=True)['deleted_at'])
        rel = self.raw('SELECT r.kind, s.key AS src, d.key AS dst, r.created_by '
                       'FROM relations r JOIN memories s ON s.id = r.src_id '
                       'JOIN memories d ON d.id = r.dst_id')
        self.assertEqual([tuple(r) for r in rel], [(SUPERSEDES, 'new', 'old', 'task:t1')])
        ops = [r['op'] for r in MemoryManager.history(namespace=NS, key='old')]
        self.assertEqual(ops[0], 'delete')

    def test_relations_keep_showing_the_replaced_memory(self):
        MemoryManager.upsert(namespace=NS, key='other', value='x')
        MemoryManager.link(src_namespace=NS, src_key='old', dst_namespace=NS,
                           dst_key='other', kind='related-to')
        self.replace()
        rels = MemoryManager.relations(namespace=NS, key='new')
        self.assertEqual([(r['kind'], r['direction'], r['other_key'], r['other_deleted'])
                          for r in rels], [(SUPERSEDES, 'out', 'old', True)])
        # Other kinds of edge to a deleted memory stay hidden, as before.
        self.assertEqual(MemoryManager.relations(namespace=NS, key='other'), [])

    def test_replaced_by_points_at_the_new_memory(self):
        self.replace()
        self.assertEqual(MemoryManager.replaced_by(namespace=NS, key='old'),
                         {'namespace': NS, 'key': 'new'})
        self.assertIsNone(MemoryManager.replaced_by(namespace=NS, key='new'))
        self.assertIsNone(MemoryManager.replaced_by(namespace='bad/ns', key='x'))

    def test_can_replace_into_an_existing_key(self):
        MemoryManager.upsert(namespace=NS, key='new', value='draft')
        MemoryManager.feedback(namespace=NS, key='new', verdict='wrong',
                               ref_kind='task', ref_id='t1')
        row = self.replace()
        self.assertEqual(row['value'], 'deploy with helm upgrade')
        self.assertEqual(row['version'], 2)
        self.assertIsNone(row['review_verdict'])
        self.assertEqual(row['confidence'], 1.0)

    def test_an_existing_link_is_not_an_error(self):
        MemoryManager.upsert(namespace=NS, key='new', value='draft')
        MemoryManager.link(src_namespace=NS, src_key='new', dst_namespace=NS,
                           dst_key='old', kind=SUPERSEDES)
        self.replace()
        self.assertEqual(self.relation_count(), 1)
        self.assertIsNone(self.get('old'))


class RefusalTests(SupersedeTestCase):

    def assert_nothing_changed(self):
        self.assertIsNotNone(self.get('old'))
        self.assertIsNone(self.get('new', include_deleted=True))
        self.assertEqual(self.relation_count(), 0)

    def test_old_memory_missing_or_already_deleted(self):
        with self.assertRaises(NotFound) as cm:
            self.replace(old=(NS, 'ghost'))
        self.assertIn('ghost', str(cm.exception))
        self.assert_nothing_changed()
        MemoryManager.soft_delete(namespace=NS, key='old')
        with self.assertRaises(NotFound):
            self.replace()
        self.assertIsNone(self.get('new', include_deleted=True))

    def test_a_memory_cannot_replace_itself(self):
        with self.assertRaises(ValidationError):
            self.replace(key='old')
        self.assertIsNotNone(self.get('old'))

    def test_bad_new_memory_is_refused_before_anything_is_written(self):
        with self.assertRaises(ValidationError):
            self.replace(kind='nonsense')
        with self.assertRaises(ValidationError):
            self.replace(old=('bad/ns', 'old'))
        self.assert_nothing_changed()

    def test_all_or_nothing_when_a_step_fails(self):
        with mock.patch.object(MemoryManager, '_soft_delete_tx',
                               side_effect=sqlite3.OperationalError('disk I/O error')):
            with self.assertRaises(sqlite3.OperationalError):
                self.replace()
        self.assert_nothing_changed()


class ResaveDeletedKeyTests(SupersedeTestCase):
    """Migration 007: saving under a key that was deleted before used to fail
    with "database disk image is malformed" (the FTS update trigger dropped
    an index entry that was never there). `supersede` deletes by design, so
    a replaced key must stay usable."""

    def fts_integrity(self):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('integrity-check')")
        finally:
            conn.close()

    def test_a_deleted_key_can_be_saved_again_and_is_searchable_once(self):
        MemoryManager.soft_delete(namespace=NS, key='old')
        row = MemoryManager.upsert(namespace=NS, key='old', value='kubectl rollout restart')
        self.assertIsNone(row['deleted_at'])
        hits = MemoryManager.search(q='rollout', namespaces=[NS])
        self.assertEqual([h['key'] for h in hits], ['old'])
        self.assertEqual(MemoryManager.search(q='apply', namespaces=[NS]), [])
        self.fts_integrity()

    def test_a_replaced_key_can_be_reused(self):
        self.replace()
        MemoryManager.upsert(namespace=NS, key='old', value='back again')
        self.assertIsNotNone(self.get('old'))
        self.fts_integrity()

    def test_migration_007_is_idempotent(self):
        conn = sqlite3.connect(self.db, isolation_level=None)
        try:
            _store_mod._migration_007(conn)
            _store_mod._migration_007(conn)
            triggers = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' "
                "AND name='memories_fts_update'")]
        finally:
            conn.close()
        self.assertEqual(triggers, ['memories_fts_update'])
        MemoryManager.soft_delete(namespace=NS, key='old')
        MemoryManager.upsert(namespace=NS, key='old', value='still works')
        self.fts_integrity()


class ParseSupersedesTests(unittest.TestCase):

    def test_accepts_an_object_and_nothing_else(self):
        parse = MemoryManager.parse_supersedes
        self.assertIsNone(parse(None))
        self.assertEqual(parse({'namespace': 'a.b', 'key': 'c.d'}), ('a.b', 'c.d'))
        for bad in ('a.b.c', {'namespace': 'a'}, {'namespace': 1, 'key': 'k'}, []):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                parse(bad)


if __name__ == '__main__':
    unittest.main()
