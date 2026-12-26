"""provider_auth: one classifier for "this assistant is not signed in" (#1142).

The fixtures are the real output of each CLI run signed out (or with a bogus
key) in a throwaway HOME, recorded with the CLI version in `captured_with`.
A CLI that rewords its error breaks a test here instead of silently losing
the sign-in card.
"""
import json
import os
import unittest

import provider_auth as pa
import runtimes

FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures',
                        'provider_auth_cli_errors.json')

# Output a program under test prints all day: an agent building a login page,
# a test suite asserting 401s, curl against a protected endpoint. None of it is
# the assistant's own credential, so none of it may raise the card in a Build.
CODE_UNDER_TEST = '''\
❯ run the auth tests
● Bash(pytest tests/test_login.py -q)
  ⎿  FAILED tests/test_login.py::test_bad_password - AssertionError: 401 Unauthorized
     E   requests.exceptions.HTTPError: 401 Client Error: Unauthorized for url: http://localhost:8000/api/login
     E   assert resp.json() == {"error": "invalid token"}
     HTTP/1.1 401 Unauthorized
     WWW-Authenticate: Bearer error="invalid_token", error_description="The access token expired"
     {"detail":"Authentication credentials were not provided."}
     Error: Unauthorized
     Unauthorized
     authentication failed for user alice
     Please log in to continue
     Not signed in
     Error: User not found.
     Error: Invalid credential
     API key not valid. Please pass a valid API key.
     invalid api key
● The login endpoint now returns 401 for a bad password. All 14 tests pass.
────────────────────────────────────────────────────────
❯
────────────────────────────────────────────────────────
  ⏵⏵ auto mode on (shift+tab to cycle)
'''


def _fixtures():
    with open(FIXTURES, encoding='utf-8') as f:
        return json.load(f)


class FixtureTest(unittest.TestCase):
    def test_every_captured_cli_error_is_classified(self):
        for fx in _fixtures():
            with self.subTest(fixture=fx['id']):
                got = pa.classify(fx['runtime'], fx['text'], source=fx['source'])
                self.assertIsNotNone(got, fx['id'])
                self.assertEqual(got['provider'], fx.get('provider', fx['runtime']))
                self.assertEqual(got['reason'], fx['reason'])
                if fx.get('key_var'):
                    self.assertEqual(got.get('key_var'), fx['key_var'])

    def test_every_runtime_has_a_captured_fixture(self):
        covered = {fx['runtime'] for fx in _fixtures()}
        self.assertEqual(set(runtimes.RUNTIMES) - covered, set())

    def test_pane_fixtures_also_classify_on_the_error_channel(self):
        # Anything strict enough for a pane is also an error-channel match.
        for fx in _fixtures():
            if fx['source'] == 'pane':
                with self.subTest(fixture=fx['id']):
                    self.assertIsNotNone(pa.classify(fx['runtime'], fx['text'], source='error'))

    def test_payload_never_carries_cli_text_or_key_material(self):
        for fx in _fixtures():
            got = pa.classify(fx['runtime'], fx['text'], source=fx['source'])
            blob = json.dumps(got)
            for leak in ('sk-', '****', 'REDACTED', 'request', 'http', 'API Error'):
                self.assertNotIn(leak, blob, fx['id'])
            self.assertLessEqual(set(got), {'provider', 'label', 'reason', 'help',
                                             'fixable_in', 'connect', 'key_var', 'command',
                                             'login_screen'})


class FalsePositiveTest(unittest.TestCase):
    def test_code_under_test_printing_auth_errors_never_flags_a_build(self):
        for runtime_id in runtimes.RUNTIMES:
            with self.subTest(runtime=runtime_id):
                self.assertIsNone(pa.classify(runtime_id, CODE_UNDER_TEST, source='pane'))

    def test_an_old_auth_error_scrolled_above_the_tail_is_ignored(self):
        old = 'Not logged in · Please run /login\n'
        later = ''.join(f'  ⎿  line {i} of real work\n' for i in range(pa.PANE_TAIL_LINES + 5))
        self.assertIsNotNone(pa.classify('claude', old + 'tail\n', source='pane'))
        self.assertIsNone(pa.classify('claude', old + later, source='pane'))

    def test_frame_only_rows_do_not_push_the_error_out_of_the_tail(self):
        screen = ('│ Error: LLM driver error: Request failed: All providers exhausted (1): '
                  'openrouter=auth_failed │\n' + '│        │\n' * 60)
        self.assertIsNotNone(pa.classify('librefang', screen, source='pane'))

    def test_another_providers_phrase_is_not_this_runtimes_failure(self):
        # A Codex Build whose agent runs `claude -p` in a tool is not Codex's
        # sign-in failing.
        self.assertIsNone(pa.classify('codex', 'Not logged in · Please run /login', source='pane'))

    def test_generic_vocabulary_is_error_channel_only(self):
        for text in ('401 Unauthorized', 'authentication failed', 'Please log in',
                     'invalid api key', 'Missing bearer token'):
            with self.subTest(text=text):
                self.assertIsNotNone(pa.classify('claude', text, source='error'))
                self.assertIsNone(pa.classify('claude', text, source='pane'))

    def test_non_auth_failures_are_not_auth(self):
        for text in ('codex exited with code 2', '429 rate limit', '403 forbidden',
                     'Connection timed out', 'unknown option -C', 'not enough credits', ''):
            for source in ('error', 'pane'):
                self.assertIsNone(pa.classify('codex', text, source=source), text)


class PayloadTest(unittest.TestCase):
    def test_each_runtime_says_where_it_is_fixed(self):
        for runtime_id, rt in runtimes.RUNTIMES.items():
            with self.subTest(runtime=runtime_id):
                p = pa.payload(runtime_id, pa.EXPIRED)
                self.assertIn(p['fixable_in'], ('settings', 'terminal', 'admin'))
                self.assertEqual(p['help'], rt['auth_help'])
                if p['fixable_in'] == 'terminal':
                    self.assertTrue(p.get('command'))
                if p['fixable_in'] == 'settings':
                    self.assertTrue(p.get('connect') or p.get('key_var'))

    def test_codex_is_a_terminal_fix_even_when_its_text_mentions_openai(self):
        p = pa.classify('codex', 'Error: Not logged in. Run `codex login` or set CODEX_API_KEY. (OpenAI)')
        self.assertEqual(p['fixable_in'], 'terminal')
        self.assertEqual(p['command'], 'codex login --device-auth')
        self.assertNotIn('key_var', p)

    def test_in_place_connect_flows(self):
        self.assertEqual(pa.payload('claude', pa.EXPIRED)['connect'], 'claude')
        self.assertEqual(pa.payload('claude', pa.EXPIRED)['label'], 'Claude')
        self.assertEqual(pa.payload('antigravity', pa.SIGNED_OUT)['connect'], 'antigravity')
        self.assertEqual(pa.payload('kc-harness', pa.INVALID_KEY)['fixable_in'], 'admin')

    def test_unknown_reason_falls_back_to_signed_out(self):
        self.assertEqual(pa.payload('claude', 'bogus')['reason'], pa.SIGNED_OUT)

    def test_generic_reasons(self):
        self.assertEqual(pa.classify('ante', 'OAuth token expired')['reason'], pa.EXPIRED)
        self.assertEqual(pa.classify('ante', 'No API key provided')['reason'], pa.SIGNED_OUT)
        self.assertEqual(pa.classify('ante', 'invalid_api_key')['reason'], pa.INVALID_KEY)


if __name__ == '__main__':
    unittest.main()
