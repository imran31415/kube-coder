"""POST /api/hypervisor/threads: the optional title, and the server log (#924).

A scan report's "Open in new chat" sends a short title, because a chat is
otherwise titled by its first message cut at 80 characters. And every way a
create can end is logged with its reason, so a click that opened no chat can
be traced from the log alone. The message and title — the user's own words —
are never logged, only their lengths.

Drives the real handler against a spec'd Mock (as board_persona_test.py does),
with HypervisorSession.create patched so nothing spawns a CLI.

Run:  python3 -m unittest tests.hypervisor_create_thread_test
"""

import contextlib
import errno
import io
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

try:
    import fcntl  # noqa: F401
except ImportError:  # pragma: no cover - platform shim
    import types
    _shim = types.ModuleType('fcntl')
    _shim.flock = lambda *a, **k: None
    _shim.lockf = lambda *a, **k: None
    _shim.LOCK_EX = _shim.LOCK_UN = _shim.LOCK_SH = _shim.LOCK_NB = 0
    sys.modules['fcntl'] = _shim

import server  # noqa: E402

MESSAGE = ('Here is the security scan report for juice-shop (port 3000):\n'
           '/home/dev/.claude-scans/s1/strix_runs/r1/penetration_test_report.md')
TITLE = 'Security report · juice-shop'


class CreateThreadTest(unittest.TestCase):
    def setUp(self):
        for name in ('HYPERVISOR_ENABLED', '_HYPERVISOR_AVAILABLE'):
            self.addCleanup(setattr, server, name, getattr(server, name))
            setattr(server, name, True)

    def _post(self, body=None, create=None, read_error=None):
        """Run the handler once. Returns (create kwargs, responses, the
        hypervisor_thread_* log events it wrote to stderr)."""
        handler = mock.Mock(spec=server.BrowserHandler)
        handler.check_claude_auth.return_value = True
        if read_error is not None:
            handler.read_json_body.side_effect = read_error
        else:
            handler.read_json_body.return_value = body
        responses = []
        handler.send_json.side_effect = lambda o, status=200: responses.append((o, status))

        captured = {}

        def fake_create(**kw):
            captured.update(kw)
            session = mock.Mock()
            session.summary.return_value = {'id': 't-924'}
            return session

        stderr = io.StringIO()
        with mock.patch.object(server.HypervisorSession, 'create', create or fake_create), \
             contextlib.redirect_stderr(stderr):
            server.BrowserHandler.handle_hypervisor_create_thread(handler)

        events = []
        for line in stderr.getvalue().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if str(row.get('event', '')).startswith('hypervisor_thread_'):
                events.append(row)
        return captured, responses, events

    # ── the title ──────────────────────────────────────────────────────────

    def test_an_explicit_title_names_the_chat(self):
        captured, responses, _ = self._post({'message': MESSAGE, 'title': TITLE})
        self.assertEqual(captured['title'], TITLE)
        self.assertEqual(responses[-1][1], 201)

    def test_without_a_title_the_chat_is_titled_by_its_message(self):
        for body in ({'message': MESSAGE}, {'message': MESSAGE, 'title': '   '}):
            captured, _, _ = self._post(body)
            self.assertEqual(captured['title'], MESSAGE)

    # ── the log ────────────────────────────────────────────────────────────

    def test_a_created_chat_is_logged_without_the_users_words(self):
        _, _, events = self._post({'message': MESSAGE, 'title': TITLE})
        self.assertEqual([e['event'] for e in events], ['hypervisor_thread_created'])
        created = events[0]
        self.assertEqual(created['thread_id'], 't-924')
        self.assertEqual(created['message_chars'], len(MESSAGE))
        self.assertTrue(created['titled'])
        logged = json.dumps(events, ensure_ascii=False)
        self.assertNotIn('penetration_test_report.md', logged)
        self.assertNotIn(TITLE, logged)

    def test_a_save_failure_gives_a_short_reason_and_logs_the_traceback(self):
        def full_disk(**_kw):
            raise OSError(errno.ENOSPC, 'No space left on device')

        _, responses, events = self._post({'message': MESSAGE}, create=full_disk)
        self.assertEqual(responses[-1], (
            {'error': 'Could not save the new chat (No space left on device).'}, 500))
        self.assertEqual([e['event'] for e in events], ['hypervisor_thread_create_failed'])
        failed = events[0]
        self.assertEqual(failed['level'], 'ERROR')
        self.assertEqual(failed['exception_type'], 'OSError')
        self.assertTrue(failed['traceback'])
        self.assertNotIn('penetration_test_report.md', json.dumps(events))

    def test_an_unexpected_failure_keeps_its_detail_in_the_log(self):
        def broken(**_kw):
            raise RuntimeError('adapter table is corrupt at /home/dev/.hypervisor')

        _, responses, events = self._post({'message': MESSAGE}, create=broken)
        self.assertEqual(responses[-1], ({'error': 'Could not start the chat. Try again.'}, 500))
        self.assertEqual(events[0]['exception_type'], 'RuntimeError')

    def test_an_assistant_without_its_key_is_refused_and_logged(self):
        reason = 'DeepSeek Harness needs an API key (DEEPSEEK_API_KEY).'
        with mock.patch.object(server.ClaudeTaskManager, 'assistant_not_ready_error',
                               return_value=reason):
            captured, responses, events = self._post(
                {'message': MESSAGE, 'assistant': 'dsh'})
        self.assertEqual(responses[-1], ({'error': reason}, 400))
        self.assertEqual(captured, {}, 'no chat may be created')
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['event'], 'hypervisor_thread_create_refused')
        self.assertEqual(events[0]['level'], 'WARNING')
        self.assertEqual(events[0]['reason'], 'assistant_not_ready')
        self.assertEqual(events[0]['assistant'], 'dsh')

    def test_a_disabled_chat_is_refused_and_logged(self):
        server.HYPERVISOR_ENABLED = False
        _, responses, events = self._post({'message': MESSAGE})
        self.assertEqual(responses[-1], ({'error': 'Hypervisor is disabled'}, 404))
        self.assertEqual((events[0]['reason'], events[0]['status']), ('disabled', 404))

    def test_a_malformed_body_is_refused_and_logged(self):
        _, responses, events = self._post(read_error=ValueError('not json'))
        self.assertEqual(responses[-1], ({'error': 'Invalid JSON body'}, 400))
        self.assertEqual(events[0]['reason'], 'invalid_json')


if __name__ == '__main__':
    unittest.main()
