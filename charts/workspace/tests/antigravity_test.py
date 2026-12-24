"""Antigravity (`agy`) as a first-class agent (#958).

The stream fixtures below are agy 1.5.15's real `--output-format stream-json`
lines, captured in a workspace pod (the `init` tool list is shortened). The
success-path lines follow the event shapes agy's headless docs give, since a
real model turn needs a paid credential CI does not have.

Run with:    python3 -m unittest tests.antigravity_test   (from charts/workspace/)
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

import agy_cli  # noqa: E402
import hypervisor_session as hs  # noqa: E402
import runtimes  # noqa: E402
import server  # noqa: E402
import token_usage as tu  # noqa: E402

CTM = server.ClaudeTaskManager
CID = '17e1a838-e7ab-4b4e-b7b5-1ab26afa1149'

# The suite pins "agy cannot say" so it never runs the pod's real `agy models`
# (which would make results depend on whoever is signed in). AccountModelsTests
# drives the real discovery through a mocked subprocess.
_REAL_ACCOUNT_MODELS = runtimes.agy_account_models
_NO_DISCOVERY = mock.patch.object(runtimes, 'agy_account_models', return_value=None)


def setUpModule():
    runtimes.reset_agy_account_models()
    _NO_DISCOVERY.start()


def tearDownModule():
    _NO_DISCOVERY.stop()
    runtimes.reset_agy_account_models()

# ── real agy 1.5.15 output ───────────────────────────────────────────────────

#: A Gemini API key the API rejects.
BAD_KEY_STREAM = [
    {'event': 'init', 'conversation_id': CID,
     'init': {'model': 'gemini-4-neon', 'cwd': '/w', 'tools': ['run_command'],
              'permission_mode': 'request-review'}},
    {'event': 'step_update', 'step_update': {
        'conversation_id': CID, 'step_index': 0, 'state': 'DONE',
        'step_type': 'user_input'}},
    {'event': 'step_update', 'step_update': {
        'conversation_id': CID, 'step_index': 1, 'state': 'DONE',
        'step_type': 'error_message'}},
    {'event': 'result', 'result': {
        'conversation_id': CID, 'status': 'ERROR', 'response': '',
        'error': ('agent executor error: generating and executing: Error 400, '
                  'Message: API key not valid. Please pass a valid API key., '
                  'Status: INVALID_ARGUMENT, Details: [map[reason:API_KEY_INVALID]]'),
        'duration_seconds': 0, 'num_turns': 1,
        'usage': {'input_tokens': 0, 'output_tokens': 0, 'thinking_tokens': 0,
                  'cache_read_tokens': 0, 'total_tokens': 0},
        'finished_reason': 'error'}},
]

#: Signed out, stdin a closed pipe: agy fails at once.
SIGNED_OUT_STREAM = [
    {'event': 'result', 'result': {
        'conversation_id': '', 'status': 'ERROR', 'response': '',
        'error': 'authentication failed or timed out', 'duration_seconds': 0,
        'num_turns': 0,
        'usage': {'input_tokens': 0, 'output_tokens': 0, 'thinking_tokens': 0,
                  'cache_read_tokens': 0, 'total_tokens': 0},
        'finished_reason': 'error'}},
]
SIGNED_OUT_STDERR = ("Error: authentication required. Run 'agy' to log in, then retry.\n"
                     'error: authentication failed or timed out\n')

#: A resumed conversation agy no longer has.
MISSING_CONVERSATION_STREAM = [
    {'event': 'result', 'result': {
        'conversation_id': 'gone', 'status': 'ERROR', 'response': '',
        'error': 'conversation "gone" not found', 'num_turns': 0}},
]

# ── a successful turn, in the documented shapes ──────────────────────────────

USAGE = {'input_tokens': 10302, 'output_tokens': 582, 'thinking_tokens': 551,
         'cache_read_tokens': 8113, 'total_tokens': 10884}


def success_stream(cid=CID):
    su = lambda **kw: {'event': 'step_update',  # noqa: E731
                       'step_update': {'conversation_id': cid, **kw}}
    return [
        {'event': 'init', 'conversation_id': cid,
         'init': {'model': 'gemini-4-neon', 'cwd': '/w', 'tools': []}},
        su(step_index=0, state='DONE', step_type='user_input'),
        su(step_index=1, state='ACTIVE', step_type='agent_response', text_delta='I will '),
        su(step_index=1, state='ACTIVE', step_type='agent_response', text_delta='run it.'),
        su(step_index=1, state='DONE', step_type='agent_response', text_delta=''),
        su(step_index=2, state='ACTIVE', step_type='tool', tool_name='run_command',
           tool_info={'name': 'run_command',
                      'parameters': {'CommandLine': 'echo hello_headless_demo'}}),
        su(step_index=2, state='DONE', step_type='tool', tool_name='run_command',
           tool_info={'name': 'run_command',
                      'parameters': {'CommandLine': 'echo hello_headless_demo'},
                      'output': 'hello_headless_demo\r\n'}),
        su(step_index=3, state='ACTIVE', step_type='agent_response', text_delta='Done: '),
        su(step_index=3, state='DONE', step_type='agent_response',
           text_delta='hello_headless_demo', usage=USAGE),
        {'event': 'result', 'result': {
            'conversation_id': cid, 'status': 'SUCCESS',
            'response': 'Done: hello_headless_demo', 'num_turns': 1, 'usage': USAGE}},
    ]


def feed(adapter, ctx, lines, rc=0):
    out = []
    for line in lines:
        out += adapter.parse(ctx, json.dumps(line) + '\n')
    return out + adapter.finalize(ctx, rc)


class AdapterBuildTests(unittest.TestCase):
    def setUp(self):
        self.a = hs.AntigravityAdapter()
        p = mock.patch.dict(os.environ, {}, clear=False)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('KC_ANTIGRAVITY_MODEL', None)

    def test_selected_through_adapter_for(self):
        self.assertIsInstance(hs._adapter_for('antigravity'), hs.AntigravityAdapter)
        # Claude and Codex keep their own adapters.
        self.assertIsInstance(hs._adapter_for('claude'), hs.ClaudeAdapter)
        self.assertIsInstance(hs._adapter_for('codex'), hs.CodexAdapter)

    def test_first_turn_carries_preamble_model_and_effort(self):
        ctx = {'preamble': 'PRE', 'model': 'gemini-4-neon', 'effort': 'xhigh',
               'workdir': '/w'}
        spec = self.a.build(ctx, 'hi', True)
        self.assertEqual(spec['argv'], [
            'agy', '-p', 'PRE\n\nhi', '--output-format', 'stream-json',
            '--dangerously-skip-permissions', '--model', 'gemini-4-neon',
            '--effort', 'xhigh'])
        self.assertEqual(spec['cwd'], '/w')
        # A closed, empty stdin: a missing login fails at once, not in 60s.
        self.assertEqual(spec['stdin'], '')

    def test_resume_uses_conversation_and_drops_preamble(self):
        ctx = {'preamble': 'PRE', 'agy_conversation_id': CID}
        argv = self.a.build(ctx, 'again', True)['argv']
        self.assertEqual(argv[:3], ['agy', '-p', 'again'])
        self.assertEqual(argv[-2:], ['--conversation', CID])

    def test_effort_is_clamped_to_the_model(self):
        # agy rejects a level the model lacks, so it must never be sent.
        cases = [('gemini-4-neon', 'max', 'xhigh'),
                 ('gemini-4-hydrogen', 'xhigh', 'xhigh'),
                 ('gemini-4-carbon', 'xhigh', 'high'),
                 ('gemini-3.8-flash', 'max', 'high'),
                 ('gemini-4-neon', 'low', 'low')]
        for model, picked, sent in cases:
            with self.subTest(model=model, picked=picked):
                argv = self.a.build({'model': model, 'effort': picked}, 'x', False)['argv']
                self.assertEqual(argv[argv.index('--effort') + 1], sent)

    def test_no_model_means_no_effort(self):
        argv = self.a.build({'effort': 'high'}, 'x', False)['argv']
        self.assertNotIn('--model', argv)
        self.assertNotIn('--effort', argv)

    def test_pod_default_model_applies(self):
        with mock.patch.dict(os.environ, {'KC_ANTIGRAVITY_MODEL': 'gemini-4-carbon'}):
            argv = self.a.build({'effort': 'max'}, 'x', False)['argv']
        self.assertEqual(argv[argv.index('--model') + 1], 'gemini-4-carbon')
        self.assertEqual(argv[argv.index('--effort') + 1], 'high')


class AdapterParseTests(unittest.TestCase):
    def setUp(self):
        self.a = hs.AntigravityAdapter()

    def ctx(self, **kw):
        ctx = dict(kw)
        self.a.build(ctx, 'x', True)
        return ctx

    def test_success_text_tools_and_usage(self):
        ctx = self.ctx(model='gemini-4-neon')
        events = feed(self.a, ctx, success_stream())
        self.assertEqual(events, [
            {'role': 'assistant', 'type': 'message', 'text': 'I will run it.'},
            {'role': 'assistant', 'type': 'tool_call', 'tool_id': 'agy-2',
             'tool': {'name': 'run_command',
                      'input': {'CommandLine': 'echo hello_headless_demo'}}},
            {'role': 'system', 'type': 'tool_result', 'tool_use_id': 'agy-2',
             'is_error': False, 'text': 'hello_headless_demo\r\n'},
            {'role': 'assistant', 'type': 'message', 'text': 'Done: hello_headless_demo'},
        ])
        self.assertEqual(ctx['agy_conversation_id'], CID)
        usage = ctx['_turn_usage']
        self.assertEqual((usage['input'], usage['cache_read'], usage['cache_write'],
                          usage['output']), (2189, 8113, 0, 582))
        self.assertEqual(usage['by_model']['gemini-4-neon']['records'], 1)
        self.assertEqual(ctx['_turn_last_call']['cache_read'], 8113)
        self.assertEqual(ctx['_turn_last_call']['model'], 'gemini-4-neon')
        # Per-turn scratch never outlives the turn.
        self.assertNotIn('_agy_steps', ctx)

    def test_tool_call_shows_while_running(self):
        ctx = self.ctx()
        out = []
        for line in success_stream()[:6]:
            out += self.a.parse(ctx, json.dumps(line))
        self.assertEqual(out[-1]['type'], 'tool_call')

    def test_tool_error_is_flagged(self):
        ctx = self.ctx()
        line = {'event': 'step_update', 'step_update': {
            'step_index': 4, 'state': 'DONE', 'step_type': 'tool',
            'tool_info': {'name': 'view_file', 'parameters': {'Path': '/nope'},
                          'error': {'type': 'NOT_FOUND', 'message': 'no such file'}}}}
        events = self.a.parse(ctx, json.dumps(line))
        self.assertEqual([e['type'] for e in events], ['tool_call', 'tool_result'])
        self.assertTrue(events[1]['is_error'])
        self.assertEqual(events[1]['text'], 'no such file')

    def test_done_event_repeating_the_whole_text_is_not_doubled(self):
        ctx = self.ctx()
        lines = [
            {'event': 'step_update', 'step_update': {
                'step_index': 1, 'state': 'ACTIVE', 'step_type': 'agent_response',
                'text_delta': 'Hello'}},
            {'event': 'step_update', 'step_update': {
                'step_index': 1, 'state': 'DONE', 'step_type': 'agent_response',
                'text_delta': 'Hello world'}},
        ]
        out = []
        for line in lines:
            out += self.a.parse(ctx, json.dumps(line))
        self.assertEqual(out, [{'role': 'assistant', 'type': 'message',
                                'text': 'Hello world'}])

    def test_response_is_used_when_no_text_streamed(self):
        ctx = self.ctx()
        events = feed(self.a, ctx, [{'event': 'result', 'result': {
            'conversation_id': CID, 'status': 'SUCCESS', 'response': 'Just this.'}}])
        self.assertEqual(events, [{'role': 'assistant', 'type': 'message',
                                   'text': 'Just this.'}])

    def test_text_without_a_done_event_is_flushed_at_result(self):
        ctx = self.ctx()
        events = feed(self.a, ctx, [
            {'event': 'step_update', 'step_update': {
                'step_index': 1, 'state': 'ACTIVE', 'step_type': 'agent_response',
                'text_delta': 'partial'}},
            {'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'partial'}}])
        self.assertEqual(events, [{'role': 'assistant', 'type': 'message',
                                   'text': 'partial'}])

    def test_rejected_api_key_is_authentication_required(self):
        ctx = self.ctx()
        events = feed(self.a, ctx, BAD_KEY_STREAM, rc=3)
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertTrue(ev['auth_required'])
        self.assertIn('Gemini API key was rejected', ev['text'])
        self.assertIn('API_KEY_INVALID', ev['detail'])
        # A zero-token failed turn is still a measurement.
        self.assertEqual(tu.classes_total(ctx['_turn_usage']), 0)

    def test_signed_out_is_authentication_required(self):
        ctx = self.ctx()
        events = feed(self.a, ctx, SIGNED_OUT_STREAM, rc=1)
        self.assertTrue(events[0]['auth_required'])
        self.assertIn('not signed in', events[0]['text'])

    def test_missing_conversation_is_forgotten(self):
        ctx = self.ctx(agy_conversation_id='gone')
        events = feed(self.a, ctx, MISSING_CONVERSATION_STREAM, rc=1)
        self.assertNotIn('agy_conversation_id', ctx)
        self.assertNotIn('auth_required', events[0])
        self.assertIn('Send your message again', events[0]['text'])

    def test_no_result_event_with_auth_text_is_still_recognised(self):
        ctx = self.ctx()
        self.a.parse(ctx, 'modelProvider is set to "gemini" in settings.json, but the '
                          'GEMINI_API_KEY environment variable is not set.\n')
        events = self.a.finalize(ctx, 1)
        self.assertTrue(events[0]['auth_required'])
        self.assertIn('no Gemini API key is set', events[0]['text'])

    def test_non_json_output_falls_back_to_raw_text(self):
        ctx = self.ctx()
        self.a.parse(ctx, 'something unexpected\n')
        self.assertEqual(self.a.finalize(ctx, 0),
                         [{'role': 'assistant', 'type': 'message',
                           'text': 'something unexpected'}])


class RunnerTests(unittest.TestCase):
    """End to end through HypervisorSession._run_turn with a fake `agy`."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for attr, val in (('HYPERVISOR_DIR', os.path.join(self.tmp, 'threads')),
                          ('WORKSPACE_HOME', self.tmp)):
            p = mock.patch.object(hs, attr, val)
            p.start()
            self.addCleanup(p.stop)
        os.makedirs(hs.HYPERVISOR_DIR)
        self.bindir = os.path.join(self.tmp, 'bin')
        os.makedirs(self.bindir)
        self.argv_log = os.path.join(self.tmp, 'argv.log')

    def fake_agy(self, lines, stderr='', rc=0):
        payload = os.path.join(self.tmp, 'stream.jsonl')
        with open(payload, 'w') as f:
            f.write('\n'.join(json.dumps(x) for x in lines) + '\n')
        err = os.path.join(self.tmp, 'stderr.txt')
        with open(err, 'w') as f:
            f.write(stderr)
        fake = os.path.join(self.bindir, 'agy')
        with open(fake, 'w') as f:
            # Records its argv and whether stdin was already closed (EOF).
            f.write('#!/bin/sh\n'
                    f'printf "%s\\n" "$@" >> "{self.argv_log}"\n'
                    f'echo "--- stdin:$(cat | wc -c)" >> "{self.argv_log}"\n'
                    f'cat "{err}" >&2\ncat "{payload}"\nexit {rc}\n')
        os.chmod(fake, 0o755)

    def run_turn(self, s, text, first):
        with mock.patch.dict(os.environ,
                             {'PATH': self.bindir + os.pathsep + os.environ['PATH']}):
            s._run_turn(text, first=first, meta=s.read_meta())

    def test_two_turns_stream_and_resume(self):
        s = hs.HypervisorSession.create(assistant='antigravity', workdir=self.tmp,
                                        cli_cmd='agy', title='x',
                                        model='gemini-4-neon', effort='medium',
                                        preamble='PRE')
        self.fake_agy(success_stream())
        self.run_turn(s, 'hello', True)
        self.fake_agy(success_stream())
        self.run_turn(s, 'and again', False)
        with open(self.argv_log) as f:
            log = f.read()
        first, second = log.split('--- stdin:0\n')[:2]
        self.assertIn('PRE\n\nhello', first)
        self.assertNotIn('--conversation', first)
        self.assertIn(f'--conversation\n{CID}', second)
        self.assertIn('--effort\nmedium', second)
        events = s.read_events()
        texts = [e['text'] for e in events if e.get('type') == 'message'
                 and e.get('role') == 'assistant']
        self.assertEqual(texts, ['I will run it.', 'Done: hello_headless_demo'] * 2)
        meta = s.read_meta()
        self.assertEqual(meta['adapter']['agy_conversation_id'], CID)
        tokens = meta['product']['tokens']
        self.assertEqual(tokens['output'], 582 * 2)
        self.assertEqual(tokens['coverage'], tu.COVERAGE_MEASURED)
        self.assertEqual(meta['product']['last_turn']['model'], 'gemini-4-neon')

    def test_signed_out_turn_has_one_auth_notice(self):
        s = hs.HypervisorSession.create(assistant='antigravity', workdir=self.tmp,
                                        cli_cmd='agy', title='x')
        self.fake_agy(SIGNED_OUT_STREAM, stderr=SIGNED_OUT_STDERR, rc=1)
        self.run_turn(s, 'hello', True)
        errors = [e for e in s.read_events() if e.get('type') == 'error']
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(errors[0]['auth_required'])


class TokenUsageTests(unittest.TestCase):
    def test_gemini_counts_are_split(self):
        u = tu.usage_from_agy_result({'usage': USAGE}, 'gemini-4-neon')
        self.assertEqual((u['input'], u['cache_read'], u['cache_write'], u['output']),
                         (2189, 8113, 0, 582))
        # Never more than agy's own total: thinking is inside output.
        self.assertEqual(tu.classes_total(u), USAGE['total_tokens'])
        self.assertEqual(u['source'], tu.SOURCE_AGY_STREAM)

    def test_absent_or_malformed_usage(self):
        self.assertIsNone(tu.usage_from_agy_result({}))
        self.assertIsNone(tu.usage_from_agy_result({'usage': 'x'}))
        self.assertIsNone(tu.usage_from_agy_result(None))
        u = tu.usage_from_agy_result({'usage': {'input_tokens': 5,
                                                'cache_read_tokens': 9}})
        self.assertEqual(u['input'], 0)  # never negative

    def test_threads_measured_but_builds_not(self):
        self.assertTrue(tu.is_thread_instrumented('antigravity'))
        self.assertEqual(tu.thread_coverage('antigravity'), tu.COVERAGE_MEASURED)
        self.assertFalse(tu.is_instrumented('antigravity'))
        self.assertTrue(tu.is_thread_instrumented('claude'))
        self.assertFalse(tu.is_thread_instrumented('codex'))


class AgySettingsTests(unittest.TestCase):
    """`modelProvider: "gemini"` must follow the Gemini key (agy_cli)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {'KC_GEMINI_DIR': os.path.join(self.tmp, '.gemini')}

    def read(self):
        with open(agy_cli.settings_path(self.env)) as f:
            return json.load(f)

    def test_set_and_clear_keep_other_keys(self):
        path = agy_cli.settings_path(self.env)
        os.makedirs(os.path.dirname(path))
        with open(path, 'w') as f:
            json.dump({'colorScheme': 'dark'}, f)
        self.assertEqual(agy_cli.set_api_key_mode(True, env=self.env), 'set')
        self.assertEqual(self.read(), {'colorScheme': 'dark', 'modelProvider': 'gemini'})
        self.assertEqual(agy_cli.set_api_key_mode(True, env=self.env), 'unchanged')
        self.assertTrue(agy_cli.api_key_mode(env=self.env))
        self.assertEqual(agy_cli.set_api_key_mode(False, env=self.env), 'cleared')
        self.assertEqual(self.read(), {'colorScheme': 'dark'})

    def test_no_file_and_no_key_writes_nothing(self):
        self.assertEqual(agy_cli.reconcile_api_key_mode(False, env=self.env), 'unchanged')
        self.assertFalse(os.path.exists(agy_cli.settings_path(self.env)))

    def test_corrupt_file_is_left_alone(self):
        path = agy_cli.settings_path(self.env)
        os.makedirs(os.path.dirname(path))
        with open(path, 'w') as f:
            f.write('{nope')
        self.assertTrue(agy_cli.set_api_key_mode(True, env=self.env).startswith('error'))
        with open(path) as f:
            self.assertEqual(f.read(), '{nope')

    def test_paths(self):
        g = self.env['KC_GEMINI_DIR']
        self.assertEqual(agy_cli.mcp_config_path(self.env),
                         os.path.join(g, 'config', 'mcp_config.json'))
        self.assertEqual(agy_cli.skills_dir(self.env), os.path.join(g, 'config', 'skills'))
        self.assertEqual(agy_cli.agy_home(self.env), self.tmp)
        self.assertEqual(agy_cli.gemini_dir({}), '/home/dev/.gemini')


class GoogleStatusProbeTests(unittest.TestCase):
    def setUp(self):
        agy_cli.forget_status()
        self.addCleanup(agy_cli.forget_status)

    def probe(self, rc, out='', err=''):
        result = mock.Mock(returncode=rc, stdout=out, stderr=err)
        with mock.patch.object(agy_cli.shutil, 'which', return_value='/usr/bin/agy'), \
             mock.patch.object(agy_cli.subprocess, 'run', return_value=result) as run:
            st = agy_cli.google_status(force=True)
        return st, run

    def test_signed_in(self):
        st, run = self.probe(0, 'gemini-4-neon-high\tGemini 4 Neon (High)\n')
        self.assertEqual(st, {'logged_in': True, 'available': True})
        argv = run.call_args[0][0]
        # Forces the Google path even when settings.json names the API key.
        self.assertEqual(argv, ['agy', '--settings', '{"modelProvider": ""}', 'models'])
        self.assertNotIn('GEMINI_API_KEY', run.call_args[1]['env'])

    def test_signed_out(self):
        st, _ = self.probe(1, 'Fetching available models...\n',
                           'Error: Please sign in to view available models.')
        self.assertEqual(st, {'logged_in': False, 'available': True})

    def test_other_failure_is_unknown_not_signed_out(self):
        st, _ = self.probe(1, '', 'dial tcp: i/o timeout')
        self.assertTrue(st['unknown'])

    def test_not_installed(self):
        with mock.patch.object(agy_cli.shutil, 'which', return_value=None):
            self.assertEqual(agy_cli.google_status(force=True),
                             {'logged_in': False, 'available': False})

    def test_cached(self):
        self.probe(0)
        with mock.patch.object(agy_cli.subprocess, 'run') as run:
            self.assertTrue(agy_cli.google_status()['logged_in'])
        run.assert_not_called()


class ModelsAndEffortTests(unittest.TestCase):
    def setUp(self):
        for k in ('KC_ANTIGRAVITY_MODELS', 'KC_ANTIGRAVITY_MODEL', 'KC_ANTIGRAVITY_EFFORT'):
            p = mock.patch.dict(os.environ, {}, clear=False)
            p.start()
            self.addCleanup(p.stop)
            os.environ.pop(k, None)

    def test_neon_first(self):
        self.assertEqual(CTM.available_models('antigravity'),
                         ['gemini-4-neon', 'gemini-helium', 'gemini-4-hydrogen',
                          'gemini-4-carbon', 'gemini-pro-orchestrator-neon',
                          'gemini-pro-orchestrator', 'claude-opus-5-5',
                          'claude-sonnet-5-5', 'gemini-3.8-flash'])
        self.assertEqual(CTM.resolve_model('antigravity', ''), 'gemini-4-neon')
        self.assertEqual(CTM.resolve_model('antigravity', 'gemini-helium'),
                         'gemini-helium')
        self.assertEqual(CTM.resolve_model('antigravity', 'gemini-4-carbon'),
                         'gemini-4-carbon')
        self.assertEqual(CTM.resolve_model('antigravity', 'gpt-9'), 'gemini-4-neon')

    def test_operator_overrides(self):
        os.environ['KC_ANTIGRAVITY_MODELS'] = 'a,b'
        self.assertEqual(CTM.available_models('antigravity'), ['a', 'b'])
        os.environ.pop('KC_ANTIGRAVITY_MODELS')
        os.environ['KC_ANTIGRAVITY_MODEL'] = 'gemini-4-hydrogen'
        self.assertEqual(CTM.available_models('antigravity')[0], 'gemini-4-hydrogen')
        os.environ['KC_ANTIGRAVITY_EFFORT'] = 'high'
        self.assertEqual(CTM.default_effort('antigravity'), 'high')

    def test_effort_axis(self):
        self.assertEqual(CTM.available_efforts('antigravity'),
                         ['low', 'medium', 'high', 'xhigh', 'max'])
        self.assertEqual(CTM.default_effort('antigravity'), 'medium')
        self.assertEqual(CTM.effort_cap('antigravity'), 'xhigh')
        # Claude's default is untouched.
        self.assertEqual(CTM.default_effort('claude'), 'high')

    def test_build_command_clamps_per_model(self):
        self.assertEqual(CTM.assistant_command('antigravity', model='gemini-4-neon',
                                               effort='max'),
                         'agy --model gemini-4-neon --effort xhigh')
        self.assertEqual(CTM.assistant_command('antigravity', model='gemini-4-carbon',
                                               effort='xhigh'),
                         'agy --model gemini-4-carbon --effort high')
        # No model, no effort: the CLI's own defaults.
        self.assertEqual(CTM.assistant_command('antigravity'), 'agy')
        self.assertEqual(CTM.effort_cli_args('antigravity', 'high'), [])

    def test_runtime_clamp(self):
        self.assertEqual(runtimes.antigravity_effort('gemini-4-neon', 'max'), 'xhigh')
        self.assertEqual(runtimes.antigravity_effort('gemini-helium', 'max'), 'xhigh')
        self.assertEqual(runtimes.antigravity_effort('claude-opus-5-5', 'xhigh'), 'high')
        self.assertEqual(runtimes.antigravity_effort('gemini-pro-orchestrator-neon', 'high'), '')
        self.assertEqual(runtimes.antigravity_effort('unknown-model', 'xhigh'), 'high')
        self.assertEqual(runtimes.antigravity_effort('', 'low'), '')
        self.assertEqual(runtimes.antigravity_effort('gemini-4-neon', 'bogus'), '')

    def test_listed_with_neon_default_model(self):
        with mock.patch('server.shutil.which',
                        side_effect=lambda c: '/usr/local/bin/agy' if c == 'agy' else None):
            entry = next(a for a in CTM.available_assistants() if a['id'] == 'antigravity')
        self.assertEqual(entry['model'], 'gemini-4-neon')
        self.assertEqual(entry['models'][0], 'gemini-4-neon')
        self.assertEqual(entry['effort'], 'medium')
        self.assertTrue(entry['ready'])


# `agy models` from agy 1.5.24 on a Google sign-in whose plan lists Hydrogen
# only — the account that hit "--effort is not supported for model
# \"gemini-4-neon\"" when Neon was the hard-coded default.
HYDROGEN_ONLY_LISTING = (
    'Fetching available models...\n'
    'gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\n'
    'gemini-4-hydrogen-xhigh\tGemini 4 Hydrogen (XHigh)\n'
    'gemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)\n'
    'gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n'
)


class AccountModelsTests(unittest.TestCase):
    """The account's own `agy models` listing drives pickers, defaults and
    effort ceilings; the static catalog is only the fallback."""

    def setUp(self):
        runtimes.reset_agy_account_models()
        self.addCleanup(runtimes.reset_agy_account_models)
        p = mock.patch.object(runtimes, 'agy_account_models', _REAL_ACCOUNT_MODELS)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {}, clear=False)
        p.start()
        self.addCleanup(p.stop)
        for k in ('KC_ANTIGRAVITY_MODELS', 'KC_ANTIGRAVITY_MODEL'):
            os.environ.pop(k, None)
        p = mock.patch.object(runtimes.shutil, 'which',
                              side_effect=lambda c: '/usr/local/bin/agy' if c == 'agy' else None)
        p.start()
        self.addCleanup(p.stop)

    def listing(self, stdout=HYDROGEN_ONLY_LISTING, rc=0):
        proc = mock.Mock(returncode=rc, stdout=stdout, stderr='')
        p = mock.patch.object(runtimes.subprocess, 'run', return_value=proc)
        run = p.start()
        self.addCleanup(p.stop)
        return run

    def test_parse(self):
        self.assertEqual(runtimes.parse_agy_models(HYDROGEN_ONLY_LISTING),
                         {'gemini-4-hydrogen': 'xhigh'})
        self.assertEqual(runtimes.parse_agy_models(
            'gemini-4-carbon-low\tC\ngemini-4-carbon-high\tC\n'
            'gemini-3.8-flash\tFlash\n'),
            {'gemini-4-carbon': 'high', 'gemini-3.8-flash': ''})
        self.assertEqual(runtimes.parse_agy_models('Not signed in\n'), {})

    def test_hydrogen_only_account_defaults_to_hydrogen(self):
        run = self.listing()
        self.assertEqual(CTM.available_models('antigravity'), ['gemini-4-hydrogen'])
        self.assertEqual(CTM.resolve_model('antigravity', 'gemini-4-neon'),
                         'gemini-4-hydrogen')
        self.assertEqual(CTM.assistant_command(
            'antigravity', model=CTM.resolve_model('antigravity', ''), effort='medium'),
            'agy --model gemini-4-hydrogen --effort medium')
        # Cached: one `agy models` run serves every caller.
        self.assertEqual(run.call_count, 1)

    def test_saved_neon_thread_is_moved_to_an_offered_model(self):
        self.listing()
        argv = hs.AntigravityAdapter().build(
            {'model': 'gemini-4-neon', 'effort': 'medium'}, 'x', False)['argv']
        self.assertEqual(argv[argv.index('--model') + 1], 'gemini-4-hydrogen')
        self.assertEqual(argv[argv.index('--effort') + 1], 'medium')

    def test_operator_model_list_disables_the_swap(self):
        self.listing()
        os.environ['KC_ANTIGRAVITY_MODELS'] = 'my-custom-gemini'
        self.assertEqual(runtimes.agy_usable_model('my-custom-gemini'), 'my-custom-gemini')

    def test_known_models_keep_catalog_order_then_new_ones(self):
        self.listing('gemini-5-x-low\tX\ngemini-4-carbon-high\tC\n'
                     'gemini-4-neon-xhigh\tN\n')
        self.assertEqual(CTM.available_models('antigravity'),
                         ['gemini-4-neon', 'gemini-4-carbon', 'gemini-5-x'])
        os.environ['KC_ANTIGRAVITY_MODEL'] = 'gemini-4-carbon'
        self.assertEqual(CTM.available_models('antigravity')[0], 'gemini-4-carbon')

    def test_listed_ceiling_and_effortless_models(self):
        self.listing('gemini-4-neon-low\tN\ngemini-4-neon-medium\tN\n'
                     'gemini-3.8-flash\tFlash\n')
        runtimes.agy_account_models()
        self.assertEqual(runtimes.antigravity_effort('gemini-4-neon', 'xhigh'), 'medium')
        self.assertEqual(runtimes.antigravity_effort('gemini-3.8-flash', 'low'), '')
        # Unlisted model: the static table still applies.
        self.assertEqual(runtimes.antigravity_effort('gemini-4-carbon', 'max'), 'high')

    def test_failed_listing_falls_back_to_catalog(self):
        self.listing(stdout='', rc=1)
        self.assertEqual(CTM.available_models('antigravity')[0], 'gemini-4-neon')
        self.assertEqual(runtimes.agy_usable_model('gemini-4-neon'), 'gemini-4-neon')

    def test_timeout_falls_back_to_catalog(self):
        p = mock.patch.object(runtimes.subprocess, 'run',
                              side_effect=runtimes.subprocess.TimeoutExpired('agy', 20))
        p.start()
        self.addCleanup(p.stop)
        self.assertEqual(CTM.available_models('antigravity')[0], 'gemini-4-neon')

    def test_no_binary_never_runs_agy(self):
        run = self.listing()
        with mock.patch.object(runtimes.shutil, 'which', return_value=None):
            self.assertIsNone(runtimes.agy_account_models())
        run.assert_not_called()


class ProviderKeyTests(unittest.TestCase):
    """GEMINI_API_KEY in the Settings store flips agy's settings.json."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(server.ProviderKeysManager, 'KEYS_FILE',
                              os.path.join(self.tmp, 'keys.json'))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'KC_GEMINI_DIR': os.path.join(self.tmp, '.gemini')})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('GEMINI_API_KEY', None)

    def test_save_and_remove(self):
        self.assertIn('GEMINI_API_KEY', server.ProviderKeysManager.ALLOWED)
        self.assertIn('GEMINI_API_KEY', hs._PROVIDER_KEY_VARS)
        ok, err = server.ProviderKeysManager.set('GEMINI_API_KEY', 'AIzaTEST1234')
        self.assertTrue(ok, err)
        self.assertTrue(agy_cli.api_key_mode())
        self.assertEqual(server.ProviderKeysManager.env_overlay()['GEMINI_API_KEY'],
                         'AIzaTEST1234')
        self.assertEqual(server.ProviderKeysManager.public_view()['GEMINI_API_KEY'],
                         {'set': True, 'hint': '…1234'})
        server.ProviderKeysManager.delete('GEMINI_API_KEY')
        self.assertFalse(agy_cli.api_key_mode())

    def test_pod_env_key_keeps_api_mode_after_store_delete(self):
        server.ProviderKeysManager.set('GEMINI_API_KEY', 'AIzaSTORE')
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'AIzaPOD'}):
            server.ProviderKeysManager.delete('GEMINI_API_KEY')
            self.assertTrue(agy_cli.api_key_mode())

    def test_boot_reconcile(self):
        agy_cli.set_api_key_mode(True)
        self.assertEqual(server.ProviderKeysManager.sync_antigravity_mode(), 'cleared')
        self.assertFalse(agy_cli.api_key_mode())

    def test_other_keys_do_not_touch_agy(self):
        server.ProviderKeysManager.set('OPENROUTER_API_KEY', 'sk-or-x')
        self.assertFalse(os.path.exists(agy_cli.settings_path()))


class DefaultAssistantTests(unittest.TestCase):
    """The user's own default agent (#958)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(server.UserPreferencesManager, 'FILE',
                              os.path.join(self.tmp, 'user-settings.json'))
        p.start()
        self.addCleanup(p.stop)
        for attr in ('WORKSPACE_DEFAULT_ASSISTANT', 'HYPERVISOR_DEFAULT_ASSISTANT'):
            p = mock.patch.object(server, attr, 'claude')
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch('server.shutil.which',
                       side_effect=lambda c: f'/usr/bin/{c}' if c in ('agy', 'codex') else None)
        p.start()
        self.addCleanup(p.stop)

    def default_id(self):
        return next(a['id'] for a in CTM.available_assistants() if a['default'])

    def test_new_workspace_starts_on_claude(self):
        self.assertFalse(os.path.exists(server.UserPreferencesManager.FILE))
        self.assertEqual(self.default_id(), 'claude')
        self.assertEqual(CTM.resolve_assistant(''), 'claude')
        self.assertEqual(server.hypervisor_default_assistant(), 'claude')
        self.assertEqual(server.UserPreferencesManager.public_view(),
                         {'default_assistant': '', 'effective': 'claude',
                          'workspace_default': 'claude'})

    def test_user_default_drives_every_surface_and_persists(self):
        ok, err = server.UserPreferencesManager.set_default_assistant('antigravity')
        self.assertTrue(ok, err)
        # A fresh read of the file — what a reload or a restart sees.
        with open(server.UserPreferencesManager.FILE) as f:
            self.assertEqual(json.load(f), {'default_assistant': 'antigravity'})
        self.assertEqual(self.default_id(), 'antigravity')
        self.assertEqual(CTM.available_assistants()[0]['id'], 'antigravity')
        self.assertEqual(CTM.resolve_assistant(''), 'antigravity')
        self.assertEqual(CTM.resolve_assistant('claude'), 'claude')  # explicit wins
        self.assertEqual(server.hypervisor_default_assistant(), 'antigravity')

    def test_clear_returns_to_workspace_default(self):
        server.UserPreferencesManager.set_default_assistant('codex')
        server.UserPreferencesManager.set_default_assistant('')
        self.assertEqual(self.default_id(), 'claude')

    def test_rejects_unknown_and_not_ready(self):
        ok, err = server.UserPreferencesManager.set_default_assistant('nope')
        self.assertFalse(ok)
        self.assertIn('not available', err)
        with mock.patch('server.shutil.which',
                        side_effect=lambda c: '/usr/bin/dsh' if c == 'dsh' else None), \
             mock.patch.object(CTM, '_provider_keys', return_value={}):
            ok, err = server.UserPreferencesManager.set_default_assistant('deepseek-harness')
        self.assertFalse(ok)
        self.assertIn('DEEPSEEK_API_KEY', err)

    def test_pick_that_stops_being_available_falls_back(self):
        server.UserPreferencesManager.set_default_assistant('antigravity')
        with mock.patch('server.shutil.which', return_value=None):
            self.assertEqual(self.default_id(), 'claude')
            self.assertEqual(CTM.resolve_assistant(''), 'claude')

    def test_routes(self):
        from handlers import settings as hset
        h = mock.Mock(spec=server.BrowserHandler)
        h.check_claude_auth.return_value = True
        sent = []
        h.send_json.side_effect = lambda o, s=200: sent.append((o, s))
        h.read_json_body.return_value = {'assistant': 'antigravity'}
        hset.SettingsRoutes.handle_default_assistant_set(h)
        self.assertEqual(sent[-1][1], 200)
        self.assertEqual(sent[-1][0]['effective'], 'antigravity')
        hset.SettingsRoutes.handle_default_assistant_get(h)
        self.assertEqual(sent[-1][0]['default_assistant'], 'antigravity')
        h.read_json_body.return_value = {'assistant': 7}
        hset.SettingsRoutes.handle_default_assistant_set(h)
        self.assertEqual(sent[-1][1], 400)
        h.check_claude_auth.return_value = False
        hset.SettingsRoutes.handle_default_assistant_get(h)
        self.assertEqual(sent[-1][1], 401)

    def test_route_table(self):
        from handlers import settings as hset
        def handler(method, path):
            return hset.ROUTES.match(method, path, path)[0].handler
        self.assertEqual(handler('GET', '/api/settings/default-assistant'),
                         'handle_default_assistant_get')
        self.assertEqual(handler('POST', '/api/settings/default-assistant'),
                         'handle_default_assistant_set')
        for step in ('start', 'code', 'poll', 'cancel'):
            self.assertEqual(
                handler('POST', f'/api/subscriptions/antigravity/login/{step}'),
                f'handle_agy_login_{step}')
        # The generic logout route answers for antigravity (with instructions).
        self.assertEqual(handler('DELETE', '/api/subscriptions/antigravity'),
                         'handle_subscriptions_logout')


class GoogleSignInTests(unittest.TestCase):
    """AntigravityWebLoginManager against agy 1.5.15's `acp --login` text."""

    M = server.AntigravityWebLoginManager
    PANE = ('Open this link in a browser to log in with Google:\n'
            '  https://accounts.google.com/o/oauth2/auth?access_type=offline&client_id=x'
            '&code_challenge=y&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback'
            '&response_type=code&state=z\n'
            'Then paste the authorization code, or the full URL of the page you land on, '
            'and press Enter:\n')

    def test_url_and_states(self):
        self.assertTrue(self.M.parse_login_url(self.PANE).startswith(
            'https://accounts.google.com/o/oauth2/auth?'))
        self.assertTrue(self.M.parse_login_url(self.PANE).endswith('state=z'))
        self.assertEqual(self.M.classify(self.PANE), ('awaiting_code', None))
        self.assertEqual(self.M.classify(self.PANE + 'x\n__KC_AGY_EXIT__:0\n'),
                         ('success', None))
        failed = (self.PANE + 'bogus\ncouldn\'t log in: token exchange failed: oauth2: '
                  '"invalid_grant" "Malformed auth code."\n__KC_AGY_EXIT__:1\n')
        state, err = self.M.classify(failed)
        self.assertEqual(state, 'failed')
        self.assertIn('invalid_grant', err)
        self.assertEqual(self.M.classify('__KC_AGY_EXIT__:1\n'),
                         ('failed', 'Google sign-in did not complete.'))
        # Its session never collides with the Claude flow's.
        self.assertNotEqual(self.M.SESSION, server.ClaudeWebLoginManager.SESSION)

    def test_code_gate(self):
        good = ('4/0AanRRrtExampleCode-abc_123',
                'https://antigravity.google/oauth-callback?code=4/0Aan&state=z')
        for code in good:
            self.assertTrue(self.M._CODE_RE.match(code), code)
        for code in ('short', 'has space in it', 'line\nbreak1234', "quote'1234567"):
            self.assertFalse(self.M._CODE_RE.match(code), code)

    def test_start_command(self):
        calls = []

        def tmux(*args):
            calls.append(args)
            if args[0] == 'capture-pane':
                return mock.Mock(returncode=0, stdout=self.PANE)
            return mock.Mock(returncode=0, stdout='', stderr='')

        with mock.patch.object(self.M, '_tmux', side_effect=tmux), \
             mock.patch('server.shutil.which', return_value='/usr/bin/agy'):
            out = self.M.start(timeout=2)
        self.assertTrue(out['url'].startswith('https://accounts.google.com/'))
        new = next(c for c in calls if c[0] == 'new-session')
        inner = new[-1]
        self.assertIn('env -u GEMINI_API_KEY HOME=/home/dev agy acp --login', inner)
        self.assertIn('__KC_AGY_EXIT__', inner)

    def test_submit_sends_literal_code(self):
        calls = []

        def tmux(*args):
            calls.append(args)
            if args[0] == 'capture-pane':
                return mock.Mock(returncode=0, stdout=self.PANE)
            return mock.Mock(returncode=0)

        with mock.patch.object(self.M, '_tmux', side_effect=tmux):
            self.assertEqual(self.M.submit_code('4/0AanRRrtExample'), (True, None))
        self.assertIn(('send-keys', '-t', self.M.SESSION, '-l', '4/0AanRRrtExample'), calls)

    def test_success_is_verified_with_agy(self):
        pane = self.PANE + 'code\n__KC_AGY_EXIT__:0\n'
        tmux = lambda *a: mock.Mock(returncode=0, stdout=pane)  # noqa: E731
        for logged_in, connected in ((True, True), (False, False)):
            view = {'antigravity': {'logged_in': logged_in}}
            with mock.patch.object(self.M, '_tmux', side_effect=tmux), \
                 mock.patch.object(server.SubscriptionStatusManager, 'public_view',
                                   return_value=view):
                self.assertEqual(self.M.poll()['connected'], connected)

    def test_logout_explains_instead_of_pretending(self):
        ok, err = server.SubscriptionStatusManager.logout('antigravity')
        self.assertFalse(ok)
        self.assertIn('/logout', err)

    def test_status_view(self):
        with mock.patch('server.shutil.which', return_value='/usr/bin/agy'), \
             mock.patch.object(agy_cli, 'google_status',
                               return_value={'logged_in': True, 'available': True}), \
             mock.patch.object(server.ProviderKeysManager, 'gemini_key_present',
                               return_value=True):
            st = server.SubscriptionStatusManager._antigravity_status()
            self.assertTrue(server.SubscriptionStatusManager.antigravity_credential_present())
        self.assertEqual(st, {'logged_in': True, 'available': True, 'kind': 'google',
                              'api_key': True, 'overridden_by_key': True,
                              'can_logout': False})


if __name__ == '__main__':
    unittest.main()
