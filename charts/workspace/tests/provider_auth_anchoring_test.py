"""A Build is flagged only by its CLI's own error FRAME (#1142 review).

A Build's screen is mostly the agent's prose and its tools' output. A phrase
that merely appears there ("when the OAuth token has expired we refresh…", a
test asserting "Credit balance is too low", a Go test's "unexpected status
401 Unauthorized") is not the assistant being refused. Each pane signature is
anchored to the line the CLI itself prints, prefix and all, and only the last
lines of the screen are read: where a CLI that stopped on the error leaves it.

The chat channel is different: an error event there is already the CLI
failing, so the broad vocabulary of the old _CLAUDE_AUTH_ERR_RE (#494) still
decides, and every one of its phrases keeps its friendly message.

Run with:    python3 -m unittest tests.provider_auth_anchoring_test
(from charts/workspace/)
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import provider_auth as pa  # noqa: E402
from provider_auth_test import _fixtures  # noqa: E402

RULE = '─' * 80


def claude_screen(body):
    """A Claude Code TUI screen: `body` above the composer and footer."""
    return f'{body}\n\n{RULE}\n❯ \n{RULE}\n  ⏵⏵ auto mode on (shift+tab to cycle)\n'


def codex_screen(body):
    return f'{body}\n\n{RULE}\n› Ask Codex to do anything\n{RULE}\n  ← for agents · ? for shortcuts\n'


# The review's examples, each as the Build's real screen would show it. None
# is the assistant's own credential, so none may raise the card.
MUST_NOT_FLAG = {
    'claude-summary-mentions-oauth-expiry': ('claude', claude_screen(
        '⏺ Done. The client retries once: when the OAuth token has expired we refresh\n'
        '  it and replay the request, and an OAuth token is invalid only after the\n'
        '  refresh fails too. Credit balance is too low is surfaced as a 402 banner.')),
    'claude-pytest-quotes-credit-balance': ('claude', claude_screen(
        '⏺ Bash(pytest tests/test_billing.py -q)\n'
        "  ⎿  FAILED tests/test_billing.py::test_low_balance - AssertionError: assert 'Credit balance is too low' == 'Low balance'\n"
        '     E     - Credit balance is too low\n'
        '     E     + Low balance\n'
        '     1 failed, 12 passed in 0.41s')),
    'codex-go-test-prints-401': ('codex', codex_screen(
        '• Ran go test ./client/...\n'
        '  └ --- FAIL: TestFetch (0.00s)\n'
        '        client_test.go:42: unexpected status 401 Unauthorized\n'
        '    2026/12/26 10:00:00 unexpected status 401 Unauthorized: token rejected\n'
        '    FAIL\tgithub.com/acme/api/client\t0.012s')),
    'antigravity-npm-test-prints-gemini-key-message': ('antigravity', (
        '> acme-web@1.0.0 test\n> vitest run\n\n'
        ' FAIL  src/gemini.test.ts > refuses to start without a key\n'
        'Error: GEMINI_API_KEY environment variable is not set\n'
        ' ✗ authentication error\n'
        ' Test Files  1 failed (1)\n')),
    'claude-agent-quotes-the-signature-while-editing-it': ('claude', claude_screen(
        '⏺ Update(charts/workspace/provider_auth.py)\n'
        '  ⎿  Updated charts/workspace/provider_auth.py with 1 addition\n'
        "       79 +        _sig(r'Not logged in · Please run /login', SIGNED_OUT),\n"
        '⏺ The pane form now has to match Claude\'s whole line, "Not logged in · Please run /login",\n'
        '  not the phrase anywhere. Quoted in a list it reads:\n'
        '  - Not logged in · Please run /login\n'
        '  > Failed to authenticate: OAuth token revoked. Log in again.')),
    'ante-test-runner-names-a-test-authentication-error': ('ante', (
        '  ✓ login › accepts a good password\n'
        '  ✗ authentication error\n'
        '    expected 200, got 401\n'
        '  2 passing, 1 failing\n')),
    'opencode-app-logs-provider-auth-error': ('opencode-openrouter', (
        '$ bun test\n'
        'src/auth.test.ts:\n'
        '(fail) maps ProviderAuthError to a 401 [0.41ms]\n'
        '  error: expect(received).toBe(expected)\n'
        'Error: User not found.\n')),
    'kc-harness-app-prints-urllib-401': ('kc-harness', (
        '$ python fetch.py\n'
        'urllib.error.HTTPError: HTTP Error 401: Unauthorized\n')),
}

# An old auth error that has since scrolled up: the CLI recovered (the user
# signed in, the agent carried on) and the bottom of the screen is ordinary.
SCROLLED_PAST = claude_screen(
    '  ⎿  Invalid API key · Fix external API key\n'
    + ''.join(f'⏺ step {i}: edited src/module_{i}.py\n' for i in range(20)))


class AnchoredPaneTest(unittest.TestCase):
    def test_the_review_examples_are_not_flagged(self):
        for name, (runtime, screen) in MUST_NOT_FLAG.items():
            with self.subTest(example=name):
                self.assertIsNone(pa.for_build({'assistant': runtime}, screen, 1.0))

    def test_an_error_above_the_final_block_is_not_read(self):
        self.assertIsNone(pa.for_build({'assistant': 'claude'}, SCROLLED_PAST, 1.0))

    def test_every_pane_fixture_still_is(self):
        for fx in _fixtures():
            if fx['source'] == 'pane':
                with self.subTest(fixture=fx['id']):
                    self.assertIsNotNone(pa.for_build({'assistant': fx['runtime']}, fx['text'], 1.0))

    def test_every_pane_signature_is_anchored_to_the_line_start(self):
        for family, sigs in pa.SIGNATURES.items():
            for pattern, _reason, pane, _login in sigs:
                if pane:
                    with self.subTest(family=family, pattern=pattern.pattern):
                        self.assertTrue(pattern.pattern.startswith('^'))

    def test_only_the_last_lines_are_read(self):
        self.assertLessEqual(pa.PANE_TAIL_LINES, 12)


class LoginScreenTest(unittest.TestCase):
    """Typing "continue⏎" into a CLI's sign-in menu picks an option: on
    Codex's first-run menu it starts a browser login the pod cannot finish.
    The payload says when the screen is such a menu, so no surface offers
    Continue there."""

    def test_login_menus_are_marked(self):
        for fx in _fixtures():
            with self.subTest(fixture=fx['id']):
                got = pa.classify(fx['runtime'], fx['text'], source=fx['source'])
                self.assertEqual(bool(got.get('login_screen')), bool(fx.get('login_screen')), fx['id'])


# Phrases the old _CLAUDE_AUTH_ERR_RE caught on the chat channel (#494), and
# the Claude 2.1.353 strings. On a chat error event each is a sign-in failure.
CLAUDE_CHAT_ERRORS = {
    'Please run /login': pa.SIGNED_OUT,
    'Session expired. Please run /login to sign in again.': pa.EXPIRED,
    'OAuth token revoked · Please run /login': pa.EXPIRED,
    'Not authenticated': pa.SIGNED_OUT,
    'Not authenticated with a claude.ai account. Run /login and try again.': pa.SIGNED_OUT,
    'Failed to authenticate: OAuth token revoked. Log in again.': pa.EXPIRED,
    'Failed to authenticate: OAuth session expired and could not be refreshed': pa.EXPIRED,
    'Failed to authenticate: your claude.ai login expired.': pa.EXPIRED,
    'Failed to authenticate: this login reached its time limit and cannot be renewed.': pa.EXPIRED,
    'Your login expired. Sign in again to continue.': pa.EXPIRED,
    'Credit balance is too low': pa.NO_CREDITS,
    'Invalid API key · Please run /login': pa.INVALID_KEY,
    'API Error: 401 {"type":"error","error":{"type":"authentication_error"}}': pa.INVALID_KEY,
}


class ClaudeChatCoverageTest(unittest.TestCase):
    def test_each_claude_error_is_a_sign_in_failure_in_chat(self):
        for text, reason in CLAUDE_CHAT_ERRORS.items():
            with self.subTest(text=text):
                got = pa.classify('claude', text, source='error')
                self.assertIsNotNone(got)
                self.assertEqual((got['provider'], got['reason']), ('claude', reason))


if __name__ == '__main__':
    unittest.main()
