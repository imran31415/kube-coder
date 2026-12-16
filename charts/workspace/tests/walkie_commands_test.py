#!/usr/bin/env python3
"""Unit + gateway integration tests for instant Walkie-Talkie commands (#1066)."""

import os
import sys
import tempfile
import unittest
from unittest import mock

WORKSPACE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

import gateway  # noqa: E402
import walkie_commands as wc  # noqa: E402
from adapters.internal import LoopbackAdapter  # noqa: E402


class ParseInstantCommandTest(unittest.TestCase):
    def test_strips_wake_words_and_politeness(self):
        self.assertEqual(wc.parse_instant_command("Hey kube-coder, what's running?"),
                         wc.WalkieCommand(kind='status'))
        self.assertEqual(wc.parse_instant_command('Please can you repeat that!'),
                         wc.WalkieCommand(kind='repeat'))
        self.assertEqual(wc.parse_instant_command('Could you switch to Codex please.'),
                         wc.WalkieCommand(kind='switch_assistant', target='Codex'))

    def test_multi_clause_tasky_phrases_fall_through_to_llm(self):
        for phrase in (
            'status and then refactor auth',
            'switch to codex and fix the failing test',
            'kill build demo because it broke',
            'continue build after checking logs',
            'status, also check PRs',
            'use claude when writing docs',
        ):
            self.assertIsNone(wc.parse_instant_command(phrase), f'should not match: {phrase}')

    def test_safe_and_destructive_classification(self):
        self.assertEqual(wc.parse_instant_command('continue build alpha'),
                         wc.WalkieCommand(kind='continue_build', target='alpha', destructive=False))
        self.assertEqual(wc.parse_instant_command('kill build alpha'),
                         wc.WalkieCommand(kind='kill_build', target='alpha', destructive=True))
        self.assertEqual(wc.parse_instant_command('kill all builds'),
                         wc.WalkieCommand(kind='kill_all_builds', destructive=True))
        self.assertEqual(wc.parse_instant_command('delete this chat'),
                         wc.WalkieCommand(kind='delete_chat', destructive=True))
        self.assertEqual(wc.parse_instant_command('pick option two'),
                         wc.WalkieCommand(kind='pick_option', target='2', destructive=False))
        self.assertIsNone(wc.parse_instant_command('two'))  # bare number alone is not a pick


class WalkieCommandRouterTest(unittest.TestCase):
    def _router(self, **overrides):
        self.now = [1000.0]
        self.tasks = [
            {'task_id': 't1', 'name': 'auth-fix', 'status': 'running'},
            {'task_id': 't2', 'name': 'docs-pass', 'status': 'stopped'},
        ]
        self.killed = []
        self.continued = []
        self.default_agent = ['claude']
        self.assistants = [
            {'id': 'claude', 'label': 'Claude Code', 'ready': True},
            {'id': 'codex', 'label': 'Codex', 'ready': True},
            {'id': 'deepseek-harness', 'label': 'DeepSeek Harness', 'ready': False, 'needs': 'DEEPSEEK_API_KEY'},
        ]
        self.projects = [{'id': 'p1', 'name': 'kube-coder', 'workdir': '/home/dev/kube-coder'}]
        self.last_reply = {'text': 'Tests passed with zero errors.', 'quick_replies': ['Deploy', 'Run lint']}

        def set_agent(aid):
            self.default_agent[0] = aid
            return True, None

        kw = dict(
            list_tasks=lambda: list(self.tasks),
            kill_task=lambda tid: self.killed.append(tid),
            continue_task=lambda tid: (self.continued.append(tid) or True, ''),
            list_assistants=lambda: list(self.assistants),
            set_default_assistant=set_agent,
            list_projects=lambda: list(self.projects),
            last_reply_getter=lambda _id: self.last_reply,
            clear_chat=lambda _id: 'Cleared chat.',
            clock=lambda: self.now[0],
            confirm_ttl=30.0,
        )
        kw.update(overrides)
        return wc.WalkieCommandRouter(**kw)

    def test_status_repeat_continue_and_switch(self):
        r = self._router()
        out = r.handle('u1', "what's running")
        self.assertEqual(out.command, 'status')
        self.assertIn('1 running (auth-fix)', out.text)

        rep = r.handle('u1', 'repeat that')
        self.assertEqual(rep.text, 'Tests passed with zero errors.')
        self.assertEqual(rep.quick_replies, ['Deploy', 'Run lint'])

        cont = r.handle('u1', 'continue build')
        self.assertEqual(self.continued, ['t2'])
        self.assertIn('docs-pass', cont.text)

        sw = r.handle('u1', 'switch to codex')
        self.assertEqual(self.default_agent[0], 'codex')
        self.assertIn('Codex', sw.text)

        not_ready = r.handle('u1', 'use deepseek')
        self.assertIn('DEEPSEEK_API_KEY', not_ready.text)
        self.assertEqual(self.default_agent[0], 'codex')

        proj = r.handle('u1', 'switch to kube-coder')
        self.assertEqual(proj.command, 'switch_project')
        self.assertIn('kube-coder', proj.text)

    def test_destructive_kill_requires_confirmation_and_honors_ttl_and_cancel(self):
        r = self._router()
        staged = r.handle('u1', 'kill build')
        self.assertTrue(staged.confirm_pending)
        self.assertEqual(staged.quick_replies, ['Confirm', 'Cancel'])
        self.assertEqual(self.killed, [])

        # Cancel clears without killing.
        cancelled = r.handle('u1', 'cancel')
        self.assertEqual(cancelled.text, 'Cancelled.')
        self.assertEqual(self.killed, [])
        self.assertFalse(r.has_pending_confirmation('u1'))

        # Stage again, then expire past 30 s TTL -> confirm refuses.
        r.handle('u1', 'kill build auth-fix')
        self.now[0] += 35.0
        expired = r.handle('u1', 'confirm')
        self.assertEqual(expired.command, 'confirm_expired')
        self.assertEqual(self.killed, [])

        # Stage again and confirm within TTL -> kills target.
        r.handle('u1', 'kill build auth-fix')
        self.now[0] += 5.0
        done = r.handle('u1', 'yes')
        self.assertEqual(done.command, 'kill_build')
        self.assertEqual(self.killed, ['t1'])
        self.assertIn('Killed build auth-fix', done.text)

    def test_unrelated_message_clears_stale_confirmation(self):
        r = self._router()
        r.handle('u1', 'kill build')
        self.assertTrue(r.has_pending_confirmation('u1'))
        # Unrelated conversational prompt clears pending and returns None (falls to LLM).
        self.assertIsNone(r.handle('u1', 'explain how the router works'))
        self.assertFalse(r.has_pending_confirmation('u1'))

    def test_readonly_mode_blocks_mutating_and_destructive_commands(self):
        r = self._router(readonly_mode=True)
        out = r.handle('u1', 'kill build')
        self.assertFalse(out.confirm_pending)
        self.assertIn('read-only', out.text)
        self.assertFalse(r.has_pending_confirmation('u1'))


class GatewayInstantIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='kc-walkie-cmd-')
        self.registry = gateway.IdentityRegistry(base_dir=self.tmp)
        self.registry.bind(gateway.INTERNAL_IDENTITY, 'internal',
                           workspace='default', workspace_host='local', token='tok')
        self.preview = gateway.GatewayPreview()
        self.adapter = LoopbackAdapter(self.preview.transcript)
        self.client = mock.MagicMock()
        self.client.exists.return_value = True
        self.client.status.return_value = 'idle'
        self.client.last_seq.return_value = 0
        self.client.create_thread.return_value = 'th-1'
        self.client.send.return_value = True
        self.killed = []
        self.router = wc.WalkieCommandRouter(
            list_tasks=lambda: [{'task_id': 't1', 'name': 'api-refactor', 'status': 'running'}],
            kill_task=lambda tid: self.killed.append(tid),
            last_reply_getter=lambda _id: {'text': 'Pick one', 'quick_replies': ['Deploy now', 'Run tests']},
        )
        self.gw = gateway.ConversationGateway(
            registry=self.registry,
            client_factory=lambda _b: self.client,
            token_verifier=lambda _t: True,
            instant_router=self.router,
        )

    def _send(self, text):
        raw = gateway.RawRequest(form={'from': gateway.INTERNAL_IDENTITY, 'text': text})
        return self.gw.handle_inbound(self.adapter, raw)

    def test_instant_status_skips_llm_and_tags_transcript_meta(self):
        res = self._send("What's running?")
        self.assertEqual(res.action, 'instant')
        self.assertEqual(res.detail, 'status')
        self.client.send.assert_not_called()
        out = self.preview.transcript.since(0)[-1]
        self.assertIn('api-refactor', out['text'])
        self.assertTrue(out['meta'].get('instant'))
        self.assertEqual(out['meta'].get('command'), 'status')

    def test_confirmation_cancel_does_not_hit_gateway_stop_and_confirm_kills(self):
        res1 = self._send('kill build')
        self.assertEqual(res1.action, 'instant')
        staged_card = self.preview.transcript.since(0)[-1]
        self.assertTrue(staged_card['meta'].get('confirm_pending'))
        self.assertEqual(staged_card['quick_replies'], ['Confirm', 'Cancel'])

        # "cancel" resolves the pending confirmation instead of calling client.stop().
        res2 = self._send('cancel')
        self.assertEqual(res2.action, 'instant')
        self.assertEqual(res2.detail, 'cancel_confirm')
        self.client.stop.assert_not_called()
        self.assertEqual(self.killed, [])

        # Stage + confirm kills the build.
        self._send('kill build')
        res3 = self._send('Confirm')
        self.assertEqual(res3.action, 'instant')
        self.assertEqual(self.killed, ['t1'])

    def test_pick_option_forwards_chosen_reply_to_llm(self):
        res = self._send('pick option 2')
        self.assertEqual(res.action, 'dispatched')
        self.client.send.assert_called_once()
        self.assertEqual(self.client.send.call_args.args[1], 'Run tests')

    def test_compound_prompt_still_goes_to_llm(self):
        res = self._send('status and then check the failing test')
        self.assertEqual(res.action, 'dispatched')
        self.client.send.assert_called_once()


if __name__ == '__main__':
    unittest.main()
