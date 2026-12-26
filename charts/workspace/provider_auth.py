"""Is this run failing because its assistant is not signed in? (#1142)

The one classifier for provider authentication failures. The Hypervisor
(chat), the Build status reconciler, the sub-agent orchestrator and the board
runner all ask here, so a CLI wording change is fixed (and tested) once.

    classify(runtime_id, text, source=...) -> payload | None

`payload` is what every surface renders: which provider, why, and where it is
fixed. It never carries the CLI's text. Several CLIs echo the rejected key
back (Codex prints the whole key, DeepSeek its last four characters), so the
raw text stays in the pane and the runner log, never in task.json or an event.

Two strictness levels, because the two inputs differ:

* ``source='error'``: the text is the CLI's own error channel (a chat turn's
  error event, a headless run's stderr). The CLI is known to have failed, so
  the generic vocabulary below may decide.
* ``source='pane'``: the text is a terminal screen. It mixes the agent's
  status lines with every tool's output, and an agent building a login page
  prints "401 Unauthorized" all day. Only the exact phrases each CLI prints
  about its OWN credential count here, and only in the last lines of the
  screen, where a CLI that stopped on the error leaves it.

Standard library plus `runtimes` only: the orchestrator is a separate process
and imports this directly.
"""

import os
import re

import runtimes

SIGNED_OUT = 'signed_out'
EXPIRED = 'expired'
INVALID_KEY = 'invalid_key'
NO_CREDITS = 'no_credits'
REASONS = (SIGNED_OUT, EXPIRED, INVALID_KEY, NO_CREDITS)

#: How many lines at the bottom of a screen are searched (frame-only and blank
#: rows not counted). A CLI that stopped on an auth error prints it as its
#: final block, just above its composer and footer; an error further up has
#: been scrolled past by later work, and the rest of the screen is the
#: agent's prose and its tools' output.
PANE_TAIL_LINES = 12

# Explicit provider failures only. A generic exit, timeout, or failing tool
# does not establish that this agent needs credentials. Do not probe files:
# runtimes may authenticate through their own keychains or local providers.
GENERIC_AUTH_FAILURE = re.compile(
    r'\b401\s+(?:unauthorized|unauthenticated)\b'
    r'|\b(?:authentication|authorization)[ _-]*(?:required|failed|fails|error)\b'
    r'|\b(?:missing|invalid|incorrect|expired|revoked)[ _-]+(?:an?\s+)?'
    r'(?:api[ _-]?key|credentials?|(?:access |auth |oauth )?token|bearer)\b'
    r'|\b(?:api[ _-]?key|credentials?|(?:access |auth |oauth )token)\s+'
    r'(?:is |are |has |have )?(?:missing|invalid|expired|required|not (?:set|found|configured))\b'
    r'|\bno (?:api[ _-]?key|credentials?) (?:provided|found|configured)\b'
    r'|\bProviderAuthError\b'
    r'|\bmissing authentication header\b'
    r'|^\s*(?:unauthorized|unauthenticated)[.!]?\s*$'
    r'|\bnot (?:logged|signed) in\b'
    r'|\bplease (?:log in|login|sign in|authenticate)\b', re.IGNORECASE)


def _sig(pattern, reason, pane=True, login_screen=False):
    """One signature. `pane=True` marks the CLI's own error FRAME, which may
    decide on a Build's screen: such a pattern must be anchored to the start
    of the line the CLI prints (tests/provider_auth_anchoring_test.py checks
    every one starts with ``^``), so a phrase quoted in prose, in a diff or
    in a test's output never matches. `pane=False` patterns read only a CLI's
    own error channel (a chat error event, a headless run's stderr), where
    the CLI is known to have failed. `reason=None` derives the reason from
    the matched text. `login_screen` marks a sign-in menu or prompt: typing
    into it ("continue⏎") picks an option, so no surface offers Continue."""
    return (re.compile(pattern, re.IGNORECASE | re.MULTILINE), reason, pane, login_screen)


#: The start of a line Claude Code prints an error on: bare (print mode), or
#: under the prompt with its result glyph (TUI). Not the agent's own ⏺ / ●
#: bullets, not a diff's +/-, not a quote's >.
_CLAUDE = r'^[^\S\n]*(?:[⎿∷✗✘⚠][^\S\n]*)?'
#: Codex's error line: "ERROR:" (exec) or "■" (TUI).
_CODEX = r'^[^\S\n]*(?:ERROR:|■)[^\S\n]*'

# Each family: (pattern, reason, safe_in_a_pane, login_screen). The comment
# above each pattern is the CLI output it was written against;
# tests/fixtures/provider_auth_cli_errors.json holds the captured text.
SIGNATURES = {
    'claude': (
        # claude 2.1.353 TUI: "<message> · Please run /login" under the prompt
        # (also -p's whole output for "Not logged in"). Messages from the
        # binary: Not logged in / Login expired / OAuth token revoked / Login
        # reached its time limit.
        _sig(_CLAUDE + r'Not logged in[^\S\n]*·[^\S\n]*Please run /login[^\S\n]*$', SIGNED_OUT),
        _sig(_CLAUDE + r'(?:Login expired|OAuth token revoked|Login reached its time limit)'
             r'[^\S\n]*·[^\S\n]*Please run /login[^\S\n]*$', EXPIRED),
        # Bad or expired subscription token. TUI: "Please run /login · API
        # Error: 401 OAuth access token is invalid."; -p: "Failed to
        # authenticate. API Error: 401 OAuth access token is invalid."
        _sig(_CLAUDE + r'Please run /login[^\S\n]*·[^\S\n]*API Error: 401\b', EXPIRED),
        _sig(_CLAUDE + r'Failed to authenticate\.[^\S\n]*API Error: 401\b', EXPIRED),
        # "API Error: 401 {…"OAuth token has expired…"} · Please run /login"
        _sig(_CLAUDE + r'API Error: 401\b.*\bexpired\b.*·[^\S\n]*Please run /login[^\S\n]*$', EXPIRED),
        _sig(_CLAUDE + r'API Error: 401\b.*·[^\S\n]*Please run /login[^\S\n]*$', INVALID_KEY),
        # claude 2.1.353 -p: "Failed to authenticate: <why>" for a login it
        # cannot renew; and the TUI's "Your login expired, so nothing was sent."
        _sig(_CLAUDE + r'Failed to authenticate: (?:OAuth token revoked|OAuth session expired and '
             r'could not be refreshed|your claude\.ai login expired|this login reached its time limit)',
             EXPIRED),
        _sig(_CLAUDE + r'Your login expired(?:, so nothing was sent)?\.[^\S\n]*'
             r'(?:Run /login|Sign in again)', EXPIRED),
        # Rejected ANTHROPIC_API_KEY: "Invalid API key · Fix external API key"
        # (older builds: "Invalid API key · Please run /login").
        _sig(_CLAUDE + r'Invalid API key[^\S\n]*·[^\S\n]*(?:Fix external API key|Please run /login)[^\S\n]*$',
             INVALID_KEY),
        # The whole line, optionally with its "· <what to do>" tail.
        _sig(_CLAUDE + r'Credit balance is too low(?:[^\S\n]*·.*)?[^\S\n]*$', NO_CREDITS),
        # Chat only: everything the #494 regex (_CLAUDE_AUTH_ERR_RE) caught on
        # Claude's own error channel, plus the 2.1.353 wordings.
        _sig(r'"type"\s*:\s*"authentication_error"', INVALID_KEY, pane=False),
        _sig(r'credit balance is too low', NO_CREDITS, pane=False),
        _sig(r'oauth token (?:has )?expired|oauth token revoked|session expired|login expired'
             r'|could not be refreshed|reached its time limit|cannot be renewed', EXPIRED, pane=False),
        _sig(r'invalid api key|authentication[_ ]error|\bunauthorized\b|\b401\b', INVALID_KEY, pane=False),
        _sig(r'please run [`\'"]?/?login|not (?:logged in|authenticated)|failed to authenticate'
             r'|no (?:valid )?(?:api key|credentials|auth)\b', SIGNED_OUT, pane=False),
    ),
    'codex': (
        # codex-cli 0.179.0 exec: "Error: Not logged in. Run `codex login` or
        # set CODEX_API_KEY."
        _sig(r'^[^\S\n]*(?:Error:[^\S\n]*)?Not logged in\. Run `?codex login', SIGNED_OUT),
        # The interactive first-run menu a signed-out Build sits on, and the
        # browser sign-in it opens when Enter picks its first option.
        _sig(r'^[^\S\n]*Choose how you want to use Codex\.?[^\S\n]*$', SIGNED_OUT, login_screen=True),
        _sig(r'^[^\S\n]*Finish signing in via your browser[^\S\n]*$', SIGNED_OUT, login_screen=True),
        # exec: "ERROR: unexpected status 401 Unauthorized: Incorrect API key
        # provided: sk-…"; TUI: "■ unexpected status 401 Unauthorized: …"
        _sig(_CODEX + r'unexpected status 401 Unauthorized: ', INVALID_KEY),
        # "Your access token could not be refreshed because your refresh token
        # has expired. Please log out and sign in again." (and siblings)
        _sig(r'^[^\S\n]*(?:(?:ERROR:|■)[^\S\n]*)?Your (?:access token|authentication session) '
             r'could not be refreshed\b', EXPIRED),
        _sig(r'auth error code: invalid_api_key', INVALID_KEY, pane=False),
        _sig(r'refresh token (?:was already used|has expired|is invalid|was revoked)', EXPIRED, pane=False),
    ),
    'antigravity': (
        # agy 1.6.4 signed out: "Authentication required. Please visit the URL
        # to log in:" … "Or, paste the authorization code here and press
        # Enter:" … "error: authentication failed or timed out"
        _sig(r'^[^\S\n]*Authentication required\. Please visit the URL to log in', SIGNED_OUT,
             login_screen=True),
        _sig(r'^[^\S\n]*error: authentication failed or timed out[^\S\n]*$', SIGNED_OUT),
        _sig(r"^[^\S\n]*(?:Error:[^\S\n]*)?authentication required\. Run 'agy' to log in", SIGNED_OUT),
        _sig(r'GEMINI_API_KEY environment variable is not set', SIGNED_OUT, pane=False),
        _sig(r'API_KEY_INVALID|API key not valid', INVALID_KEY, pane=False),
        _sig(r'\bPlease sign in\b', SIGNED_OUT, pane=False),
    ),
    'ante': (
        # ante 0.5.0, no key: "Provider 'anthropic' needs setup. Open
        # /providers to manage access."
        _sig(r"^\W{0,4}Provider '[^']+' needs setup\. Open /providers", SIGNED_OUT),
        # Rejected key, -p: "✗ Failed: authentication error" / "HTTP 401
        # Unauthorized" / … / "Task failed: authentication error"; TUI: "✗
        # authentication error" / "└─ HTTP 401 Unauthorized" … "Check the
        # account or API key used for this provider."
        _sig(r'^[^\S\n]*✗ (?:Failed: )?authentication error[^\S\n]*\n[^\S\n]*(?:└─[^\S\n]*)?HTTP 401\b',
             INVALID_KEY),
        _sig(r'^[^\S\n]*(?:└─[^\S\n]*)?Open /providers and choose Manage access\b', INVALID_KEY),
        _sig(r'^[^\S\n]*Check the account or API key used for this provider\.[^\S\n]*$', INVALID_KEY),
        _sig(r'Task failed: authentication error', INVALID_KEY, pane=False),
    ),
    'opencode': (
        # OpenCode's typed error for a provider it has no credential for.
        _sig(r'\bProviderAuthError\b', SIGNED_OUT, pane=False),
    ),
    'openrouter': (
        # opencode 1.19.6 + OpenRouter, bad key: its log line `… level=ERROR …
        # error.error="AI_APICallError: User not found."`, then "Error: User
        # not found." The bare sentence is also a common application error,
        # so only OpenCode's own log line reads a pane.
        _sig(r'^[^\S\n]*(?:timestamp=\S+[^\S\n]+)?level=ERROR\b.*"AI_APICallError: User not found\.?"',
             INVALID_KEY),
        _sig(r'^\W*Error:\s*User not found\.?\s*$', INVALID_KEY, pane=False),
    ),
    'zen': (
        # opencode 1.19.6 + Zen, bad key: "Error: Invalid credential"
        _sig(r'^[^\S\n]*(?:timestamp=\S+[^\S\n]+)?level=ERROR\b.*"AI_APICallError: Invalid credential"',
             INVALID_KEY),
        _sig(r'^\W*Error:\s*Invalid credential\.?\s*$', INVALID_KEY, pane=False),
    ),
    'deepseek': (
        # DeepSeek API via OpenCode ("Error: Authentication Fails, Your api
        # key: ****ogus is invalid") or dsh ("x error  Internal error: turn
        # failed: Authentication Fails, …").
        _sig(r'^[^\S\n]*(?:Error:|x error\b).*Authentication Fails, Your api key: \S+ is invalid',
             INVALID_KEY),
        # dsh 0.3.0-rc.2, no key: "x error  … llm-deepseek: no API key for
        # provider route"
        _sig(r'^[^\S\n]*(?:Error:|x error\b).*no API key for provider route', SIGNED_OUT),
        _sig(r'Authentication Fails, Your api key\b', INVALID_KEY, pane=False),
        _sig(r'no API key for provider route', SIGNED_OUT, pane=False),
    ),
    'librefang': (
        # librefang 2026.10.16 in its bordered TUI: "│ Error: LLM driver error:
        # Request failed: All providers exhausted (2): openrouter=auth_failed"
        _sig(r'^(?:[^\S\n]|│)*Error: LLM driver error: .*\b[\w.-]+=auth_failed\b', INVALID_KEY),
        _sig(r'\b[\w.-]+=auth_failed\b', INVALID_KEY, pane=False),
    ),
    'harness': (
        # harness.py reports urllib's error as "= upstream API error: HTTP
        # Error 401: Unauthorized".
        _sig(r'^\W{0,3}upstream API error: HTTP Error 40[13]\b', INVALID_KEY),
    ),
}

#: runtime id -> [(signature family, provider the payload names)]. LibreFang
#: can drive the Claude CLI, and then the fix is signing in to Claude.
FAMILIES = {
    'claude': (('claude', 'claude'),),
    'codex': (('codex', 'codex'),),
    'antigravity': (('antigravity', 'antigravity'),),
    'ante': (('ante', 'ante'),),
    'opencode-openrouter': (('openrouter', 'opencode-openrouter'), ('opencode', 'opencode-openrouter')),
    'opencode-deepseek': (('deepseek', 'opencode-deepseek'), ('opencode', 'opencode-deepseek')),
    'opencode-zen': (('zen', 'opencode-zen'), ('opencode', 'opencode-zen')),
    'deepseek-harness': (('deepseek', 'deepseek-harness'),),
    'librefang': (('librefang', 'librefang'), ('claude', 'claude')),
    'kc-harness': (('harness', 'kc-harness'),),
}

# Ante and LibreFang read whichever provider key is in the environment. When
# the error names the provider that refused, the fix is that key in Settings.
_NAMED_PROVIDER = re.compile(
    r"Provider '([\w.-]+)' needs setup|Reconnect to ([\w .-]+?)\?|\b([\w.-]+)=auth_failed\b")
_PROVIDER_KEY_VARS = {
    'openrouter': 'OPENROUTER_API_KEY',
    'deepseek': 'DEEPSEEK_API_KEY',
    'anthropic': 'ANTHROPIC_API_KEY',
    'gemini': 'GEMINI_API_KEY',
}


def _named_key_var(text):
    """The Settings key for the provider `text` says refused, if it names one."""
    for m in _NAMED_PROVIDER.finditer(text or ''):
        name = next(g for g in m.groups() if g).strip().lower()
        if name in _PROVIDER_KEY_VARS:
            return _PROVIDER_KEY_VARS[name]
    return None


def is_auth_failure(text):
    """The generic vocabulary alone (kept for callers that only need yes/no
    on a CLI's own error channel)."""
    return isinstance(text, str) and bool(GENERIC_AUTH_FAILURE.search(text))


def _generic_reason(text):
    low = text.lower()
    if 'credit' in low or 'balance' in low:
        return NO_CREDITS
    if re.search(r'expired|revoked|time limit|cannot be renewed|could not be refreshed', low):
        return EXPIRED
    if re.search(r'missing|not (?:logged|signed) in|no (?:api|cred)|required|please|not (?:set|found|configured)', low):
        return SIGNED_OUT
    return INVALID_KEY


#: A line holding only a TUI's frame: LibreFang pads its chat box with empty
#: bordered rows, which would otherwise push the error out of the tail.
_FRAME_ONLY = re.compile(r'^[\s│┃║|╭╮╰╯─━═]*$')


def pane_tail(screen, lines=PANE_TAIL_LINES):
    """The last `lines` lines of a terminal screen that hold any text."""
    kept = [ln for ln in (screen or '').splitlines() if not _FRAME_ONLY.match(ln)]
    return '\n'.join(kept[-lines:])


def payload(runtime_id, reason, text='', login_screen=False):
    """The masked, render-ready description of one auth failure. `text` is
    read only to name the provider for Ante/LibreFang; none of it is kept.
    `login_screen`: the CLI sits on a sign-in menu or prompt, so typing into
    it would pick an option; Continue is not offered (#1142 review)."""
    rt = runtimes.RUNTIMES.get(runtime_id) or {}
    fix = dict(rt.get('auth_fix') or {})
    out = {
        'provider': runtime_id,
        'label': fix.pop('label', None) or rt.get('label') or runtime_id,
        'reason': reason if reason in REASONS else SIGNED_OUT,
        'help': rt.get('auth_help') or '',
    }
    if fix.pop('infer_key', False) and not fix.get('key_var'):
        named = _named_key_var(text)
        if named:
            fix['key_var'] = named
    if fix.pop('admin', False):
        out['fixable_in'] = 'admin'
    elif fix.get('connect') or fix.get('key_var'):
        out['fixable_in'] = 'settings'
    else:
        out['fixable_in'] = 'terminal'
    for k in ('connect', 'key_var', 'command'):
        if fix.get(k):
            out[k] = fix[k]
    if login_screen:
        out['login_screen'] = True
    return out


def classify(runtime_id, text, source='error'):
    """`payload` for `text` if it is `runtime_id`'s provider refusing the run
    for want of a working credential, else None.

    `source` is 'error' (the CLI's own error output) or 'pane' (a terminal
    screen, which also holds tool output; see the module docstring).
    """
    if not isinstance(text, str) or not text.strip():
        return None
    runtime_id = runtime_id or 'claude'
    pane = source == 'pane'
    if pane:
        text = pane_tail(text)
    families = FAMILIES.get(runtime_id) or tuple(
        (fam, runtime_id) for fam in SIGNATURES)
    for family, provider in families:
        for pattern, reason, pane_safe, login_screen in SIGNATURES.get(family, ()):
            if pane and not pane_safe:
                continue
            m = pattern.search(text)
            if m:
                return payload(provider, reason or _generic_reason(m.group(0)), text, login_screen)
    if not pane and GENERIC_AUTH_FAILURE.search(text):
        return payload(runtime_id, _generic_reason(text), text)
    return None


# ── Builds and sub-agents ────────────────────────────────────────────────────
#: Bytes read from the end of a finished Build's output.log.
OUTPUT_TAIL_BYTES = 16384
_ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]')


def output_tail(task_dir, nbytes=OUTPUT_TAIL_BYTES):
    """The end of a Build's output.log (the raw pane stream), ANSI stripped.
    '' when there is none. A finished Build has no screen left to read."""
    try:
        with open(os.path.join(task_dir, 'output.log'), 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - nbytes))
            raw = f.read().decode('utf-8', errors='replace')
    except OSError:
        return ''
    return _ANSI.sub('', raw).replace('\r', '\n')


#: The statuses in which a Build's `auth_required` still means something:
#: waiting on the sign-in, or ended by the refusal (where the detail page
#: still offers the sign-in and a new Build). Anywhere else (completed,
#: killed, parked, terminated) it is history, and no list, badge, toast or
#: sub-agent status may report it.
AUTH_STATUSES = frozenset(('waiting-for-input', 'error'))


def current(meta):
    """`meta`'s auth_required if its status still makes it current, else None."""
    if not isinstance(meta, dict) or meta.get('status') not in AUTH_STATUSES:
        return None
    return meta.get('auth_required') or None


def for_build(meta, screen, at):
    """The `auth_required` record for a Build whose screen ends on its own
    provider refusing it, else None. Plain terminal sessions run no agent."""
    if meta.get('kind') == 'terminal':
        return None
    got = classify(meta.get('assistant') or 'claude', screen, source='pane')
    return dict(got, at=at) if got else None
