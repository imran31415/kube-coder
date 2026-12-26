"""Provider error guidance applies to every runtime without guessing logins."""
import unittest
import io
import threading
from types import SimpleNamespace
from hypervisor_session import annotate_auth_error, auth_failure_events, is_auth_failure
from hypervisor_session import HypervisorSession
from runtimes import RUNTIMES


class AgentAuthTest(unittest.TestCase):
    def test_ante_provider_fallback_is_setup_not_authentication(self):
        unavailable = threading.Event()
        auth = threading.Event()
        session = SimpleNamespace(append_runner_log=lambda line: None)
        process = SimpleNamespace(stderr=io.StringIO("Provider 'openrouter' is unavailable; using 'local' instead\n"))
        HypervisorSession._drain_stderr(session, process, auth, unavailable)
        self.assertTrue(unavailable.is_set())
        self.assertFalse(auth.is_set())
    def test_explicit_auth_failures(self):
        for message in (
            '401 Unauthorized: Missing bearer or basic authentication in header',
            'Authentication Fails', 'invalid_api_key', 'Please log in',
            'Not signed in', 'API key is missing', 'No API key provided',
            'OAuth token expired', 'AuthenticationError', 'Unauthorized',
            'Missing Authentication header',
        ):
            with self.subTest(message=message):
                self.assertTrue(is_auth_failure(message))
                self.assertTrue(annotate_auth_error({'type': 'error', 'text': message})['auth_required'])

    def test_non_auth_failures_and_tool_errors_are_unchanged(self):
        for message in ('codex exited with code 2', '429 rate limit', '403 forbidden',
                        'Connection timed out', 'unknown option -C', 'not enough credits'):
            self.assertFalse(is_auth_failure(message), message)
        event = {'type': 'tool_result', 'text': '401 Unauthorized', 'is_error': True}
        self.assertIs(annotate_auth_error(event), event)

    def test_every_runtime_has_setup_guidance(self):
        for runtime in RUNTIMES.values():
            self.assertTrue(runtime['auth_help'].strip())

    def test_stderr_guidance_preserves_diagnostics_and_other_events(self):
        events = [{'type': 'message', 'text': 'partial response'},
                  {'type': 'error', 'text': 'codex exited with code 1'}]
        result = auth_failure_events(events, 1, True)
        self.assertEqual(result[0], events[0])
        self.assertEqual(result[1]['text'], events[1]['text'])
        self.assertTrue(result[1]['auth_required'])
        self.assertNotIn('auth_required', events[1])
        self.assertIs(auth_failure_events(events, 0, True), events)
        self.assertIs(auth_failure_events(events, 1, False), events)


class ChatAuthPayloadTest(unittest.TestCase):
    """#1142: a chat error names its provider and how to fix it, so the card
    can say "Sign in to Claude" instead of "check your provider settings"."""

    def test_error_events_carry_the_threads_provider(self):
        ev = annotate_auth_error({'type': 'error', 'text': 'Error: Not logged in. Run `codex login` or set CODEX_API_KEY.'}, 'codex')
        self.assertTrue(ev['auth_required'])
        self.assertEqual(ev['auth']['provider'], 'codex')
        self.assertEqual(ev['auth']['fixable_in'], 'terminal')
        self.assertEqual(ev['auth']['command'], 'codex login --device-auth')

    def test_a_stored_flag_without_text_still_gets_a_payload(self):
        ev = annotate_auth_error({'type': 'error', 'auth_required': True, 'text': 'codex exited with code 1'}, 'opencode-zen')
        self.assertEqual(ev['auth']['key_var'], 'OPENCODE_API_KEY')

    def test_claude_result_error_is_friendly_and_specific(self):
        from hypervisor_session import _claude_result_error_event, CLAUDE_AUTH_NEEDED_MSG
        ev = _claude_result_error_event('Failed to authenticate. API Error: 401 OAuth access token is invalid.')
        self.assertEqual(ev['text'], CLAUDE_AUTH_NEEDED_MSG)
        self.assertEqual((ev['auth']['provider'], ev['auth']['reason'], ev['auth']['connect']),
                         ('claude', 'expired', 'claude'))
        plain = _claude_result_error_event('Prompt is too long')
        self.assertEqual(plain, {'role': 'system', 'type': 'error', 'text': 'Prompt is too long'})

    def test_every_phrase_the_old_claude_regex_caught_stays_friendly(self):
        # The #494 regex (_CLAUDE_AUTH_ERR_RE) gave each of these the connect
        # prompt; folding it into provider_auth must not lose one.
        from hypervisor_session import _claude_result_error_event, CLAUDE_AUTH_NEEDED_MSG
        for raw in ('Please run /login',
                    'Session expired. Please run /login to sign in again.',
                    'OAuth token revoked · Please run /login',
                    'Not authenticated',
                    'Failed to authenticate: OAuth token revoked. Log in again.',
                    'Failed to authenticate: this login reached its time limit and cannot be renewed.',
                    'Credit balance is too low',
                    'API Error: 401 Unauthorized',
                    'Invalid API key · Please run /login'):
            with self.subTest(raw=raw):
                ev = _claude_result_error_event(raw)
                self.assertEqual(ev['text'], CLAUDE_AUTH_NEEDED_MSG)
                self.assertTrue(ev['auth_required'])
                self.assertEqual(ev['auth']['provider'], 'claude')

    def test_read_events_annotates_with_the_thread_assistant(self):
        import json, os, tempfile
        s = HypervisorSession.__new__(HypervisorSession)
        d = tempfile.mkdtemp()
        s.events_path = os.path.join(d, 'events.jsonl')
        with open(s.events_path, 'w') as f:
            f.write(json.dumps({'seq': 1, 'type': 'error', 'text': 'Error: Invalid credential'}) + '\n')
        s.read_meta = lambda: {'assistant': 'opencode-zen'}
        ev = s.read_events()[0]
        self.assertEqual(ev['auth']['provider'], 'opencode-zen')
        self.assertNotIn('Invalid credential', json.dumps(ev['auth']))
