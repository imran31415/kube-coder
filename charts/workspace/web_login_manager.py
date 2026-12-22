"""ClaudeWebLoginManager and AntigravityWebLoginManager: in-browser OAuth
sign-in session managers, moved out of server.py.
"""
import re
import shutil
import subprocess
import time

import agy_cli
from settings_managers import SubscriptionStatusManager
from task_manager import _shell_quote


class ClaudeWebLoginManager:
    """Browser-less "Connect Claude account" flow for the Settings UI.

    First-time users otherwise have to open a terminal, run `claude`, drive
    the interactive OAuth flow, and paste the authorization code back into
    tmux by hand. Instead we drive `claude auth login --claudeai` server-side
    (same pattern as GitHubManager's web login, issue #303): spawn it in a
    dedicated tmux session, scrape the OAuth URL for the dashboard to open in
    the user's own browser, accept the pasted code over the API and feed it to
    the CLI. The CLI stays authoritative over ~/.claude/.credentials.json —
    we never read or write token material ourselves, and the OAuth code=true
    paste flow means no localhost callback is needed inside the pod.
    """

    SESSION = 'kc-claude-web-login'
    # The OAuth authorize URL the CLI prints ("If the browser didn't open,
    # visit: …"). Bounded charset so pane noise can't extend the match.
    _URL_RE = re.compile(r'(https://claude\.(?:com|ai)/[^\s\'"<>]*oauth/authorize[^\s\'"<>]*)')
    _PROMPT_RE = re.compile(r'Paste code here', re.IGNORECASE)
    _FAILED_RE = re.compile(r'Login failed:?\s*(.*)')
    _EXIT_RE = re.compile(r'__KC_CLAUDE_EXIT__:(\d+)')
    # Authorization codes are base64url-ish plus the '#' separator claude.ai
    # uses between code and state. Also the safety gate before send-keys.
    _CODE_RE = re.compile(r'^[A-Za-z0-9_#-]{8,512}$')

    @staticmethod
    def _tmux(*args):
        return subprocess.run(['tmux', *args], capture_output=True, text=True)

    @classmethod
    def running(cls):
        return cls._tmux('has-session', '-t', cls.SESSION).returncode == 0

    @classmethod
    def cancel(cls):
        """Tear down the background login session (idempotent)."""
        cls._tmux('kill-session', '-t', cls.SESSION)

    @classmethod
    def _capture_pane(cls):
        # -J joins wrapped lines so the (long) OAuth URL comes back unbroken.
        r = cls._tmux('capture-pane', '-p', '-J', '-t', cls.SESSION)
        return r.stdout if r.returncode == 0 else ''

    @classmethod
    def parse_login_url(cls, pane):
        """The OAuth sign-in URL once the CLI has printed it, else None.
        Pure/text-only so it unit-tests without a real claude binary."""
        m = cls._URL_RE.search(pane or '')
        return m.group(1) if m else None

    @classmethod
    def classify(cls, pane):
        """Classify the login session from its pane text. Returns
        (state, error) where state is 'pending' | 'awaiting_code' |
        'success' | 'failed'. Anchored on the exit-code sentinel printed
        after the CLI exits; 'Login failed' supplies the error detail."""
        pane = pane or ''
        m = cls._EXIT_RE.search(pane)
        if m:
            if m.group(1) == '0':
                return 'success', None
            fail = cls._FAILED_RE.search(pane)
            detail = (fail.group(1).strip() if fail and fail.group(1) else '')
            return 'failed', detail or 'Claude sign-in did not complete.'
        if cls._PROMPT_RE.search(pane):
            return 'awaiting_code', None
        return 'pending', None

    @classmethod
    def start(cls, timeout=25):
        """Kick off `claude auth login --claudeai` in a background tmux session
        and return the OAuth URL for the dashboard to open. env -u strips a
        pod-level API key for THIS login only so the CLI can't refuse or bind
        the login to console billing. Raises RuntimeError on timeout."""
        cls.cancel()
        if not shutil.which('claude'):
            raise RuntimeError('claude CLI not available in this workspace')
        inner = (
            'env -u ANTHROPIC_API_KEY -u CLAUDE_CODE_OAUTH_TOKEN '
            'claude auth login --claudeai; '
            "printf '__KC_CLAUDE_EXIT__:%s\\n' \"$?\"; sleep 600"
        )
        # A wide pane keeps tmux from hard-truncating the URL line; -J on
        # capture handles any residual soft wrapping.
        started = cls._tmux('new-session', '-d', '-x', '400', '-y', '50',
                            '-s', cls.SESSION, 'bash', '-lc', inner)
        if started.returncode != 0:
            raise RuntimeError(
                (started.stderr or 'could not start login session').strip())
        deadline = time.time() + timeout
        while time.time() < deadline:
            pane = cls._capture_pane()
            url = cls.parse_login_url(pane)
            if url:
                return {'url': url, 'in_progress': True}
            state, err = cls.classify(pane)
            if state == 'failed':
                cls.cancel()
                raise RuntimeError(err or 'Claude sign-in could not start.')
            time.sleep(0.5)
        cls.cancel()
        raise RuntimeError(
            'Timed out waiting for the Claude sign-in URL. Check the '
            "workspace's network access and try again.")

    @classmethod
    def submit_code(cls, code):
        """Feed the pasted authorization code to the waiting CLI prompt.
        Returns (ok, error). Never logged — the code is a one-time secret."""
        code = (code or '').strip()
        if not cls._CODE_RE.match(code):
            return False, 'That does not look like a Claude authorization code.'
        if not cls.running():
            return False, 'No Claude sign-in in progress. Start over.'
        state, _ = cls.classify(cls._capture_pane())
        if state != 'awaiting_code':
            return False, 'The sign-in is not waiting for a code. Start over.'
        # -l sends the code literally (no key-name interpretation).
        sent = cls._tmux('send-keys', '-t', cls.SESSION, '-l', code)
        if sent.returncode != 0:
            return False, 'Could not reach the sign-in session. Start over.'
        cls._tmux('send-keys', '-t', cls.SESSION, 'Enter')
        return True, None

    @classmethod
    def poll(cls):
        """Report progress. On success, clean up and return the refreshed
        subscription view so the UI can flip in one round-trip."""
        running = cls.running()
        pane = cls._capture_pane() if running else ''
        state, err = cls.classify(pane)
        if state == 'success':
            cls.cancel()
            return {'connected': True, 'in_progress': False,
                    'subscriptions': SubscriptionStatusManager.public_view(),
                    'claude_ready': SubscriptionStatusManager.claude_credential_present()}
        if state == 'failed' or not running:
            cls.cancel()
            return {'connected': False, 'in_progress': False,
                    'error': err or 'Claude sign-in did not complete. Please try again.'}
        return {'connected': False, 'in_progress': True, 'state': state}


class AntigravityWebLoginManager(ClaudeWebLoginManager):
    """Browser-less "Sign in with Google" for Antigravity (#958).

    Same four-step state machine as the Claude flow it extends, driven
    through `agy acp --login` — agy's "log in with Google, then exit" mode.
    Verified against agy 1.5.15: it prints

        Open this link in a browser to log in with Google:
          https://accounts.google.com/o/oauth2/auth?...
        Then paste the authorization code, or the full URL of the page you
        land on, and press Enter:

    waits for the paste with no time limit, and either exits 0 or prints
    "couldn't log in: <reason>" and exits 1. The redirect page
    (antigravity.google/oauth-callback) shows the code, so no localhost
    callback is needed inside the pod. agy stays the only writer of its token.

    GEMINI_API_KEY is stripped for this run only, and `HOME` is the PVC home
    agy's state lives under, whatever this server's own $HOME is.
    """

    SESSION = 'kc-agy-web-login'
    _URL_RE = re.compile(r'(https://accounts\.google\.com/o/oauth2/[^\s\'"<>]*)')
    _PROMPT_RE = re.compile(r'paste the authorization code', re.IGNORECASE)
    _FAILED_RE = re.compile(r"couldn't log in:?\s*(.*)", re.IGNORECASE)
    _EXIT_RE = re.compile(r'__KC_AGY_EXIT__:(\d+)')
    # A Google authorization code ("4/0Ab…") or the full landing-page URL agy
    # also accepts. Printable, no whitespace — the gate before send-keys -l.
    _CODE_RE = re.compile(r'^[A-Za-z0-9/_.~:?&=%#+-]{8,2048}$')
    PROVIDER_LABEL = 'Google'

    @classmethod
    def start(cls, timeout=25):
        cls.cancel()
        if not shutil.which('agy'):
            raise RuntimeError('Antigravity (agy) is not installed in this workspace')
        inner = (
            f'env -u {agy_cli.API_KEY_VAR} HOME={_shell_quote(agy_cli.agy_home())} '
            'agy acp --login; '
            "printf '__KC_AGY_EXIT__:%s\\n' \"$?\"; sleep 600"
        )
        started = cls._tmux('new-session', '-d', '-x', '400', '-y', '50',
                            '-s', cls.SESSION, 'bash', '-lc', inner)
        if started.returncode != 0:
            raise RuntimeError(
                (started.stderr or 'could not start sign-in session').strip())
        deadline = time.time() + timeout
        while time.time() < deadline:
            pane = cls._capture_pane()
            url = cls.parse_login_url(pane)
            if url:
                return {'url': url, 'in_progress': True}
            state, err = cls.classify(pane)
            if state == 'failed':
                cls.cancel()
                raise RuntimeError(err or 'Google sign-in could not start.')
            time.sleep(0.5)
        cls.cancel()
        raise RuntimeError(
            'Timed out waiting for the Google sign-in link. Check the '
            "workspace's network access and try again.")

    @classmethod
    def classify(cls, pane):
        state, err = super().classify(pane)
        if state == 'failed' and err == 'Claude sign-in did not complete.':
            err = 'Google sign-in did not complete.'
        return state, err

    @classmethod
    def submit_code(cls, code):
        code = (code or '').strip()
        if not cls._CODE_RE.match(code):
            return False, ('That does not look like a Google authorization code '
                           'or sign-in page address.')
        if not cls.running():
            return False, 'No Google sign-in in progress. Start over.'
        state, _ = cls.classify(cls._capture_pane())
        if state != 'awaiting_code':
            return False, 'The sign-in is not waiting for a code. Start over.'
        sent = cls._tmux('send-keys', '-t', cls.SESSION, '-l', code)
        if sent.returncode != 0:
            return False, 'Could not reach the sign-in session. Start over.'
        cls._tmux('send-keys', '-t', cls.SESSION, 'Enter')
        return True, None

    @classmethod
    def poll(cls):
        running = cls.running()
        pane = cls._capture_pane() if running else ''
        state, err = cls.classify(pane)
        if state == 'success':
            cls.cancel()
            # agy is the authority on whether the sign-in took: re-probe now
            # rather than serve the cached "signed out".
            agy_cli.forget_status()
            view = SubscriptionStatusManager.public_view()
            if not view.get('antigravity', {}).get('logged_in'):
                return {'connected': False, 'in_progress': False,
                        'subscriptions': view,
                        'error': 'agy finished signing in, but still reports '
                                 'no Google sign-in. Please try again.'}
            return {'connected': True, 'in_progress': False,
                    'subscriptions': view}
        if state == 'failed' or not running:
            cls.cancel()
            return {'connected': False, 'in_progress': False,
                    'error': err or 'Google sign-in did not complete. Please try again.'}
        return {'connected': False, 'in_progress': True, 'state': state}

