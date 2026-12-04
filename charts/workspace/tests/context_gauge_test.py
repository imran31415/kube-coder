"""Context-window + prompt-cache gauge (#946).

The derivation lives in context_gauge.py so the web dashboard and the mobile
app render identical numbers. These tests pin it down, plus the two places that
feed it from data #574 already records: the Claude stream (Hypervisor threads)
and the session transcript (Builds).

Run with:    python3 -m unittest tests.context_gauge_test
(from charts/workspace/)
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import context_gauge as cg  # noqa: E402
import hypervisor_session as hs  # noqa: E402
import token_usage as tu  # noqa: E402


def rec(inp=10, read=0, write=0, out=5, model='claude-opus-5-5', at=1000,
        context=None, notes=None):
    r = {'input': inp, 'cache_read': read, 'cache_write': write, 'output': out,
         'model': model, 'at': at, 'notes': notes or []}
    r['context'] = context if context is not None else inp + read + write
    return r


class ContextWindowTableTest(unittest.TestCase):
    def test_known_families(self):
        self.assertEqual(cg.context_window('claude-opus-5-5'), 1_000_000)
        self.assertEqual(cg.context_window('claude-fable-5-2'), 1_000_000)
        self.assertEqual(cg.context_window('claude-sonnet-4-6'), 1_000_000)
        self.assertEqual(cg.context_window('claude-haiku-4-5'), 200_000)
        self.assertEqual(cg.context_window('claude-haiku-4-5-20251001'), 200_000)
        self.assertEqual(cg.context_window('claude-sonnet-4-5'), 200_000)

    def test_longest_prefix_wins(self):
        # claude-opus-4-8 must not fall through to the generic claude-opus-4.
        self.assertEqual(cg.context_window('claude-opus-4-8'), 1_000_000)
        self.assertEqual(cg.context_window('claude-opus-4-20250514'), 200_000)

    def test_long_context_suffix(self):
        self.assertEqual(cg.context_window('claude-sonnet-4-5[1m]'), 1_000_000)
        self.assertEqual(cg.context_window('claude-opus-5[1m]'), 1_000_000)

    def test_provider_decorations(self):
        self.assertEqual(cg.context_window('us.anthropic.claude-haiku-4-5'), 200_000)
        self.assertEqual(cg.context_window('claude-opus-4-5@20251101'), 200_000)
        self.assertEqual(cg.context_window('  Claude-Opus-5-5 '), 1_000_000)

    def test_unknown_models_have_no_window(self):
        for m in ('', None, 42, 'gpt-5', 'deepseek-chat', 'claude-unknown-9',
                  'claude-opus-55'):
            self.assertIsNone(cg.context_window(m), repr(m))


class GaugeContextTest(unittest.TestCase):
    def test_percentage_and_levels(self):
        g = cg.gauge(rec(inp=2, read=100_000, write=98, model='claude-haiku-4-5'))
        self.assertEqual(g['context']['tokens'], 100_100)
        self.assertEqual(g['context']['window'], 200_000)
        self.assertEqual(g['context']['pct'], 50.0)
        self.assertEqual(g['context']['level'], 'ok')
        self.assertEqual(g['context']['warning'], '')
        high = cg.gauge(rec(read=160_000, model='claude-haiku-4-5'))
        self.assertEqual(high['context']['level'], 'high')
        crit = cg.gauge(rec(read=185_000, model='claude-haiku-4-5'))
        self.assertEqual(crit['context']['level'], 'critical')
        self.assertEqual(crit['context']['warning'], 'Near auto-compaction')

    def test_unknown_model_shows_tokens_without_a_percentage(self):
        g = cg.gauge(rec(inp=500, read=1500, model='some-local-model'))
        self.assertEqual(g['context']['tokens'], 2000)
        self.assertIsNone(g['context']['window'])
        self.assertIsNone(g['context']['pct'])
        self.assertEqual(g['context']['level'], '')
        # The cache share needs no window, so it still renders.
        self.assertEqual(g['cache']['pct'], 75.0)

    def test_context_uses_the_last_call_not_the_turn_sum(self):
        """Ten tool calls re-send the prompt ten times; the turn sum would read
        ~10x fuller than the window really is."""
        r = cg.make_record({'input': 10, 'cache_read': 900_000, 'cache_write': 0,
                            'output': 50},
                           {'input': 1, 'cache_read': 90_000, 'cache_write': 9,
                            'model': 'claude-opus-5-5'}, at=5)
        self.assertEqual(r['context'], 90_010)
        g = cg.gauge(r)
        self.assertEqual(g['context']['pct'], 9.0)
        # The cache share and the split are the TURN's.
        self.assertEqual(g['split']['cache_read'], 900_000)

    def test_record_falls_back_to_turn_totals_and_model(self):
        r = cg.make_record({'input': 3, 'cache_read': 7}, None,
                           model='claude-opus-5-5', at=1.5)
        self.assertEqual(r['context'], 10)
        self.assertEqual(r['model'], 'claude-opus-5-5')
        self.assertEqual(r['at'], 1)

    def test_nothing_to_record(self):
        self.assertIsNone(cg.make_record({'output': 4}, {}))
        self.assertIsNone(cg.make_record(None, None))
        self.assertIsNone(cg.gauge(None))
        self.assertIsNone(cg.gauge('junk'))

    def test_shift_keeps_two_turns(self):
        prod = {}
        cg.shift(prod, {'n': 1})
        self.assertEqual(prod, {'last_turn': {'n': 1}})
        cg.shift(prod, {'n': 2})
        cg.shift(prod, {'n': 3})
        self.assertEqual(prod, {'last_turn': {'n': 3}, 'prev_turn': {'n': 2}})
        cg.shift(prod, None)  # a turn that recorded nothing changes nothing
        self.assertEqual(prod['last_turn'], {'n': 3})


class GaugeCacheTest(unittest.TestCase):
    def test_share(self):
        g = cg.gauge(rec(inp=1, read=98, write=1))
        self.assertEqual(g['cache']['pct'], 98.0)
        self.assertFalse(g['cache']['cold'])

    def test_first_turn_cold(self):
        g = cg.gauge(rec(inp=10, read=0, write=20_000))
        self.assertEqual(g['cache']['pct'], 0.0)
        self.assertTrue(g['cache']['cold'])
        self.assertEqual(g['cache']['cause'], 'first_turn')
        self.assertIn('First turn', g['cache']['cause_text'])

    def test_build_unit_names_calls(self):
        g = cg.gauge(rec(read=0, write=100), unit='call')
        self.assertIn('First call', g['cache']['cause_text'])

    def test_model_switch(self):
        prev = rec(read=99_000, write=100, model='claude-opus-5-5', at=100)
        last = rec(read=0, write=90_000, model='claude-sonnet-5-5', at=150)
        g = cg.gauge(last, prev)
        self.assertTrue(g['cache']['cold'])
        self.assertEqual(g['cache']['cause'], 'model_switch')
        self.assertIn('claude-opus-5-5 → claude-sonnet-5-5', g['cache']['cause_text'])
        self.assertEqual(g['cache']['prev_pct'], 99.9)

    def test_system_prompt_note(self):
        prev = rec(read=99_000, write=100, at=100)
        last = rec(read=1000, write=90_000, at=150, notes=['lost_watchers'])
        g = cg.gauge(last, prev)
        self.assertEqual(g['cache']['cause'], 'system_prompt_note')
        self.assertIn('lost-watcher notice', g['cache']['cause_text'])

    def test_idle_gap(self):
        prev = rec(read=99_000, write=100, at=100)
        last = rec(read=0, write=90_000, at=100 + 45 * 60)
        g = cg.gauge(last, prev)
        self.assertEqual(g['cache']['cause'], 'idle')
        self.assertIn('45 min', g['cache']['cause_text'])

    def test_unexplained_drop_is_cold_without_a_cause(self):
        prev = rec(read=99_000, write=100, at=100)
        last = rec(read=0, write=90_000, at=130)
        g = cg.gauge(last, prev)
        self.assertTrue(g['cache']['cold'])
        self.assertEqual((g['cache']['cause'], g['cache']['cause_text']), ('', ''))

    def test_steadily_low_is_not_flagged(self):
        """The flag is for a sudden drop; a share that was already low is
        visible from the number itself."""
        prev = rec(read=30, write=70, at=100)
        last = rec(read=25, write=75, at=110)
        self.assertFalse(cg.gauge(last, prev)['cache']['cold'])

    def test_no_input_no_share(self):
        g = cg.gauge(rec(inp=0, read=0, write=0, context=5))
        self.assertIsNone(g['cache']['pct'])
        self.assertFalse(g['cache']['cold'])


class ThreadCaptureTest(unittest.TestCase):
    """The Claude adapter keeps the last main-thread call and the turn's
    one-off notes; the runner turns them into records; summary() exposes the
    gauge."""

    @staticmethod
    def _assistant(read, write=0, inp=1, model='claude-opus-5-5', parent=None):
        o = {'type': 'assistant', 'message': {
            'model': model, 'content': [{'type': 'text', 'text': 'x'}],
            'usage': {'input_tokens': inp, 'cache_read_input_tokens': read,
                      'cache_creation_input_tokens': write, 'output_tokens': 3}}}
        if parent:
            o['parent_tool_use_id'] = parent
        return json.dumps(o)

    def test_last_main_thread_call_wins_and_subagents_are_skipped(self):
        a = hs.ClaudeAdapter()
        ctx = {}
        a.parse(ctx, self._assistant(read=1000))
        a.parse(ctx, self._assistant(read=5000, write=10))
        a.parse(ctx, self._assistant(read=77, parent='toolu_1'))
        self.assertEqual(ctx['_turn_last_call'],
                         {'input': 1, 'cache_read': 5000, 'cache_write': 10,
                          'output': 3, 'model': 'claude-opus-5-5'})

    def test_build_resets_and_records_notes(self):
        a = hs.ClaudeAdapter()
        ctx = {'_turn_last_call': {'input': 1}, 'claude_session_id': 's',
               'lost_bg_watchers': ['sleep 60']}
        a.build(ctx, 'hi', first=False)
        self.assertNotIn('_turn_last_call', ctx)
        self.assertEqual(ctx['_turn_sys_notes'], ['lost_watchers'])
        ctx2 = {'claude_session_id': 's'}
        a.build(ctx2, 'hi', first=False)
        self.assertNotIn('_turn_sys_notes', ctx2)

    def test_summary_carries_the_gauge(self):
        tmp = tempfile.mkdtemp()
        orig = hs.HYPERVISOR_DIR
        try:
            hs.HYPERVISOR_DIR = os.path.join(tmp, 'threads')
            os.makedirs(hs.HYPERVISOR_DIR)
            s = hs.HypervisorSession.create(assistant='claude', workdir=tmp, cli_cmd='claude',
                                            title='x')
            self.assertIsNone(s.summary()['context_gauge'])
            m = s.read_meta()
            prod = m.setdefault('product', {})
            cg.shift(prod, rec(read=99_000, write=100, at=100))
            cg.shift(prod, rec(read=0, write=90_000, at=120,
                               model='claude-haiku-4-5'))
            s._write_meta(m)
            g = s.summary()['context_gauge']
            self.assertEqual(g['model'], 'claude-haiku-4-5')
            self.assertEqual(g['context']['pct'], 45.0)
            self.assertTrue(g['cache']['cold'])
            self.assertEqual(g['cache']['cause'], 'model_switch')
            # A malformed record degrades to no gauge, never an exception.
            m['product']['last_turn'] = {'context': 'lots', 'model': 7}
            s._write_meta(m)
            self.assertIsNotNone(s.summary())
        finally:
            hs.HYPERVISOR_DIR = orig
            shutil.rmtree(tmp, ignore_errors=True)

    def test_runner_records_the_turn(self):
        """End to end through _run_turn with a fake `claude` on PATH that
        streams two main-thread calls and a result event."""
        tmp = tempfile.mkdtemp()
        orig_dir, orig_home = hs.HYPERVISOR_DIR, hs.WORKSPACE_HOME
        try:
            hs.HYPERVISOR_DIR = os.path.join(tmp, 'threads')
            hs.WORKSPACE_HOME = tmp
            os.makedirs(hs.HYPERVISOR_DIR)
            bindir = os.path.join(tmp, 'bin')
            os.makedirs(bindir)
            lines = [
                {'type': 'system', 'subtype': 'init', 'session_id': 'sess-1'},
                json.loads(self._assistant(read=0, write=40_000, inp=5)),
                json.loads(self._assistant(read=40_000, write=500, inp=5)),
                {'type': 'result', 'subtype': 'success', 'session_id': 'sess-1',
                 'usage': {'input_tokens': 10, 'cache_read_input_tokens': 40_000,
                           'cache_creation_input_tokens': 40_500,
                           'output_tokens': 6}},
            ]
            payload = os.path.join(tmp, 'stream.jsonl')
            with open(payload, 'w') as f:
                f.write('\n'.join(json.dumps(x) for x in lines) + '\n')
            fake = os.path.join(bindir, 'claude')
            with open(fake, 'w') as f:
                f.write(f'#!/bin/sh\ncat "{payload}"\n')
            os.chmod(fake, 0o755)
            s = hs.HypervisorSession.create(assistant='claude', workdir=tmp, cli_cmd='claude',
                                            title='x')
            with mock.patch.dict(os.environ,
                                 {'PATH': bindir + os.pathsep + os.environ['PATH']}):
                s._run_turn('hello', first=True, meta=s.read_meta())
            m = s.read_meta()
            last = m['product']['last_turn']
            self.assertEqual(last['context'], 40_505)
            self.assertEqual(last['cache_read'], 40_000)
            self.assertEqual(last['model'], 'claude-opus-5-5')
            # Transient per-turn keys never persist on the adapter ctx.
            for k in ('_turn_last_call', '_turn_sys_notes', '_turn_usage'):
                self.assertNotIn(k, m['adapter'])
            g = s.summary()['context_gauge']
            self.assertEqual(g['context']['tokens'], 40_505)
            self.assertAlmostEqual(g['cache']['pct'], 49.7)
            self.assertEqual(g['cache']['cause'], 'first_turn')
        finally:
            hs.HYPERVISOR_DIR, hs.WORKSPACE_HOME = orig_dir, orig_home
            shutil.rmtree(tmp, ignore_errors=True)


class BuildRecentCallsTest(unittest.TestCase):
    """Builds: the transcript reader keeps the last two main-thread calls."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _line(self, mid, read, write=0, model='claude-opus-5-5',
              ts='2026-07-30T00:00:00Z', side=False):
        return json.dumps({
            'type': 'assistant', 'isSidechain': side, 'timestamp': ts,
            'message': {'id': mid, 'model': model, 'usage': {
                'input_tokens': 1, 'cache_read_input_tokens': read,
                'cache_creation_input_tokens': write, 'output_tokens': 2}}}) + '\n'

    def test_recent_calls_resume_and_skip_sidechains(self):
        p = os.path.join(self.tmp, 's.jsonl')
        with open(p, 'w') as f:
            f.write(self._line('m1', 0, 30_000))
            f.write(self._line('m2', 30_000, 10))
        _, state = tu.ingest([p])
        r = tu.recent_calls(state, p)
        self.assertEqual([x['cache_read'] for x in r], [0, 30_000])
        self.assertEqual(r[-1]['at'], 1785369600)
        with open(p, 'a') as f:
            f.write(self._line('m3', 5, 1, side=True))
            f.write(self._line('m4', 0, 31_000, ts='2026-07-30T01:00:00Z'))
        _, state = tu.ingest([p], state)
        r = tu.recent_calls(state, p)
        self.assertEqual([x['cache_read'] for x in r], [30_000, 0])
        g = cg.gauge(*[cg.make_record(x, x, at=x['at']) for x in reversed(r)],
                     unit='call')
        self.assertTrue(g['cache']['cold'])
        self.assertEqual(g['cache']['cause'], 'idle')
        self.assertIn('60 min', g['cache']['cause_text'])

    def test_recent_calls_tolerates_junk(self):
        self.assertEqual(tu.recent_calls(None, 'x'), [])
        self.assertEqual(tu.recent_calls({'files': 'nope'}, 'x'), [])
        self.assertEqual(tu.recent_calls({'files': {'x': {'recent': 'z'}}}, 'x'), [])
        self.assertIsNone(tu._iso_epoch('yesterday'))
        self.assertIsNone(tu._iso_epoch(None))


if __name__ == '__main__':
    unittest.main()
