"""`auth_required` on a Build: its provider refused it for want of a sign-in.

Before #1142 a Build whose CLI printed "Not logged in · Please run /login"
just sat in `waiting-for-input` (or ended `error`) with nothing on the task
record to say why. The reconciler now classifies the bottom of the screen (or
of output.log, once the session is gone) with provider_auth and records a
masked payload: provider, reason, where it is fixed. Never the CLI's text.

tmux is simulated via subprocess.run stubs and TASKS_DIR is a tempdir, so
nothing here reaches live workspace state.

Run with:    python3 -m unittest tests.task_auth_required_test
(from charts/workspace/)
"""

import json
import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import mcp_agent_orchestrator as orch  # noqa: E402
import server  # noqa: E402
import task_status  # noqa: E402
from provider_auth_test import CODE_UNDER_TEST, _fixtures  # noqa: E402
from task_waiting_reason_test import WAITING, WaitingBase, digest, pane  # noqa: E402
from provider_auth_anchoring_test import MUST_NOT_FLAG  # noqa: E402

CTM = server.ClaudeTaskManager


def fixture(fid):
    return next(f for f in _fixtures() if f['id'] == fid)['text']


CLAUDE_EXPIRED = fixture('claude-tui-bad-oauth')
CODEX_SIGNED_OUT = fixture('codex-exec-bad-api-key')


def gone(*args, **kwargs):
    """subprocess.run stub: the session has exited."""
    return mock.Mock(returncode=1, stdout='', stderr='no session')


class BuildAuthRequiredTest(WaitingBase):
    def _static(self, screen, tid='t', **meta):
        """Running, with this screen already captured once (unchanged since),
        but well inside the idle window."""
        return self._task(tid, status='running', boot_id='boot-1',
                          pane_hash=digest(screen),
                          last_activity_at=time.time() - 3, **meta)

    def test_a_static_signed_out_screen_waits_at_once_with_the_payload(self):
        self._static(CLAUDE_EXPIRED, assistant='claude')
        self._poll(CLAUDE_EXPIRED)
        m = self._read()
        self.assertEqual(m['status'], WAITING)
        auth = m['auth_required']
        self.assertEqual((auth['provider'], auth['reason'], auth['fixable_in']),
                         ('claude', 'expired', 'settings'))
        self.assertEqual(auth['connect'], 'claude')
        self.assertIsInstance(auth['at'], float)

    def test_a_build_whose_code_prints_401_is_not_flagged(self):
        self._running(CODE_UNDER_TEST, assistant='claude')
        self._poll(CODE_UNDER_TEST)
        m = self._read()
        self.assertEqual(m['status'], WAITING)   # idle as before
        self.assertNotIn('auth_required', m)

    def test_code_under_test_does_not_shortcut_the_idle_window(self):
        self._static(CODE_UNDER_TEST, assistant='claude')
        self._poll(CODE_UNDER_TEST)
        self.assertEqual(self._read()['status'], 'running')

    def test_activity_after_sign_in_clears_it(self):
        self._task('t', status=WAITING, waiting_for_input=True, boot_id='boot-1',
                   assistant='claude', pane_hash=digest(CLAUDE_EXPIRED),
                   last_activity_at=time.time() - 60,
                   auth_required={'provider': 'claude', 'reason': 'expired'})
        self._poll(CLAUDE_EXPIRED + '\n● Working on it…\n')
        m = self._read()
        self.assertEqual(m['status'], 'running')
        self.assertNotIn('auth_required', m)

    def test_each_runtime_build_pane_fixture_is_recorded(self):
        for fx in _fixtures():
            if fx['source'] != 'pane':
                continue
            with self.subTest(fixture=fx['id']):
                tid = fx['id']
                self._static(fx['text'], tid=tid, assistant=fx['runtime'])
                self._poll(fx['text'])
                auth = self._read(tid).get('auth_required')
                self.assertIsNotNone(auth, fx['id'])
                self.assertEqual(auth['reason'], fx['reason'])

    def test_a_terminal_session_is_never_flagged(self):
        self._static(CLAUDE_EXPIRED, kind='terminal')
        self._poll(CLAUDE_EXPIRED)
        self.assertNotIn('auth_required', self._read())

    def test_an_exited_build_reads_its_output_log(self):
        d = self._task('t', status='running', boot_id='boot-1', assistant='codex')
        with open(os.path.join(d, 'output.log'), 'w') as f:
            f.write('\x1b[31m' + CODEX_SIGNED_OUT + '\x1b[0m')
        with open(task_status.exit_code_path(d), 'w') as f:
            f.write('1')
        with mock.patch.object(server.subprocess, 'run', side_effect=gone):
            CTM.reconcile_running()
        m = self._read()
        self.assertEqual(m['status'], 'error')
        self.assertEqual(m['auth_required']['provider'], 'codex')
        self.assertEqual(m['auth_required']['command'], 'codex login --device-auth')
        # Codex echoes the rejected key; none of the text reaches task.json.
        self.assertNotIn('sk-', json.dumps(m))
        self.assertNotIn('Incorrect API key', json.dumps(m))

    def test_list_rows_carry_it(self):
        self._static(CLAUDE_EXPIRED, assistant='claude')
        self._task('other', status='completed', boot_id='boot-1')
        self._poll(CLAUDE_EXPIRED)
        # Still on the sign-in screen when listed (a gone session would
        # complete it, and a completed Build's record is history).
        with mock.patch.object(server.subprocess, 'run', side_effect=pane(CLAUDE_EXPIRED)):
            rows = {r['task_id']: r for r in CTM.list_tasks()}
        self.assertEqual(rows['t']['auth_required']['provider'], 'claude')
        self.assertNotIn('auth_required', rows['other'])

    def test_a_quoted_phrase_never_shortcuts_the_idle_window(self):
        # The fast path flips a Build to waiting on its FIRST unchanged poll,
        # which emits a feed event and returns wait_for_agent early. Only the
        # CLI's own anchored error frame may take it.
        for name, (runtime, screen) in MUST_NOT_FLAG.items():
            with self.subTest(example=name):
                self._static(screen, tid=name, assistant=runtime)
                self._poll(screen)
                m = self._read(name)
                self.assertEqual(m['status'], 'running')
                self.assertNotIn('auth_required', m)

    def _refused(self, tid='t', status=WAITING, **meta):
        return self._task(tid, status=status, waiting_for_input=status == WAITING,
                          boot_id='boot-1', assistant='claude',
                          auth_required={'provider': 'claude', 'reason': 'expired', 'at': 1.0},
                          **meta)

    def test_a_finished_build_drops_it(self):
        for to in (task_status.COMPLETED, task_status.KILLED, task_status.PARKED):
            with self.subTest(to=to):
                d = self._refused(tid=f'fin-{to}')
                CTM._transition(d, to)
                m = self._read(f'fin-{to}')
                self.assertEqual(m['status'], to)
                self.assertNotIn('auth_required', m)

    def test_an_errored_build_keeps_it(self):
        d = self._refused()
        CTM._transition(d, task_status.ERROR)
        self.assertEqual(self._read()['auth_required']['provider'], 'claude')

    def test_a_stale_record_on_a_finished_build_is_never_reported(self):
        # Written before this rule, or by a writer that does not clear it.
        for status in (task_status.COMPLETED, task_status.KILLED, task_status.PARKED,
                       task_status.TERMINATED):
            self._refused(tid=f'old-{status}', status=status)
        with mock.patch.object(server.subprocess, 'run', side_effect=gone):
            rows = CTM.list_tasks()
        self.assertEqual([r for r in rows if r.get('auth_required')], [])
        self.assertNotIn('auth_required', CTM.get_task('old-completed') or {})


class OrchestratorAuthRequiredTest(WaitingBase):
    def test_a_sub_agent_that_exits_on_a_sign_in_error_says_so(self):
        d = self._task('sub', status='running', boot_id='boot-1', assistant='claude')
        with open(os.path.join(d, 'output.log'), 'w') as f:
            f.write(fixture('claude-print-no-login'))
        with open(task_status.exit_code_path(d), 'w') as f:
            f.write('1')
        with mock.patch.object(orch, '_task_dir', return_value=d), \
                mock.patch.object(orch.subprocess, 'run', side_effect=gone):
            out = orch._tool_get_agent_status({'task_id': 'sub'})
        payload = json.loads(out['content'][0]['text'])
        self.assertEqual(payload['status'], 'error')
        self.assertEqual(payload['auth_required']['reason'], 'signed_out')
        self.assertEqual(payload['auth_required']['provider'], 'claude')

    def test_a_sub_agent_that_fails_otherwise_does_not(self):
        d = self._task('sub', status='running', boot_id='boot-1', assistant='claude')
        with open(os.path.join(d, 'output.log'), 'w') as f:
            f.write(CODE_UNDER_TEST)
        with open(task_status.exit_code_path(d), 'w') as f:
            f.write('1')
        with mock.patch.object(orch, '_task_dir', return_value=d), \
                mock.patch.object(orch.subprocess, 'run', side_effect=gone):
            out = orch._tool_get_agent_status({'task_id': 'sub'})
        self.assertIsNone(json.loads(out['content'][0]['text'])['auth_required'])

    def test_a_sub_agent_that_finished_after_a_refusal_reports_none(self):
        d = self._task('sub', status='completed', boot_id='boot-1', assistant='claude',
                       auth_required={'provider': 'claude', 'reason': 'expired'})
        with mock.patch.object(orch, '_task_dir', return_value=d), \
                mock.patch.object(orch.subprocess, 'run', side_effect=gone):
            out = orch._tool_get_agent_status({'task_id': 'sub'})
        self.assertIsNone(json.loads(out['content'][0]['text'])['auth_required'])


if __name__ == '__main__':
    unittest.main()
