"""Memory feedback and the "needs review" flag (#956).

Read in this order:
- migration 006 adds four nullable review columns and is safe to run twice;
- feedback: helpful/stale/wrong move `confidence` by fixed steps (clamped),
  stale/wrong raise the review flag, a `feedback` trace row is written, and a
  rating is not an edit (no version bump, no access bump);
- ranking multiplies by confidence, so a memory flagged wrong drops below an
  otherwise equal one (acceptance 1);
- the flag clears on new content (upsert, a value edit) or a person's
  "Looks right" (resolve_review), and never on a metadata-only edit.

Run with:    python3 -m unittest tests.memory_feedback_test
(from charts/workspace/)
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import memory.store as _store_mod  # noqa: E402
from memory.manager import (  # noqa: E402
    MemoryManager, NotFound, ValidationError, REVIEW_NOTE_MAX)
from memory.store import MemoryStore  # noqa: E402

NS = 'project.kc'
TASK = ('task', 't1')


class FeedbackTestCase(unittest.TestCase):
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

    def mk(self, key='k', value='deploy with helm upgrade', **kw):
        return MemoryManager.upsert(namespace=NS, key=key, value=value, **kw)

    def rate(self, verdict, key='k', note=None, ref=TASK):
        return MemoryManager.feedback(namespace=NS, key=key, verdict=verdict,
                                      note=note, ref_kind=ref[0], ref_id=ref[1])

    def row(self, key='k'):
        return MemoryManager.get(namespace=NS, key=key)

    def raw(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


class MigrationTests(FeedbackTestCase):

    def test_adds_the_review_columns_once(self):
        self.mk()
        cols = [r['name'] for r in self.raw('PRAGMA table_info(memories)')]
        self.assertTrue({'review_verdict', 'review_note', 'review_at',
                         'review_by'} <= set(cols))
        conn = sqlite3.connect(self.db, isolation_level=None)
        try:
            _store_mod._migration_006(conn)   # a second process, or a re-run
            _store_mod._migration_006(conn)
        finally:
            conn.close()
        cols_after = [r['name'] for r in self.raw('PRAGMA table_info(memories)')]
        self.assertEqual(cols_after, cols)

    def test_new_and_existing_memories_start_unflagged(self):
        row = self.mk()
        self.assertIsNone(row['review_verdict'])
        self.assertEqual(row['confidence'], 1.0)


class FeedbackTests(FeedbackTestCase):

    def test_wrong_halves_confidence_and_flags_for_review(self):
        self.mk()
        row = self.rate('wrong', note='the chart moved to charts/v2')
        self.assertEqual(row['confidence'], 0.5)
        self.assertEqual(row['review_verdict'], 'wrong')
        self.assertEqual(row['review_note'], 'the chart moved to charts/v2')
        self.assertEqual(row['review_by'], 'task:t1')
        self.assertIsNotNone(row['review_at'])

    def test_stale_lowers_less_and_flags(self):
        self.mk()
        row = self.rate('stale')
        self.assertEqual(row['confidence'], 0.75)
        self.assertEqual(row['review_verdict'], 'stale')
        self.assertIsNone(row['review_note'])   # empty note stored as NULL

    def test_helpful_raises_confidence_and_never_clears_a_flag(self):
        self.mk()
        self.rate('wrong', note='bad')
        row = self.rate('helpful', ref=('thread', 'c9'))
        self.assertEqual(row['confidence'], 0.6)
        self.assertEqual(row['review_verdict'], 'wrong')
        self.assertEqual(row['review_by'], 'task:t1')

    def test_confidence_is_clamped_to_zero_and_one(self):
        self.mk()
        self.assertEqual(self.rate('helpful')['confidence'], 1.0)
        self.rate('wrong')
        self.assertEqual(self.rate('wrong')['confidence'], 0.0)
        self.assertEqual(self.rate('wrong')['confidence'], 0.0)

    def test_the_latest_report_wins(self):
        self.mk()
        self.rate('wrong', note='first')
        row = self.rate('stale', note='second', ref=('thread', 'c2'))
        self.assertEqual((row['review_verdict'], row['review_note'], row['review_by']),
                         ('stale', 'second', 'thread:c2'))

    def test_a_rating_is_traced_but_is_not_a_use_or_an_edit(self):
        before = self.mk()
        self.rate('helpful')
        after = self.row()
        self.assertEqual(after['version'], before['version'])
        self.assertEqual(after['updated_at'], before['updated_at'])
        self.assertEqual(after['access_count'], 0)
        self.assertIsNone(after['last_accessed_at'])
        refs = self.raw('SELECT ref_kind, ref_id, via, access_kind FROM memory_refs')
        self.assertEqual([tuple(r) for r in refs], [('task', 't1', 'feedback', 'read')])

    def test_a_rated_memory_shows_in_the_build_trace(self):
        self.mk('recalled')
        self.mk('rated')
        MemoryManager.log_ref(namespace=NS, key='recalled', ref_kind='task',
                              ref_id='t1', via='recall')
        self.rate('helpful', key='recalled')
        self.rate('wrong', key='rated')
        trace = {m['key']: m for m in MemoryManager.trace(ref_kind='task', ref_id='t1')}
        self.assertEqual(trace['recalled']['via'], 'recall')
        self.assertEqual(trace['recalled']['uses'], {'recall': 1, 'feedback': 1})
        self.assertEqual(trace['rated']['via'], 'feedback')

    def test_rejects_bad_input_without_writing(self):
        self.mk()
        for bad in ('meh', None, ['wrong']):
            with self.subTest(verdict=bad), self.assertRaises(ValidationError):
                self.rate(bad)
        with self.assertRaises(ValidationError):
            self.rate('wrong', note='x' * (REVIEW_NOTE_MAX + 1))
        with self.assertRaises(ValidationError):
            self.rate('wrong', note=42)
        with self.assertRaises(ValidationError):
            MemoryManager.feedback(namespace='bad/ns', key='k', verdict='wrong',
                                   ref_kind='task', ref_id='t1')
        self.assertEqual(self.row()['confidence'], 1.0)
        self.assertEqual(self.raw('SELECT COUNT(*) FROM memory_refs')[0][0], 0)

    def test_missing_or_deleted_memory_is_not_found(self):
        with self.assertRaises(NotFound):
            self.rate('wrong', key='ghost')
        self.mk('gone')
        MemoryManager.soft_delete(namespace=NS, key='gone')
        with self.assertRaises(NotFound):
            self.rate('wrong', key='gone')


class RankingTests(FeedbackTestCase):

    def test_a_memory_flagged_wrong_drops_below_an_equal_one(self):
        self.mk('a', value='deploy the chart with helm upgrade')
        self.mk('b', value='deploy the chart with helm upgrade')
        self.rate('wrong', key='a')
        hits = MemoryManager.search(q='helm upgrade', namespaces=[NS])
        self.assertEqual([h['key'] for h in hits], ['b', 'a'])
        self.assertAlmostEqual(hits[1]['_score'], hits[0]['_score'] / 2, places=3)

    def test_score_uses_confidence_without_the_or_idiom(self):
        now = time.time()
        base = {'fts_rank': -2.0, 'importance': 0.5, 'updated_at': now}
        full = MemoryManager._rerank_score({**base, 'confidence': None}, now)
        self.assertAlmostEqual(MemoryManager._rerank_score({**base, 'confidence': 1.0}, now), full)
        self.assertEqual(MemoryManager._rerank_score({**base, 'confidence': 0.0}, now), 0.0)
        self.assertEqual(MemoryManager._fused_score({**base, 'confidence': 0.0}, 1.0, now), 0.0)

    def test_injection_skips_a_memory_rated_wrong_twice(self):
        self.mk('bad', value='deploy the chart with helm upgrade', importance=0.9)
        self.rate('wrong', key='bad')
        self.rate('wrong', key='bad')
        picked = MemoryManager.top_for_prompt('helm upgrade deploy')
        self.assertNotIn('bad', [m['key'] for m in picked])

    def test_keywordless_fallback_weighs_confidence_too(self):
        MemoryManager.upsert(namespace='user.p', key='hi', value='tabs',
                             kind='preference', importance=0.9)
        MemoryManager.upsert(namespace='user.p', key='lo', value='spaces',
                             kind='preference', importance=0.6)
        MemoryManager.upsert(namespace='user.p', key='zero', value='x',
                             kind='preference', importance=1.0)
        MemoryManager.feedback(namespace='user.p', key='hi', verdict='wrong',
                               ref_kind='task', ref_id='t1')
        for _ in range(2):
            MemoryManager.feedback(namespace='user.p', key='zero', verdict='wrong',
                                   ref_kind='task', ref_id='t1')
        picked = [m['key'] for m in MemoryManager.top_for_prompt('the and of')]
        self.assertEqual(picked, ['lo', 'hi'])   # 0.6 > 0.9*0.5; zero is out


class ReviewClearTests(FeedbackTestCase):

    def flagged(self):
        self.mk()
        self.rate('wrong', note='stale path')

    def test_a_rewrite_clears_the_flag_and_restores_trust(self):
        self.flagged()
        row = self.mk(value='deploy with helm upgrade --atomic')
        self.assertIsNone(row['review_verdict'])
        self.assertIsNone(row['review_note'])
        self.assertEqual(row['confidence'], 1.0)

    def test_a_value_edit_clears_the_flag(self):
        self.flagged()
        row = MemoryManager.update_partial(namespace=NS, key='k', value='fixed')
        self.assertIsNone(row['review_verdict'])
        self.assertEqual(row['confidence'], 1.0)

    def test_a_value_edit_keeps_an_explicit_confidence(self):
        self.flagged()
        row = MemoryManager.update_partial(namespace=NS, key='k', value='fixed',
                                           confidence=0.3)
        self.assertEqual(row['confidence'], 0.3)
        self.assertIsNone(row['review_verdict'])

    def test_a_metadata_edit_or_same_value_keeps_the_flag(self):
        self.flagged()
        row = MemoryManager.update_partial(namespace=NS, key='k', tags='ops')
        self.assertEqual((row['review_verdict'], row['confidence']), ('wrong', 0.5))
        row = MemoryManager.update_partial(namespace=NS, key='k',
                                           value='deploy with helm upgrade')
        self.assertEqual((row['review_verdict'], row['confidence']), ('wrong', 0.5))

    def test_looks_right_clears_and_is_safe_to_repeat(self):
        self.flagged()
        row = MemoryManager.resolve_review(namespace=NS, key='k', source='dashboard')
        self.assertIsNone(row['review_verdict'])
        self.assertIsNone(row['review_by'])
        self.assertEqual(row['confidence'], 1.0)
        again = MemoryManager.resolve_review(namespace=NS, key='k')
        self.assertEqual(again['version'], row['version'])

    def test_list_can_keep_only_flagged_memories(self):
        self.flagged()
        self.mk('fine')
        self.mk('helped')
        self.rate('helpful', key='helped')
        rows = MemoryManager.list(needs_review=True)
        self.assertEqual([r['key'] for r in rows], ['k'])
        self.assertEqual(len(MemoryManager.list()), 3)

    def test_looks_right_on_a_missing_memory_is_not_found(self):
        with self.assertRaises(NotFound):
            MemoryManager.resolve_review(namespace=NS, key='ghost')


if __name__ == '__main__':
    unittest.main()
