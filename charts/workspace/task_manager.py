"""ClaudeTaskManager: the Build lifecycle, moved out of server.py.

A Build is an agent CLI running in its own tmux session, with its state in
`<TASKS_DIR>/<id>/task.json`. This module owns creating, launching, watching,
messaging, stopping and reporting on those sessions, plus the helpers only it
uses (the tmux screen-prompt parser, the busy-task cap, the model lists).

It was cut out of server.py unchanged. server.py re-exports every name the
rest of the backend reaches for (`server.ClaudeTaskManager`,
`server.strip_ansi`, ...), so `handlers.server.ClaudeTaskManager` and the tests
see the same objects as before.

## Names that still live in server.py

ClaudeTaskManager calls managers and reads settings that have not left
server.py yet. It must not `import server` for them: that is a cycle, and in
the pod the backend runs as `python3 server.py` (`__main__`), so an `import
server` would execute a second copy of the file (see handlers/__init__.py).
Instead server.py calls `bind()` below once all of them exist, just before its
`__main__` block. Until then each is a placeholder (None or False). When one of
them moves into a module of its own, import it from there and drop it from
`_FROM_SERVER`.

`bind()` copies values, so a test that changes one of these must change it on
this module (`task_manager.ALLOW_INTERNAL_HOOKS = True`), not on server.
"""
from observability_logging import legacy_log
from observability_metrics import ProcessCounters
import subprocess
import os
import sys
import json
import time
import re
import hmac
import hashlib
import secrets
import shutil
import threading
import uuid
import urllib.parse
import urllib.request
import urllib.error
import socket
import fcntl

import approval_auth
import poll_cache
import runtimes
import safe_http
import task_continue
import task_status
import provider_auth
try:
    import spend_caps as _spend_caps
except ImportError:
    _spend_caps = None
from devcontainer_manager import DevcontainerManager

try:
    import worktree_conflicts
    _WORKTREE_CONFLICTS_AVAILABLE = True
except ImportError:      # pragma: no cover - module always ships beside task_manager.py
    worktree_conflicts = None
    _WORKTREE_CONFLICTS_AVAILABLE = False

try:
    import task_interventions as ti
    _INTERVENTIONS_AVAILABLE = True
except ImportError:      # pragma: no cover - module always ships beside task_manager.py
    ti = None
    _INTERVENTIONS_AVAILABLE = False


#: What server.py hands over in bind(): sibling managers, settings it reads
#: from the environment, and the results of its guarded imports.
_FROM_SERVER = (
    # managers
    'EventBroker', 'FeedManager', 'ProjectsManager',
    'PrometheusMetricsCollector', 'ProviderKeysManager',
    'SubscriptionStatusManager', 'UserPreferencesManager', 'WorktreeManager',
    # helpers and settings
    'chat_owner_of_task', 'ALLOW_INTERNAL_HOOKS', 'WORKSPACE_DEFAULT_ASSISTANT',
    '_hook_public_ip',
    # guarded imports
    'MemoryManager', '_MEMORY_AVAILABLE', 'memory_stale_refs',
    'hv_claude_project_dir', 'hv_locate_session_log', '_HYPERVISOR_AVAILABLE',
    'tu', '_TOKEN_USAGE_AVAILABLE', 'cg', '_CONTEXT_GAUGE_AVAILABLE',
    'tt', '_TOOL_TRACE_AVAILABLE', 'to', '_TASK_OUTCOME_AVAILABLE', 'cr',
    'devcontainer', '_DEVCONTAINER_AVAILABLE', 'worktrees',
)

EventBroker = FeedManager = ProjectsManager = None
PrometheusMetricsCollector = ProviderKeysManager = None
SubscriptionStatusManager = UserPreferencesManager = WorktreeManager = None
chat_owner_of_task = _hook_public_ip = WORKSPACE_DEFAULT_ASSISTANT = None
ALLOW_INTERNAL_HOOKS = False
MemoryManager = memory_stale_refs = None
hv_claude_project_dir = hv_locate_session_log = None
tu = cg = tt = to = cr = devcontainer = worktrees = None
_MEMORY_AVAILABLE = _HYPERVISOR_AVAILABLE = _TOKEN_USAGE_AVAILABLE = False
_CONTEXT_GAUGE_AVAILABLE = _TOOL_TRACE_AVAILABLE = False
_TASK_OUTCOME_AVAILABLE = _DEVCONTAINER_AVAILABLE = False
_server = None


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    g = globals()
    g['_server'] = module
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


# OpenCode Zen (issue #395) — the free coding models on OpenCode's hosted Zen
# gateway; and the DeepSeek Harness model ids (#639). Both now live in the
# runtime catalog (runtimes.py, #604) because the orchestrator needs the same
# defaults and used to carry hand-copied literals with "keep in sync with
# server.py" comments above them. Aliased here so this module's existing
# readers are unchanged.
_OPENCODE_ZEN_FREE_MODELS = runtimes.OPENCODE_ZEN_FREE_MODELS
_OPENCODE_ZEN_DEFAULT_MODEL = runtimes.OPENCODE_ZEN_DEFAULT_MODEL
_DSH_MODELS = runtimes.DSH_MODELS
_DSH_DEFAULT_MODEL = runtimes.DSH_DEFAULT_MODEL
_CODEX_MODELS = runtimes.CODEX_MODELS
_OPENROUTER_MODELS = runtimes.OPENROUTER_MODELS
_OPENROUTER_DEFAULT_MODEL = runtimes.OPENROUTER_DEFAULT_MODEL


# Defensive cap on the (unused) hook response body we read, so a hostile
# endpoint can't stream us unbounded data at delivery time.
HOOK_MAX_RESPONSE_BYTES = int(os.environ.get('KC_HOOK_MAX_RESPONSE_BYTES', str(64 * 1024)))


# Strip ANSI escape sequences (CSI, OSC, single-char) from terminal output
# captured via `tmux pipe-pane`, so the dashboard chat view stays readable.
_ANSI_RE = re.compile(
    r'\x1b\[[0-9;?]*[ -/]*[@-~]'   # CSI
    r'|\x1b\][^\x07]*\x07'          # OSC ... BEL
    r'|\x1b[NOPYZ\\^_=>78<]'        # single-char escapes
)


def strip_ansi(text):
    return _ANSI_RE.sub('', text)


# --- Interactive-prompt screen parser (issue #204) ------------------------
# When a Claude Code task pauses on an in-terminal prompt — the numbered
# permission menu or a free-form yes/no question — we parse the captured tmux
# pane into a structured description the dashboard renders as tappable
# quick-reply buttons (one tap to approve, instead of typing into the raw ttyd
# iframe — the highest-value mobile win). The parser is deliberately server-side
# so web AND the native mobile app both benefit from one implementation.
#
# Parsing a TUI is brittle, so we anchor on Claude Code's real layout and fail
# safe: anything unrecognized returns None, and the plain composer stays fully
# in control. See parse_screen_prompt for the two recognized shapes.

# A numbered option line, e.g. "❯ 1. Yes" or "2. Yes, and don't ask again".
# The leading ❯ is Claude Code's selection caret (only the highlighted option
# carries it); we accept a plain '>' as a fallback for terminals that render it
# that way. The trailing "N. " requires a dot AND a space so version strings
# like "1.2.3" never match.
_PROMPT_OPTION_RE = re.compile(r'^(?:(❯|>)\s*)?(\d+)\.\s+(.+)$')

# A free-form yes/no marker: (y/n), [y/n], (yes/no), with tolerant spacing.
_YESNO_RE = re.compile(
    r'[\(\[]\s*y(?:es)?\s*/\s*n(?:o)?\s*[\)\]]', re.IGNORECASE)

# A line made up solely of box-drawing / rule characters (the borders tmux
# captures around Claude's prompt box). Treated as blank for question lookup.
_BOX_ONLY_RE = re.compile(r'^[\s─-╿|]+$')


def _normalize_prompt_line(line):
    """Strip trailing whitespace and the vertical box borders tmux captures so a
    bordered TUI line like '│ ❯ 1. Yes           │' becomes '❯ 1. Yes'. Lines
    that are only box-drawing rules collapse to '' so they're skipped."""
    s = line.strip().strip('│┃|').strip()
    if not s or _BOX_ONLY_RE.match(s):
        return ''
    return s


def parse_screen_prompt(text):
    """Parse the most-recent Claude Code TUI screen for an interactive prompt the
    user must answer, returning a structured description the dashboard renders as
    buttons — or None when no known prompt is on screen.

    Two shapes are recognized:

      1. A numbered choice block (the permission prompt):
             Do you want to proceed?
             ❯ 1. Yes
               2. Yes, and don't ask again
               3. No, and tell Claude what to do differently
         → {'kind': 'choice', 'question': 'Do you want to proceed?',
            'options': [{'index': 1, 'label': 'Yes'}, ...]}

      2. A free-form yes/no question carrying a (y/n) marker:
             Continue? (y/n)
         → {'kind': 'yesno', 'question': 'Continue?',
            'options': [{'index': 'y', 'label': 'Yes'},
                        {'index': 'n', 'label': 'No'}]}

    We only trust a numbered block that (a) starts at 1 and runs sequentially,
    (b) has >= 2 options, and (c) shows the ❯ selection caret — the caret is the
    anchor that distinguishes a live permission menu from an ordinary numbered
    list Claude may have printed in prose. Blocks are scanned bottom-up so the
    live prompt (always at the foot of the screen) wins.
    """
    if not text:
        return None

    norm = [_normalize_prompt_line(l) for l in text.splitlines()]

    # --- 1. Numbered choice block ---------------------------------------
    # Map each option line to (index, label, has_caret).
    opt_lines = {}
    for i, s in enumerate(norm):
        m = _PROMPT_OPTION_RE.match(s)
        if m:
            opt_lines[i] = (int(m.group(2)), m.group(3).strip(), m.group(1) is not None)

    # Group consecutive option-line indices into blocks.
    blocks = []
    cur = []
    prev = None
    for i in sorted(opt_lines):
        if prev is not None and i != prev + 1:
            blocks.append(cur)
            cur = []
        cur.append(i)
        prev = i
    if cur:
        blocks.append(cur)

    # Prefer the bottom-most valid block (the live prompt).
    for block in reversed(blocks):
        opts = [opt_lines[i] for i in block]
        indices = [o[0] for o in opts]
        has_caret = any(o[2] for o in opts)
        if len(opts) >= 2 and has_caret and indices == list(range(1, len(opts) + 1)):
            # Question = nearest non-blank normalized line above the block.
            question = None
            for j in range(block[0] - 1, -1, -1):
                if norm[j]:
                    question = norm[j]
                    break
            return {
                'kind': 'choice',
                'question': question,
                'options': [{'index': o[0], 'label': o[1]} for o in opts],
            }

    # --- 2. Free-form yes/no --------------------------------------------
    for i in range(len(norm) - 1, -1, -1):
        s = norm[i]
        if s and _YESNO_RE.search(s):
            q = _YESNO_RE.sub('', s).strip().rstrip('?').strip()
            question = f'{q}?' if q else None
            if not question:
                for j in range(i - 1, -1, -1):
                    if norm[j]:
                        question = norm[j]
                        break
            return {
                'kind': 'yesno',
                'question': question,
                'options': [
                    {'index': 'y', 'label': 'Yes'},
                    {'index': 'n', 'label': 'No'},
                ],
            }

    return None


# How long a task's rendered tmux screen must stay unchanged before we treat
# it as waiting-for-input. While an agent works it streams output / animates a
# spinner+timer, so the screen keeps changing; a static screen means it has
# finished its turn (or hit a prompt) and is awaiting the human. This replaced
# a regex scraper that never worked against the agents' full-screen TUIs.
# Env-overridable for tuning.
try:
    IDLE_WAITING_SECONDS = float(os.environ.get('KC_IDLE_WAITING_SECONDS', '90'))
except ValueError:
    IDLE_WAITING_SECONDS = 90.0


def _shell_quote(s):
    """Quote a string for safe use in a shell command."""
    import shlex
    return shlex.quote(s)


_UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-'
                      r'[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')


def _valid_uuid(s):
    """True for a canonical 8-4-4-4-12 uuid string (#574).

    Gate for anything derived from a task's `session_id`: it becomes a
    `--session-id` CLI argument and a transcript filename, and Claude Code
    refuses to launch on a malformed one — so a legacy or hand-edited task.json
    must degrade to "no session id", never to a dead Build or a path escape."""
    return bool(isinstance(s, str) and _UUID_RE.match(s.strip()))


def _dedup_keep_order(items):
    """Drop duplicates and empties, preserving first-seen order. Used to build
    model lists where a configured default is prepended to a curated set and may
    already appear in it (#308)."""
    seen = set()
    out = []
    for it in items:
        it = (it or '').strip()
        if it and it not in seen:
            seen.add(it)
            out.append(it)
    return out


def _resolve_claude_config_path(env=None):
    """`$KC_CLAUDE_CONFIG_PATH`, or `~/.claude.json` when unset/blank (#762).

    Same blank-means-default contract as `$KC_FEED_DIR`: every test that
    launches a Build pre-answers Claude Code's dialogs in this file, and the
    auto-mode answer is global, so a test run must not reach the developer's
    real config. Leave it unset in every deployment."""
    src = os.environ if env is None else env
    return ((src.get('KC_CLAUDE_CONFIG_PATH') or '').strip()
            or os.path.expanduser('~/.claude.json'))


#: The busy-task ceiling's memory-derived default (#928). Memory kept back for
#: everything that is not a Build -- the dashboard, VS Code, the browser, the
#: MCP servers -- then one busy Build per KC_TASK_MEMORY_MB (about what an agent
#: session holds), clamped to a floor and a ceiling.
TASK_MEMORY_RESERVE_MB = 2048
MAX_TASKS_FLOOR, MAX_TASKS_CEILING = 4, 20
#: The default when the memory limit cannot be read, or there is none.
MAX_TASKS_FALLBACK = 15
_CGROUP_LIMIT_FILES = ('/sys/fs/cgroup/memory.max',                    # v2
                       '/sys/fs/cgroup/memory/memory.limit_in_bytes')  # v1


def memory_limit_bytes(paths=_CGROUP_LIMIT_FILES):
    """This container's memory limit, or None when there is none to read.
    cgroup v2 writes `max` for unlimited; v1 a number near 2**63."""
    for path in paths:
        try:
            with open(path) as f:
                raw = f.read().strip()
        except OSError:
            continue
        if raw == 'max':
            return None
        try:
            limit = int(raw)
        except ValueError:
            continue
        return limit if 0 < limit < (1 << 50) else None
    return None


def default_max_tasks(env=None, limit_bytes=None, paths=_CGROUP_LIMIT_FILES):
    """`(cap, source)` for KC_MAX_TASKS.

    An explicit positive KC_MAX_TASKS wins (`env`). Otherwise the cap follows
    the memory limit (`memory`): 8 GiB -> 12 (the old fixed default),
    16 GiB -> 20, 4 GiB -> 4. With no readable limit, MAX_TASKS_FALLBACK
    (`default`).
    """
    env = os.environ if env is None else env
    raw = (env.get('KC_MAX_TASKS') or '').strip()
    if raw:
        try:
            if int(raw) > 0:
                return int(raw), 'env'
        except ValueError:
            pass
    if limit_bytes is None:
        limit_bytes = memory_limit_bytes(paths)
    if not limit_bytes:
        return MAX_TASKS_FALLBACK, 'default'
    try:
        per_task = max(64, int(env.get('KC_TASK_MEMORY_MB') or 512))
    except ValueError:
        per_task = 512
    usable = limit_bytes // (1024 * 1024) - TASK_MEMORY_RESERVE_MB
    return (max(MAX_TASKS_FLOOR, min(MAX_TASKS_CEILING, usable // per_task)),
            'memory')


class ClaudeTaskManager:
    """Manages Claude Code tasks running in tmux sessions"""

    # The workspace home — the PVC — not `$HOME`, which on a pod whose user is
    # `ubuntu` is an ephemeral /home/ubuntu. mcp_dashboard.py resolves the same
    # variable with the same default so the two can never drift apart; they did
    # once, and every board tool 401'd for it (#633). A knob that moved only one
    # of them would just rebuild the same bug, so it moves both or neither.
    WORKSPACE_HOME = os.environ.get('KC_WORKSPACE_HOME', '/home/dev')
    TASKS_DIR = os.path.join(WORKSPACE_HOME, '.claude-tasks')
    TOKEN_FILE = os.path.join(TASKS_DIR, '.api-token')
    # Claude Code's per-user config; we pre-accept folder-trust here so a freshly
    # launched interactive task doesn't block on the trust dialog (see
    # _ensure_claude_trust). Tests redirect it (_resolve_claude_config_path).
    CLAUDE_CONFIG_PATH = _resolve_claude_config_path()

    #: Cached pod-boot identity (#792). See boot_id() below.
    _boot_id = None

    @staticmethod
    def boot_id():
        """Identity of the pod boot this process belongs to, '' if unknowable.

        Stamped into task.json at birth and back-stamped onto any live task
        that predates this process, which is what lets a dead tmux session be
        told apart from a WIPED one: a session can vanish because the agent's
        CLI exited (`completed`), or because the pod restarted and took every
        session with it (`terminated`). Nothing in the task dir distinguishes
        those after the fact — the pod that watched the agent work is gone —
        so the task has to carry the boot that last saw it alive.

        '' means we could not determine a boot identity. Callers must then
        fall back to the old behaviour rather than guess: a FALSE `terminated`
        would make an orchestrator re-run work that actually finished, which
        is the mirror image of the bug this fixes.
        """
        if ClaudeTaskManager._boot_id is None:
            boot = ''
            if _DEVCONTAINER_AVAILABLE:
                try:
                    boot = devcontainer.boot_id() or ''
                except Exception as e:   # pragma: no cover - defensive
                    legacy_log('workspace', f'[tasks] boot_id unavailable: {e}', file=sys.stderr)
            ClaudeTaskManager._boot_id = boot
        return ClaudeTaskManager._boot_id

    @staticmethod
    def ensure_tasks_dir():
        os.makedirs(ClaudeTaskManager.TASKS_DIR, mode=0o700, exist_ok=True)

    @staticmethod
    def get_or_create_token():
        ClaudeTaskManager.ensure_tasks_dir()
        if os.path.exists(ClaudeTaskManager.TOKEN_FILE):
            with open(ClaudeTaskManager.TOKEN_FILE, 'r') as f:
                token = f.read().strip()
                if token:
                    return token
        token = secrets.token_urlsafe(36)
        with open(ClaudeTaskManager.TOKEN_FILE, 'w') as f:
            f.write(token)
        os.chmod(ClaudeTaskManager.TOKEN_FILE, 0o600)
        return token

    @staticmethod
    def verify_token(token):
        if not os.path.exists(ClaudeTaskManager.TOKEN_FILE):
            return False
        with open(ClaudeTaskManager.TOKEN_FILE, 'r') as f:
            stored = f.read().strip()
        return secrets.compare_digest(token, stored)

    @staticmethod
    def token_health():
        """`(ok, reason)` for the bearer token agents will authenticate with.

        Agents reach this API through mcp_dashboard.py, which reads the very
        same file. Checking it once, up front, is what turns N opaque per-item
        failures into one accurate refusal — see the call site in
        `BoardRunsManager.create` and issue #633.
        """
        path = ClaudeTaskManager.TOKEN_FILE
        if not os.path.exists(path):
            return False, f'no API token at {path}'
        try:
            with open(path, 'r') as f:
                if not f.read().strip():
                    return False, f'the API token at {path} is empty'
        except OSError as e:
            return False, f'the API token at {path} is unreadable: {e}'
        return True, ''

    # ── App-proxy sessions (mobile WebView) ──────────────────────────────
    # A native WebView can attach an Authorization header to its FIRST request
    # only — every sub-resource (script/css/XHR/websocket) an embedded app
    # loads goes out headerless and would 401 against the app proxy. The web
    # dashboard doesn't have this problem because oauth2-proxy's session
    # cookie rides on every request. These sessions give the Bearer-token
    # client the same property: one Bearer-authenticated mint request sets a
    # short-lived, HMAC-signed cookie that check_app_proxy_auth() accepts —
    # for /api/apps + /api/app-proxy/* ONLY, never the general API. The HMAC
    # is keyed off the stored Bearer token, so regenerating the token also
    # invalidates every outstanding app session. Stateless: nothing to store
    # or clean up.
    APP_SESSION_TTL_SECONDS = 12 * 3600

    @staticmethod
    def _app_session_sig(expiry_ts):
        """HMAC for an app session, or None when no Bearer token exists yet
        (nothing to key off — mint is Bearer-gated, so this only happens for
        verify, which must then reject)."""
        if not os.path.exists(ClaudeTaskManager.TOKEN_FILE):
            return None
        with open(ClaudeTaskManager.TOKEN_FILE, 'r') as f:
            key = f.read().strip().encode('utf-8')
        if not key:
            return None
        msg = f'app-session:{expiry_ts}'.encode('utf-8')
        return hmac.new(key, msg, hashlib.sha256).hexdigest()

    @staticmethod
    def mint_app_session():
        """-> 'expiry.sig' cookie value, valid for APP_SESSION_TTL_SECONDS."""
        expiry = int(time.time()) + ClaudeTaskManager.APP_SESSION_TTL_SECONDS
        sig = ClaudeTaskManager._app_session_sig(expiry)
        if sig is None:
            # Bearer auth passed, so a token exists unless AUTH_MODE=none —
            # where the proxy is open anyway and the cookie value is inert.
            return f'{expiry}.none'
        return f'{expiry}.{sig}'

    @staticmethod
    def verify_app_session(value):
        try:
            expiry_s, sig = value.split('.', 1)
            expiry = int(expiry_s)
        except (ValueError, AttributeError):
            return False
        if expiry < time.time():
            return False
        expect = ClaudeTaskManager._app_session_sig(expiry)
        return expect is not None and hmac.compare_digest(sig, expect)

    @staticmethod
    def regenerate_token():
        ClaudeTaskManager.ensure_tasks_dir()
        token = secrets.token_urlsafe(36)
        with open(ClaudeTaskManager.TOKEN_FILE, 'w') as f:
            f.write(token)
        os.chmod(ClaudeTaskManager.TOKEN_FILE, 0o600)
        return token

    # ── Assistant selection ──────────────────────────────────────────────
    # Assistant options surfaced in the dashboard dropdown:
    #   1. Claude Code   — always available (anthropic-hosted)
    #   2. Ante CLI      — always available (pre-installed in the image)
    #   3. Antigravity   — `agy` CLI; listed when its binary is present (OAuth login)
    #   4. LibreFang     — agent-OS CLI; opt-in (#754), then binary-gated
    #   5. OpenRouter    — OpenCode CLI proxied through OpenRouter
    #   6. DeepSeek      — OpenCode CLI against DeepSeek's native API
    #   7. Opensource GPU — kc-harness against the configured Ollama endpoint
    # The legacy `opencode-fallback` assistant was retired in favour of
    # kc-harness: same endpoint, narrow tool surface, XML-aware parser, so
    # small local models actually execute tools instead of describing them.
    # Derived from the runtime catalog (runtimes.py, #604) rather than
    # re-listing the ids: this is the dropdown's PRESENTATION view of a runtime
    # (id + label + the two picker markers), and duplicating the id set here is
    # exactly the drift the catalog exists to remove — a runtime could be
    # launchable but unlistable, or listed but unlaunchable. Which of these
    # entries a given workspace actually offers is decided by
    # available_assistants() below, on binary presence; a missing provider key
    # marks the entry not-ready (#702) rather than removing it, so the picker
    # can say what it needs instead of the option silently vanishing.
    #
    # `trainingDisclosure` stays camelCase because it is wire format: the SPA
    # and the mobile app read it off /api/claude/assistants.
    ASSISTANTS = {
        rid: dict(
            {'id': rid, 'label': entry['label']},
            **({'free': True} if entry.get('free') else {}),
            **({'trainingDisclosure': True} if entry.get('training_disclosure')
               else {}),
        )
        for rid, entry in runtimes.RUNTIMES.items()
    }

    @staticmethod
    def _provider_keys():
        """Provider keys as the dropdown should see them: a key the user set in
        Settings counts exactly as much as one baked into the pod env.

        ProviderKeysManager persists self-service keys on the PVC and applies
        them at every CLI spawn, but nothing ever copies them into this
        process's environ. Gating the dropdown on os.environ alone therefore
        hid every self-service entry — the user set a DeepSeek key, the key was
        used correctly the moment a turn ran, but the assistant never appeared
        to be selectable in the first place. A stored key wins over the pod
        env, matching env_overlay's own override semantics.
        """
        merged = {k: v for k, v in os.environ.items()
                  if k in ProviderKeysManager.ALLOWED}
        merged.update(ProviderKeysManager.env_overlay())
        return merged

    @staticmethod
    def available_assistants():
        # Claude is always first-listed and always installed, but it is no
        # longer hard-flagged as the default — the configured workspace default
        # (KC_DEFAULT_ASSISTANT, issue #395) decides which entry carries
        # default=True and sorts to the front. See _apply_default_flag below.
        out = [dict(ClaudeTaskManager.ASSISTANTS['claude'])]
        # Every other entry needs its CLI in the image: the lean `core` image
        # target (#1038) ships Claude Code alone, and an assistant whose binary
        # is absent must drop out of the pickers rather than fail at launch.
        if shutil.which('ante'):
            out.append(dict(ClaudeTaskManager.ASSISTANTS['ante']))
        # Self-service keys (Settings) count the same as pod-env keys here.
        keys = ClaudeTaskManager._provider_keys()

        def _entry(rid, needs, **extra):
            """A listed entry that may be installed-but-unauthenticated (#702).

            `needs` is the provider key that makes it launchable. Present →
            an ordinary ready entry; missing → the same entry carrying
            ready=False and the variable name, so every picker can render
            "· needs API key" and a Settings link instead of the entry silently
            not existing. Only entries that opt in this way can be not-ready:
            everything else defaults to ready=True below."""
            entry = dict(ClaudeTaskManager.ASSISTANTS[rid], **extra)
            if not keys.get(needs):
                entry['ready'] = False
                entry['needs'] = needs
            return entry

        # Antigravity — listed only when its `agy` CLI is actually resolvable
        # (older images predate it; /usr/local/bin/agy is a symlink to a PVC path
        # start.sh seeds). It signs in two ways (#958): a Gemini API key or a
        # Google sign-in, both from Settings. The second is invisible to a key
        # check, so binary presence stays the listing signal and a missing
        # login surfaces as the chat's "Authentication required" notice.
        if shutil.which('agy'):
            out.append(dict(
                ClaudeTaskManager.ASSISTANTS['antigravity'],
                # The account's own default (#958 follow-up): what `agy
                # models` lists, not a hard-coded Neon the plan may lack.
                model=ClaudeTaskManager.available_models('antigravity')[0],
            ))
        # Codex — listed only when its CLI is resolvable (older images predate
        # it). Auth is ChatGPT OAuth (`codex login` once in the pod), so binary
        # presence is the right signal — same as Antigravity. Optional model via
        # KC_CODEX_MODEL (codex picks its own default otherwise).
        if shutil.which('codex'):
            out.append(dict(
                ClaudeTaskManager.ASSISTANTS['codex'],
                model=os.environ.get('KC_CODEX_MODEL', ''),
            ))
        # DeepSeek Harness — listed on BINARY presence, like agy/codex, and
        # marked not-ready when the key is missing (#702). Hiding it was worse
        # than useless: the entry simply vanished with nothing on the page
        # saying why, so a workspace that had `dsh` installed looked like the
        # install had failed, and there was no way to discover that a key was
        # all it wanted. `ready: False` + `needs` keeps the honest half of the
        # old gate — nothing may LAUNCH it without a key (see
        # assistant_needs, resolve_assistant and the two create handlers) —
        # while letting the picker say so out loud. An older image without the
        # binary still doesn't list it; nothing else is affected.
        if shutil.which('dsh'):
            out.append(_entry(
                'deepseek-harness', 'DEEPSEEK_API_KEY',
                model=os.environ.get('KC_DSH_MODEL', _DSH_DEFAULT_MODEL),
            ))
        # LibreFang — OPT-IN (#754), and then listed only when its CLI is
        # actually resolvable (older images predate it, and
        # /usr/local/bin/librefang is a symlink to a PVC path start.sh seeds),
        # so the dropdown never advertises a dead option. The chart value
        # (assistant.librefang.enabled → KC_LIBREFANG_ENABLED) is the same one
        # that makes start.sh seed its home and start its kernel daemon: a
        # workspace that didn't opt in has neither, so the honest answer is
        # that the assistant isn't here — not a not-ready entry (#702) waiting
        # on a key it would still not be able to use.
        if runtimes.is_enabled('librefang') and shutil.which('librefang'):
            out.append(dict(ClaudeTaskManager.ASSISTANTS['librefang']))
        has_opencode = shutil.which('opencode') is not None
        # All three OpenCode-backed providers follow the same #702 rule: listed
        # whenever the `opencode` binary is installed, and marked `ready=False`
        # with `needs` until their API key is saved in Settings or pod env, so
        # no provider silently disappears from the picker.
        if has_opencode:
            out.append(_entry(
                'opencode-openrouter', 'OPENROUTER_API_KEY',
                model=os.environ.get('KC_OPENROUTER_MODEL', _OPENROUTER_DEFAULT_MODEL),
            ))
        if has_opencode:
            out.append(_entry(
                'opencode-deepseek', 'DEEPSEEK_API_KEY',
                model=os.environ.get('KC_DEEPSEEK_MODEL', 'deepseek-chat'),
            ))
        if has_opencode:
            out.append(_entry(
                'opencode-zen', 'OPENCODE_API_KEY',
                model=os.environ.get('KC_OPENCODE_ZEN_MODEL', _OPENCODE_ZEN_DEFAULT_MODEL),
            ))
        if os.environ.get('KC_FALLBACK_BASE_URL'):
            out.append(dict(
                ClaudeTaskManager.ASSISTANTS['kc-harness'],
                model=os.environ.get('KC_HARNESS_MODEL')
                      or os.environ.get('KC_FALLBACK_MODEL', 'qwen3:32b-q4_K_M'),
            ))
        # Selectable models for the Hypervisor's in-chat model switcher (#308).
        # Only assistants whose adapter honours a per-thread `model` populate a
        # non-empty list; the frontend shows the switcher only then. First entry
        # is the default.
        for a in out:
            # Wire shape is uniform (#702): every entry carries `ready`, so a
            # client can test the field rather than "absent means ready".
            a.setdefault('ready', True)
            a['models'] = ClaudeTaskManager.available_models(a['id'])
            # Reasoning-effort axis (#362): the 5-stop list (empty → SPA hides
            # the selector), the assistant's default, and its native ceiling so
            # the UI can show an honest "runs <cap>" hint when a pick is clamped.
            a['efforts'] = ClaudeTaskManager.available_efforts(a['id'])
            a['effort'] = ClaudeTaskManager.default_effort(a['id'])
            a['effortCap'] = ClaudeTaskManager.effort_cap(a['id'])
        return ClaudeTaskManager._apply_default_flag(out)

    @staticmethod
    def _apply_default_flag(assistants):
        """Flag the configured workspace default (KC_DEFAULT_ASSISTANT, #395)
        with default=True and sort it to the front; every other entry gets
        default=False. When the configured default isn't in the enabled set
        (e.g. opencode-zen selected but no OPENCODE_API_KEY provisioned) we log
        loudly and fall back to claude instead of silently mis-defaulting."""
        # Only a LAUNCHABLE entry may be the default (#702): a not-ready one is
        # listed for discovery, but flagging it default would seed every picker
        # — and every client that trusts `default` — with an agent that cannot
        # run a turn.
        ids = {a['id'] for a in assistants if a.get('ready', True)}
        # The user's own pick (#958) wins over the operator's starting point;
        # a pick that is not launchable right now falls back to it.
        target = UserPreferencesManager.default_assistant()
        if target not in ids:
            target = WORKSPACE_DEFAULT_ASSISTANT
        if target not in ids:
            if target != 'claude':
                legacy_log('workspace',
                    f'[assistant] configured default {target!r} is not enabled '
                    f'(available: {sorted(ids)}); falling back to claude. '
                    'Check the assistant.default value and that its API key / '
                    'shared secret is provisioned.',
                    file=sys.stderr)
            target = 'claude'
        for a in assistants:
            a['default'] = (a['id'] == target)
        # Stable sort: the flagged default first, everything else keeps order.
        assistants.sort(key=lambda a: 0 if a['default'] else 1)
        return assistants

    # Models the in-chat switcher offers per assistant (issue #308). An assistant
    # appears here only when its adapter threads a per-thread `--model`:
    # claude (aliases; `default` means "let the CLI pick" → the adapter omits
    # --model), and the two opencode providers (native model ids; the adapter
    # keeps the opencode provider prefix and swaps the model). Every list is
    # overridable per assistant via a comma-separated env var (below), so an
    # operator can curate exactly what their deployment offers. Codex/Antigravity
    # honour ctx['model'] too but ship no default list — their ids move fast, so
    # they only get a switcher when the operator sets the env var.
    #
    # Fable 5.2 (#361) rides as the full model id and sits last so it can never
    # become the fallback default (resolve_model falls back to the first entry):
    # it's priced above Opus tier and behaves differently at the API (always-on
    # adaptive thinking), so it must stay an explicit per-thread opt-in. Those
    # API differences are handled inside the Claude Code CLI itself; this layer
    # only passes `--model claude-fable-5-2` through.
    _CLAUDE_MODELS = ('default', 'opus', 'sonnet', 'haiku', 'claude-fable-5-2')

    # assistant id → env var that (when set) fully replaces its model list.
    _MODEL_LIST_ENV = {
        'claude': 'KC_CLAUDE_MODELS',
        'opencode-openrouter': 'KC_OPENROUTER_MODELS',
        'opencode-deepseek': 'KC_DEEPSEEK_MODELS',
        'opencode-zen': 'KC_OPENCODE_ZEN_MODELS',
        'codex': 'KC_CODEX_MODELS',
        'antigravity': 'KC_ANTIGRAVITY_MODELS',
        'deepseek-harness': 'KC_DSH_MODELS',
    }

    @staticmethod
    def _builtin_models(assistant_id):
        """The default model list for an assistant, before any env override.
        Free/cheap options are surfaced but the assistant's existing configured
        default stays first so behaviour doesn't silently change (#308)."""
        if assistant_id == 'claude':
            return list(ClaudeTaskManager._CLAUDE_MODELS)
        if assistant_id == 'opencode-openrouter':
            # First = the workspace's configured default; then current flagship
            # Anthropic, DeepSeek, OpenAI, and free OpenRouter coding models.
            # The opencode adapter prepends `openrouter/`.
            default = os.environ.get('KC_OPENROUTER_MODEL', _OPENROUTER_DEFAULT_MODEL)
            return _dedup_keep_order([default, *_OPENROUTER_MODELS])
        if assistant_id == 'opencode-deepseek':
            # Native DeepSeek API ids (`deepseek-flash` maps to DeepSeek-V4.1-Flash);
            # the opencode adapter prepends `deepseek/`.
            default = os.environ.get('KC_DEEPSEEK_MODEL', 'deepseek-chat')
            return _dedup_keep_order(
                [default, 'deepseek-flash', 'deepseek-chat', 'deepseek-reasoner'])
        if assistant_id == 'codex':
            # Codex GPT-6 lineup with `default` sentinel first so the CLI picks
            # its own account default unless the user or KC_CODEX_MODEL chooses.
            pinned = (os.environ.get('KC_CODEX_MODEL') or '').strip()
            return _dedup_keep_order(
                ([pinned] if pinned else []) + list(_CODEX_MODELS))
        if assistant_id == 'opencode-zen':
            # Zen's free model ids; the opencode adapter prepends `opencode-zen/`.
            # Configured default first (unchanged behaviour), then the rest of
            # the free catalogue so they're one tap away in the switcher.
            default = os.environ.get('KC_OPENCODE_ZEN_MODEL', _OPENCODE_ZEN_DEFAULT_MODEL)
            return _dedup_keep_order([default, *_OPENCODE_ZEN_FREE_MODELS])
        if assistant_id == 'deepseek-harness':
            # The harness's own ids, read off a live `session/new`'s advertised
            # model option. The bridge resolves a bare id here against that
            # option, so this layer never handles the encoded
            # ["provider","model"] pair form. The experimental vision model the
            # harness also offers is left out of the default list — an operator
            # who wants it sets KC_DSH_MODELS.
            default = os.environ.get('KC_DSH_MODEL', _DSH_DEFAULT_MODEL)
            return _dedup_keep_order([default, *_DSH_MODELS])
        if assistant_id == 'antigravity':
            # agy's own ids without the effort suffix (#958): effort is its own
            # selector, sent as `--effort`. The models the signed-in account
            # lists (`agy models`, cached), Neon first when offered, unless the
            # operator pinned a default with KC_ANTIGRAVITY_MODEL; the static
            # catalog only when agy cannot be asked.
            return runtimes.agy_model_choices(
                os.environ.get('KC_ANTIGRAVITY_MODEL', ''))
        return []

    @staticmethod
    def available_models(assistant_id):
        """Selectable model ids for `assistant_id`, default first. Empty when the
        assistant has no in-chat model choice (the switcher stays hidden). An env
        override (see _MODEL_LIST_ENV) fully replaces the built-in list."""
        env_key = ClaudeTaskManager._MODEL_LIST_ENV.get(assistant_id)
        if env_key:
            override = (os.environ.get(env_key) or '').strip()
            if override:
                return [m.strip() for m in override.split(',') if m.strip()]
        return ClaudeTaskManager._builtin_models(assistant_id)

    @staticmethod
    def resolve_model(assistant, requested):
        """Validate a requested model against the assistant's allow-list; fall
        back to the assistant's default (first entry). Returns '' when the
        assistant offers no model choice — the dashboard hides the switcher, but
        webhooks/CLI callers are free-form so we defend the boundary."""
        models = ClaudeTaskManager.available_models(assistant)
        if not models:
            return ''
        if requested and requested in models:
            return requested
        return models[0]

    # ── Reasoning effort (#362) ──────────────────────────────────────────────
    # A single canonical 5-stop axis surfaced identically for every assistant
    # (stable labels), mapped per-assistant to each CLI's native knob. The
    # concept replaces the deprecated raw thinking-token budget: current models
    # expose `effort`, not a fixed token count.
    _EFFORT_LEVELS = ('low', 'medium', 'high', 'xhigh', 'max')
    _DEFAULT_EFFORT = 'high'

    # assistant id → its native effort support, expressed as the TOP canonical
    # level the assistant actually honours (its native set is [low..cap]). A pick
    # above the cap clamps DOWN to it (resolve_native_effort). Assistants absent
    # here have no usable per-thread effort knob and the selector stays hidden:
    #   * opencode-*  — reasoningEffort is opencode.json-only (one shared file,
    #                   racy per-turn) AND a silent no-op for Anthropic models
    #                   over OpenRouter; no clean per-invocation override exists.
    #   * ante        — no documented effort/reasoning surface (~/.ante/settings.json
    #                   only carries mcp_servers).
    #   * librefang / antigravity — no effort concept.
    # Claude Code + Codex top out at native `xhigh` (raw APIs go to `max`, but the
    # CLIs cap at xhigh), so `max` clamps to `xhigh`. kc-harness talks an
    # OpenAI-compatible endpoint whose `reasoning_effort` tops at `high`, so both
    # `xhigh` and `max` clamp to `high`.
    _EFFORT_CAP = {
        'claude': 'xhigh',
        'codex': 'xhigh',
        'kc-harness': 'high',
        # DeepSeek Harness exposes off/low/high/max as a session config option,
        # so `max` is genuinely reachable and nothing clamps. Its four stops
        # don't line up 1:1 with the canonical five — _DSH_EFFORT_VOCAB below
        # owns that translation.
        'deepseek-harness': 'max',
        # Antigravity (#958): agy's `--effort` takes low..xhigh on Gemini 4
        # Neon/Hydrogen and low..high on Carbon/Flash, and REJECTS a level the
        # model lacks. The assistant ceiling is xhigh; the per-model clamp is
        # runtimes.antigravity_effort, applied wherever the flag is built.
        'antigravity': 'xhigh',
    }

    # Canonical level → the DeepSeek Harness's own word for it. `high` is the
    # harness's DEFAULT and its documented "balance for most tasks", so the
    # canonical default maps 1:1 and canonical `medium` rounds UP to it rather
    # than down to `low` — understating effort is the more surprising failure.
    # `off` is never selected: a user who picks a level wants reasoning.
    # NB: MUST mirror hypervisor_session.DeepseekHarnessAdapter._EFFORT_NATIVE,
    # which delivers the same knob on the Hypervisor path — a unit test asserts
    # the two stay in lockstep, exactly as _EFFORT_CAP does.
    _DSH_EFFORT_VOCAB = {'low': 'low', 'medium': 'high', 'high': 'high',
                         'xhigh': 'max', 'max': 'max'}

    # assistant id → env var overriding its DEFAULT effort (helm
    # assistant.<name>.effort → KC_*_EFFORT), mirroring _MODEL_LIST_ENV/KC_*_MODEL.
    _EFFORT_DEFAULT_ENV = {
        'claude': 'KC_CLAUDE_EFFORT',
        'codex': 'KC_CODEX_EFFORT',
        'kc-harness': 'KC_HARNESS_EFFORT',
        'deepseek-harness': 'KC_DSH_EFFORT',
        'antigravity': 'KC_ANTIGRAVITY_EFFORT',
    }

    # A runtime whose own default effort is not `high`. Gemini 4 Neon's default
    # is Medium (agy docs), so a fresh Antigravity thread starts there.
    _EFFORT_DEFAULT_BUILTIN = {'antigravity': 'medium'}

    @staticmethod
    def _effort_supported(assistant):
        return assistant in ClaudeTaskManager._EFFORT_CAP

    @staticmethod
    def effort_cap(assistant):
        """Highest canonical level this assistant honours natively ('' when it
        has no effort knob). Drives the SPA's 'runs <cap>' hint when a pick is
        clamped."""
        return ClaudeTaskManager._EFFORT_CAP.get(assistant, '')

    @staticmethod
    def available_efforts(assistant):
        """Canonical levels to show for `assistant` — always the full 5-stop axis
        (stable labels) when the assistant has ANY effort knob, else [] so the
        SPA hides the selector (same pattern as assistants with no model list)."""
        if not ClaudeTaskManager._effort_supported(assistant):
            return []
        return list(ClaudeTaskManager._EFFORT_LEVELS)

    @staticmethod
    def default_effort(assistant):
        """The assistant's default canonical effort: an operator override
        (KC_*_EFFORT, validated) else `high`. '' when the assistant has no knob."""
        if not ClaudeTaskManager._effort_supported(assistant):
            return ''
        env_key = ClaudeTaskManager._EFFORT_DEFAULT_ENV.get(assistant)
        override = (os.environ.get(env_key) or '').strip().lower() if env_key else ''
        if override in ClaudeTaskManager._EFFORT_LEVELS:
            return override
        return ClaudeTaskManager._EFFORT_DEFAULT_BUILTIN.get(
            assistant, ClaudeTaskManager._DEFAULT_EFFORT)

    @staticmethod
    def resolve_effort(assistant, requested):
        """Validate a requested CANONICAL effort against the 5-stop axis; fall
        back to the assistant's default. Returns '' when the assistant has no
        effort knob (selector hidden; webhooks/CLI callers are free-form so we
        defend the boundary). Note this returns the canonical level as picked —
        clamping to the assistant's native ceiling happens at injection time in
        resolve_native_effort so the UI can still show the honest effective level."""
        if not ClaudeTaskManager._effort_supported(assistant):
            return ''
        req = (requested or '').strip().lower()
        if req in ClaudeTaskManager._EFFORT_LEVELS:
            return req
        return ClaudeTaskManager.default_effort(assistant)

    @staticmethod
    def resolve_native_effort(assistant, requested):
        """The concrete level to hand the assistant's CLI: the resolved canonical
        pick, clamped DOWN to the assistant's native ceiling (_EFFORT_CAP). E.g.
        `max`→`xhigh` for claude/codex, `xhigh`/`max`→`high` for kc-harness.
        Returns '' when the assistant has no effort knob (nothing injected)."""
        level = ClaudeTaskManager.resolve_effort(assistant, requested)
        if not level:
            return ''
        cap = ClaudeTaskManager._EFFORT_CAP.get(assistant, '')
        levels = ClaudeTaskManager._EFFORT_LEVELS
        if cap and levels.index(level) > levels.index(cap):
            return cap
        return level

    # assistant id → how a NON-Hypervisor launch (a Build tab / dispatched task,
    # which runs the CLI under tmux rather than through an adapter) hands over
    # the effort: an env var, or a `-c key=value` argv pair. A Hypervisor thread
    # doesn't come through here — its adapter injects the same knob itself (see
    # hypervisor_session's native_effort call sites) because it builds its own
    # argv/env per turn. Keys MUST match _EFFORT_CAP; a unit test asserts it, so
    # adding an assistant to one table without the other fails loudly.
    _EFFORT_DELIVERY = {
        'claude': {'env': 'CLAUDE_CODE_EFFORT_LEVEL'},
        'codex': {'config': 'model_reasoning_effort'},
        'kc-harness': {'env': 'KC_EFFORT'},
        # A third delivery shape: a plain `--flag value` pair. `vocab`
        # translates the canonical level into the CLI's own word first, for a
        # CLI whose stops don't match the canonical five.
        'deepseek-harness': {'flag': '--effort', 'vocab': _DSH_EFFORT_VOCAB},
        # `--effort <level>`, clamped to the launch's MODEL (`per_model`):
        # agy rejects a level its model lacks, and with no model there is no
        # known range, so nothing is sent (runtimes.antigravity_effort).
        'antigravity': {'flag': '--effort', 'per_model': True},
    }

    @staticmethod
    def effort_env(assistant, effort):
        """Env overlay delivering `effort` to a tmux-launched CLI ({} when the
        assistant takes it as an argv flag instead, or has no knob)."""
        spec = ClaudeTaskManager._EFFORT_DELIVERY.get(assistant) or {}
        native = ClaudeTaskManager.resolve_native_effort(assistant, effort)
        if not native or not spec.get('env'):
            return {}
        return {spec['env']: native}

    @staticmethod
    def effort_cli_args(assistant, effort, model=''):
        """argv fragment delivering `effort` to a tmux-launched CLI ([] when it
        takes an env var instead, or has no knob). Shell-quoted: the result is
        spliced into the `bash -lc` command line built by assistant_command.
        `model` is the launch's resolved model, which a `per_model` runtime
        (Antigravity) clamps the level to."""
        spec = ClaudeTaskManager._EFFORT_DELIVERY.get(assistant) or {}
        native = ClaudeTaskManager.resolve_native_effort(assistant, effort)
        if spec.get('per_model'):
            native = runtimes.antigravity_effort(model, native)
        if not native:
            return []
        if spec.get('config'):
            return ['-c', _shell_quote(f'{spec["config"]}={native}')]
        if spec.get('flag'):
            value = (spec.get('vocab') or {}).get(native, native)
            return [spec['flag'], _shell_quote(value)]
        return []

    @staticmethod
    def assistant_needs(requested):
        """The provider key a LISTED-but-unauthenticated assistant is waiting
        for, or '' when it is ready (or not listed at all — that case belongs
        to resolve_assistant's fallback, not to this one).

        Lets a request handler tell the two failures apart: "this workspace
        cannot run that agent" (fall back) versus "that agent is installed and
        one key away" (say so, issue #702)."""
        if not requested:
            return ''
        for a in ClaudeTaskManager.available_assistants():
            if a['id'] == requested:
                return '' if a.get('ready', True) else (a.get('needs') or '')
        return ''

    @staticmethod
    def assistant_not_ready_error(requested):
        """A user-readable rejection for a not-ready assistant, or None when the
        request may proceed. The wording is the picker's, so the message a
        client renders inline and the one the API returns agree."""
        needs = ClaudeTaskManager.assistant_needs(requested)
        if not needs:
            return None
        label = ClaudeTaskManager.ASSISTANTS.get(requested, {}).get(
            'label', requested)
        return (f'{label} needs an API key ({needs}). '
                'Add it in Settings \u2192 Provider API keys, then try again.')

    @staticmethod
    def resolve_assistant(requested):
        """Validate the caller's choice; fall back to the configured workspace
        default (KC_DEFAULT_ASSISTANT, #395), then claude, on anything unknown
        or disabled (the dashboard hides disabled options, but webhooks/crons/
        CLI clients are free-form so we defend the boundary). Logs loudly on
        every fallback so a mis-provisioned default is visible instead of
        silently reverting to claude."""
        # READY entries only. A not-ready assistant (#702) is listed so the
        # picker can offer it and explain what it needs, but it is not
        # launchable — a webhook or cron naming one must fall back loudly,
        # exactly as it did when the entry was hidden outright.
        enabled = {a['id'] for a in ClaudeTaskManager.available_assistants()
                   if a.get('ready', True)}
        if requested and requested in enabled:
            return requested
        if requested:
            legacy_log('workspace',
                f'[assistant] requested assistant {requested!r} is not enabled '
                f'(available: {sorted(enabled)}); falling back to the workspace '
                'default.',
                file=sys.stderr)
        user_default = UserPreferencesManager.default_assistant()
        if user_default in enabled:
            return user_default
        default = WORKSPACE_DEFAULT_ASSISTANT
        if default in enabled:
            return default
        if default != 'claude':
            legacy_log('workspace',
                f'[assistant] configured default {default!r} is not enabled '
                f'(available: {sorted(enabled)}); falling back to claude.',
                file=sys.stderr)
        return 'claude'

    # Unattended task sources — no human is watching the live terminal, so the
    # CLI must launch in auto-approve/skip-permissions mode or it stalls on the
    # API-key dialog and per-tool permission prompts (issue #296). The
    # interactive Build tab (source null / 'manual') is deliberately excluded:
    # a person watches that terminal and answers its prompts.
    # `board:` is a board-run worker (see BoardRunsManager._start_worker). It
    # belongs here for exactly the reason in the comment above: nobody is
    # watching that terminal. Its absence made propose-mode runs — the DEFAULT
    # mode — stall on the permission prompt for get_board_item, a READ, before
    # any write was even proposed.
    _UNATTENDED_SOURCE_PREFIXES = ('webhook:', 'cron:', 'desktop:', 'board:')
    _UNATTENDED_SOURCES = ('hypervisor-tool',)

    @staticmethod
    def _is_unattended_source(source):
        if not source:
            return False
        s = str(source)
        return (s in ClaudeTaskManager._UNATTENDED_SOURCES
                or s.startswith(ClaudeTaskManager._UNATTENDED_SOURCE_PREFIXES))

    @staticmethod
    def resolve_auto_approve(source, explicit=None):
        """Decide whether a new task launches its CLI with skip-permissions.

        An explicit value always wins, in both directions. When it is None,
        the source decides: unattended sources (hypervisor-tool, webhook:*,
        cron:*, desktop:*, board:*) auto-approve so a launch nobody watches
        doesn't stall on a prompt or dialog; everything else stays off,
        including the interactive Build tab (source null / 'manual') and
        page-watch:*. See issues #296 and #769.

        Who asks, and with what `explicit`:
          * POST /api/claude/tasks: the body's `auto_approve` flag.
          * The cron fire (handlers/triggers.py): None.
          * The webhook fire: None when the sender proved itself (a verified
            HMAC, or the owner's Test button), False for an unsigned webhook.
          * Board runs: None.
        The page-watch fire never asks; it passes False outright (see
        PageWatchManager). The desktop launcher doesn't ask yet either, so
        `desktop:` only takes effect through POST /api/claude/tasks."""
        if explicit is not None:
            return bool(explicit)
        return ClaudeTaskManager._is_unattended_source(source)

    # Memoized `claude --help` probe for --session-id support (see
    # _claude_supports_session_id). None = not probed yet.
    _CLAUDE_SESSION_ID_SUPPORTED = None

    @staticmethod
    def _claude_supports_session_id():
        """Whether this pod's Claude Code accepts `--session-id` (#574).

        Pinning the session id is what makes a Build's spend measurable, but an
        unrecognised flag would make the CLI refuse to start — measurement
        killing the thing it measures, which is exactly the failure this feature
        must not have. So probe `--help` once per server process (~340ms) and
        cache it; anything unexpected reads as unsupported, costing only the
        measurement."""
        cached = ClaudeTaskManager._CLAUDE_SESSION_ID_SUPPORTED
        if cached is not None:
            return cached
        supported = False
        try:
            r = subprocess.run(['claude', '--help'], capture_output=True,
                               text=True, timeout=20)
            supported = '--session-id' in (r.stdout or '')
        except Exception as e:
            legacy_log('workspace', f'[token-usage] claude --session-id probe failed: {e}',
                  file=sys.stderr)
        if not supported:
            legacy_log('workspace', '[token-usage] claude does not advertise --session-id; Build '
                  'token usage will report as not-measured', file=sys.stderr)
        ClaudeTaskManager._CLAUDE_SESSION_ID_SUPPORTED = supported
        return supported

    # Memoized `claude --help` probe for --resume support (#588 Phase 6).
    _CLAUDE_RESUME_SUPPORTED = None

    @staticmethod
    def _claude_supports_resume():
        """Whether this pod's Claude Code accepts `--resume` (#588 Phase 6).

        Same reasoning as the `--session-id` probe above, and the same failure
        to avoid: an unrecognised flag makes the CLI refuse to start, so a
        board item sent back for re-scoping would land on a dead command
        instead of an agent. Unsupported degrades to a fresh Build carrying the
        prior reason and evidence in its prompt — worse, but honest, and the
        review card says which happened.
        """
        cached = ClaudeTaskManager._CLAUDE_RESUME_SUPPORTED
        if cached is not None:
            return cached
        supported = False
        try:
            r = subprocess.run(['claude', '--help'], capture_output=True,
                               text=True, timeout=20)
            supported = '--resume' in (r.stdout or '')
        except Exception as e:
            legacy_log('workspace', f'[board-review] claude --resume probe failed: {e}',
                  file=sys.stderr)
        if not supported:
            legacy_log('workspace', '[board-review] claude does not advertise --resume; a sent-'
                  'back board item will start a fresh build with its prior '
                  'context in the prompt', file=sys.stderr)
        ClaudeTaskManager._CLAUDE_RESUME_SUPPORTED = supported
        return supported

    @staticmethod
    def _claude_session_args(model, session_id, resume_session_id):
        """The `claude` launch hook (#604): the stateful bits the runtime catalog
        deliberately does NOT model as a template, because they depend on what
        THIS CLI build advertises rather than on the runtime's identity.

        Returns (argv_fragment, final) — `final` means "stop here", because
        --resume and --session-id are mutually exclusive: you cannot both mint a
        new session and continue an old one, and continuing is the whole point.

        Resume (#588 Phase 6) is checked first and wins. The transcript the CLI
        reopens is the one --session-id pinned at that Build's birth, so it only
        works for a Build we launched, in the same workdir.

        Otherwise pin the session id (#574) so the Build's transcript lands at a
        path we KNOW: ~/.claude/projects/<escaped-cwd>/<session_id>.jsonl. That is
        what makes a Build's token usage readable at all, and it removes the "most
        recently modified .jsonl in this project dir" guess, which is ambiguous
        the moment a Build and a Hypervisor thread share a workdir. Only a
        well-formed uuid is passed through — Claude Code refuses to launch on
        anything else — and only when this CLI advertises the flag at all.
        """
        if (_valid_uuid(resume_session_id)
                and ClaudeTaskManager._claude_supports_resume()):
            return [f'--resume {_shell_quote(resume_session_id)}'], True
        if (_valid_uuid(session_id)
                and ClaudeTaskManager._claude_supports_session_id()):
            return [f'--session-id {_shell_quote(session_id)}'], False
        return [], False

    @staticmethod
    def assistant_command(assistant, auto_approve=False, model='', effort='',
                          session_id='', resume_session_id=''):
        """The interactive launch command for `assistant`, rendered from the
        runtime catalog (charts/workspace/runtimes.py, #604).

        This used to be nine hand-written `if assistant ==` branches, each
        re-deriving its own model default and re-applying _shell_quote by hand
        against a hostile env var. The per-runtime knowledge now lives in exactly
        one place; what is left here is the three things that are genuinely this
        call site's business — resolving the model, resolving the skip-approvals
        flag, and resolving effort — plus one registered hook for Claude's
        session/resume flags.

        `model` / `effort` are the caller's per-launch choices (already run
        through resolve_model / resolve_effort). Both are optional and both fall
        back to the workspace env default when empty, so every existing call site
        keeps its exact previous command. `model` is what lets a project default
        (#483) reach an interactive build; `effort` (#362) is only used by the
        CLIs that take it as a flag — the ones that read an env var instead are
        served by effort_env() at launch.

        auto_approve launches the REPL with the CLI's skip-permissions flag so it
        never blocks on an in-terminal approval menu. This is required for
        surfaces that drive the agent purely by pasting text (the Hypervisor chat,
        which has no way to answer an arrow/number permission prompt) — mirrors
        the headless orchestrator's per-CLI skip flags. The Build tab leaves this
        off so its live terminal keeps prompting for approval as before. A runtime
        whose catalog entry declares no `skip_permissions_flag` launches
        unchanged; for deepseek-harness that is a documented no-op rather than an
        oversight (see its catalog entry).

        An unknown id falls through to Claude, exactly as the branch chain did —
        the retired `opencode-fallback` id still lands on `claude`.
        """
        entry = runtimes.RUNTIMES.get(assistant)
        if entry is None:
            assistant, entry = 'claude', runtimes.RUNTIMES['claude']
        skip_flag = entry.get('skip_permissions_flag')
        parts = runtimes.render(
            assistant, entry['launch_args'],
            quote=_shell_quote,
            model=runtimes.resolve_model(assistant, model),
            arg=runtimes.resolve_arg(assistant),
            skip=[skip_flag] if (auto_approve and skip_flag) else [],
            effort=ClaudeTaskManager.effort_cli_args(
                assistant, effort,
                model=runtimes.resolve_model(assistant, model)),
        )
        if entry.get('launch_hook') == 'claude_session_args':
            extra, _final = ClaudeTaskManager._claude_session_args(
                model, session_id, resume_session_id)
            if extra:
                parts = ' '.join([parts, *extra])
        return parts

    # Soft ceiling on concurrently-BUSY tasks created through this manager
    # (dashboard / desktop / webhook / cron). Protects the pod from a
    # webhook/cron storm — or a buggy POST loop — spawning unbounded working
    # agents. The MCP orchestrator enforces its own KC_MAX_SUBAGENTS cap for
    # spawned sub-agents; this is the HTTP-create equivalent (issue #98).
    #
    # Only BUSY tasks count (#928). A Build that finished its turn parks on
    # `waiting-for-input` with its session still open; counting it filled the
    # cap with finished work while nothing was running. Idle sessions are
    # bounded instead by the idle-session reaper, which closes them.
    #
    # The default follows the container's memory limit (#928): the cap is a
    # memory guard first -- the ide container has been OOMKilled at 8Gi
    # (#847) -- so a 16 GiB pod should not be held to a 4 GiB pod's number.
    # An explicit KC_MAX_TASKS always wins. See default_max_tasks.
    MAX_TASKS, MAX_TASKS_SOURCE = default_max_tasks()

    #: Task statuses whose open session does NOT hold a slot: the agent is
    #: parked waiting for someone, or the Build is already over and its
    #: session is merely on its way out.
    _IDLE_FOR_CAP = frozenset({task_status.WAITING}) | task_status.TERMINAL_STATUSES

    @staticmethod
    def _session_names():
        """Names of every live tmux session, or [] when tmux has none to give.

        A missing tmux binary is ZERO sessions rather than an error: a task IS
        a tmux session, so no tmux means no tasks. The `returncode != 0`
        branch already made that judgement for "tmux ran and told us
        nothing"; letting FileNotFoundError escape meant the same fact,
        discovered one step earlier, became a 500 instead. It surfaced from
        BoardRunsManager.create's concurrency clamp, which only wanted a
        number.
        """
        try:
            r = subprocess.run(
                ['tmux', 'list-sessions', '-F', '#{session_name}'],
                capture_output=True, text=True,
            )
        except OSError:
            return []
        if r.returncode != 0:
            return []
        return r.stdout.splitlines()

    @staticmethod
    def count_tasks():
        """`{'busy': n, 'idle': n}` over the live kube-coder-* sessions.

        The split comes from each Build's task.json `status` — the reconciler's
        own derivation — never from the screen. A session whose record is
        missing or unreadable counts as busy: an unknown session may well be
        working, and the cap exists to err that way.
        """
        out = {'busy': 0, 'idle': 0}
        prefix = 'kube-coder-'
        for name in ClaudeTaskManager._session_names():
            if not name.startswith(prefix):
                continue
            task_id = name[len(prefix):]
            status = None
            if re.fullmatch(r'[A-Za-z0-9_-]+', task_id):
                try:
                    with open(os.path.join(ClaudeTaskManager.TASKS_DIR,
                                           task_id, 'task.json')) as f:
                        meta = json.load(f)
                    if isinstance(meta, dict):
                        status = meta.get('status')
                except (OSError, ValueError):
                    pass
            if status in ClaudeTaskManager._IDLE_FOR_CAP:
                out['idle'] += 1
            else:
                out['busy'] += 1
        return out

    @staticmethod
    def count_live_tasks():
        """The number of BUSY dashboard tasks — what KC_MAX_TASKS limits.

        Idle (`waiting-for-input`) sessions are left out (#928); see
        count_tasks for the split.
        """
        return ClaudeTaskManager.count_tasks()['busy']

    @staticmethod
    def at_capacity():
        """(at_cap, busy, max) — whether the busy-task ceiling is reached."""
        busy = ClaudeTaskManager.count_live_tasks()
        return busy >= ClaudeTaskManager.MAX_TASKS, busy, ClaudeTaskManager.MAX_TASKS

    @staticmethod
    def _capacity_rejection():
        counts = ClaudeTaskManager.count_tasks()
        busy, idle = counts['busy'], counts['idle']
        cap = ClaudeTaskManager.MAX_TASKS
        return {
            'status': 'rejected',
            'task_id': None,
            'code': 'at_capacity',
            'busy': busy,
            'idle': idle,
            'max_tasks': cap,
            'error': f'concurrent task limit reached ({busy}/{cap} busy, '
                     f'{idle} idle not counted); wait for a task to finish '
                     'or raise KC_MAX_TASKS',
        }

    @staticmethod
    def _spend_cap_rejection(decision):
        return {
            'status': 'rejected',
            'task_id': None,
            'code': 'spend_cap_exceeded',
            'reason': decision.get('reason', 'hard_cap_exceeded'),
            'scope': decision.get('scope', 'workspace'),
            'scope_id': decision.get('scope_id', 'workspace'),
            'window_days': decision.get('window_days'),
            'spent_usd': decision.get('spent_usd'),
            'hard_usd': decision.get('hard_usd'),
            'soft_usd': decision.get('soft_usd'),
            'is_estimate': True,
            'error': decision.get('message') or 'Spend hard cap exceeded',
        }

    @staticmethod
    def rejection_body(task):
        """The 429 body for a refused create: the error, plus the busy / idle
        split or spend cap details."""
        body = {'error': task.get('error')}
        if task.get('code') == 'at_capacity':
            body.update({k: task[k] for k in
                         ('code', 'busy', 'idle', 'max_tasks') if k in task})
        elif task.get('code') == 'spend_cap_exceeded':
            body.update({k: task[k] for k in
                         ('code', 'reason', 'scope', 'scope_id', 'window_days',
                          'spent_usd', 'hard_usd', 'soft_usd', 'is_estimate')
                         if k in task})
        return body

    @staticmethod
    def create_task(prompt, workdir=None, response_url=None, response_secret=None,
                    source=None, disable_memory_injection=False, assistant=None,
                    parent_task_id=None, system_preamble=None, auto_approve=False,
                    project_id=None, model=None, effort=None,
                    board_id=None, board_item_id=None, resume_session_id='',
                    isolate=False, base_ref=None, worktree_slug=None,
                    base_sha=None, board_run_context=None, origin_thread_id=None):
        """Launch a Build. Returns its meta, or a refusal dict whose `status`
        is `rejected` / `invalid` / `conflict` / `lock_timeout` / `error`.

        `isolate=True` (#701) runs the Build in its own git worktree on its
        own `kc/<slug>` branch with its own `$PORT`. The order below is the
        whole of "nothing half-created": a request that cannot be isolated is
        refused before any task directory exists, and a launch that fails
        after the worktree was made takes the worktree back with it.
        `isolate=False` does not reach a single line of the new code.
        """
        wt_plan = None
        if isolate:
            wt_plan, refusal = WorktreeManager.plan(
                workdir, base_ref=base_ref, base_sha=base_sha, slug=worktree_slug)
            if refusal:
                return refusal
        at_cap, _, _ = ClaudeTaskManager.at_capacity()
        if at_cap:
            return ClaudeTaskManager._capacity_rejection()
        if _spend_caps is not None and _server is not None:
            decision = _spend_caps.enforce_for_server(
                _server, action='create_task',
                project_id=project_id, workdir=workdir, assistant=assistant)
            if decision.get('outcome') == 'deny':
                return ClaudeTaskManager._spend_cap_rejection(decision)
        ClaudeTaskManager.ensure_tasks_dir()
        task_id = f"{int(time.time())}-{secrets.token_hex(4)}"
        session_id = str(uuid.uuid4())
        spawn_args = (task_id, session_id, prompt, workdir, response_url,
                      response_secret, source, disable_memory_injection,
                      assistant, parent_task_id, system_preamble, auto_approve,
                      project_id, model, effort, board_id, board_item_id,
                      resume_session_id)
        if wt_plan is None:
            return ClaudeTaskManager._spawn_task(*spawn_args, board_run_context=board_run_context,
                                                 origin_thread_id=origin_thread_id)

        wt, refusal = WorktreeManager.acquire(wt_plan, task_id)
        if refusal:
            return refusal
        try:
            meta = ClaudeTaskManager._spawn_task(*spawn_args, worktree=wt, board_run_context=board_run_context,
                                                 origin_thread_id=origin_thread_id)
        except BaseException:
            WorktreeManager.rollback(wt)
            raise
        if meta.get('status') == 'error' and wt.get('created'):
            # tmux refused the session: nothing ran in the worktree, so it
            # goes. A REUSED worktree is left alone — it held work before
            # this launch was ever attempted.
            WorktreeManager.rollback(wt)
            meta['worktree']['removed_at'] = time.time()
            meta['worktree']['rollback'] = True
            ClaudeTaskManager._atomic_update_meta(
                os.path.join(ClaudeTaskManager.TASKS_DIR, task_id),
                lambda m: m.get('worktree', {}).update(
                    removed_at=meta['worktree']['removed_at'], rollback=True))
        return meta

    @staticmethod
    def _task_env_args(task_id, task_dir):
        """The `-e` pairs that name the Build itself: its id, and the progress
        note it keeps for whoever continues it after a restart (#957). Shared
        by a launch and by resuming a parked Build."""
        return ['-e', f'KC_TASK_ID={task_id}',
                '-e', f'KC_PROGRESS_FILE={task_continue.progress_path(task_dir)}']

    @staticmethod
    def _session_env_args(assistant, effort, source_workdir, worktree=None,
                          board_id='', board_item_id='', board_run_context=None):
        """The `tmux new-session -e K=V` arguments a Build's session starts
        with, apart from KC_TASK_ID. Shared by a launch and by resuming a
        parked Build (#928), so a resumed session gets the same environment
        its first launch did.
        """
        # Overlay any user-set provider keys onto the new session's env, so a key
        # set in Settings (no redeploy) reaches the CLI subprocess. Store wins
        # over the pod env; when unset the pod/helm default carries through.
        provider_env = []
        # containerEnv/remoteEnv from an APPLIED devcontainer.json (#594), so a
        # repo's NODE_ENV reaches the agent that works in it. Precedence is
        # pod < devcontainer < provider keys < effort, enforced here by
        # DROPPING any devcontainer key that a later layer also sets rather
        # than by relying on tmux `-e` ordering. devcontainer.py already refuses
        # ANTHROPIC_*/GH_*/PATH/LD_* outright; this is the second line, so that
        # even a denylist gap cannot let a repo win over a real provider key.
        _dc_env = {}
        if _DEVCONTAINER_AVAILABLE:
            _dc_env = DevcontainerManager.env_for_workdir(source_workdir)
        _later_keys = set(ProviderKeysManager.env_overlay().keys()) | \
            set(ClaudeTaskManager.effort_env(assistant, effort).keys())
        # A repo's devcontainer `PORT` must not override the leased one — two
        # isolated Builds of the same repo would both bind it again.
        _wt_env = WorktreeManager.session_env(worktree) if worktree else {}
        _later_keys |= set(_wt_env)
        for k, v in _dc_env.items():
            if k in _later_keys:
                continue
            provider_env += ['-e', f'{k}={v}']
        for k, v in ProviderKeysManager.env_overlay().items():
            provider_env += ['-e', f'{k}={v}']
        # Reasoning effort for the CLIs that read it from the environment (#362) —
        # Claude Code's CLAUDE_CODE_EFFORT_LEVEL and kc-harness's KC_EFFORT.
        # Empty for assistants that take a flag (codex, via assistant_command)
        # or have no knob at all, so nothing changes for them.
        for k, v in ClaudeTaskManager.effort_env(assistant, effort).items():
            provider_env += ['-e', f'{k}={v}']
        # Board binding (#588 Phase 4) — explicit plumbing, exactly as
        # KC_TASK_ID below. Only ever the ID: the credential is resolved
        # server-side at request time and never travels on an agent's env.
        if board_id:
            provider_env += ['-e', f'KC_BOARD_ID={board_id}']
            if board_run_context:
                context = approval_auth.issue_worker_context(board_run_context, board_id, str(board_item_id))
                provider_env += ['-e', f'KC_BOARD_WORKER_CONTEXT={context}']
            if board_item_id:
                provider_env += ['-e', f'KC_BOARD_ITEM_ID={board_item_id}']
        # Isolation (#701): where the worktree is, its branch, and the port
        # this Build's dev server should bind.
        for k, v in _wt_env.items():
            provider_env += ['-e', f'{k}={v}']
        return provider_env

    @staticmethod
    def _spawn_task(task_id, *args, **kwargs):
        """Launch a Build with the reconciler held off until tmux has answered.

        See `_launching`: the guard has to outlive every exit from the launch,
        an exception included, or the task could never be settled.
        """
        ClaudeTaskManager._launching.add(task_id)
        try:
            return ClaudeTaskManager._launch_task(task_id, *args, **kwargs)
        finally:
            ClaudeTaskManager._launching.discard(task_id)

    @staticmethod
    def _launch_task(task_id, session_id, prompt, workdir, response_url,
                     response_secret, source, disable_memory_injection, assistant,
                     parent_task_id, system_preamble, auto_approve, project_id,
                     model, effort, board_id, board_item_id, resume_session_id,
                     worktree=None, board_run_context=None, origin_thread_id=None):
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        os.makedirs(task_dir, mode=0o700)

        if workdir is None:
            workdir = '/home/dev'

        # An isolated Build (#701) RUNS in its worktree — the transcript path,
        # `--resume`, Claude's folder trust and the Preview tab all key on the
        # cwd — but the folder it was launched against still decides which
        # project it belongs to and which devcontainer env it gets.
        source_workdir = workdir
        if worktree:
            workdir = worktree['cwd']

        # Bind the task to a project at birth (#533). An explicit id wins — the
        # CTO stamps the project its thread is bound to, so a dispatched build
        # counts even when it runs outside the project's tree — otherwise infer
        # it from the workdir. Always recorded, so the field is never missing.
        if project_id is None:
            try:
                project_id = ProjectsManager.project_for_workdir(source_workdir)
            except Exception as e:  # attribution must never fail a task launch
                legacy_log('workspace', f'[projects] workdir attribution failed: {e}', file=sys.stderr)
                project_id = ''

        # Per-project assistant/model/effort defaults (#483). Resolved AFTER the
        # project binding above and BEFORE the assistant, so a build the CTO
        # dispatches for a project runs on that project's configured harness even
        # though the dispatch tool sends no assistant. An explicit caller value
        # always wins; the workspace default remains the last resort. Everything
        # still goes through resolve_*, so a stale project default degrades
        # instead of launching a dead CLI.
        p_assistant, p_model, p_effort = ProjectsManager.defaults_for(project_id)
        assistant = ClaudeTaskManager.resolve_assistant(assistant or p_assistant)
        model = ClaudeTaskManager.resolve_model(assistant, model or p_model)
        effort = ClaudeTaskManager.resolve_effort(assistant, effort or p_effort)

        session_name = f'kube-coder-{task_id}'

        # Token accounting (#574): record the Claude session id ONLY when we can
        # actually pin the CLI to it — otherwise the transcript lands under an id
        # we don't know, and claiming one would turn "unmeasurable" into a
        # confident, wrong zero. Same condition assistant_command applies.
        claude_session_id = (
            session_id if (assistant == 'claude'
                           and ClaudeTaskManager._claude_supports_session_id())
            else '')

        # A RESUMED build (#588 Phase 6) reopens the ORIGINAL build's
        # transcript rather than starting one of its own, so it must not claim
        # a session id: the token ledger locates spend by `claude_session_id`,
        # and two task.json files naming the same .jsonl would count that
        # transcript twice — turning the re-scoping round trip into a source of
        # phantom spend. The original task keeps the attribution, which is also
        # the honest reading: it is one continuous session that a human
        # interrupted with a question.
        resumed_from = ''
        if resume_session_id:
            claude_session_id = ''
            resumed_from = resume_session_id

        # ── Memory auto-injection (opt-in, OFF by default) ────────────────
        # Optionally compute a <workspace_memories> block from top-K relevant
        # memories and prepend it to the pasted prompt. This is now OFF by
        # default: it front-loaded a large block of memories into every new
        # session (especially noisy for Ante), and the agent can pull
        # memories on demand via the memory MCP tools — which CLAUDE.md
        # already documents. Set KC_MEMORY_PREINJECT=1 to restore the old
        # prepend behavior. `disable_memory_injection` still force-disables.
        _preinject = os.environ.get('KC_MEMORY_PREINJECT', '').strip().lower() \
            in ('1', 'true', 'yes', 'on')
        injected_memories = []
        injection_block = ''
        if _MEMORY_AVAILABLE and _preinject and not disable_memory_injection:
            try:
                # Scope retrieval to the task's project (#359) so a build for
                # one project can't be primed with another's memories — the
                # manager widens it to `user.*` too (#593) so the build still
                # knows the user's preferences. No project => workspace-global,
                # exactly as before.
                _scope = f'project.{project_id}' if project_id else None
                injected_memories = MemoryManager.top_for_prompt(
                    prompt or '', namespace_scope=_scope)
                # Warn inline about memories naming files that are gone
                # (#956); repo-relative paths are checked in the Build's own
                # folder.
                memory_stale_refs.annotate(injected_memories, base_dir=workdir)
                injection_block = MemoryManager.format_injection_block(injected_memories)
            except Exception as e:  # never fail task creation on memory errors
                legacy_log('workspace', f'[memory] auto-inject failed: {e}', file=sys.stderr)
                injected_memories = []
                injection_block = ''

        meta = {
            'task_id': task_id,
            'session_id': session_id,
            # The Claude Code session id this Build's CLI was launched with
            # (#574) — recorded at birth so its transcript, and therefore its
            # token spend, is locatable deterministically instead of guessed
            # from the most-recently-modified log in the project dir. Empty for
            # every other assistant: none of them writes a readable transcript.
            'claude_session_id': claude_session_id,
            'prompt': prompt,
            'workdir': workdir,
            'project_id': project_id or '',
            'status': 'running',
            'created_at': time.time(),
            # The pod boot that launched this task (#792). A tmux session that
            # vanishes while this is still the current boot means the agent's
            # CLI exited; one that vanishes after a restart means the session
            # was wiped, and the task is `terminated`, not `completed`.
            'boot_id': ClaudeTaskManager.boot_id(),
            'tmux_session': session_name,
            'assistant': assistant,
            # Whether the CLI was launched with its skip-permissions flag.
            # Recorded so resuming a parked Build (#928) relaunches it the
            # same way: a Hypervisor-driven session cannot answer a menu.
            'auto_approve': bool(auto_approve),
            # Effective model / reasoning effort for this build (#483, #362).
            # '' when the assistant offers no such choice.
            'model': model or '',
            'effort': effort or '',
            'parent_task_id': parent_task_id,
            # Board Processor (#588 Phase 4). A Build dispatched to work one
            # item is bound to it the same way a chat thread is, and the
            # binding rides KC_BOARD_ID / KC_BOARD_ITEM_ID on the session env
            # below so the dashboard MCP's board tools resolve. Empty for every
            # other build, so the field is never missing.
            'board_id': board_id or '',
            'board_item_id': str(board_item_id or ''),
            # The Claude session this build CONTINUES (#588 Phase 6), empty for
            # every ordinary build. Recorded so a resumed board item is
            # traceable back to the work it is continuing, and so the empty
            # `claude_session_id` above reads as deliberate rather than missing.
            'resumed_session_id': resumed_from,
            'sub_task_ids': [],
            'memory_injected': [
                {'namespace': m.get('namespace'), 'key': m.get('key')}
                for m in injected_memories
            ],
        }
        if disable_memory_injection:
            meta['memory_injection_disabled'] = True
        # Optional completion-hook fields. When response_url is set, the server
        # POSTs the final task state (status + tail output) to that URL once the
        # task reaches a terminal state. response_secret, if present, is used to
        # HMAC-SHA256-sign the body (X-Kube-Coder-Signature-256: sha256=...).
        # `source` is a free-form string ('webhook:<id>', 'cron:<id>', etc.)
        # used by the dashboard to badge triggered tasks.
        if response_url:
            meta['response_url'] = response_url
        if response_secret:
            meta['response_secret'] = response_secret
        if source:
            meta['source'] = source
        # The chat that dispatched this Build (#929), so its Feed alerts can
        # go through that chat instead of the Build. Absent for every Build
        # that did not come from a chat turn.
        if origin_thread_id:
            meta['origin_thread_id'] = origin_thread_id
        if worktree:
            meta['worktree'] = WorktreeManager.meta_for(worktree, source_workdir)

        meta_path = os.path.join(task_dir, 'task.json')
        with open(meta_path, 'w') as f:
            json.dump(meta, f, indent=2)

        prompt_file = os.path.join(task_dir, 'prompt.txt')
        with open(prompt_file, 'w') as f:
            f.write(injection_block)
            if system_preamble:
                f.write(system_preamble)
            if worktree and prompt:
                f.write(WorktreeManager.isolation_note(worktree))
            if cr is not None and prompt:
                f.write(cr.format_preamble_checks(cr.resolve_for_task(
                    meta, ProjectsManager.get_project)[0]))
            f.write(prompt)

        # Record what this Build was handed up front (#955). One transaction;
        # log_refs logs its own failures and never raises.
        if injected_memories and _MEMORY_AVAILABLE:
            MemoryManager.log_refs(
                ref_kind='task', ref_id=task_id, via='inject',
                keys=[(m['namespace'], m['key']) for m in injected_memories])

        # Launch the interactive assistant CLI in a tmux session. We export
        # KC_TASK_ID into the session env so the MCP memory server (spawned
        # by the assistant) can attribute writes to this task. The CLI is
        # chosen per task: Claude Code by default; OpenCode (via OpenRouter
        # or a custom fallback endpoint) when those providers are configured
        # on the workspace and the caller passes the matching `assistant`
        # value. See ClaudeTaskManager.assistant_command().
        # Pre-accept Claude's folder-trust dialog for this workdir, and
        # pre-answer No to the "Do you want to use this API key?" dialog a
        # pod-env ANTHROPIC_API_KEY triggers alongside a subscription login,
        # so the auto-pasted initial prompt below isn't swallowed by either
        # (see _ensure_claude_trust / _api_key_to_reject, #375). Only
        # relevant for the Claude CLI.
        # The seed is verified by read-back, and its verdict is NOT discarded
        # (#800): a seed that didn't stick means this launch will meet the
        # dialog, which is worth a loud line in the server log and a mark on
        # the task — the post-launch watchdog in send_prompt() answers it.
        if assistant == 'claude':
            trusted = ClaudeTaskManager._ensure_claude_trust(
                workdir,
                reject_api_key=ClaudeTaskManager._api_key_to_reject())
            if not trusted:
                legacy_log('workspace', f'[ClaudeTaskManager] WARNING: folder-trust for {workdir} '
                      'is NOT recorded in Claude\'s config after retries — a '
                      'concurrent CLI is likely rewriting it; relying on the '
                      'post-launch trust-dialog watchdog (#800)',
                      file=sys.stderr)
                meta['trust_seed_failed'] = True
                # Locked, not a rewrite of `meta`: that copy still says
                # `running`, and a kill can already have landed.
                ClaudeTaskManager._atomic_update_meta(
                    task_dir, lambda m: m.__setitem__('trust_seed_failed', True))

        cli_cmd = ClaudeTaskManager.assistant_command(
            assistant, auto_approve=auto_approve, model=model, effort=effort,
            session_id=session_id, resume_session_id=resume_session_id)
        shell_cmd = task_status.launch_shell_command(workdir, cli_cmd, task_dir)
        provider_env = ClaudeTaskManager._session_env_args(
            assistant, effort, source_workdir, worktree,
            board_id=board_id, board_item_id=board_item_id,
            board_run_context=board_run_context)
        tmux_cmd = [
            'tmux', 'new-session', '-d',
            '-s', session_name,
            '-x', '220', '-y', '50',
            *ClaudeTaskManager._task_env_args(task_id, task_dir),
            *provider_env,
            'bash', '-lc', shell_cmd,
        ]

        result = worktrees.launch_writer(workdir, tmux_cmd, runner=subprocess.run,
                                        wt_root=WorktreeManager.root(), capture_output=True, text=True)
        if result.returncode != 0:
            return ClaudeTaskManager._fail_launch(
                task_dir, meta, result.stderr.strip())

        # Mirror the tmux pane output to a log file so it survives session/pod restarts.
        # `pipe-pane -o` toggles output piping; the appended `cat >> ...` keeps writing
        # for the lifetime of the session.
        output_log = os.path.join(task_dir, 'output.log')
        subprocess.run(
            ['tmux', 'pipe-pane', '-o', '-t', session_name,
             f'cat >> {_shell_quote(output_log)}'],
            capture_output=True, text=True,
        )

        # Send the initial prompt to the interactive claude session after it starts
        # Use tmux load-buffer + paste-buffer for clean multi-line handling
        def send_prompt():
            # An empty first message is a supported, interactive Build: the
            # user types into the REPL themselves. There is nothing to paste,
            # and a paste of nothing can never be verified, so recording that
            # as `prompt_delivered: False` handed the Build to the reaper,
            # which errored it once it went idle.
            if ClaudeTaskManager._prompt_file_empty(prompt_file):
                try:
                    ClaudeTaskManager._atomic_update_meta(
                        task_dir,
                        lambda m: m.__setitem__('prompt_delivered', True))
                except Exception as e:
                    legacy_log('workspace', f"[ClaudeTaskManager] prompt_delivered update failed: {e}",
                          file=sys.stderr)
                return
            # Wait for the assistant's TUI to finish drawing before pasting,
            # rather than a blind fixed delay. Pasting into a half-drawn screen
            # (banner, MCP download, or a leftover dialog) drops the prompt. For
            # Claude we insist on a real composer-ready signal (issue #288)
            # rather than mere screen stability, which its staggered startup
            # notices trip falsely.
            saw_dialog = False
            try:
                delivered, saw_dialog = ClaudeTaskManager._deliver_launch_prompt(
                    session_name, prompt_file, f'prompt-{task_id}',
                    expect_composer=(assistant == 'claude'))
            except Exception as e:
                legacy_log('workspace', f"[ClaudeTaskManager] Failed to send prompt: {e}")
                delivered = False
            if saw_dialog:
                legacy_log('workspace', f'[ClaudeTaskManager] {task_id}: answered Claude\'s '
                      f'folder-trust dialog in {workdir}; prompt '
                      f'{"delivered" if delivered else "STILL UNDELIVERED"} (#800)',
                      file=sys.stderr)
            # Surface delivery so the dashboard can flag an idle task whose
            # initial prompt never landed (composer stayed empty) — and say
            # WHY when the trust dialog is what ate it, since `waiting-for-
            # input` is also the state of a task that finished (#800).
            def record(m):
                m.update(ClaudeTaskManager._launch_delivery_fields(
                    delivered, saw_dialog))

            try:
                ClaudeTaskManager._atomic_update_meta(task_dir, record)
            except Exception as e:
                legacy_log('workspace', f"[ClaudeTaskManager] prompt_delivered update failed: {e}",
                      file=sys.stderr)

        threading.Thread(target=send_prompt, daemon=True).start()

        EventBroker.publish('task.created', {
            'task_id': meta.get('task_id'),
            'status': meta.get('status'),
            'name': meta.get('name'),
            'assistant': meta.get('assistant'),
            'parent_task_id': meta.get('parent_task_id'),
        })
        # Record this child on its parent so the Subagents tab / list-by-parent
        # reflect API-created lineage (not just MCP-orchestrator-spawned ones).
        ClaudeTaskManager._append_sub_task_id(parent_task_id, task_id)
        return meta

    @staticmethod
    def _append_sub_task_id(parent_task_id, child_task_id):
        """Append a child task id to its parent's sub_task_ids (best-effort).

        Mirrors mcp_agent_orchestrator._append_sub_task_id but uses the meta
        file lock (_atomic_update_meta) so concurrent creates can't clobber the
        list. No-op if there's no parent or the parent task is gone (issue #111).
        """
        if not parent_task_id:
            return
        parent_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, parent_task_id)
        if not os.path.isfile(os.path.join(parent_dir, 'task.json')):
            return

        def mutate(m):
            subs = m.get('sub_task_ids') or []
            if child_task_id not in subs:
                subs.append(child_task_id)
                m['sub_task_ids'] = subs

        try:
            ClaudeTaskManager._atomic_update_meta(parent_dir, mutate)
        except Exception as e:
            legacy_log('workspace', f'[ClaudeTaskManager] sub_task_id append failed: {e}',
                  file=sys.stderr)

    @staticmethod
    def create_terminal_task(workdir=None):
        """Create a task that runs an interactive bash session under tmux.

        Mirrors create_task() but skips launching claude and pasting a prompt —
        useful so the dashboard's Terminal button leaves a row in the task
        list that can be re-attached later, even if the original browser tab
        is closed.
        """
        at_cap, _, _ = ClaudeTaskManager.at_capacity()
        if at_cap:
            return ClaudeTaskManager._capacity_rejection()
        if _spend_caps is not None and _server is not None:
            decision = _spend_caps.enforce_for_server(
                _server, action='create_task', workdir=workdir)
            if decision.get('outcome') == 'deny':
                return ClaudeTaskManager._spend_cap_rejection(decision)
        ClaudeTaskManager.ensure_tasks_dir()
        task_id = f"{int(time.time())}-{secrets.token_hex(4)}"
        session_id = str(uuid.uuid4())
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        os.makedirs(task_dir, mode=0o700)

        if workdir is None:
            workdir = '/home/dev'

        session_name = f'kube-coder-{task_id}'

        meta = {
            'task_id': task_id,
            'session_id': session_id,
            'kind': 'terminal',
            'prompt': f'Terminal · {workdir}',
            'workdir': workdir,
            'status': 'running',
            'created_at': time.time(),
            'boot_id': ClaudeTaskManager.boot_id(),   # see Build meta above (#792)
            'tmux_session': session_name,
        }

        shell_cmd = f'cd {_shell_quote(workdir)} && exec bash -l'
        tmux_cmd = [
            'tmux', 'new-session', '-d',
            '-s', session_name,
            '-x', '220', '-y', '50',
            'bash', '-lc', shell_cmd,
        ]
        ClaudeTaskManager._launching.add(task_id)
        try:
            meta_path = os.path.join(task_dir, 'task.json')
            with open(meta_path, 'w') as f:
                json.dump(meta, f, indent=2)
            result = worktrees.launch_writer(workdir, tmux_cmd, runner=subprocess.run,
                                             wt_root=WorktreeManager.root(), capture_output=True, text=True)
        finally:
            ClaudeTaskManager._launching.discard(task_id)
        if result.returncode != 0:
            return ClaudeTaskManager._fail_launch(
                task_dir, meta, result.stderr.strip())

        output_log = os.path.join(task_dir, 'output.log')
        subprocess.run(
            ['tmux', 'pipe-pane', '-o', '-t', session_name,
             f'cat >> {_shell_quote(output_log)}'],
            capture_output=True, text=True,
        )

        EventBroker.publish('task.created', {
            'task_id': meta.get('task_id'),
            'status': meta.get('status'),
            'name': meta.get('name'),
            'kind': meta.get('kind'),
        })
        return meta

    @staticmethod
    def list_tasks(parent=None):
        ClaudeTaskManager.ensure_tasks_dir()
        tasks = []
        try:
            entries = sorted(os.listdir(ClaudeTaskManager.TASKS_DIR), reverse=True)
        except OSError:
            return tasks

        for entry in entries:
            task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, entry)
            meta_path = os.path.join(task_dir, 'task.json')
            if not os.path.isfile(meta_path):
                continue
            try:
                with open(meta_path, 'r') as f:
                    meta = json.load(f)
                ClaudeTaskManager._reconcile_status(meta, task_dir)

                # Filter by parent_task_id when requested
                task_parent = meta.get('parent_task_id')
                if parent is not None and task_parent != parent:
                    continue

                row = {
                    'task_id': meta.get('task_id', entry),
                    'name': meta.get('name'),
                    # The task as asked: a continuation (#957) stores its
                    # generated prompt in `prompt` and the asked one here.
                    'prompt': (meta.get('original_prompt') or meta.get('prompt', ''))[:120],
                    'status': meta.get('status', 'unknown'),
                    'created_at': meta.get('created_at'),
                    'finished_at': meta.get('finished_at') or meta.get('killed_at'),
                    # Moment the rendered screen last changed — drives the
                    # dashboard's idle-duration label + stale escalation.
                    'last_activity_at': meta.get('last_activity_at'),
                    'source': meta.get('source'),
                    'kind': meta.get('kind', 'claude'),
                    'assistant': meta.get('assistant'),
                    # Where it runs and who it belongs to — attribution is only
                    # debuggable from the API if both are on the wire (#533).
                    'workdir': meta.get('workdir'),
                    'project_id': meta.get('project_id') or '',
                    'parent_task_id': task_parent,
                    'sub_task_ids': meta.get('sub_task_ids', []),
                    'memory_injected': meta.get('memory_injected', []),
                    'memory_injection_disabled':
                        bool(meta.get('memory_injection_disabled')),
                    # "Launched but never actually started" (#800). An
                    # orchestrator polling twenty Builds can only tell a wedged
                    # one from a finished one if these are on the LIST, not
                    # just the detail endpoint: both report waiting-for-input.
                    # None (not False) while the delivery thread is still in
                    # flight, so "unknown yet" stays distinct from "failed".
                    'prompt_delivered': meta.get('prompt_delivered'),
                    'stalled_at_trust_dialog':
                        bool(meta.get('stalled_at_trust_dialog')),
                    # Token spend for this Build (#574) — zero-but-marked when
                    # the assistant isn't instrumented.
                    'usage': ClaudeTaskManager.usage_view(meta),
                    'auto_approve': bool(meta.get('auto_approve')),
                    'trace': (tt.trace_view(meta, tu.is_instrumented)
                              if (_TOOL_TRACE_AVAILABLE and _TOKEN_USAGE_AVAILABLE) else None),
                    'privileged_ops': list(meta.get('privileged_ops') or []),
                    'outcome': (to.evaluate_outcome(meta, tt.load_trace(task_dir) if _TOOL_TRACE_AVAILABLE else None)
                                if _TASK_OUTCOME_AVAILABLE else meta.get('outcome')),
                    'failure_class': (meta.get('failure_class')
                                      or (to.classify_server_failure(meta)
                                          if (_TASK_OUTCOME_AVAILABLE and meta.get('status') in task_status.FAILED_STATUSES)
                                          else None)),
                }
                # Waiting Builds only, so every other row is unchanged.
                if meta.get('waiting_reason'):
                    row['waiting_reason'] = meta['waiting_reason']
                # A provider refused it (#1142): one field every list, badge
                # and notification reads. Masked: provider, reason, fix.
                if provider_auth.current(meta):
                    row['auth_required'] = meta['auth_required']
                # Parked Builds only (#928): when, and on which reason.
                if meta.get('status') == task_status.PARKED:
                    row['parked_at'] = meta.get('parked_at')
                    row['parked_reason'] = meta.get('parked_reason')
                # Isolated Builds only (#701), so every other row is unchanged.
                # Read from the stored snapshot — a list never runs git.
                if meta.get('worktree'):
                    row['worktree'] = WorktreeManager.brief(meta)
                tasks.append(row)
            except (json.JSONDecodeError, OSError):
                continue
        return tasks

    @staticmethod
    def reconcile_running(max_tasks=1000):
        """Reconcile every non-terminal task once; return the count touched.

        This is what the background TaskReconciler calls so a finished task's
        completion hook fires (and finished_at / waiting-for-input update) even
        when no client is reading it. Without it, _reconcile_status only runs
        lazily on list/get/stream, so a headless webhook/cron callback can be
        arbitrarily delayed — or never fire if nothing polls (issue #96).

        Best-effort: a bad task dir is skipped, never raised. Terminal tasks
        are skipped cheaply (no tmux subprocess).
        """
        ClaudeTaskManager.ensure_tasks_dir()
        try:
            entries = sorted(os.listdir(ClaudeTaskManager.TASKS_DIR), reverse=True)
        except OSError:
            return 0
        reconciled = 0
        for entry in entries[:max_tasks]:
            task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, entry)
            meta_path = os.path.join(task_dir, 'task.json')
            if not os.path.isfile(meta_path):
                continue
            try:
                with open(meta_path, 'r') as f:
                    meta = json.load(f)
            except (json.JSONDecodeError, OSError):
                continue
            # Cheap skip for terminal tasks — avoids the tmux has-session call.
            if meta.get('status') not in task_status.LIVE_STATUSES:
                continue
            try:
                ClaudeTaskManager._reconcile_status(meta, task_dir)
                reconciled += 1
            except Exception as e:
                legacy_log('workspace', f'[task-reconciler] reconcile {entry} failed: {e}',
                      file=sys.stderr)
        return reconciled

    # ── Undelivered-prompt reaper (#813) ─────────────────────────────────
    # A Build whose first prompt never reached the agent idles at
    # `waiting-for-input` forever: it cannot finish, so it cannot self-kill,
    # and enough of them pin every slot under KC_MAX_TASKS until each new POST
    # is a 429. The reaper re-delivers the prompt a bounded number of times and
    # then fails the Build so its slot comes back.
    #
    # The decision rests ONLY on what this server recorded in task.json --
    # `prompt_delivered` (the delivery path's own verdict) and `status` (its
    # own quiescence derivation). Never on captured screen text: an empty
    # composer shows greyed ghost-suggestion text that reads as static content,
    # and a screen-scraping nudger was fooled by exactly that.

    @staticmethod
    def _env_number(name, default, cast=float, minimum=0):
        try:
            return max(minimum, cast(os.environ.get(name, default)))
        except (TypeError, ValueError):
            return cast(default)

    #: Master switch. On by default; `KC_PROMPT_REAPER=0` turns the reaper off.
    PROMPT_REAPER_ENABLED = (os.environ.get('KC_PROMPT_REAPER', '1').strip().lower()
                             not in ('0', 'false', 'no', 'off', ''))

    #: Seconds a Build must sit idle with its prompt undelivered before the
    #: reaper touches it, so a delivery still working through a slow start is
    #: never raced.
    PROMPT_REAP_GRACE = _env_number.__func__('KC_PROMPT_REAP_GRACE_S', 120)

    #: Re-delivery attempts before the Build is failed.
    PROMPT_REAP_RETRIES = _env_number.__func__('KC_PROMPT_REAP_RETRIES', 3, int)

    #: Minimum seconds between two re-delivery attempts at one Build.
    PROMPT_REAP_RETRY_GAP = _env_number.__func__('KC_PROMPT_REAP_RETRY_GAP_S', 60)

    _redelivering = set()
    _redelivering_lock = threading.Lock()

    @staticmethod
    def _prompt_file_empty(prompt_file):
        """True when a Build's prompt.txt has nothing to paste: an interactive
        Build started without a first message. A missing or unreadable file
        is NOT empty -- the reaper must not wave through what it cannot read."""
        try:
            with open(prompt_file, encoding='utf-8', errors='replace') as f:
                return not f.read().strip()
        except OSError:
            return False

    @staticmethod
    def _launch_delivery_fields(delivered, saw_dialog):
        """task.json fields for a launch delivery's verdict.

        `delivered` None means MAYBE sent: `prompt_delivered` is left null
        and `prompt_delivery_unknown` set, so neither the reaper nor the
        dashboard's "never delivered" flag treats it as undelivered — a
        re-paste would run the whole task twice (#1134 review).
        """
        fields = {'prompt_delivered': delivered}
        if delivered is None:
            fields['prompt_delivery_unknown'] = True
        if saw_dialog:
            fields['trust_dialog_answered'] = True
        if saw_dialog and delivered is False:
            fields['stalled_at_trust_dialog'] = True
        return fields

    @staticmethod
    def _reap_candidate(meta, now):
        """True when task.json says this Build is idle with an undelivered
        prompt. `prompt_delivered` must be literally False: absent means
        delivery is still in flight (or the Build predates the field), and
        True means the prompt landed."""
        if meta.get('status') != 'waiting-for-input':
            return False
        if meta.get('prompt_delivered') is not False:
            return False
        # A prompt that MAY have been sent is never re-pasted (#1134 review).
        if meta.get('prompt_delivery_unknown'):
            return False
        # A follow-up the server pasted AND submitted means someone is driving
        # this session: re-pasting the original prompt on top of that work, or
        # killing the session under it, would be the reaper's own damage.
        if meta.get('followups'):
            return False
        idle_since = meta.get('last_activity_at') or 0
        return now - idle_since >= ClaudeTaskManager.PROMPT_REAP_GRACE

    @staticmethod
    def _redeliver_prompt(task_id, task_dir, meta):
        """Run one re-delivery attempt and record the verdict. Blocking; the
        reaper calls it from a daemon thread."""
        session_name = meta.get('tmux_session') or f'kube-coder-{task_id}'
        try:
            delivered, saw_dialog = ClaudeTaskManager._deliver_launch_prompt(
                session_name, os.path.join(task_dir, 'prompt.txt'),
                f'prompt-{task_id}',
                expect_composer=(meta.get('assistant') == 'claude'))
        except Exception as e:
            legacy_log('workspace', f'[prompt-reaper] {task_id}: redelivery raised: {e}',
                  file=sys.stderr)
            delivered, saw_dialog = False, False
        finally:
            with ClaudeTaskManager._redelivering_lock:
                ClaudeTaskManager._redelivering.discard(task_id)

        def record(m):
            if m.get('status') not in task_status.LIVE_STATUSES:
                return False
            if delivered:
                m['prompt_delivered'] = True
                m['prompt_redelivered_at'] = time.time()
            elif delivered is None:
                m.update(ClaudeTaskManager._launch_delivery_fields(None, False))
            if saw_dialog:
                m['trust_dialog_answered'] = True

        try:
            ClaudeTaskManager._atomic_update_meta(task_dir, record)
        except Exception as e:
            legacy_log('workspace', f'[prompt-reaper] {task_id}: could not record redelivery: {e}',
                  file=sys.stderr)
        legacy_log('workspace', f'[prompt-reaper] {task_id}: redelivery '
              f'{"succeeded" if delivered else "failed" if delivered is False else "may have been sent"} (#813)',
              file=sys.stderr)
        return delivered

    @staticmethod
    def _fail_undelivered(task_id, task_dir, meta, attempts):
        """Mark an unrecoverable Build `error` and free its tmux slot."""
        failed_at = time.time()
        reason = (f'the initial prompt was never delivered to the agent after '
                  f'{attempts} re-delivery attempt(s)')

        def still_undelivered(m):
            # The Build may have recovered while the reaper was deciding.
            return (m.get('status') == 'waiting-for-input'
                    and m.get('prompt_delivered') is False)

        _, moved = ClaudeTaskManager._transition(
            task_dir, 'error', guard=still_undelivered, at=failed_at,
            fields={'error': reason, 'prompt_undelivered_reaped_at': failed_at,
                    'failure_class': 'harness'},
            end_session=True)
        if not moved:
            return False
        legacy_log('workspace', f'[prompt-reaper] {task_id}: failed -- {reason} (#813)',
              file=sys.stderr)
        return True

    @staticmethod
    def reap_undelivered(now=None):
        """One reaper pass. Returns `{'retried': n, 'errored': n}`.

        Each idle Build with `prompt_delivered is False` gets up to
        PROMPT_REAP_RETRIES re-deliveries, PROMPT_REAP_RETRY_GAP apart; the
        pass after the last one fails it and kills its session. Attempts are
        counted in task.json BEFORE they run, so a crash mid-delivery still
        spends the attempt and the loop cannot go on forever.
        """
        ClaudeTaskManager.ensure_tasks_dir()
        now = time.time() if now is None else now
        out = {'retried': 0, 'errored': 0}
        try:
            entries = sorted(os.listdir(ClaudeTaskManager.TASKS_DIR), reverse=True)
        except OSError:
            return out
        for entry in entries:
            task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, entry)
            try:
                with open(os.path.join(task_dir, 'task.json')) as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict) or \
                    not ClaudeTaskManager._reap_candidate(meta, now):
                continue
            # A Build started without a first message has nothing to deliver;
            # Builds launched before the launch path learned that still carry
            # `prompt_delivered: False`, so settle them here instead of
            # erroring a session the user is typing into.
            if ClaudeTaskManager._prompt_file_empty(
                    os.path.join(task_dir, 'prompt.txt')):
                ClaudeTaskManager._atomic_update_meta(
                    task_dir,
                    lambda m: m.__setitem__('prompt_delivered', True)
                    if m.get('prompt_delivered') is False else False)
                continue
            task_id = meta.get('task_id') or entry
            with ClaudeTaskManager._redelivering_lock:
                if task_id in ClaudeTaskManager._redelivering:
                    continue
            session_name = meta.get('tmux_session') or f'kube-coder-{task_id}'
            alive = subprocess.run(['tmux', 'has-session', '-t', session_name],
                                   capture_output=True, text=True)
            if alive.returncode != 0:
                continue  # the reconciler settles a gone session
            attempts = int(meta.get('prompt_redelivery_attempts') or 0)
            if attempts >= ClaudeTaskManager.PROMPT_REAP_RETRIES:
                if ClaudeTaskManager._fail_undelivered(
                        task_id, task_dir, meta, attempts):
                    out['errored'] += 1
                continue
            last = float(meta.get('prompt_redelivery_at') or 0)
            if now - last < ClaudeTaskManager.PROMPT_REAP_RETRY_GAP:
                continue

            def spend(m, _now=now):
                if m.get('status') != 'waiting-for-input' or \
                        m.get('prompt_delivered') is not False:
                    return False
                m['prompt_redelivery_attempts'] = \
                    int(m.get('prompt_redelivery_attempts') or 0) + 1
                m['prompt_redelivery_at'] = _now

            updated = ClaudeTaskManager._atomic_update_meta(task_dir, spend)
            if updated is None or \
                    updated.get('prompt_redelivery_at') != now:
                continue
            with ClaudeTaskManager._redelivering_lock:
                ClaudeTaskManager._redelivering.add(task_id)
            legacy_log('workspace', f'[prompt-reaper] {task_id}: idle with an undelivered prompt; '
                  f'redelivery {updated["prompt_redelivery_attempts"]}/'
                  f'{ClaudeTaskManager.PROMPT_REAP_RETRIES} (#813)',
                  file=sys.stderr)
            threading.Thread(
                target=ClaudeTaskManager._redeliver_prompt,
                args=(task_id, task_dir, updated), daemon=True,
            ).start()
            out['retried'] += 1
        return out

    # ── Idle-session reaper (#928) ───────────────────────────────────────
    # A Build that finished its turn parks on `waiting-for-input` with its
    # REPL (about 450 MB) still open, for hours. The reaper closes such a
    # session after a TTL and marks the Build `parked`: the tmux session goes,
    # the transcript and task.json stay, and sending it a message (or POST
    # /resume) reopens it with `claude --resume` in the same folder.
    #
    # As with #813, every decision rests on what task.json records -- status,
    # waiting_reason and the activity timestamps -- never on screen text. The
    # two checks that are not task.json are safety gates only: git (never
    # close an agent whose folder holds uncommitted or unpushed work) and
    # tmux's own attached-client count (never close a session someone is
    # watching).

    #: Seconds a Build may sit `waiting-for-input` with reason `idle` before
    #: its session is closed. 0 turns this half of the reaper off.
    IDLE_SESSION_TTL = _env_number.__func__('KC_IDLE_SESSION_TTL_S', 1800)

    #: The same for reason `question` -- a Build blocked on the user. Longer,
    #: because someone is expected to answer; still closed eventually, since
    #: the question survives in the transcript. 0 turns this half off.
    IDLE_QUESTION_TTL = _env_number.__func__('KC_IDLE_QUESTION_TTL_S', 21600)

    _resuming = set()
    _resuming_lock = threading.Lock()

    @staticmethod
    def resume_session_id(meta):
        """The Claude session a parked Build would reopen, or '' when it
        cannot be resumed. Only Claude Code Builds launched with a pinned
        session id (or themselves resumed from one) qualify: every other CLI
        loses its context when its process goes, so closing it would be
        closing it for good."""
        if meta.get('assistant') != 'claude' or meta.get('kind') == 'terminal':
            return ''
        for key in ('claude_session_id', 'resumed_session_id'):
            sid = meta.get(key) or ''
            if _valid_uuid(sid):
                return sid
        return ''

    @staticmethod
    def _park_ttl(meta):
        """The idle TTL for this Build's waiting reason; 0 = never park.
        `trust_dialog` and `undelivered` are the #813 reaper's to settle."""
        reason = meta.get('waiting_reason')
        if reason == 'idle':
            return ClaudeTaskManager.IDLE_SESSION_TTL
        if reason == 'question':
            return ClaudeTaskManager.IDLE_QUESTION_TTL
        return 0

    @staticmethod
    def _idle_since(meta):
        """The last moment task.json saw this Build do or receive anything."""
        moments = [meta.get('last_activity_at'), meta.get('created_at'),
                   meta.get('resumed_at')]
        moments += [f.get('sent_at') for f in (meta.get('followups') or [])
                    if isinstance(f, dict)]
        return max([float(t) for t in moments
                    if isinstance(t, (int, float))] or [0.0])

    @staticmethod
    def _park_candidate(meta, now):
        """True when task.json says this Build has idled past its TTL and could
        be resumed if closed. Board-bound Builds are left alone: a board run's
        worker context is issued at launch and cannot be re-issued on resume."""
        cls = ClaudeTaskManager
        if meta.get('status') != task_status.WAITING:
            return False
        if meta.get('board_id'):
            return False
        ttl = cls._park_ttl(meta)
        if ttl <= 0:
            return False
        if not cls.resume_session_id(meta):
            return False
        return now - cls._idle_since(meta) >= ttl

    @staticmethod
    def _session_attached(session_name):
        """Whether a client is attached to the session. True when tmux cannot
        say: an answer we could not get must not read as "nobody watching"."""
        try:
            r = subprocess.run(
                ['tmux', 'display-message', '-p', '-t', session_name,
                 '#{session_attached}'],
                capture_output=True, text=True)
        except OSError:
            return True
        if r.returncode != 0:
            return True
        try:
            return int((r.stdout or '').strip() or '0') > 0
        except ValueError:
            return True

    @staticmethod
    def _park(task_id, task_dir, meta, now):
        """Close one idle Build's session and mark it `parked`. False when the
        Build moved on while the reaper was deciding."""
        cls = ClaudeTaskManager
        reason = meta.get('waiting_reason')
        seen = (meta.get('last_activity_at'), len(meta.get('followups') or []))

        def unchanged(m):
            return (m.get('status') == task_status.WAITING
                    and m.get('waiting_reason') == reason
                    and (m.get('last_activity_at'),
                         len(m.get('followups') or [])) == seen)

        _, moved = cls._transition(
            task_dir, task_status.PARKED, guard=unchanged, at=now,
            fields={'parked_at': now, 'parked_reason': reason,
                    'parked_idle_s': round(now - cls._idle_since(meta))},
            end_session=True)
        if moved:
            legacy_log('workspace', f'[idle-reaper] {task_id}: closed the session after '
                  f'{round(now - cls._idle_since(meta))}s waiting ({reason}); '
                  'parked, resumable (#928)', file=sys.stderr)
        return moved

    @staticmethod
    def park_idle(now=None):
        """One idle-reaper pass. Returns `{'parked': n, 'kept': {reason: n}}`.

        `kept` counts candidates that were past their TTL but held back --
        attached, unsaved work in their folder -- so a status endpoint can
        say why a long-idle session is still open.
        """
        cls = ClaudeTaskManager
        cls.ensure_tasks_dir()
        now = time.time() if now is None else now
        out = {'parked': 0, 'kept': {}}

        def keep(why):
            out['kept'][why] = out['kept'].get(why, 0) + 1

        if cls.IDLE_SESSION_TTL <= 0 and cls.IDLE_QUESTION_TTL <= 0:
            return out
        try:
            entries = sorted(os.listdir(cls.TASKS_DIR), reverse=True)
        except OSError:
            return out
        for entry in entries:
            task_dir = os.path.join(cls.TASKS_DIR, entry)
            try:
                with open(os.path.join(task_dir, 'task.json')) as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict) or not cls._park_candidate(meta, now):
                continue
            task_id = meta.get('task_id') or entry
            if task_id in cls._launching:
                continue
            with cls._resuming_lock:
                if task_id in cls._resuming:
                    continue
            if not cls._claude_supports_resume():
                keep('resume_unsupported')
                continue
            session_name = meta.get('tmux_session') or f'kube-coder-{task_id}'
            alive = subprocess.run(['tmux', 'has-session', '-t', session_name],
                                   capture_output=True, text=True)
            if alive.returncode != 0:
                continue  # the reconciler settles a gone session
            if cls._session_attached(session_name):
                keep('attached')
                continue
            unsaved = worktrees.unsaved_work(meta.get('workdir') or '')
            if unsaved:
                keep(unsaved)
                continue
            if cls._park(task_id, task_dir, meta, now):
                out['parked'] += 1
        return out

    @staticmethod
    def resume_task(task_id, prompt=None, actor='user'):
        """Reopen a parked Build's session in place. Returns `(meta, error)`.

        The Build keeps its id, folder, worktree and transcript: the CLI is
        relaunched with `--resume` on the session it was parked with, under
        the same tmux name and environment. `prompt`, when given, is
        delivered once the composer is up and recorded as a follow-up.

        The session is started BEFORE the status moves, so a failed launch
        leaves the Build parked and resumable rather than `running` with
        nothing behind it. `error` is 'Task not found', 'not_parked',
        'not_resumable', 'busy' (a resume already in flight), 'at_capacity'
        (meta is then the 429 refusal) or a launch failure.
        """
        cls = ClaudeTaskManager
        if not re.fullmatch(r'[A-Za-z0-9_-]+', task_id or ''):
            return None, 'Task not found'
        task_dir = os.path.join(cls.TASKS_DIR, task_id)
        meta = cls.read_meta(task_id)
        if meta is None:
            return None, 'Task not found'
        if meta.get('status') not in task_status.RESUMABLE_STATUSES:
            return None, 'not_parked'
        sid = cls.resume_session_id(meta)
        if not sid or not cls._claude_supports_resume():
            return None, 'not_resumable'
        wt = meta.get('worktree') if isinstance(meta.get('worktree'), dict) else None
        if wt and wt.get('removed_at'):
            return None, 'its worktree has been removed'
        workdir = meta.get('workdir') or '/home/dev'
        if not os.path.isdir(workdir):
            return None, f'{workdir} no longer exists'
        if cls.at_capacity()[0]:
            return cls._capacity_rejection(), 'at_capacity'
        if _spend_caps is not None and _server is not None:
            decision = _spend_caps.enforce_for_server(
                _server, action='resume_task',
                project_id=meta.get('project_id'), workdir=workdir,
                assistant=meta.get('assistant'))
            if decision.get('outcome') == 'deny':
                return cls._spend_cap_rejection(decision), 'spend_cap_exceeded'
        with cls._resuming_lock:
            if task_id in cls._resuming:
                return None, 'busy'
            cls._resuming.add(task_id)
        cls._launching.add(task_id)
        try:
            return cls._relaunch_parked(task_id, task_dir, meta, sid, wt,
                                        workdir, prompt, actor=actor)
        finally:
            cls._launching.discard(task_id)
            with cls._resuming_lock:
                cls._resuming.discard(task_id)

    @staticmethod
    def _relaunch_parked(task_id, task_dir, meta, sid, wt, workdir, prompt, actor='user'):
        cls = ClaudeTaskManager
        session_name = meta.get('tmux_session') or f'kube-coder-{task_id}'
        effort = meta.get('effort') or ''
        source_workdir = (wt or {}).get('source_workdir') or workdir
        cls._ensure_claude_trust(workdir,
                                 reject_api_key=cls._api_key_to_reject())
        cli_cmd = cls.assistant_command(
            'claude', auto_approve=bool(meta.get('auto_approve')),
            model=meta.get('model') or '', effort=effort,
            resume_session_id=sid)
        env = cls._session_env_args(
            'claude', effort, source_workdir, wt,
            board_id=meta.get('board_id') or '',
            board_item_id=meta.get('board_item_id') or '')
        # Clear any exit_code left by an earlier run/park so a crash or pod
        # restart on the resumed session cannot inherit a stale exit status.
        try:
            os.remove(task_status.exit_code_path(task_dir))
        except FileNotFoundError:
            pass
        tmux_cmd = [
            'tmux', 'new-session', '-d', '-s', session_name,
            '-x', '220', '-y', '50',
            *cls._task_env_args(task_id, task_dir), *env,
            'bash', '-lc', task_status.launch_shell_command(workdir, cli_cmd, task_dir),
        ]
        result = worktrees.launch_writer(
            workdir, tmux_cmd, runner=subprocess.run,
            wt_root=WorktreeManager.root(), capture_output=True, text=True)
        if result.returncode != 0:
            return None, (result.stderr or '').strip() or 'tmux refused the session'
        subprocess.run(
            ['tmux', 'pipe-pane', '-o', '-t', session_name,
             f'cat >> {_shell_quote(os.path.join(task_dir, "output.log"))}'],
            capture_output=True, text=True)

        now = time.time()
        boot = cls.boot_id()

        def claim(m):
            if m.get('status') not in task_status.RESUMABLE_STATUSES:
                return False
            m.setdefault('resumes', []).append({
                'at': now, 'parked_at': m.get('parked_at'),
                'parked_reason': m.get('parked_reason')})
            for key in ('parked_at', 'parked_reason', 'parked_idle_s'):
                m.pop(key, None)
            m['resumed_at'] = now
            m['last_activity_at'] = now
            m.pop('pane_hash', None)
            if boot:
                m['boot_id'] = boot   # a restart after this is detectable (#792)
            if prompt:
                m.setdefault('followups', []).append(
                    {'prompt': prompt, 'sent_at': now, 'resumed': True, 'actor': actor})

        prev_status = meta.get('status') or 'parked'
        prev_parked_reason = meta.get('parked_reason') or ''
        prev_term_reason = meta.get('termination_reason') or ''
        updated, moved = cls._transition(task_dir, task_status.RUNNING,
                                         record=claim)
        if not moved:
            # Deleted (or resumed by someone else) while we launched.
            cls._end_session({'tmux_session': session_name}, task_id)
            return None, 'not_parked'
        if _INTERVENTIONS_AVAILABLE:
            ti.record_event(
                task_dir, 'resume', actor=actor,
                detail={
                    'from_status': prev_status,
                    'parked_reason': prev_parked_reason,
                    'termination_reason': prev_term_reason,
                    'has_prompt': bool(prompt),
                },
                now=now,
            )
        legacy_log('workspace', f'[idle-reaper] {task_id}: resumed session {sid} (#928)',
              file=sys.stderr)
        if prompt:
            prompt_file = os.path.join(task_dir, 'resume-prompt.txt')
            with open(prompt_file, 'w') as f:
                f.write(prompt)
            threading.Thread(
                target=cls._deliver_resume_prompt,
                args=(task_id, task_dir, session_name, prompt_file),
                daemon=True).start()
        return updated, None

    @staticmethod
    def _deliver_resume_prompt(task_id, task_dir, session_name, prompt_file):
        try:
            delivered, _ = ClaudeTaskManager._deliver_launch_prompt(
                session_name, prompt_file, f'resume-{task_id}',
                expect_composer=True)
        except Exception as e:
            legacy_log('workspace', f'[idle-reaper] {task_id}: resume prompt raised: {e}',
                  file=sys.stderr)
            delivered = False
        try:
            ClaudeTaskManager._atomic_update_meta(
                task_dir,
                lambda m: m.__setitem__('resume_prompt_delivered', delivered))
        except Exception as e:
            legacy_log('workspace', f'[idle-reaper] {task_id}: could not record delivery: {e}',
                  file=sys.stderr)

    # ── Continue a Build a restart stopped (#957) ────────────────────────
    #
    # `terminated` is terminal and stays so: Continue starts a NEW Build in
    # the same folder, with the original task, the old progress note and the
    # git state in its prompt (task_continue.build_prompt). Always a fresh
    # agent, so its tokens, trace and outcome are recorded like any Build.

    _continuing = set()
    _continuing_lock = threading.Lock()

    #: create_task refusal codes that keep their own user-facing message.
    _CONTINUE_PASSTHROUGH = frozenset(('at_capacity', 'worktree_cap', 'spend_cap_exceeded'))

    @staticmethod
    def continue_task(task_id, actor='user'):
        """Continue a `terminated` Build. Returns `(meta, code)`.

        Success: the new Build's meta and None. Failure: a
        `task_continue.ERRORS` code, with meta None, or a dict naming a
        related Build: the existing continuation for `already_continued`,
        the new Build that failed to launch for `launch_failed`.
        """
        cls = ClaudeTaskManager
        if not isinstance(task_id, str) or not cls._TASK_ID_RE.fullmatch(task_id):
            return None, 'not_found'
        with cls._continuing_lock:
            if task_id in cls._continuing:
                return None, 'busy'
            cls._continuing.add(task_id)
        try:
            return cls._continue_unguarded(task_id, actor)
        finally:
            with cls._continuing_lock:
                cls._continuing.discard(task_id)

    @staticmethod
    def _continue_unguarded(task_id, actor):
        cls = ClaudeTaskManager
        old_dir = os.path.join(cls.TASKS_DIR, task_id)
        meta = cls.read_meta(task_id)
        if meta is None:
            return None, 'not_found'
        # A Build nobody has looked at since the restart still reads
        # `running` on disk; the reconcile is what turns it `terminated`.
        cls._reconcile_status(meta, old_dir)
        code = task_continue.refusal(meta)
        if code == 'already_continued':
            return {'task_id': meta.get('continued_by')}, code
        if code:
            return None, code
        assistant = meta.get('assistant') or None
        if assistant and cls.assistant_not_ready_error(assistant):
            return None, 'agent_not_ready'
        where, code = task_continue.placement(meta)
        if code:
            return None, code

        prompt = task_continue.build_prompt(
            meta, task_continue.read_progress(old_dir), task_continue.git_state(meta))
        # The old Build's webhook (response_url) is deliberately not carried
        # over: it was already told `terminated`, and a second delivery for a
        # different task id would surprise the receiver.
        new = ClaudeTaskManager.create_task(
            prompt,
            auto_approve=bool(meta.get('auto_approve')),
            assistant=assistant,
            model=meta.get('model') or None,
            effort=meta.get('effort') or None,
            project_id=meta.get('project_id') or None,
            parent_task_id=meta.get('parent_task_id') or None,
            origin_thread_id=meta.get('origin_thread_id') or None,
            **where)
        new = new if isinstance(new, dict) else {}
        new_id = new.get('task_id')
        if not new_id:
            refused = new.get('code') or ''
            legacy_log('workspace', f'[continue] {task_id} failed: create refused '
                       f'({new.get("status")}/{refused}): {new.get("error")}')
            if refused in cls._CONTINUE_PASSTHROUGH:
                return None, refused
            if refused == 'busy':
                return None, 'folder_in_use'
            return None, 'launch_failed'
        if new.get('status') == 'error':
            legacy_log('workspace', f'[continue] {task_id} failed: new build {new_id} '
                       f'did not launch: {new.get("error")}')
            return new, 'launch_failed'

        cls._link_continuation(task_id, old_dir, meta, new_id, actor)
        legacy_log('workspace', f'[continue] {task_id} -> {new_id}')
        return cls.read_meta(new_id) or new, None

    @staticmethod
    def _link_continuation(old_id, old_dir, old_meta, new_id, actor):
        """Bookkeeping once the new Build is running: the intervention, the
        two links, the title. Each step logs and never raises, because the
        new Build is already working and the click must not read as failed.

        The intervention is recorded FIRST: it re-syncs a summary into
        task.json without the meta lock, and the `continued_by` written after
        it (under the lock) is what blocks a second Continue.
        """
        cls = ClaudeTaskManager
        if _INTERVENTIONS_AVAILABLE:
            try:
                ti.record_event(old_dir, 'resume', actor=actor, detail={
                    'from_status': 'terminated',
                    'termination_reason': old_meta.get('termination_reason') or '',
                    'continued_in': new_id,
                })
            except Exception as e:
                legacy_log('workspace', f'[continue] {old_id}: recording the intervention failed: {e}')

        def mark_old(m):
            m['continued_by'] = new_id

        def mark_new(m):
            m['continued_from'] = old_id
            m['original_prompt'] = task_continue.original_prompt(old_meta)
            m['name'] = task_continue.continued_name(old_meta)

        for task_dir, mutate, field in (
                (old_dir, mark_old, 'continued_by'),
                (os.path.join(cls.TASKS_DIR, new_id), mark_new, 'continued_from')):
            try:
                if cls._atomic_update_meta(task_dir, mutate) is None:
                    raise OSError('task.json is gone')
            except Exception as e:
                legacy_log('workspace', f'[continue] {old_id}: writing {field} failed: {e}')

    @staticmethod
    def task_status(task_id):
        """Just the reconciled status string, or None if the task is gone.

        `get_task` shells out to `tmux capture-pane` and parses the screen for
        a pending prompt; that is right for rendering task detail and wrong for
        a poll loop watching twenty board workers every few seconds. This does
        the same reconcile — so a finished tmux session still flips to
        `completed` and quiescence still derives `waiting-for-input` — and
        nothing else.
        """
        # Task ids are [A-Za-z0-9_-]; refuse anything else so a caller-supplied
        # id can never traverse out of TASKS_DIR.
        if not re.fullmatch(r'[A-Za-z0-9_-]+', task_id or ''):
            return None
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        meta_path = os.path.join(task_dir, 'task.json')
        if not os.path.isfile(meta_path):
            return None
        try:
            with open(meta_path) as f:
                meta = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None
        ClaudeTaskManager._reconcile_status(meta, task_dir)
        return meta.get('status', 'unknown')

    _TASK_ID_RE = re.compile(r'[A-Za-z0-9_-]+')

    @staticmethod
    def read_meta(task_id):
        """task.json as stored — no reconcile, no tmux capture. For callers
        that need a Build's workdir / worktree / session id many times over
        (the review list, a send-back, the worktree sweep) where `get_task`'s
        `capture-pane` per call would be the whole cost. None when absent."""
        if not isinstance(task_id, str) or \
                not ClaudeTaskManager._TASK_ID_RE.fullmatch(task_id):
            return None
        try:
            with open(os.path.join(ClaudeTaskManager.TASKS_DIR, task_id,
                                   'task.json'), encoding='utf-8') as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return None
        return meta if isinstance(meta, dict) else None

    @staticmethod
    def get_task(task_id):
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        meta_path = os.path.join(task_dir, 'task.json')
        if not os.path.isfile(meta_path):
            return None
        with open(meta_path, 'r') as f:
            meta = json.load(f)
        ClaudeTaskManager._reconcile_status(meta, task_dir)
        ClaudeTaskManager._deliveries_view(task_id, meta)
        if not provider_auth.current(meta):
            meta.pop('auth_required', None)   # history, not a sign-in to ask for

        # Parallel isolated Build overlap / merge-conflict prediction (#945).
        if _WORKTREE_CONFLICTS_AVAILABLE and isinstance(meta.get('worktree'), dict):
            ov = worktree_conflicts.safe_for_task(
                task_id, ClaudeTaskManager.TASKS_DIR,
                on_error=lambda e: legacy_log(
                    'workspace', f'[task_manager] overlap check failed for {task_id}: {e}',
                    file=sys.stderr),
            )
            if ov is not None:
                meta['overlaps'] = ov

        # Token spend (#574): the public ledger replaces the stored one, and the
        # private resume state (byte offsets, dedupe ring) never goes on the wire.
        meta.pop('usage_ingest', None)
        usage_view = ClaudeTaskManager.usage_view(meta)
        if usage_view is not None:
            meta['usage'] = usage_view
        if _TOOL_TRACE_AVAILABLE and _TOKEN_USAGE_AVAILABLE:
            meta['trace'] = tt.trace_view(meta, tu.is_instrumented)
        meta['auto_approve'] = bool(meta.get('auto_approve'))
        meta['privileged_ops'] = list(meta.get('privileged_ops') or [])
        # #957: the server alone decides, so web and phone never re-derive it.
        meta['can_continue'] = task_continue.refusal(meta) is None
        if _TASK_OUTCOME_AVAILABLE:
            meta['outcome'] = to.evaluate_outcome(
                meta, tt.load_trace(task_dir) if _TOOL_TRACE_AVAILABLE else None)
            if not meta.get('failure_class') and meta.get('status') in task_status.FAILED_STATUSES:
                meta['failure_class'] = to.classify_server_failure(meta)

        # Get recent output from live tmux pane or fallback to log file
        recent_output = ''
        session_name = meta.get('tmux_session', f'kube-coder-{task_id}')
        result = subprocess.run(
            ['tmux', 'capture-pane', '-J', '-t', session_name, '-p', '-S', '-50'],
            capture_output=True, text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            recent_output = result.stdout
        meta['recent_output'] = recent_output
        # Structured interactive prompt (numbered permission menu / yes-no) the
        # dashboard renders as tappable quick-reply buttons (issue #204). Wrapped
        # so a parser hiccup never breaks task-detail; None means "no buttons".
        try:
            meta['pending_prompt'] = parse_screen_prompt(recent_output)
        except Exception:
            meta['pending_prompt'] = None
        ClaudeTaskManager._apply_detected_prompt(meta, meta['pending_prompt'])
        return meta

    @staticmethod
    def get_task_output(task_id, tail=None, ansi=False):
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        meta_path = os.path.join(task_dir, 'task.json')
        if not os.path.isfile(meta_path):
            return None

        with open(meta_path, 'r') as f:
            meta = json.load(f)

        # For live sessions, capture the tmux pane content. `-e` preserves the
        # SGR color escape sequences so a client that renders ANSI (the mobile
        # app) gets syntax-highlighted output; without it tmux emits plain text.
        session_name = meta.get('tmux_session', f'kube-coder-{task_id}')
        # -J joins wrapped lines, so URLs the assistant prints that overflow the
        # 220-col pane come back as one logical line — critical for the SPA's
        # URL-detection strip in the Terminal tab.
        cmd = ['tmux', 'capture-pane', '-J', '-t', session_name, '-p', '-S', '-200']
        if ansi:
            cmd.insert(1, '-e')
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode == 0 and result.stdout.strip():
            output = result.stdout
            if tail:
                lines = output.split('\n')
                return '\n'.join(lines[-tail:])
            return output

        # Fallback to output.log if session is gone (raw stream — has ANSI; strip
        # unless the caller asked to keep it).
        output_path = os.path.join(task_dir, 'output.log')
        if os.path.exists(output_path):
            with open(output_path, 'r', errors='replace') as f:
                raw = ''.join(f.readlines()[-tail:]) if tail else f.read()
            return raw if ansi else strip_ansi(raw)
        return '(no output available)'

    # ── Follow-up delivery (#927) ────────────────────────────────────────
    # A follow-up used to be fire-and-hope: the HTTP call held the paste and
    # submit (a minute or more on a slow TUI), a client that gave up first saw
    # a bare timeout, and the server carried on pasting behind its back. Each
    # follow-up now gets a delivery record on the task, one delivery runs per
    # Build at a time, and a caller can either wait for the outcome or take
    # the delivery id and read it back.

    #: Delivery records kept on a task: enough to answer "what happened to
    #: the one I just sent", not a history (`followups[]` is that).
    DELIVERY_HISTORY = 20

    #: How long a key that was delivered keeps a repeat of it from being sent
    #: again. A retried request is seconds-to-minutes late; a deliberate
    #: second "carry on" an hour later is a new message.
    FOLLOWUP_DEDUPE_WINDOW = float(
        os.environ.get('KC_FOLLOWUP_DEDUPE_WINDOW', '900'))

    #: Delivery states on top of `_deliver_prompt_outcome`'s.
    PENDING = 'pending'          # being delivered right now
    PASTED = 'pasted'            # submit=False: in the box, by request
    RESUMED = 'resumed'          # a parked Build was resumed with it (#928)
    INTERRUPTED = 'interrupted'  # pending when the server process went away

    #: States a repeat of the same idempotency key must NOT send again: it
    #: is on its way, already sent, or we cannot tell whether it was.
    _DELIVERY_HOLDS_KEY = ('pending', 'delivered', 'pasted', 'resumed',
                           'unknown', 'interrupted')

    #: Task id -> the delivery id in flight for it. In-process on purpose: a
    #: restart ends every delivery with it, which is what lets a `pending`
    #: record with no entry here be reported as `interrupted`.
    _active_deliveries = {}
    _delivery_lock = threading.Lock()

    @staticmethod
    def delivery_budget():
        """Seconds one follow-up delivery can take, worst case, by design.

        Built from the same constants `_deliver_prompt_outcome` spends: the
        appear budget once, then each re-paste's floor, release settle, box
        clear and submit nudges. A caller that waits less than this is the
        30 s client of #927 giving up on a delivery still in progress.
        """
        cls = ClaudeTaskManager
        submit = cls.SUBMIT_ENTER_TRIES * (
            cls.SUBMIT_CONFIRM_TIMEOUT + cls.SUBMIT_ESCAPE_SETTLE
            + 2 * cls.PASTE_POLL_INTERVAL)
        clear = (len(cls.COMPOSER_CLEAR_KEYS) + 1) * 0.5
        retry = cls.PASTE_RETRY_FLOOR + cls.PASTE_END_SETTLE + clear + submit
        # 3 attempts, the default; tmux round-trips are the margin.
        return round(cls.PASTE_APPEAR_TIMEOUT + cls.PASTE_END_SETTLE + submit
                     + 2 * retry + 10.0, 1)

    @staticmethod
    def _delivery_view(task_id, d):
        """A delivery record as a caller should read it."""
        view = dict(d)
        if view.get('state') == ClaudeTaskManager.PENDING and \
                ClaudeTaskManager._active_deliveries.get(task_id) != view.get('id'):
            view['state'] = ClaudeTaskManager.INTERRUPTED
            view['reason'] = ('the dashboard server restarted while this was '
                              'being delivered; read the task\'s input box '
                              'before sending it again')
        return view

    @staticmethod
    def _deliveries_view(task_id, meta):
        if meta.get('deliveries'):
            meta['deliveries'] = [ClaudeTaskManager._delivery_view(task_id, d)
                                  for d in meta['deliveries']]
        return meta

    @staticmethod
    def get_delivery(task_id, delivery_id):
        """`(delivery, task_status)` for one follow-up delivery, or None."""
        meta_path = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id,
                                 'task.json')
        try:
            with open(meta_path) as f:
                meta = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None
        for d in meta.get('deliveries') or []:
            if d.get('id') == delivery_id:
                return (ClaudeTaskManager._delivery_view(task_id, d),
                        meta.get('status'))
        return None

    @staticmethod
    def delivery_error_text(delivery):
        """What a failed delivery left the task holding, as one sentence."""
        cls = ClaudeTaskManager
        state = (delivery or {}).get('state')
        reason = (delivery or {}).get('reason') or 'no reason recorded'
        if state == cls.LEFT_UNSENT:
            return ('Follow-up left UNSENT in the input box: ' + reason + '. '
                    'Nothing was submitted. Press Enter in the task terminal to '
                    'send it, or send it again: the box is emptied before the '
                    'next paste.')
        if state == cls.NOT_DELIVERED:
            return ('Follow-up not delivered: ' + reason + '. The input box '
                    'does not hold it and nothing was submitted, so it is safe '
                    'to send again.')
        if state == cls.INTERRUPTED:
            return 'Follow-up delivery interrupted: ' + reason + '.'
        if state == cls.PENDING:
            return ('Follow-up still being delivered (' + reason + '). Do '
                    'not send it again; read delivery '
                    + str(delivery.get('id')) + ' for its outcome.')
        return ('Follow-up delivery failed and the input box could not be '
                'read: ' + reason + '. Check the task terminal before sending '
                'it again.')

    @staticmethod
    def _claim_delivery(task_id, task_dir, prompt, submit, key):
        """Start a delivery record, or say why this request must not start one.

        Returns `(delivery, why)`: `why` is None for a new delivery (now the
        task's active one), `'duplicate'` when an earlier delivery of the same
        `key` answers this request, `'busy'` when another follow-up to this
        Build is still being pasted -- pasting a second one into the same box
        is how copies stack -- and `'gone'` when the task vanished.
        """
        cls = ClaudeTaskManager
        now = time.time()
        with cls._delivery_lock:
            try:
                with open(os.path.join(task_dir, 'task.json')) as f:
                    meta = json.load(f)
            except (OSError, json.JSONDecodeError):
                return None, 'gone'
            records = meta.get('deliveries') or []
            if key:
                for d in reversed(records):
                    if d.get('key') != key:
                        continue
                    view = cls._delivery_view(task_id, d)
                    at = d.get('finished_at') or d.get('started_at') or now
                    if view['state'] in cls._DELIVERY_HOLDS_KEY and (
                            view['state'] == cls.PENDING
                            or now - at < cls.FOLLOWUP_DEDUPE_WINDOW):
                        return view, 'duplicate'
                    break  # left unsent / not delivered: a retry is safe
            active = cls._active_deliveries.get(task_id)
            if active:
                for d in records:
                    if d.get('id') == active:
                        return cls._delivery_view(task_id, d), 'busy'
                return {'id': active, 'state': cls.PENDING}, 'busy'
            delivery = {
                'id': 'dlv-' + secrets.token_hex(6),
                'state': cls.PENDING,
                'reason': 'pasting into the input box',
                'submit': bool(submit),
                'started_at': now,
                'prompt_chars': len(prompt),
                'prompt_sha256': hashlib.sha256(
                    prompt.encode('utf-8')).hexdigest()[:16],
            }
            if key:
                delivery['key'] = key

            def add(m):
                m['deliveries'] = ((m.get('deliveries') or [])
                                   + [delivery])[-cls.DELIVERY_HISTORY:]

            if cls._atomic_update_meta(task_dir, add) is None:
                return None, 'gone'
            cls._active_deliveries[task_id] = delivery['id']
        return dict(delivery), None

    @staticmethod
    def _finish_delivery(task_id, task_dir, delivery_id, state, reason):
        """Record a delivery's outcome and release the Build for the next one.

        Returns the task as it now stands (None if it is gone)."""
        cls = ClaudeTaskManager
        now = time.time()

        def mutate(m):
            for d in m.get('deliveries') or []:
                if d.get('id') == delivery_id:
                    d.update(state=state, reason=reason, finished_at=now)

        try:
            return cls._atomic_update_meta(task_dir, mutate)
        finally:
            with cls._delivery_lock:
                if cls._active_deliveries.get(task_id) == delivery_id:
                    del cls._active_deliveries[task_id]

    @staticmethod
    def send_followup(task_id, prompt, submit=True, actor='user'):
        """Deliver a follow-up and wait for it. Returns `(task, error)`.

        The original contract, kept for in-process callers (Board runs);
        `followup` is the full one."""
        res = ClaudeTaskManager.followup(task_id, prompt, submit=submit, actor=actor)
        if res['kind'] in ('sent', 'duplicate'):
            return res['task'], None
        return None, res['error']

    @staticmethod
    def followup(task_id, prompt, submit=True, key=None, wait=True, actor='user'):
        """Deliver a follow-up prompt into a live Build (#927).

        submit=False pastes the text into the input box WITHOUT pressing Enter
        -- the dashboard's "Paste from clipboard" action, so a mobile user can
        drop text in, review it, and submit themselves.

        `key` makes the request idempotent: while a delivery of the same key
        is in flight, was delivered within `FOLLOWUP_DEDUPE_WINDOW`, or ended
        in a state nobody can vouch for, the request sends nothing and
        answers with that delivery instead. `wait=False` returns as soon as
        the delivery is claimed and runs it on a thread; the caller reads the
        outcome back with `get_delivery`.

        Returns a dict with `kind`:
          'sent'      -- delivered (task + delivery)
          'accepted'  -- wait=False: started (task + delivery, still pending)
          'duplicate' -- an earlier delivery of `key` answers it; nothing sent
          'busy'      -- another follow-up to this Build is mid-delivery
          'failed'    -- delivery ran and did not deliver; `error` says what
                         the box was left holding
          'refused'   -- not attempted (`error`): no such task, finished, ...
        """
        cls = ClaudeTaskManager
        task_dir = os.path.join(cls.TASKS_DIR, task_id)
        meta_path = os.path.join(task_dir, 'task.json')

        def result(kind, task=None, delivery=None, error=None):
            return {'kind': kind, 'task': task, 'delivery': delivery,
                    'error': error}

        if not os.path.isfile(meta_path):
            return result('refused', error='Task not found')
        with open(meta_path, 'r') as f:
            meta = json.load(f)

        # A finished Build takes no more input, even with a session still up.
        if meta.get('status') in task_status.TERMINAL_STATUSES:
            return result('refused', error='Session is no longer running')

        # A parked Build (#928) had its idle session closed; a message is how
        # it is picked up again, so sending one resumes it. A paste-only
        # request has nothing to resume FOR.
        parked = meta.get('status') in task_status.RESUMABLE_STATUSES
        if parked and not submit:
            return result('refused',
                          error='Session is parked; send a message to resume it')
        session_name = meta.get('tmux_session', f'kube-coder-{task_id}')
        if not parked:
            check = subprocess.run(
                ['tmux', 'has-session', '-t', session_name],
                capture_output=True, text=True,
            )
            if check.returncode != 0:
                return result('refused', error='Session is no longer running')

        delivery, why = cls._claim_delivery(task_id, task_dir, prompt,
                                            submit, key)
        if why == 'gone':
            return result('refused', error='Task not found')
        if why == 'duplicate':
            with open(meta_path) as f:
                task = cls._deliveries_view(task_id, json.load(f))
            return result('duplicate', task, delivery)
        if why == 'busy':
            return result('busy', delivery=delivery, error=(
                'Another follow-up to this task is still being delivered '
                f'({delivery.get("id")}); nothing was pasted. Wait for it to '
                'finish, then send this one.'))

        def run():
            return cls._run_followup(task_id, task_dir, delivery['id'],
                                     prompt, submit, parked, session_name,
                                     actor=actor, pre_meta=meta)

        if not wait:
            def background():
                try:
                    run()
                except Exception as e:  # never leave it pending forever
                    legacy_log('workspace', f'[followup] {task_id}: delivery '
                               f'{delivery["id"]} crashed: {e}',
                               file=sys.stderr)
            threading.Thread(target=background, daemon=True,
                             name=f'followup-{task_id}').start()
            with open(meta_path) as f:
                task = cls._deliveries_view(task_id, json.load(f))
            return result('accepted', task, delivery)
        return run()

    @staticmethod
    def _run_followup(task_id, task_dir, delivery_id, prompt, submit, parked,
                      session_name, actor='user', pre_meta=None):
        """The delivery itself, recorded whatever happens. See `followup`."""
        cls = ClaudeTaskManager
        finished = []

        def finish(kind, state, reason, task=None, error=None):
            finished.append(state)
            updated = cls._finish_delivery(task_id, task_dir, delivery_id,
                                           state, reason)
            view = cls.get_delivery(task_id, delivery_id)
            delivery = view[0] if view else {'id': delivery_id,
                                             'state': state, 'reason': reason}
            if kind == 'failed' and error is None:
                error = cls.delivery_error_text(delivery)
            if task is None and kind == 'sent' and updated is not None:
                task = cls._deliveries_view(task_id, updated)
            return {'kind': kind, 'task': task, 'delivery': delivery,
                    'error': error}

        try:
            if parked:
                resumed, err = cls.resume_task(task_id, prompt=prompt, actor=actor)
                if resumed is None or err:
                    text = cls.resume_error_text(err, resumed)
                    return finish('failed', cls.NOT_DELIVERED, text,
                                  error=text)
                return finish('sent', cls.RESUMED, 'the parked Build was '
                              'resumed with this message as its prompt')

            # Capture pending_prompt before pasting so permission-prompt replies
            # are logged as kind='approval' with answers_prompt (#954).
            pre_snapshot = dict(pre_meta) if isinstance(pre_meta, dict) else {}
            if pre_snapshot.get('status') == 'waiting-for-input' and not pre_snapshot.get('pending_prompt'):
                cap = subprocess.run(
                    ['tmux', 'capture-pane', '-J', '-t', session_name, '-p', '-S', '-50'],
                    capture_output=True, text=True,
                )
                if cap.returncode == 0 and cap.stdout:
                    pre_snapshot['pending_prompt'] = parse_screen_prompt(cap.stdout)

            # load-buffer + paste-buffer for clean multi-line handling. One
            # delivery per Build at a time, so the file is never shared.
            prompt_file = os.path.join(task_dir, 'followup.txt')
            with open(prompt_file, 'w') as f:
                f.write(prompt)

            # Reuse the shared paste+verify path (issue #288). The TUI is
            # already settled for a follow-up, but the verify+retry still
            # guards against a dropped paste, and Claude/OpenCode's
            # bracketed-paste Enter-absorption is handled by the nudge.
            got = cls._deliver_prompt_outcome(
                session_name, prompt_file, f'followup-{task_id}',
                submit=submit,
                dialogs=cls._dialog_mode((pre_meta or {}).get('assistant')))
            if got['state'] != cls.DELIVERED:
                return finish('failed', got['state'], got['reason'])

            # A paste (no submit) leaves the text sitting in the input box --
            # nothing was actually sent, so don't flip status, but DO log the
            # intervention in events.jsonl (#954).
            if not submit:
                if _INTERVENTIONS_AVAILABLE:
                    ti.record_event(
                        task_dir, 'followup', actor=actor,
                        detail={'prompt': prompt[:240], 'submit': False, 'delivery_id': delivery_id},
                    )
                return finish('sent', cls.PASTED,
                              'pasted into the input box; not submitted')

            # Update metadata under an exclusive lock so concurrent /message
            # calls don't drop each other's appends to followups[].
            sent_at = time.time()

            def record_followup(m):
                # The Build ended while the text was being pasted, so nothing
                # is left to read it. Refused rather than recorded: the caller
                # must hear what a session already dead at the top of this
                # call gets. Parked counts too: the idle reaper closed the
                # session while the text was being pasted (#928).
                if m.get('status') in task_status.TERMINAL_STATUSES or \
                        m.get('status') in task_status.RESUMABLE_STATUSES:
                    return False
                m.setdefault('followups', []).append(
                    {'prompt': prompt, 'sent_at': sent_at,
                     'delivery_id': delivery_id, 'actor': actor})

            updated, _ = cls._transition(
                task_dir, 'running', record=record_followup)
            if updated is not None and \
                    updated.get('status') in task_status.TERMINAL_STATUSES:
                text = 'Session is no longer running'
                return finish('failed', cls.NOT_DELIVERED,
                              'the Build ended while it was being sent',
                              error=text)
            if updated is not None and \
                    updated.get('status') in task_status.RESUMABLE_STATUSES:
                text = ('The session was closed while idle as this message '
                        'was sent; send it again to resume the Build')
                return finish('failed', cls.NOT_DELIVERED,
                              'the idle session was closed as it was sent',
                              error=text)
            if _INTERVENTIONS_AVAILABLE:
                ev_kind, ans_prompt = ti.classify_followup(pre_snapshot, prompt, submit=True)
                ti.record_event(
                    task_dir, ev_kind, actor=actor,
                    detail={'prompt': prompt[:240], 'submit': True, 'delivery_id': delivery_id},
                    answers_prompt=ans_prompt,
                    now=sent_at,
                )
            return finish('sent', cls.DELIVERED, 'submitted')
        except Exception as e:
            if not finished:
                finish('failed', cls.UNKNOWN,
                       f'the delivery crashed: {type(e).__name__}: {e}')
            raise

    @staticmethod
    def resume_error_text(err, meta=None):
        """A resume_task error code as a sentence for an API caller."""
        if err in ('at_capacity', 'spend_cap_exceeded') and meta:
            return meta.get('error')
        return {
            'not_parked': 'Task is not parked',
            'not_resumable': ('This Build cannot be resumed: only Claude Code '
                              'Builds with a recorded session can'),
            'busy': 'A resume of this Build is already in progress',
        }.get(err, err or 'Resume failed')

    @staticmethod
    def _end_session(meta, task_id):
        """Kill a Build's tmux session. A session that is already gone is fine."""
        subprocess.run(
            ['tmux', 'kill-session', '-t',
             meta.get('tmux_session') or f'kube-coder-{task_id}'],
            capture_output=True, text=True,
        )

    @staticmethod
    def complete_for_publish(task_id):
        """End a quiescent Build's interactive session before PR publication.

        Board / Software Factory workers park in `waiting-for-input` with their
        tmux REPL still open after reporting a disposition. `_publish_idle()`
        refuses to publish while any tmux session is alive in the worktree, so
        the factory calls this once checks pass and no further retries will
        run. A Build that is still `running` is never touched.
        """
        if not isinstance(task_id, str) or \
                not ClaudeTaskManager._TASK_ID_RE.fullmatch(task_id):
            return None
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        if not os.path.isfile(os.path.join(task_dir, 'task.json')):
            return None
        updated, moved = ClaudeTaskManager._transition(
            task_dir, task_status.COMPLETED,
            guard=lambda m: m.get('status') == task_status.WAITING,
            end_session=True,
        )
        if updated is not None and not moved and updated.get('status') in (
            task_status.COMPLETED, task_status.PARKED,
        ):
            # Already completed or parked, e.g. a non-interactive CLI exited
            # or a prior attempt wrote status before closing the tmux shell.
            ClaudeTaskManager._end_session(updated, task_id)
        return updated

    @staticmethod
    def delete_task(task_id, actor='user', reason=''):
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        if not os.path.isfile(os.path.join(task_dir, 'task.json')):
            return None

        prev = ClaudeTaskManager.read_meta(task_id) or {}
        prev_status = prev.get('status') or 'unknown'
        updated, moved = ClaudeTaskManager._transition(
            task_dir, 'killed', end_session=True,
            fields={'failure_class': 'intervention'})
        if updated is not None and not moved:
            # Already finished: nothing about the record changes. The kill is
            # still attempted, because status is written first and a crash
            # between the two leaves a session only this retry can clean up.
            ClaudeTaskManager._end_session(updated, task_id)
        if _INTERVENTIONS_AVAILABLE and moved and updated is not None:
            ti.record_event(
                task_dir, 'kill', actor=actor,
                detail={'prev_status': prev_status, 'reason': str(reason or '')[:200]},
            )
            updated = ClaudeTaskManager.read_meta(task_id) or updated
        return updated

    @staticmethod
    def rename_task(task_id, body):
        """Rename a task. Returns (meta, error).

        Empty/whitespace-only name clears the field. Cap 100 chars after
        stripping control characters.
        """
        if 'name' not in body:
            return None, 'name field required'
        raw = body['name']
        if not isinstance(raw, str):
            return None, 'name must be a string'
        cleaned = ''.join(
            ch for ch in raw if ch == ' ' or ch.isprintable()
        ).strip()
        if len(cleaned) > 100:
            return None, 'name too long (max 100)'

        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        if not os.path.isdir(task_dir):
            return None, 'not_found'

        renamed_at = time.time()

        def mutate(m):
            if cleaned:
                m['name'] = cleaned
                m['renamed_at'] = renamed_at
            else:
                m.pop('name', None)
                m.pop('renamed_at', None)

        updated = ClaudeTaskManager._atomic_update_meta(task_dir, mutate)
        if updated is None:
            return None, 'not_found'
        return updated, None

    @staticmethod
    def _atomic_update_meta(task_dir, mutate_fn):
        """Atomically read-modify-write task.json under an exclusive flock.

        mutate_fn(meta) may modify meta in place. Returning False skips the write
        (used when the mutator decides the update is no longer needed after seeing
        fresh state). Returns the post-mutation meta dict, or None if the task
        directory is gone. The sub-agent orchestrator takes this same lock.
        """
        return task_status.atomic_update_meta(task_dir, mutate_fn)

    # ── Build lifecycle ──────────────────────────────────────────────────
    # Every status change goes through `_transition`, so one table
    # (task_status.TRANSITIONS) says what is legal and one place runs what a
    # change implies.

    #: Terminal statuses that record their moment under a name of their own,
    #: alongside `finished_at`.
    _STATUS_TIMESTAMPS = {'killed': 'killed_at', 'terminated': 'terminated_at'}

    #: Task ids between their first task.json write and tmux answering. There
    #: is no session to find yet, and without this the reconciler would call
    #: that absence `completed` -- which no longer can be undone, so the Build
    #: would stay `completed` while it ran and a failed launch could not record
    #: its error. In-process on purpose: a restart ends every launch with it.
    _launching = set()

    @staticmethod
    def _transition(task_dir, to, *, guard=None, record=None, fields=None,
                    at=None, end_session=False, screen=''):
        """Move a Build to status `to`. Returns `(meta, moved)`.

        `meta` is task.json as it now stands (None if the task is gone) and
        `moved` says whether THIS call made the change, so concurrent callers
        cannot both run the side effects.

        Under the task lock: `record(m)` runs whether or not the status can
        move, for fields that travel with this write (returning False abandons
        the write entirely). The move then needs the table to allow it and
        `guard(m)`, if given, to return truthy. `fields` are set only when it
        happens. The completion hook is claimed here too, which is what makes
        it at-most-once. `waiting_reason` is set on entering waiting, from
        `screen`, and removed on leaving it.

        Outside the lock, only when moved: the session is ended if
        `end_session` (after the write, so the reconciler can't mistake the
        disappearance for a finish), then `_after_transition`.
        """
        cls = ClaudeTaskManager
        at = time.time() if at is None else at
        terminal = to in task_status.TERMINAL_STATUSES
        moved = fire_hook = False

        def mutate(m):
            nonlocal moved, fire_hook
            if record is not None and record(m) is False:
                return False
            if not task_status.can_transition(m.get('status'), to) or \
                    (guard is not None and not guard(m)):
                return record is not None  # keep only what `record` wrote
            m['status'] = to
            m.update(fields or {})
            if to == 'waiting-for-input':
                m['waiting_for_input'] = True
                m['waiting_reason'] = cls._waiting_reason(m, screen)
                # Parked on its provider refusing it (#1142): which provider,
                # why, where to fix it. Never the screen text itself.
                auth = provider_auth.for_build(m, screen, at)
                if auth:
                    m['auth_required'] = auth
                else:
                    m.pop('auth_required', None)
            else:
                m.pop('waiting_for_input', None)
                m.pop('last_input_prompt', None)
                m.pop('waiting_reason', None)
                # Current only while waiting on the sign-in or ended by it.
                if to not in provider_auth.AUTH_STATUSES:
                    m.pop('auth_required', None)
            if terminal:
                m['finished_at'] = at
                if to in cls._STATUS_TIMESTAMPS:
                    m[cls._STATUS_TIMESTAMPS[to]] = at
                if m.get('response_url') and not m.get('hook_fired_at'):
                    m['hook_fired_at'] = at
                    fire_hook = True
            moved = True

        updated = cls._atomic_update_meta(task_dir, mutate)
        if updated is None or not moved:
            return updated, False
        task_id = updated.get('task_id') or os.path.basename(task_dir)
        if end_session:
            try:
                cls._end_session(updated, task_id)
            except Exception as e:
                legacy_log('workspace', f'[task-lifecycle] {task_id}: kill failed: {e}',
                      file=sys.stderr)
        cls._after_transition(updated, task_dir, task_id, to, fire_hook,
                              session_was_gone=not end_session)
        return updated, True

    @staticmethod
    def _after_transition(meta, task_dir, task_id, to, fire_hook,
                          session_was_gone):
        """The consequences of one status change. Each is independent: the
        status is already on disk, so a failure here must not cost the rest."""
        cls = ClaudeTaskManager
        terminal = to in task_status.TERMINAL_STATUSES
        event = {'task_id': task_id, 'status': to}
        if terminal:
            event['finished_at'] = meta.get('finished_at')

        effects = []
        # Settle spend only once the CLI has really gone. Straight after a kill
        # it may still be flushing, and this scan is marked final; the next
        # read of the task does it instead.
        if terminal and session_was_gone:
            effects.append(lambda: cls.ingest_usage(meta, task_dir))
        if fire_hook:
            effects.append(lambda: cls._fire_completion_hook(meta))
        effects.append(lambda: EventBroker.publish('task.status', event))
        # A Build its chat is watching notifies through that chat (#929):
        # no waiting row of its own, and its history row links the chat first.
        owner = (chat_owner_of_task(meta)
                 if terminal or to in ('waiting-for-input', task_status.PARKED) else '')
        if terminal:
            effects.append(lambda: FeedManager.emit_task_terminal(meta, to, thread_id=owner))
        elif to == 'waiting-for-input' and not owner:
            effects.append(lambda: FeedManager.emit_task_waiting(meta))
        elif to == task_status.PARKED:
            effects.append(lambda: FeedManager.emit_task_parked(meta, thread_id=owner))
        # What the Build changed, recorded when it stops or parks (#701), so a
        # list or a review card can show it without running git.
        if (terminal or to in ('waiting-for-input', task_status.PARKED)) \
                and meta.get('worktree'):
            effects.append(lambda: WorktreeManager.snapshot_async(task_id))
        if _WORKTREE_CONFLICTS_AVAILABLE and isinstance(meta.get('worktree'), dict):
            wt_path = meta['worktree'].get('path')
            if wt_path:
                effects.append(lambda p=wt_path: worktree_conflicts.invalidate_path(p))
        for effect in effects:
            try:
                effect()
            except Exception as e:
                legacy_log('workspace', f'[task-lifecycle] {task_id}: side effect of {to} '
                      f'failed: {type(e).__name__}: {e}', file=sys.stderr)

    @staticmethod
    def _fail_launch(task_dir, meta, error):
        """tmux refused the session. Returns the task as it now stands."""
        updated, _ = ClaudeTaskManager._transition(
            task_dir, 'error', fields={'error': error, 'failure_class': 'tool'})
        if updated is None:   # the task dir went away under the launch
            return {**meta, 'status': 'error', 'error': error, 'failure_class': 'tool'}
        return updated

    @staticmethod
    def record_outcome(task_id, payload):
        if not _TASK_OUTCOME_AVAILABLE:
            return None, 'task_outcome unavailable', 503
        return to.record_outcome_on_disk(
            ClaudeTaskManager.TASKS_DIR, task_id, payload,
            atomic_update_meta=ClaudeTaskManager._atomic_update_meta,
            ingest_fn=ClaudeTaskManager.ingest_usage,
            load_trace_fn=tt.load_trace if _TOOL_TRACE_AVAILABLE else None)

    @staticmethod
    def override_outcome(task_id, actor='human', reason=''):
        if not _TASK_OUTCOME_AVAILABLE:
            return None, 'task_outcome unavailable', 503
        return to.override_outcome_on_disk(
            ClaudeTaskManager.TASKS_DIR, task_id, actor=actor, reason=reason,
            atomic_update_meta=ClaudeTaskManager._atomic_update_meta,
            load_trace_fn=tt.load_trace if _TOOL_TRACE_AVAILABLE else None)

    @staticmethod
    def run_checks(task_id, names=None):
        if cr is None:
            return None, 'check_registry unavailable', 503
        return cr.run_task_checks_on_disk(
            ClaudeTaskManager.TASKS_DIR, task_id, names=names,
            atomic_update_meta=ClaudeTaskManager._atomic_update_meta,
            get_project_fn=ProjectsManager.get_project,
            project_for_workdir_fn=ProjectsManager.project_for_workdir)

    @staticmethod
    def _api_key_to_reject():
        """The env ANTHROPIC_API_KEY worth pre-rejecting at launch, or None.

        With a subscription (OAuth) login active, a pod-env ANTHROPIC_API_KEY
        makes Claude Code ask "Do you want to use this API key?" on launch —
        a third startup dialog that swallows the auto-pasted prompt exactly
        like the trust dialog (#375). Subscription is the default auth on
        these workspaces, so the answer is No (using the key would also
        silently shift billing from the subscription to API credits).

        Two cases keep the key: a key the user explicitly pasted in Settings
        (ProviderKeysManager) is an opt-in to API-key auth, and without a
        subscription login the env key may be the only working auth.
        """
        env_key = os.environ.get('ANTHROPIC_API_KEY', '')
        if not env_key:
            return None
        if 'ANTHROPIC_API_KEY' in ProviderKeysManager.env_overlay():
            return None
        if SubscriptionStatusManager._claude_status().get('kind') != 'subscription':
            return None
        return env_key

    @staticmethod
    def _write_claude_trust(workdir, config_path=None, reject_api_key=None):
        """Pre-accept Claude Code's folder-trust + onboarding for `workdir`.

        A freshly launched interactive `claude` shows "Do you trust the files
        in this folder?" the first time it runs in a directory. The initial
        prompt is auto-pasted shortly after launch (send_prompt), so without
        this the paste lands in the trust dialog and the following Enter just
        dismisses it — the prompt is silently lost.

        We seed top-level `hasCompletedOnboarding` and
        `projects[workdir].hasTrustDialogAccepted` in ~/.claude.json. When
        `reject_api_key` is given (see _api_key_to_reject) we additionally
        pre-answer No to the "Do you want to use this API key?" dialog:
        Claude Code records answers as the key's LAST 20 CHARACTERS (verified
        against a live config — not a hash) under
        `customApiKeyResponses.{approved,rejected}`; an existing answer in
        either list is the user's and is respected. The auto-mode setup nudge
        is pre-dismissed too (#762, _dismiss_auto_mode_setup). Idempotent:
        only writes when a value is actually missing, so steady-state launches
        do zero writes and don't race a live Claude rewriting the same file.
        Best-effort — never raises, never clobbers an unreadable/invalid config.

        `workdir` is one path or a list of them (_claude_trust_paths: a git
        worktree also needs its repository root trusted, #1130); every one of
        them is seeded in the same write.

        Returns True if the file was written, False otherwise — which is NOT
        the same question as "is `workdir` trusted now?": False covers both
        "already seeded, nothing to do" and "the write failed". Callers want
        the latter question, so they go through `_ensure_claude_trust`, which
        reads the file back (#800).
        """
        path = config_path or ClaudeTaskManager.CLAUDE_CONFIG_PATH
        paths = [workdir] if isinstance(workdir, str) else list(workdir)
        lock_path = path + '.kc.lock'
        try:
            with open(lock_path, 'a') as lockf:
                fcntl.flock(lockf, fcntl.LOCK_EX)
                try:
                    try:
                        with open(path, 'r') as f:
                            cfg = json.load(f)
                    except FileNotFoundError:
                        cfg = {}
                    if not isinstance(cfg, dict):
                        # Don't overwrite a config we don't understand.
                        return False

                    changed = False
                    if cfg.get('hasCompletedOnboarding') is not True:
                        cfg['hasCompletedOnboarding'] = True
                        changed = True
                    projects = cfg.get('projects')
                    if not isinstance(projects, dict):
                        projects = {}
                        cfg['projects'] = projects
                    for p in paths:
                        proj = projects.get(p)
                        if not isinstance(proj, dict):
                            proj = {}
                            projects[p] = proj
                        if proj.get('hasTrustDialogAccepted') is not True:
                            proj['hasTrustDialogAccepted'] = True
                            changed = True

                    changed |= ClaudeTaskManager._dismiss_auto_mode_setup(cfg)

                    if reject_api_key:
                        tail = reject_api_key[-20:]
                        resp = cfg.get('customApiKeyResponses')
                        if not isinstance(resp, dict):
                            resp = {}
                        approved = resp.get('approved')
                        approved = approved if isinstance(approved, list) else []
                        rejected = resp.get('rejected')
                        rejected = rejected if isinstance(rejected, list) else []
                        if tail not in approved and tail not in rejected:
                            cfg['customApiKeyResponses'] = {
                                **resp,
                                'approved': approved,
                                'rejected': rejected + [tail],
                            }
                            changed = True

                    if not changed:
                        return False
                    tmp = path + '.kc.tmp'
                    with open(tmp, 'w') as f:
                        json.dump(cfg, f, indent=2)
                    os.replace(tmp, path)
                    return True
                finally:
                    fcntl.flock(lockf, fcntl.LOCK_UN)
        except (OSError, json.JSONDecodeError) as e:
            legacy_log('workspace', f'[ClaudeTaskManager] trust-seed for {", ".join(paths)} failed: {e}',
                  file=sys.stderr)
            return False

    @staticmethod
    def _trust_accepted(workdir, config_path=None):
        """True when Claude's config records `workdir` as a trusted folder.

        The read half of the seed. `workdir` may be a list, and then EVERY
        path in it must be trusted. Unreadable, invalid or non-dict configs
        answer False — if we cannot see the entry we must assume the CLI
        cannot either.
        """
        path = config_path or ClaudeTaskManager.CLAUDE_CONFIG_PATH
        paths = [workdir] if isinstance(workdir, str) else list(workdir)
        try:
            with open(path) as f:
                cfg = json.load(f)
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(cfg, dict):
            return False
        projects = cfg.get('projects')
        if not isinstance(projects, dict):
            return False
        return all(isinstance(projects.get(p), dict)
                   and projects[p].get('hasTrustDialogAccepted') is True
                   for p in paths)

    #: Directories trust is never WIDENED to (#1131 review). Trust likely
    #: covers everything below a folder, so a workdir inside a dotfiles repo
    #: rooted at a home directory must not hand out trust for the whole home.
    #: The caller's own `$HOME` is added at call time. `workdir` itself is
    #: still seeded, as it always was: that is the folder the Build runs in.
    TRUST_NEVER_WIDEN_TO = ('/', '/home/dev', '/home/ubuntu', '/root')

    @staticmethod
    def _claude_trust_paths(workdir):
        """Every path Claude may ask to trust when opened in `workdir`.

        `workdir` itself, its git toplevel, and — only for a LINKED worktree
        (its git dir is not the common dir) — the MAIN worktree's root.
        Claude Code 2.1.353 keys the trust question on the repository root
        ("Trust this repository? /home/dev/kube-coder, Opened from
        …/issue-1113"), so seeding only the worktree path no longer prevents
        the dialog (#1130). Neither extra path is ever `/` or a home directory
        (TRUST_NEVER_WIDEN_TO). Outside git, or when git fails, this is just
        `[workdir]`. Never raises.
        """
        paths = [workdir]
        if not isinstance(workdir, str) or not os.path.isdir(workdir):
            return paths

        def git(*args):
            try:
                r = subprocess.run(['git', '-C', workdir, *args],
                                   capture_output=True, text=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                return None
            out = r.stdout.strip() if isinstance(r.stdout, str) else ''
            return out if r.returncode == 0 and os.path.isabs(out) else None

        common = git('rev-parse', '--path-format=absolute', '--git-common-dir')
        own = git('rev-parse', '--path-format=absolute', '--git-dir')
        # A linked worktree's git dir is `<common>/worktrees/<name>`; the
        # common dir of a non-bare repository is `<main root>/.git`.
        linked = bool(common and own and
                      os.path.realpath(common) != os.path.realpath(own))
        main_root = (os.path.dirname(common)
                     if linked and os.path.basename(common) == '.git' else None)
        never = {os.path.realpath(p)
                 for p in ClaudeTaskManager.TRUST_NEVER_WIDEN_TO}
        home = os.environ.get('HOME')
        if home:
            never.add(os.path.realpath(home))
        for p in (git('rev-parse', '--show-toplevel'), main_root):
            if p and p not in paths and os.path.realpath(p) not in never:
                paths.append(p)
        return paths

    #: Seed → read-back rounds before we give up on the shared config (#800).
    TRUST_SEED_TRIES = 3
    #: Pause between them, long enough for a concurrent CLI's own wholesale
    #: rewrite to land so our re-seed is the later writer.
    TRUST_SEED_RETRY_DELAY = 0.3

    @staticmethod
    def _ensure_claude_trust(workdir, config_path=None, reject_api_key=None,
                             tries=None, delay=None):
        """Seed folder-trust for `workdir` and CONFIRM the seed survived.

        `~/.claude.json` is a single mutable file that EVERY running Claude
        CLI rewrites wholesale, and those rewrites take no part in our flock.
        A CLI that loaded the config before our seed and wrote it back after
        silently drops `projects[workdir]` — last-writer-wins. On a workspace
        with 8–10 concurrent Builds that is not rare: three of them wedged on
        the trust dialog for 12 hours with their workdir absent from the
        config entirely (#800).

        So we don't trust the write: we read the file back, and re-seed up to
        `tries` times while the entry is missing. Returns True when `workdir`
        is trusted at the end, False when it is not — in which case the launch
        is expected to hit the dialog and `_clear_trust_dialog` answers it.
        Best-effort, never raises.

        Inside a git worktree the repository root is seeded and read back
        too (_claude_trust_paths, #1130).
        """
        tries = ClaudeTaskManager.TRUST_SEED_TRIES if tries is None else tries
        delay = ClaudeTaskManager.TRUST_SEED_RETRY_DELAY if delay is None else delay
        paths = ClaudeTaskManager._claude_trust_paths(workdir)
        for attempt in range(max(1, tries)):
            ClaudeTaskManager._write_claude_trust(
                paths, config_path=config_path, reject_api_key=reject_api_key)
            if ClaudeTaskManager._trust_accepted(paths, config_path=config_path):
                return True
            if attempt + 1 < max(1, tries):
                legacy_log('workspace', f'[ClaudeTaskManager] trust seed for {workdir} did not '
                      f'stick (attempt {attempt + 1}) — re-seeding',
                      file=sys.stderr)
                time.sleep(delay)
        return False

    @staticmethod
    def _dismiss_auto_mode_setup(cfg):
        """Answer "Don't show again" to the auto-mode setup nudge in `cfg`.

        The nudge is "Set up auto mode for your environment?" in Claude Code
        2.1.233 and "Teach auto mode about your environment?" in 2.1.284. It
        appears after a turn ends in an auto-mode session, so an unattended
        Build finishes its work and then sits on the dialog forever (#762).
        The answer is GLOBAL, not per-project: the CLI stores it as top-level
        `autoModeEnvSetup.dismissed` (verified against both shipped CLIs). The
        CLI's own fields in that object (`denials`, `dismissedAt`) are kept;
        a malformed value is replaced. Returns True if `cfg` changed.
        """
        setup = cfg.get('autoModeEnvSetup')
        if not isinstance(setup, dict):
            setup = {}
        if setup.get('dismissed') is True:
            return False
        cfg['autoModeEnvSetup'] = {**setup, 'dismissed': True}
        return True

    @staticmethod
    def _capture_pane(session_name):
        """Return the rendered tmux pane text, or None if capture failed."""
        r = subprocess.run(
            ['tmux', 'capture-pane', '-p', '-t', session_name],
            capture_output=True, text=True,
        )
        return r.stdout if r.returncode == 0 else None

    @staticmethod
    def _pane_input_ready(pane):
        """True when the pane shows a live REPL composer ready for input.

        Detects Claude Code / OpenCode's interactive state: the shortcuts
        footer ('for shortcuts') plus an input-prompt affordance (the box
        composer's `> ` / `❯`). This is the signal that the TUI has finished
        its staggered startup paint (banner, promos, plan-limit / auto-update
        notices) and will actually accept a pasted prompt. Screen *stability*
        alone is not enough — a quiet gap between two async notices looks
        settled while the composer still isn't accepting input, which silently
        drops the initial paste (issue #288).
        """
        if not pane:
            return False
        if 'for shortcuts' not in pane:
            return False
        return '> ' in pane or '❯' in pane

    # Claude Code's folder-trust dialog, across CLI generations (#800, #810,
    # #1130):
    #
    #     Quick safety check: Is this a project you created or one you trust?
    #     ❯ 1. Yes, I trust this folder                       (numbered, old)
    #       2. No, exit
    #
    #     Trust this repository?                              (2.1.353)
    #     /home/dev/kube-coder
    #     Opened from /home/dev/.worktrees/kube-coder/issue-1113
    #     Files here can run code without asking. Learn more
    #     ❯ No, exit
    #       Yes, I trust this repository
    #     enter to confirm · esc to cancel
    #
    # The question is reworded every few releases, so it is not what we match.
    # ONE rule decides whether a dialog is live (see _live_menu, #1131 review):
    # the LAST options block on screen is the trust dialog's ("No, exit" /
    # "Yes, I trust …", or "Yes, proceed" next to "No, exit"), nothing but its
    # own key hints sit below it, and Claude's input box is not drawn (a modal
    # replaces it). A dialog quoted in the transcript or typed into the input
    # box fails that rule, whatever it says.

    #: Other first-run modals that cover the composer: the API-key question
    #: (#375) and the auto-mode setup nudge (#762, both wordings). The config
    #: seed pre-answers them; these catch a seed that did not stick, so a
    #: paste into one is never reported as delivered (#1130).
    BLOCKING_MODAL_MARKERS = (
        'do you want to use this api key',
        'auto mode for your environment',
        'auto mode about your environment',
    )

    #: The trust dialog's own questions, used ONLY as blocking-modal headings
    #: and never to answer it (#1134 review): if a future CLI rewords the
    #: "Yes" option, the dialog is still seen as covering the box — nothing
    #: is pasted into it — but no keys are sent, so a preselected "No, exit"
    #: is never confirmed. They must sit close above the options.
    TRUST_QUESTION_MARKERS = (
        'trust this repository',
        'files here can run code without asking',
        'do you trust the files in this folder',
        'a project you created or one you trust',
    )
    TRUST_QUESTION_REACH = 6

    #: What a live dialog may draw below its last option: its own key hints
    #: ("enter to confirm · esc to cancel"; older boxed dialogs sat on the
    #: "? for shortcuts" row), at most DIALOG_FOOTER_LINES of them, plus at
    #: most DIALOG_EXTRA_LINES other lines ("Learn more: https://…", a
    #: reworded hint) (#1134 review).
    DIALOG_FOOTERS = ('enter to confirm', 'esc to cancel', 'to navigate',
                      'for shortcuts')
    DIALOG_FOOTER_LINES = 3
    DIALOG_EXTRA_LINES = 2

    #: How far above its options block a blocking modal's heading may sit,
    #: body text in between (#1131 review: a long setup modal was missed).
    MODAL_HEADING_REACH = 20

    @staticmethod
    def _option_text(line):
        """An option line without its `❯` selector and `1.` numbering."""
        return re.sub(r'^\d+\.\s*', '', line.lstrip('❯>').strip())

    @staticmethod
    def _trust_option(line):
        """'yes' / 'no' / None: which trust-dialog option `line` renders.

        `line` is normalized and lowercased; every layout reads alike once the
        selector and numbering are dropped (_option_text).
        """
        s = ClaudeTaskManager._option_text(line)
        if s.startswith('no, exit'):
            return 'no'
        if s.startswith('yes, i trust') or any(
                s.startswith(n)
                for n in ClaudeTaskManager.TRUST_DIALOG_YES_NEEDLES):
            return 'yes'
        return None

    @staticmethod
    def _is_option_line(line):
        """A menu option, live or quoted: a trust option, a numbered choice
        (`1. Yes`, `❯ 1. Yes`, `> 1. Yes`), or any `❯`-selected line."""
        return bool(ClaudeTaskManager._trust_option(line)
                    or re.match(r'^([❯>]\s*)?\d+\.\s', line)
                    or line.startswith('❯'))

    @staticmethod
    def _is_selected(line):
        """The option the selector is on: `❯ …`, or `> 1. …` in the oldest
        numbered layout."""
        return line.startswith('❯') or bool(re.match(r'^>\s*\d+\.', line))

    @staticmethod
    def _is_rule(raw):
        s = raw.strip()
        return len(s) >= 3 and set(s) <= set('─━╌╍═')

    @staticmethod
    def _input_box_openers(raw_lines):
        """`[(index, kind)]` of every input-box-shaped thing on screen.

        Claude's input box is a `╭…╰` box whose first line opens with `>`/`❯`
        ('box', index of the `╭`), or a `>`/`❯` line right under a horizontal
        rule ('rule', index of that line; 2.1.353). A menu option is never a
        box's first line. Quoted ones in the transcript are found too; the
        caller decides which matter (_input_box_covers).
        """
        cls = ClaudeTaskManager

        def opens_box(raw):
            norm = _normalize_prompt_line(raw)
            return (norm[:1] in ('>', '❯')
                    and not cls._trust_option(norm.lower())
                    and not re.match(r'^[>❯]\s*\d+\.', norm))

        found, prev = [], ''
        for i, raw in enumerate(raw_lines):
            s = raw.strip()
            if s.startswith('╭'):
                first = next((r for r in raw_lines[i + 1:]
                              if _normalize_prompt_line(r)), '')
                if not first.strip().startswith('╰') and opens_box(first):
                    found.append((i, 'box'))
            elif cls._is_rule(prev) and opens_box(raw):
                found.append((i, 'rule'))
            if s:
                prev = s
        return found

    @staticmethod
    def _input_box_covers(raw_lines, last):
        """True when an input box sits BELOW raw line `last` (a menu's last
        option), or holds it: opened above it and closed below it. A box
        quoted wholly above it is transcript and does not count (#1134
        review). A modal replaces the input box, so a menu with the box below
        or around it is text, not a live dialog.
        """
        cls = ClaudeTaskManager
        for o, kind in cls._input_box_openers(raw_lines):
            if o > last:
                return True
            if kind == 'box':
                close = next((k for k in range(o + 1, len(raw_lines))
                              if raw_lines[k].strip().startswith('╰')), None)
                if close is not None and close > last:
                    return True
            elif any(cls._is_rule(r) for r in raw_lines[last + 1:]):
                return True
        return False

    @staticmethod
    def _live_menu(pane):
        """The LAST options block on screen, when it is live, else None.

        Live: no input box below or around it (_input_box_covers), and below
        its last option nothing but the dialog's own key hints plus at most
        DIALOG_EXTRA_LINES other lines. Returns `(lines, start, end)`: the
        screen's non-blank normalized lowercased lines and the block's bounds
        in them. This is the whole of dialog detection (#1131 review): a
        quote higher up, a prompt below it, or an input box below or around
        it means "not live".
        """
        cls = ClaudeTaskManager
        if not pane:
            return None
        raw = strip_ansi(pane).splitlines()
        boxes = {o for o, kind in cls._input_box_openers(raw) if kind == 'rule'}
        rows = [i for i, r in enumerate(raw) if _normalize_prompt_line(r)]
        lines = [_normalize_prompt_line(raw[i]).lower() for i in rows]
        opts = [k for k, l in enumerate(lines)
                if cls._is_option_line(l) and rows[k] not in boxes]
        if not opts:
            return None
        end = opts[-1]
        if cls._input_box_covers(raw, rows[end]):
            return None
        tail = lines[end + 1:]
        extra = [l for l in tail if not any(f in l for f in cls.DIALOG_FOOTERS)]
        if len(extra) > cls.DIALOG_EXTRA_LINES or \
                len(tail) - len(extra) > cls.DIALOG_FOOTER_LINES:
            return None
        start = end
        while start > 0 and cls._is_option_line(lines[start - 1]):
            start -= 1
        return lines, start, end

    @staticmethod
    def _live_trust_block(pane):
        """The live trust dialog's option lines, or None (see _live_menu).

        Every option in the block is a trust option, one says "Yes, I trust …"
        (or "Yes, proceed" next to "No, exit" — alone, that is some other
        menu's Yes), and a `❯` selector or `1.` numbering marks it a menu.
        """
        cls = ClaudeTaskManager
        menu = cls._live_menu(pane)
        if not menu:
            return None
        lines, start, end = menu
        block = lines[start:end + 1]
        kinds = [cls._trust_option(l) for l in block]
        if None in kinds or 'yes' not in kinds:
            return None
        trusting = any(cls._option_text(l).startswith('yes, i trust')
                       for l in block)
        if not trusting and 'no' not in kinds:
            return None
        if not any(cls._is_selected(l) or re.match(r'^\d+\.', l)
                   for l in block):
            return None
        return block

    @staticmethod
    def _pane_shows_trust_dialog(pane):
        """True when the pane is parked on Claude's folder-trust dialog.

        This is the robust half of the #800 fix: it reads the SCREEN, so it is
        immune to whatever a concurrent CLI did to the shared config.
        """
        return ClaudeTaskManager._live_trust_block(pane) is not None

    @staticmethod
    def _pane_shows_blocking_modal(pane):
        """True when ANY first-run modal has the keyboard (#1130).

        The trust dialog, or a live menu (_live_menu) whose heading, at most
        MODAL_HEADING_REACH lines above it with no other option in between,
        is one of BLOCKING_MODAL_MARKERS. While one is up a paste goes to the
        modal, not the composer, so nothing on screen can confirm a delivery.
        A permission prompt is NOT one: a follow-up "1" is how it is answered.
        """
        cls = ClaudeTaskManager
        if cls._pane_shows_trust_dialog(pane):
            return True
        menu = cls._live_menu(pane)
        if not menu:
            return False
        lines, start, _ = menu
        for d, h in enumerate(range(start - 1,
                                    max(-1, start - 1 - cls.MODAL_HEADING_REACH),
                                    -1)):
            # Another menu's selected or trust option above: the heading, if
            # any, is that menu's. Numbered PROSE in a body does not stop the
            # search (#1134 review).
            if cls._is_selected(lines[h]) or cls._trust_option(lines[h]):
                return False
            if any(m in lines[h] for m in cls.BLOCKING_MODAL_MARKERS):
                return True
            if d < cls.TRUST_QUESTION_REACH and any(
                    m in lines[h] for m in cls.TRUST_QUESTION_MARKERS):
                return True
        return False

    #: Answer attempts before we declare the dialog un-clearable (#800).
    #: Four, not three: on a dialog whose selector starts on "No, exit"
    #: (Claude Code >= 2.1.310) the answer is two keystrokes across two
    #: attempts (arrow, then Enter), and a mid-redraw capture may spend one.
    TRUST_DIALOG_ANSWER_TRIES = 4

    #: The affirmative option's wording across CLI generations: "Yes, I trust
    #: this repository" (2.1.353, #1130), "Yes, I trust this folder", and
    #: "Yes, proceed" in the oldest. Any other "Yes, I trust …" also counts
    #: (_trust_option).
    TRUST_DIALOG_YES_NEEDLES = ('yes, i trust this repository',
                                'yes, i trust this folder', 'yes, proceed')

    @staticmethod
    def _trust_dialog_answer_keys(pane):
        """The next tmux keystroke(s) that move the trust dialog toward "Yes".

        Claude Code 2.1.310 reordered the dialog: the selector now STARTS on
        "No, exit", and the options lost their `1.`/`2.` numbering — so the
        historical `1` + Enter answer types an ignored character and then
        confirms the WRONG option, exiting the CLI and killing the task it was
        meant to rescue. Read the pane instead of assuming a layout:

          * selector already on the affirmative option  ->  ('Enter',)
          * selector on some other option               ->  one arrow toward
            the affirmative line (the next attempt re-reads and confirms)
          * no selector, affirmative option numbered 1  ->  ('1', 'Enter'),
            the historical answer, still correct there
          * no LIVE trust dialog (_live_trust_block)    ->  () — send
            nothing: `1` + Enter into an input box SUBMITS it, and arrows
            steer whatever menu IS live (#1131 review)
        """
        block = ClaudeTaskManager._live_trust_block(pane)
        if not block:
            return ()
        kinds = [ClaudeTaskManager._trust_option(l) for l in block]
        yes_i = kinds.index('yes')
        sel_i = next((i for i, l in enumerate(block)
                      if ClaudeTaskManager._is_selected(l)), None)
        if sel_i is None:
            return (('1', 'Enter') if re.match(r'^([❯>]\s*)?1\.', block[yes_i])
                    else ())
        if sel_i == yes_i:
            return ('Enter',)
        return ('Down',) if yes_i > sel_i else ('Up',)

    @staticmethod
    def _clear_trust_dialog(session_name, tries=None, settle=0.6):
        """Answer "Yes, I trust this folder" if the session is on the dialog.

        The folder is one the workspace itself just created for this task, so
        the trust question has a known-safe answer — and the alternative is the
        Build sitting on the modal forever while reporting the same
        `waiting-for-input` as a task that finished (#800). Each attempt sends
        whatever keystroke the CURRENT pane calls for (see
        _trust_dialog_answer_keys — the dialog's layout changed across CLI
        versions, and a layout-blind answer can confirm "No, exit"), then
        re-reads the pane to confirm.

        Returns `(seen, cleared)`: whether a dialog was on screen at all, and
        whether the screen is free of it now. No dialog ⇒ `(False, True)`, so
        the common path costs one capture and sends no keys.
        """
        tries = (ClaudeTaskManager.TRUST_DIALOG_ANSWER_TRIES
                 if tries is None else tries)
        seen = False
        for _ in range(max(1, tries)):
            pane = ClaudeTaskManager._capture_pane(session_name)
            if not ClaudeTaskManager._pane_shows_trust_dialog(pane):
                return seen, True
            seen = True
            keys = ClaudeTaskManager._trust_dialog_answer_keys(pane)
            if keys:
                # No option line to steer by: send nothing rather than guess
                # (#1131 review), and look again after the redraw.
                subprocess.run(
                    ['tmux', 'send-keys', '-t', session_name, *keys],
                    capture_output=True, text=True,
                )
            time.sleep(settle)
        still = ClaudeTaskManager._capture_pane(session_name)
        return seen, not ClaudeTaskManager._pane_shows_trust_dialog(still)

    @staticmethod
    def _screen_advanced(before, after):
        """True if the pane visibly changed between two captures.

        Used to confirm a paste actually landed (empty composer → content)
        and that Enter registered as a submit (composer cleared / assistant
        started working). If either capture is unavailable we can't tell, so
        we assume it advanced — better than re-pasting into a session we
        can't observe (which would duplicate the text).
        """
        if before is None or after is None:
            return True
        return after != before

    # Claude Code swaps a long or multi-line paste for a placeholder in the
    # input box — `[Pasted text #1 +14 lines]` — so the prompt's own words are
    # NOT on screen. The `#N` counter is also what makes a STACKED paste
    # visible: two placeholders in one box means two copies of the prompt
    # waiting to be sent as one message (#805). Matched against
    # whitespace-free text (see `_match_text`) because the placeholder wraps
    # inside the box like any other content.
    PASTE_PLACEHOLDER_RE = re.compile(r'\[pastedtext#\d+')

    #: Characters of the prompt used as its on-screen fingerprint. The TAIL,
    #: not the head: a prompt longer than the box scrolls, and the end is what
    #: stays visible.
    PASTE_NEEDLE_CHARS = 48

    @staticmethod
    def _match_text(text):
        """Whitespace-free, lowercased text, for substring matching on a pane.

        The composer wraps a pasted prompt across lines and pads each one, so
        the prompt is never on screen verbatim. Dropping ALL whitespace makes a
        wrapped line indistinguishable from an unwrapped one, which is what
        lets delivery look for the prompt ITSELF rather than for "the screen
        changed since we pasted" (#805).
        """
        if text is None:
            return None
        return re.sub(r'\s+', '', strip_ansi(text)).lower()

    @staticmethod
    def _paste_needle(prompt_file, chars=None):
        """Fingerprint of the prompt we are about to paste, or None.

        None means "no fingerprint available" (unreadable or near-empty file),
        and every caller then falls back to the older screen-changed signal
        rather than guessing.
        """
        chars = ClaudeTaskManager.PASTE_NEEDLE_CHARS if chars is None else chars
        try:
            with open(prompt_file, encoding='utf-8', errors='replace') as f:
                text = f.read()
        except OSError:
            return None
        norm = ClaudeTaskManager._match_text(text) or ''
        if len(norm) < 2:
            return None
        return norm[-chars:]

    @staticmethod
    def _strip_composer_affordance(line):
        """One input-box line without its borders or its `> ` prompt marker."""
        s = _normalize_prompt_line(line)
        return s[1:].strip() if s[:1] in ('>', '❯') else s

    @staticmethod
    def _pane_composer_text(pane):
        """The text sitting in the TUI's input box right now, or None.

        Reads the composer REGION, not the whole screen, and that distinction
        is the heart of the #805 fix: a submitted prompt is still on screen in
        the transcript above, so a whole-pane search can never tell "submitted"
        from "still sitting unsent in the box". The box is the bottom-most
        complete one on screen (Claude draws the shortcuts footer below it);
        CLIs that draw a bare `> ` line instead fall back to that line.

        Returns '' for an input box that is readable and holds nothing —
        distinct from None, which means "no input box found on this screen" and
        leaves the caller on its older screen-changed heuristic.
        """
        if not pane:
            return None
        lines = strip_ansi(pane).splitlines()
        bottom = None
        for i, line in enumerate(lines):
            if line.strip().startswith('╰'):
                bottom = i
        if bottom is not None:
            for top in range(bottom - 1, -1, -1):
                if lines[top].strip().startswith('╭'):
                    return '\n'.join(
                        ClaudeTaskManager._strip_composer_affordance(l)
                        for l in lines[top + 1:bottom]).strip()
        for line in reversed(lines):
            if _normalize_prompt_line(line)[:1] in ('>', '❯'):
                return ClaudeTaskManager._strip_composer_affordance(line)
        return None

    @staticmethod
    def _paste_copies(pane, needle):
        """How many copies of the pasted prompt the input box is holding.

        `0` — the box is readable and does not hold it: empty before a paste,
        emptied by the Enter that sent it. `>= 1` — it does, and more than one
        is a stacked paste. `-1` — unreadable (capture failed, or a UI whose
        box we cannot find), so the caller must fall back to `_screen_advanced`
        rather than act on a number it does not have.
        """
        text = ClaudeTaskManager._pane_composer_text(pane)
        if text is None:
            return -1
        norm = ClaudeTaskManager._match_text(text) or ''
        placeholders = len(ClaudeTaskManager.PASTE_PLACEHOLDER_RE.findall(norm))
        if placeholders:
            return placeholders
        if not needle:
            # No fingerprint: an empty box still proves the prompt is not in
            # it, but anything else on screen (Claude's own greyed hint text,
            # for one) is not evidence either way.
            return 0 if not norm else -1
        return norm.count(needle)

    #: Bracketed-paste END marker (#927). Sent literally, it closes a paste
    #: the composer is still inside. Measured on Claude Code 2.1.325 in a
    #: throwaway tmux: after a lone `ESC[200~`, Enter, C-c and Escape are all
    #: swallowed as paste text and the box looks frozen; this marker releases
    #: it, and on an idle composer it inserts nothing.
    PASTE_END_MARKER = '\x1b[201~'

    @staticmethod
    def _end_stuck_paste(session_name):
        """Close an unterminated bracketed paste in the session's TUI."""
        subprocess.run(
            ['tmux', 'send-keys', '-t', session_name, '-l',
             ClaudeTaskManager.PASTE_END_MARKER],
            capture_output=True, text=True,
        )

    @staticmethod
    def _pane_shows_busy(pane):
        """True when the CLI is visibly working on a turn.

        Claude Code's footer reads `esc to interrupt` only while a turn runs.
        Used to tell a prompt SENT (by our Enter, or by anyone else's) from a
        box Escape emptied, which looks the same from the box alone (#927).
        """
        return bool(pane) and 'esc to interrupt' in strip_ansi(pane).lower()

    #: Key sequences tried, in order, to empty an input box that still holds a
    #: previous attempt's paste. `C-u` kills the line; Escape is Claude Code's
    #: own "clear the composer" and gets a multi-line paste placeholder that a
    #: single kill-line leaves behind. Before a submit both are no-ops on an
    #: already-empty box, so the cheap path costs one capture and no keys.
    COMPOSER_CLEAR_KEYS = (('C-u',), ('C-u', 'C-u'), ('Escape', 'C-u'))

    @staticmethod
    def _clear_composer(session_name, needle, settle=0.4):
        """Empty the input box so a re-paste cannot stack a second copy (#805).

        Returns True once the box is known not to hold the prompt (or cannot be
        read, which is unverifiable either way); False when copies are still
        there after every clear attempt — the caller must NOT paste again then,
        because that is exactly how a box ends up holding the prompt three
        times.
        """
        for i, keys in enumerate(ClaudeTaskManager.COMPOSER_CLEAR_KEYS):
            if ClaudeTaskManager._paste_copies(
                    ClaudeTaskManager._capture_pane(session_name), needle) <= 0:
                return True
            if not i:
                # A composer stuck inside an unterminated bracketed paste
                # takes every key below as more paste text, so the box never
                # empties and a re-paste stacks on top of it (#927). Close
                # the paste first; on a composer that is not in one, the
                # marker is ignored.
                ClaudeTaskManager._end_stuck_paste(session_name)
            subprocess.run(
                ['tmux', 'send-keys', '-t', session_name, *keys],
                capture_output=True, text=True,
            )
            time.sleep(settle)
        return ClaudeTaskManager._paste_copies(
            ClaudeTaskManager._capture_pane(session_name), needle) <= 0

    # How long a pasted prompt may take to SHOW UP in the input box before we
    # call it dropped. The old check was 0.4s, which is a race rather than a
    # test: a cold Claude Code start (every #728 wake, or a busy node) ingests
    # the paste long after that, and reading "not yet" as "lost" pasted the
    # prompt two more times and then gave up without ever pressing Enter — the
    # Build sat at `prompt_delivered: false` with three copies in its box
    # (#805). Still bounded, because a paste that genuinely never arrives has
    # to be pasted again (#288).
    PASTE_APPEAR_TIMEOUT = float(os.environ.get('KC_PASTE_APPEAR_TIMEOUT', '45'))

    #: How often to look for it. Also the settle before the FIRST look, so the
    #: bracketed paste is ingested before anything judges the screen.
    PASTE_POLL_INTERVAL = 0.4

    #: Floor for a re-paste's own wait once the first attempt has spent the
    #: whole appear budget. Without it a retry would look once and declare
    #: failure; with it, total delivery stays well inside the Board run's
    #: quiet-settle window instead of multiplying the ceiling by `retries`.
    PASTE_RETRY_FLOOR = 4.0

    #: How long a paste released by the END marker gets to show up (#927).
    PASTE_END_SETTLE = 1.5

    @staticmethod
    def _wait_for_paste(session_name, needle, before, timeout=None,
                        interval=None, modals=True):
        """Wait for a pasted prompt to appear in the input box.

        Returns `(landed, pane)`. `landed` is True as soon as the box holds the
        prompt — the positive signal the 0.4s screen-diff never had. An
        unreadable box falls back to `_screen_advanced`, and a session whose
        captures keep failing is treated as landed: it cannot be observed, and
        pasting again into a session we cannot see is how text gets duplicated.
        Gives up at once on the folder-trust dialog — nothing is going to
        appear in a composer that is covered by a modal, so waiting out the
        ceiling only delays the caller that can answer it (#800). With
        `modals`, a modal on screen is never a landed paste, and in particular
        "the screen changed" is not one (#1130). The prompt sitting in the box
        is checked first: that is direct evidence, and a prompt that merely
        QUOTES a dialog must not read as one (#1131 review).
        """
        timeout = (ClaudeTaskManager.PASTE_APPEAR_TIMEOUT
                   if timeout is None else timeout)
        interval = (ClaudeTaskManager.PASTE_POLL_INTERVAL
                    if interval is None else interval)
        deadline = time.time() + max(0.0, timeout)
        pane = None
        misses = 0
        while True:
            time.sleep(interval)
            pane = ClaudeTaskManager._capture_pane(session_name)
            if pane is None:
                misses += 1
                if misses >= ClaudeTaskManager.PANE_GONE_STRIKES:
                    return True, None
            else:
                misses = 0
                copies = ClaudeTaskManager._paste_copies(pane, needle)
                if copies > 0:
                    return True, pane
                if modals and ClaudeTaskManager._pane_shows_blocking_modal(pane):
                    return False, pane
                if copies < 0 and ClaudeTaskManager._screen_advanced(before, pane):
                    return True, pane
            if time.time() >= deadline:
                return False, pane

    #: Submit attempts per delivery: a bare Enter, plus nudges for the one the
    #: bracketed paste absorbs. A nudge on an emptied box is a no-op, so this
    #: only bounds how long we insist.
    SUBMIT_ENTER_TRIES = 3

    #: Pause between the Escape and the Enter of a nudge. Claude Code v2.1.310
    #: stopped submitting on a bare Enter right after a bracketed paste (the
    #: text just sits in the box, and a re-Enter changes nothing); Escape, a
    #: beat, then Enter does submit it with its full content (#813). Older
    #: CLIs simply see a harmless Escape.
    SUBMIT_ESCAPE_SETTLE = 0.5

    #: `_submit_and_confirm` result: the nudge's Escape emptied the box rather
    #: than sending it, so the prompt is gone and has to be pasted again.
    SUBMIT_CLEARED = 'cleared'

    #: `_submit_and_confirm` result: a modal took the keyboard, so the box
    #: "emptying" proves nothing (#1130).
    SUBMIT_BLOCKED = 'blocked'

    #: Captures taken before an unreadable box after a blocked submit is
    #: called unknown (#1134 review).
    MAYBE_SENT_LOOKS = 3

    #: How long one Enter gets to empty the box before the next nudge.
    SUBMIT_CONFIRM_TIMEOUT = 2.5

    @staticmethod
    def _submit_and_confirm(session_name, needle, pasted, tries=None,
                            timeout=None, interval=None, modals=True):
        """Press Enter until the input box empties — the proof of a submit.

        The box emptying is the only observable that distinguishes "sent" from
        "sitting there typed but unsent", which is the state a Build used to be
        left in. Bounded nudges cover the Enter that gets absorbed into the
        bracketed paste (#288). The first attempt is a bare Enter; every nudge
        after it is Escape + pause + Enter, because on Claude Code v2.1.310 a
        bare Enter after a paste never submits and repeating it never helps
        (#813).

        Returns True (sent), False (never registered), `SUBMIT_CLEARED`, or
        — with `modals` — `SUBMIT_BLOCKED` when a modal is on screen and the
        box no longer shows the prompt, so its emptying proves nothing.
        """
        tries = ClaudeTaskManager.SUBMIT_ENTER_TRIES if tries is None else tries
        timeout = (ClaudeTaskManager.SUBMIT_CONFIRM_TIMEOUT
                   if timeout is None else timeout)
        interval = (ClaudeTaskManager.PASTE_POLL_INTERVAL
                    if interval is None else interval)
        busy_before = ClaudeTaskManager._pane_shows_busy(pasted)
        for attempt in range(max(1, tries)):
            if attempt:
                # An Enter that vanished may be sitting inside a paste the
                # composer never closed; Escape would vanish the same way.
                ClaudeTaskManager._end_stuck_paste(session_name)
                subprocess.run(
                    ['tmux', 'send-keys', '-t', session_name, 'Escape'],
                    capture_output=True, text=True,
                )
                time.sleep(ClaudeTaskManager.SUBMIT_ESCAPE_SETTLE)
                # Some CLIs treat Escape as "clear the composer". An emptied
                # box here was NOT sent -- reading it as a submit would report
                # a delivery that never happened -- so hand it back to be
                # pasted again. Unless the CLI is now working on a turn it was
                # not working on before: then the empty box is a SUBMIT (a
                # late Enter, or a human's), and pasting again is exactly the
                # duplicate #927 found in the box ten minutes later.
                pane = ClaudeTaskManager._capture_pane(session_name)
                copies = ClaudeTaskManager._paste_copies(pane, needle)
                if copies <= 0 and modals and \
                        ClaudeTaskManager._pane_shows_blocking_modal(pane):
                    return ClaudeTaskManager.SUBMIT_BLOCKED
                if copies == 0:
                    if not busy_before and \
                            ClaudeTaskManager._pane_shows_busy(pane):
                        return True
                    return ClaudeTaskManager.SUBMIT_CLEARED
            subprocess.run(
                ['tmux', 'send-keys', '-t', session_name, 'Enter'],
                capture_output=True, text=True,
            )
            deadline = time.time() + max(0.0, timeout)
            while True:
                time.sleep(interval)
                pane = ClaudeTaskManager._capture_pane(session_name)
                copies = ClaudeTaskManager._paste_copies(pane, needle)
                if copies <= 0 and modals and \
                        ClaudeTaskManager._pane_shows_blocking_modal(pane):
                    return ClaudeTaskManager.SUBMIT_BLOCKED
                if copies == 0:
                    return True
                if copies < 0 and ClaudeTaskManager._screen_advanced(pasted, pane):
                    return True
                if time.time() >= deadline:
                    break
        return False

    #: `_deliver_prompt_outcome` states (#927). Each one says what the input
    #: box was left holding, because that is what a caller has to act on.
    DELIVERED = 'delivered'          # submitted (or, without submit, pasted)
    LEFT_UNSENT = 'left_unsent'      # the prompt is in the box, NOT sent
    NOT_DELIVERED = 'not_delivered'  # the box does not hold it; nothing sent
    UNKNOWN = 'unknown'              # failed, and the box cannot be read

    @staticmethod
    def _clear_blocking_modal(session_name):
        """Get a first-run modal out of the composer's way, if one is up.

        Only the trust dialog is answered here: its answer is known-safe (the
        folder is the task's own, #800) and its keystrokes are read off the
        pane. The API-key and auto-mode modals are pre-answered in the config
        and are not guessed at; they are reported instead. Returns
        `(clear, answered)`: whether the composer is free of modals now, and
        whether a trust dialog was answered to get there. No modal costs one
        capture and sends no keys.
        """
        cls = ClaudeTaskManager
        pane = cls._capture_pane(session_name)
        if not cls._pane_shows_blocking_modal(pane):
            return True, False
        if not cls._pane_shows_trust_dialog(pane):
            return False, False
        seen, cleared = cls._clear_trust_dialog(session_name)
        if not cleared or cls._pane_shows_blocking_modal(
                cls._capture_pane(session_name)):
            return False, seen
        # The composer was behind the dialog and has to paint before a paste
        # can land in it.
        cls._wait_for_pane_ready(session_name, floor=0.0, expect_composer=True)
        return True, seen

    #: `_deliver_prompt_outcome(dialogs=…)`: how delivery treats Claude's
    #: first-run modals (#1130, #1131 review).
    #:   'answer' — a Claude LAUNCH: answer the trust dialog before each paste
    #:              and again after one that took the paste or the Enter.
    #:   'detect' — a Claude follow-up: never count a paste or a submit made
    #:              while a modal is up, but type nothing into it.
    #:   None     — any other assistant: no modal logic at all.
    DIALOGS_ANSWER = 'answer'
    DIALOGS_DETECT = 'detect'

    @staticmethod
    def _dialog_mode(assistant):
        """The `dialogs` mode for a follow-up to a Build of `assistant`."""
        return (ClaudeTaskManager.DIALOGS_DETECT
                if (assistant or 'claude') == 'claude' else None)

    @staticmethod
    def _deliver_prompt(session_name, prompt_file, buf_name, submit=True,
                        retries=3, appear_timeout=None, dialogs=DIALOGS_DETECT):
        """`_deliver_prompt_outcome` as True (delivered), False (not), or
        None — MAYBE sent (`maybe_sent`), which must never be pasted again."""
        out = ClaudeTaskManager._deliver_prompt_outcome(
            session_name, prompt_file, buf_name, submit=submit,
            retries=retries, appear_timeout=appear_timeout, dialogs=dialogs,
        )
        if out['state'] == ClaudeTaskManager.DELIVERED:
            return True
        return None if out.get('maybe_sent') else False

    @staticmethod
    def _settle_outcome(session_name, needle, reason):
        """What a FAILED delivery left behind, read off the box once."""
        cls = ClaudeTaskManager
        copies = cls._paste_copies(cls._capture_pane(session_name), needle)
        if copies > 0:
            state = cls.LEFT_UNSENT
        elif copies == 0:
            state = cls.NOT_DELIVERED
        else:
            state = cls.UNKNOWN
        return {'state': state, 'reason': reason}

    @staticmethod
    def _deliver_prompt_outcome(session_name, prompt_file, buf_name,
                                submit=True, retries=3, appear_timeout=None,
                                dialogs=DIALOGS_DETECT):
        """Paste a prompt file into a live tmux TUI and verify delivery.

        Shared path for the initial prompt (create_task) and follow-ups
        (send_followup). Loads `prompt_file` into a tmux buffer, pastes it into
        the session's input box, and — when `submit` — presses Enter until the
        box empties.

        The paste is a BRACKETED one (`paste-buffer -p`): tmux wraps it in the
        paste start/end markers whenever the CLI asked for them, so the two
        always arrive as a pair. Without `-p` tmux sends the raw text with each
        newline as a carriage return, and Claude Code 2.1.325 submits the first
        line of a multi-line prompt on its own (measured, #927).

        A paste into a still-initializing TUI can be silently *dropped*, and
        re-sending Enter cannot recover that (the box is empty), so a dropped
        paste has to be pasted again (#288). But a paste into a SLOW TUI is
        only late, not lost: it is queued and shows up seconds later. Telling
        those apart is what this does — it waits, up to `appear_timeout`, for
        the prompt itself to appear in the box, and only re-pastes if it never
        does. Every re-paste empties the box first, and is abandoned if the box
        will not empty, so a late arrival can never leave two copies stacked in
        it (#805, #927).

        Returns `{'state', 'reason'}`: `DELIVERED`, or what the box was left
        holding — `LEFT_UNSENT` (the prompt is there, unsent), `NOT_DELIVERED`
        (it is not) or `UNKNOWN` (unreadable). A failure is loud, because the
        honest state is a Build that visibly never received its prompt rather
        than one quietly holding it unsent.

        `dialogs` (see DIALOGS_ANSWER) decides what a modal does. Unless it is
        None, nothing counts as delivered while a modal covers the box. Only
        'answer' (a Claude launch) types into one: the trust dialog is
        answered before each paste, and a paste the dialog took is done again
        once it is gone; any other modal stops delivery (#1130).
        """
        cls = ClaudeTaskManager
        answer = dialogs == cls.DIALOGS_ANSWER
        modals = dialogs is not None
        needle = cls._paste_needle(prompt_file)
        attempts = max(1, retries)
        budget = (cls.PASTE_APPEAR_TIMEOUT
                  if appear_timeout is None else appear_timeout)
        spend_by = time.time() + max(0.0, budget)
        reason = 'no attempt ran'
        for attempt in range(attempts):
            if answer and not cls._clear_blocking_modal(session_name)[0]:
                reason = 'a dialog is covering the input box'
                break
            # Never paste on top of a copy of this prompt. On the first attempt
            # that can only be a previous delivery round's leftovers (the
            # launch path retries around the trust dialog); on a retry it is
            # our own paste, which may have landed late after all.
            if attempt or cls._paste_copies(
                    cls._capture_pane(session_name), needle) > 0:
                if not cls._clear_composer(session_name, needle):
                    reason = 'the input box could not be emptied for a re-paste'
                    break
            try:
                subprocess.run(
                    ['tmux', 'load-buffer', '-b', buf_name, prompt_file],
                    capture_output=True, text=True, check=True,
                )
                before = cls._capture_pane(session_name)
                subprocess.run(
                    ['tmux', 'paste-buffer', '-p', '-b', buf_name,
                     '-t', session_name],
                    capture_output=True, text=True, check=True,
                )
            except subprocess.CalledProcessError as e:
                legacy_log('workspace', f'[ClaudeTaskManager] paste failed: {e}', file=sys.stderr)
                cls._delete_buffer(buf_name)
                reason = f'tmux refused the paste: {e}'
                continue
            landed, pasted = cls._wait_for_paste(
                session_name, needle, before,
                timeout=max(cls.PASTE_RETRY_FLOOR, spend_by - time.time()),
                modals=modals)
            covered = modals and cls._pane_shows_blocking_modal(pasted)
            if not landed and not covered:
                # A paste the composer is still INSIDE is buffered, not drawn,
                # so it reads as dropped -- and pasting again would stack a
                # second copy into the same open paste (#927). Close it and
                # look once more before calling it lost.
                cls._end_stuck_paste(session_name)
                landed, pasted = cls._wait_for_paste(
                    session_name, needle, before,
                    timeout=cls.PASTE_END_SETTLE, modals=modals)
                # The second look can be the one that finds a modal; reading
                # that as a dropped paste would paste into it (#1131 review).
                covered = modals and cls._pane_shows_blocking_modal(pasted)
            cls._delete_buffer(buf_name)
            if not landed:
                if covered:
                    # The modal has the keyboard, so the prompt never reached
                    # the composer. At launch the next attempt answers it and
                    # pastes again; anywhere else it is reported, not typed
                    # into (#800, #1130).
                    reason = 'a dialog is covering the input box'
                    if answer:
                        continue
                    break
                # The box is still empty at the deadline, so this paste really
                # was dropped rather than late — paste it again (#288).
                legacy_log('workspace', f'[ClaudeTaskManager] {session_name}: pasted prompt never '
                      f'appeared in the input box after '
                      f'{attempt + 1}/{attempts} attempt(s) (#805)',
                      file=sys.stderr)
                reason = 'the paste never appeared in the input box'
                continue
            if not submit:
                return {'state': cls.DELIVERED, 'reason': 'pasted, not submitted'}
            sent = cls._submit_and_confirm(session_name, needle, pasted,
                                           modals=modals)
            if sent is True:
                return {'state': cls.DELIVERED, 'reason': 'submitted'}
            if sent == cls.SUBMIT_CLEARED:
                reason = 'Escape emptied the input box before it was sent'
                continue
            if sent == cls.SUBMIT_BLOCKED:
                # A dialog came up over the box after our Enter. Whether the
                # Enter sent the prompt first only shows once the dialog is
                # gone, and only a box still HOLDING the prompt proves it was
                # not sent — a busy footer may simply not be drawn yet, and
                # pasting again then sends it twice (#1131 review).
                reason = 'a dialog covered the input box during the submit'
                if not answer or not cls._clear_blocking_modal(session_name)[0]:
                    legacy_log('workspace', f'[ClaudeTaskManager] {session_name}: '
                          f'{reason}; delivery unknown', file=sys.stderr)
                    return {'state': cls.UNKNOWN, 'reason': reason,
                            'maybe_sent': True}
                # One failed capture is not an answer: look again before
                # deciding (#1134 review).
                busy = False
                for look in range(cls.MAYBE_SENT_LOOKS):
                    if look:
                        time.sleep(cls.PASTE_POLL_INTERVAL)
                    pane = cls._capture_pane(session_name)
                    copies = cls._paste_copies(pane, needle)
                    busy = cls._pane_shows_busy(pane)
                    if copies >= 0 or busy:
                        break
                if copies > 0:
                    reason = 'a dialog took the Enter; pasting again'
                    continue
                if copies == 0 or busy:
                    return {'state': cls.DELIVERED,
                            'reason': 'submitted (a dialog then opened and '
                                      'was answered)'}
                # Still unreadable. The Enter may well have sent it, so this
                # is `maybe_sent`: reported, and never re-pasted by the reaper
                # — that would run the whole task twice (#1134 review).
                reason = ('a dialog covered the input box during the submit; '
                          'the box cannot be read')
                legacy_log('workspace', f'[ClaudeTaskManager] {session_name}: '
                      f'{reason}', file=sys.stderr)
                return {'state': cls.UNKNOWN, 'reason': reason,
                        'maybe_sent': True}
            # The prompt IS in the box and Enter did not clear it. Say so and
            # stop: another paste would only add a second copy of a prompt that
            # is already sitting there, and the box is now the one thing a
            # human (or the /key endpoint) can submit by hand.
            reason = ('the prompt is in the input box but Enter never '
                      'submitted it')
            break
        legacy_log('workspace', f'[ClaudeTaskManager] {session_name}: PROMPT NOT DELIVERED — '
              f'{reason} (#805)', file=sys.stderr)
        return cls._settle_outcome(session_name, needle, reason)

    #: Clear-the-dialog-and-deliver-again rounds at launch (#800).
    LAUNCH_PROMPT_ROUNDS = 2

    @staticmethod
    def _deliver_launch_prompt(session_name, prompt_file, buf_name,
                               expect_composer=True, rounds=None):
        """Deliver a freshly launched task's initial prompt, dialog and all.

        The seed in `_ensure_claude_trust` can be clobbered between the seed
        and the CLI reading it, so this is the post-launch half of #800 and it
        does not depend on the config at all:

          1. wait for the composer,
          2. answer the folder-trust dialog if it is in the way,
          3. paste + submit the prompt,
          4. if the dialog is STILL on screen, it ate the paste — go round
             again rather than leaving the prompt unsent.

        Step 4 is the part the old one-shot paste lacked: the dialog swallowed
        the text and the following Enter dismissed it, which is precisely how a
        Build ended up idle with `prompt_delivered: False` and an empty
        worktree. Re-pasting is safe here because a prompt that landed in the
        dialog never reached the composer.

        Returns `(delivered, saw_dialog)`. `delivered` is None when the prompt
        MAY have been sent (see _deliver_prompt): record it as unknown, never
        redeliver it (_launch_delivery_fields).
        """
        rounds = ClaudeTaskManager.LAUNCH_PROMPT_ROUNDS if rounds is None else rounds
        saw_dialog = False
        delivered = False
        for _ in range(max(1, rounds)):
            ClaudeTaskManager._wait_for_pane_ready(
                session_name, expect_composer=expect_composer)
            seen = False
            if expect_composer:
                seen, cleared = ClaudeTaskManager._clear_trust_dialog(session_name)
                saw_dialog = saw_dialog or seen
                if seen and cleared:
                    # The composer was behind the dialog; it has to paint
                    # before a paste can land in it.
                    ClaudeTaskManager._wait_for_pane_ready(
                        session_name, expect_composer=True)
            delivered = ClaudeTaskManager._deliver_prompt(
                session_name, prompt_file, buf_name,
                dialogs=(ClaudeTaskManager.DIALOGS_ANSWER if expect_composer
                         else None))
            if delivered is None:
                # Maybe sent: another round would paste it a second time.
                return None, saw_dialog
            if not expect_composer:
                break
            still_up = ClaudeTaskManager._pane_shows_trust_dialog(
                ClaudeTaskManager._capture_pane(session_name))
            if delivered and not still_up:
                break
            if not still_up and not seen:
                # Nothing trust-related in the way — `_deliver_prompt` already
                # retried its own paste, so another round just repeats it.
                break
            # A dialog was (or still is) in front of the composer, so whatever
            # `_deliver_prompt` thought it saw was the dialog reacting.
            saw_dialog = True
            delivered = False
        return delivered, saw_dialog

    @staticmethod
    def _delete_buffer(buf_name):
        subprocess.run(
            ['tmux', 'delete-buffer', '-b', buf_name],
            capture_output=True, text=True,
        )

    # How long to wait for a freshly spawned CLI's composer before giving up
    # and pasting anyway. Measured at 33s for a cold Claude Code start in a
    # container (275MB binary + MCP server spawn), against the old 12s ceiling
    # — so the wait expired, the prompt was pasted into a TUI not yet accepting
    # input, and Enter was ignored. The paste RENDERS, which is what makes the
    # failure so quiet: the task simply idles with its prompt sitting in the
    # composer until something reaps it.
    #
    # Raising this is close to free: _wait_for_pane_ready returns the moment
    # the composer appears, so a fast start is unaffected. The only cost is
    # that a genuinely stuck TUI is waited on for longer before we paste into
    # it regardless — and that paste was going to fail either way.
    PANE_READY_TIMEOUT = float(os.environ.get('KC_PANE_READY_TIMEOUT', '45'))

    # Consecutive failed captures that mean the session is GONE rather than
    # still drawing. `_capture_pane` returns None only when tmux itself errors,
    # and the session was created moments earlier — so a short run of failures
    # is a dead session, not a slow one. Three at the 0.6s default interval is
    # under two seconds, well inside the noise of a real TUI's startup.
    PANE_GONE_STRIKES = 3

    @staticmethod
    def _wait_for_pane_ready(session_name, floor=2.0, ceiling=None, interval=0.6,
                             expect_composer=False):
        """Block until the session's TUI is ready for a pasted prompt.

        Prefers a real input-readiness signal — the composer affordance (see
        _pane_input_ready) — over mere screen stability. A freshly spawned CLI
        paints staggered async startup notices (banner, promos, plan-limit /
        auto-update warnings); a quiet gap between them can look 'settled'
        while the composer still isn't accepting input, silently dropping the
        pasted prompt (issue #288). Returns True once the composer is
        detected.

        When `expect_composer` is False (non-Claude UIs without that footer),
        falls back to the old settle heuristic — two identical captures
        `interval` apart — so those launches don't stall. Gives up after
        `ceiling` seconds either way so a perpetually-animating UI still gets
        the prompt (the paste path then verifies + retries delivery). Returns
        False straight away on Claude's folder-trust modal: no composer is
        coming while it is up, and the caller has to answer it first (#800).
        Best-effort; safe if capture fails.
        """
        if ceiling is None:
            ceiling = ClaudeTaskManager.PANE_READY_TIMEOUT
        time.sleep(floor)
        deadline = time.time() + max(0.0, ceiling - floor)
        prev = ClaudeTaskManager._capture_pane(session_name)
        if ClaudeTaskManager._pane_input_ready(prev):
            return True
        # A composer behind the folder-trust modal is never going to appear, so
        # waiting out the ceiling for it just delays the answer by 45s per
        # wedged launch — and with 8–10 Builds starting at once that is the
        # whole problem (#800). Hand back to the caller, which answers the
        # dialog and then waits again for the composer it was covering.
        if ClaudeTaskManager._pane_shows_trust_dialog(prev):
            return False
        # A capture that FAILS is not a pane that is still drawing — tmux says
        # "can't find session". Waiting out the full ceiling for a session that
        # no longer exists buys nothing: the paste that follows cannot land
        # either. A few consecutive misses is the give-up signal, which also
        # stops a launch that died instantly from polling tmux ~75 times.
        misses = 1 if prev is None else 0
        while time.time() < deadline:
            time.sleep(interval)
            cur = ClaudeTaskManager._capture_pane(session_name)
            if ClaudeTaskManager._pane_input_ready(cur):
                return True
            if ClaudeTaskManager._pane_shows_trust_dialog(cur):
                return False
            if cur is None:
                misses += 1
                if misses >= ClaudeTaskManager.PANE_GONE_STRIKES:
                    return False
            else:
                misses = 0
            if not expect_composer and cur is not None and cur == prev:
                return False
            prev = cur
        return False

    @staticmethod
    def _is_safe_response_url(url):
        """Allow only http(s) URLs to public IPs. Reject:
          - non-http(s) schemes (file://, gopher://) — they turn urlopen() into
            an SSRF / local-file primitive
          - hosts that resolve to RFC1918, link-local, loopback or unspecified
            ranges — would let an attacker probe the cloud metadata service
            (169.254.169.254), in-cluster services (10.x), or the workspace
            itself (localhost)
        Set ALLOW_INTERNAL_HOOKS=true to opt back in (single-user / trusted
        deploys that need to POST hook results into the cluster)."""
        if not url or not isinstance(url, str):
            return False
        try:
            parsed = urllib.parse.urlparse(url)
        except (ValueError, TypeError):
            return False
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            return False
        if ALLOW_INTERNAL_HOOKS:
            return True
        host = parsed.hostname or ''
        if not host:
            return False
        # Resolve to *all* addresses; reject if any one is internal. This is a
        # cheap pre-check at task-creation time; the authoritative check (and
        # DNS pinning that closes the TOCTOU / rebinding window) happens at
        # delivery time in _resolve_and_pin. Fail CLOSED: an unresolvable host
        # is rejected rather than deferred to urlopen — deferring lets the name
        # resolve to an internal target at fire time.
        try:
            infos = socket.getaddrinfo(host, None)
        except (socket.gaierror, UnicodeError):
            return False
        if not infos:
            return False
        for info in infos:
            sockaddr = info[4]
            try:
                addr = sockaddr[0]
            except (IndexError, TypeError):
                return False
            if _hook_public_ip(addr) is None:
                return False
        return True

    # Bounded retries for completion-hook delivery (issue #97).
    HOOK_MAX_ATTEMPTS = int(os.environ.get('KC_HOOK_MAX_ATTEMPTS', '4'))

    @staticmethod
    def _build_hook_request(meta):
        """Build (url, body_bytes, headers) for the completion hook, or
        (None, None, None) when the URL is missing/unsafe."""
        url = meta.get('response_url')
        if not ClaudeTaskManager._is_safe_response_url(url):
            return None, None, None
        try:
            tail_output = ClaudeTaskManager.get_task_output(meta.get('task_id', ''), tail=200) or ''
        except Exception:
            tail_output = ''
        payload = {
            'task_id': meta.get('task_id'),
            'status': meta.get('status'),
            'prompt': meta.get('prompt'),
            'workdir': meta.get('workdir'),
            'source': meta.get('source'),
            'created_at': meta.get('created_at'),
            'finished_at': meta.get('finished_at') or meta.get('killed_at'),
            # Only set on `terminated` (#792). A receiver that cares just about
            # done-ness can keep reading `status`; one that auto-recovers needs
            # to know the run was wiped rather than finished.
            'termination_reason': meta.get('termination_reason'),
            'output': tail_output,
        }
        body = json.dumps(payload).encode('utf-8')
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'kube-coder-completion-hook/1.0',
        }
        secret = meta.get('response_secret')
        if secret:
            sig = hmac.new(secret.encode('utf-8'), body, hashlib.sha256).hexdigest()
            headers['X-Kube-Coder-Signature-256'] = f'sha256={sig}'
        return url, body, headers

    @staticmethod
    def _record_hook_delivery(task_id, delivery):
        """Persist completion-hook delivery state on the task meta (best-effort)."""
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        if not os.path.isfile(os.path.join(task_dir, 'task.json')):
            return
        try:
            ClaudeTaskManager._atomic_update_meta(
                task_dir, lambda m: m.__setitem__('hook_delivery', delivery))
        except Exception:
            pass

    @staticmethod
    def _resolve_and_pin(host, port):
        """Resolve `host` exactly ONCE and return a single validated IP string
        to connect to (see safe_http.resolve_and_pin). Kept as a method because
        it is part of this manager's tested surface; the policy decision —
        whether ALLOW_INTERNAL_HOOKS relaxes the public-only classification —
        stays HERE rather than in safe_http, which takes it as a parameter."""
        return safe_http.resolve_and_pin(
            host, port, allow_internal=ALLOW_INTERNAL_HOOKS)

    @staticmethod
    def _hook_urlopen(req, timeout=10):
        """urlopen replacement for completion-hook delivery that pins the
        connection to a validated IP and rejects redirects (see
        safe_http.open_pinned). Raises _HookSSRFError for an
        unsafe/unresolvable/unsupported target; other errors propagate as
        usual so _deliver_hook's retry/dead-letter logic is unchanged.

        The hook's response body is UNUSED, so we drain at most
        HOOK_MAX_RESPONSE_BYTES and discard it — a hostile endpoint must not be
        able to stream us unbounded data at delivery time. (Board fetches want
        the body instead and call safe_http.fetch.)"""
        resp = safe_http.open_pinned(
            req, timeout=timeout, allow_internal=ALLOW_INTERNAL_HOOKS)
        try:
            resp.read(HOOK_MAX_RESPONSE_BYTES)
        except Exception:
            pass
        return resp

    @staticmethod
    def _deliver_hook(task_id, url, body, headers, max_attempts=None):
        """POST with bounded exponential-backoff retry; record delivery state.

        On success persists hook_delivery={state:'delivered',...}; on exhaustion
        persists {state:'failed', last_error,...} (the dead-letter the redeliver
        endpoint re-attempts). A permanent 4xx (except 429) is not retried.
        Runs in a daemon thread; never raises.
        """
        attempts = max_attempts or ClaudeTaskManager.HOOK_MAX_ATTEMPTS
        last_err = ''
        for attempt in range(1, attempts + 1):
            try:
                req = urllib.request.Request(url, data=body, headers=headers, method='POST')
                with ClaudeTaskManager._hook_urlopen(req, timeout=10) as resp:
                    status = getattr(resp, 'status', 200)
                ClaudeTaskManager._record_hook_delivery(task_id, {
                    'state': 'delivered', 'attempts': attempt,
                    'status': status, 'delivered_at': time.time(),
                })
                # Counted here rather than derived from task.json (#105): a
                # pruned task takes its delivery record with it, and a total
                # that can fall is not a counter. NB outcome, not task_id —
                # per-task labels are unbounded cardinality.
                ProcessCounters.inc(PrometheusMetricsCollector.HOOK_COUNTER,
                                    {'outcome': 'delivered'})
                legacy_log('workspace', f'[completion-hook] task={task_id} -> {url} ({status}) attempt {attempt}')
                return
            except urllib.error.HTTPError as e:
                last_err = f'HTTP {e.code}'
                if 400 <= e.code < 500 and e.code != 429:
                    break  # permanent client error — don't waste attempts
            except Exception as e:
                last_err = f'{type(e).__name__}: {e}'
            if attempt < attempts:
                time.sleep(min(30.0, 0.5 * (2 ** (attempt - 1))))
        ClaudeTaskManager._record_hook_delivery(task_id, {
            'state': 'failed', 'attempts': attempts,
            'last_error': last_err, 'last_attempt_at': time.time(),
        })
        ProcessCounters.inc(PrometheusMetricsCollector.HOOK_COUNTER,
                            {'outcome': 'failed'})
        legacy_log('workspace', f'[completion-hook] task={task_id} -> {url} FAILED after {attempts}: {last_err}',
              file=sys.stderr)

    @staticmethod
    def _fire_completion_hook(meta):
        """Deliver the task's terminal state to meta['response_url'] with
        bounded retries, from a daemon thread.

        Idempotent: callers set meta['hook_fired_at'] under the meta lock before
        invoking this, so duplicate transitions (e.g. concurrent reconciles)
        don't re-send. Delivery is retried with backoff and dead-lettered on
        exhaustion (see _deliver_hook / redeliver_hook). HMAC signing via
        response_secret is unchanged.
        """
        url, body, headers = ClaudeTaskManager._build_hook_request(meta)
        if url is None:
            if meta.get('response_url'):
                legacy_log('workspace', f'[completion-hook] task={meta.get("task_id")} skipped: '
                      'unsafe URL scheme', file=sys.stderr)
            return
        threading.Thread(
            target=ClaudeTaskManager._deliver_hook,
            args=(meta.get('task_id', '?'), url, body, headers),
            daemon=True,
        ).start()

    @staticmethod
    def redeliver_hook(task_id):
        """Re-attempt a task's completion hook (used by the redeliver endpoint).
        Returns (ok: bool, message: str)."""
        task_dir = os.path.join(ClaudeTaskManager.TASKS_DIR, task_id)
        meta_path = os.path.join(task_dir, 'task.json')
        if not os.path.isfile(meta_path):
            return False, 'task not found'
        try:
            with open(meta_path) as f:
                meta = json.load(f)
        except (OSError, json.JSONDecodeError):
            return False, 'task metadata unreadable'
        url, body, headers = ClaudeTaskManager._build_hook_request(meta)
        if url is None:
            return False, 'task has no (valid) response_url'
        threading.Thread(
            target=ClaudeTaskManager._deliver_hook,
            args=(task_id, url, body, headers),
            daemon=True,
        ).start()
        return True, 'redelivery started'

    # ── Build token accounting (#574) ────────────────────────────────────
    # Builds run an interactive CLI in a tmux pane: no structured stream, so no
    # Build had ever reported a token. Claude Code does write a durable JSONL
    # transcript per session, and its assistant records carry per-message `model`
    # + `usage` — so a Build's spend is recoverable by reading that file. The
    # transcript path is deterministic because create_task pins the CLI's session
    # id (see assistant_command).
    #
    # Seconds between transcript re-scans for one task. Scans are incremental
    # (resume offset per file), but /metrics and the task list poll often enough
    # that a floor is worth having.
    USAGE_SCAN_INTERVAL = float(os.environ.get('KC_USAGE_SCAN_INTERVAL', '15'))

    @staticmethod
    def _usage_unavailable(meta, coverage):
        """A zero ledger stamped with WHY it is zero — the difference between
        'this Build spent nothing' and 'nothing here can be measured'."""
        u = tu.empty_usage(source=tu.SOURCE_TRANSCRIPT, coverage=coverage)
        u['assistant'] = meta.get('assistant') or ''
        return u

    @staticmethod
    def ingest_usage(meta, task_dir, force=False):
        """Fold this Build's transcript usage into task.json, and return it.

        Idempotent: `token_usage.ingest` keeps a per-file cumulative ledger plus
        a resume offset, and the totals are recomputed as the sum over files — so
        re-scanning an unchanged transcript adds nothing, and even a full rescan
        after losing the resume state converges to the same figure instead of
        doubling it. There is also no overlap with the Hypervisor's own
        accounting: a thread's usage comes from its live stream, and a Build
        reads only the one transcript whose session id it launched with, so two
        sessions sharing a workdir can no longer be attributed to each other.

        Never raises, and never mutates status — measuring a Build must not be
        able to affect it. Returns the usage dict, or None when nothing was done.
        """
        if not (_TOKEN_USAGE_AVAILABLE and _HYPERVISOR_AVAILABLE):
            return None
        try:
            existing = meta.get('usage') if isinstance(meta.get('usage'), dict) else {}
            assistant = meta.get('assistant') or ''
            if not tu.is_instrumented(assistant):
                has_trace = (not _TOOL_TRACE_AVAILABLE
                             or (isinstance(meta.get('trace'), dict)
                                 and meta['trace'].get('coverage') == tt.COVERAGE_NONE))
                if existing.get('coverage') == tu.COVERAGE_NOT_INSTRUMENTED and has_trace:
                    return existing
                return ClaudeTaskManager._store_usage(
                    meta, task_dir,
                    ClaudeTaskManager._usage_unavailable(
                        meta, tu.COVERAGE_NOT_INSTRUMENTED), None,
                    trace=tt.empty_trace(tt.COVERAGE_NONE) if _TOOL_TRACE_AVAILABLE else None,
                    privileged_ops=[] if _TOOL_TRACE_AVAILABLE else None)
            session_id = meta.get('claude_session_id') or ''
            if not _valid_uuid(session_id):
                has_trace = (not _TOOL_TRACE_AVAILABLE
                             or (isinstance(meta.get('trace'), dict)
                                 and meta['trace'].get('coverage') == tt.COVERAGE_NO_SESSION))
                if existing.get('coverage') == tu.COVERAGE_NO_SESSION and has_trace:
                    return existing
                return ClaudeTaskManager._store_usage(
                    meta, task_dir,
                    ClaudeTaskManager._usage_unavailable(
                        meta, tu.COVERAGE_NO_SESSION), None,
                    trace=tt.empty_trace(tt.COVERAGE_NO_SESSION) if _TOOL_TRACE_AVAILABLE else None,
                    privileged_ops=[] if _TOOL_TRACE_AVAILABLE else None)

            state = meta.get('usage_ingest') if isinstance(
                meta.get('usage_ingest'), dict) else {}
            live = meta.get('status') in task_status.LIVE_STATUSES
            has_trace = not _TOOL_TRACE_AVAILABLE or isinstance(meta.get('trace'), dict)
            if not live and state.get('final') and has_trace:
                return existing or None
            if live and not force:
                last = state.get('scanned_at')
                if (isinstance(last, (int, float))
                        and time.time() - last < ClaudeTaskManager.USAGE_SCAN_INTERVAL):
                    return existing or None

            workdir = meta.get('workdir') or '/home/dev'
            main = hv_locate_session_log(workdir, session_id)
            paths = [main] if main else []
            paths += tu.subagent_transcripts(
                hv_claude_project_dir(workdir), session_id)

            scan_state = state if (not _TOOL_TRACE_AVAILABLE or 'trace' in state or not state.get('files')) else {}
            collector = (
                tt.TraceCollector(
                    task_dir, workdir=workdir,
                    allowed_roots=tt.allowed_roots_for_meta(meta),
                    prev_state=scan_state.get('trace'), main_path=main)
                if _TOOL_TRACE_AVAILABLE else None
            )
            usage, new_state = tu.ingest(
                paths, scan_state, coverage=tu.COVERAGE_MEASURED,
                on_record=collector.on_record if collector else None,
                on_reset=collector.on_reset if collector else None)
            usage['assistant'] = assistant
            usage['session_id'] = session_id
            usage['transcript_found'] = bool(paths)
            usage['recent_calls'] = tu.recent_calls(new_state, main)
            trace_summary = priv_ops = None
            if collector is not None:
                trace_summary, priv_ops, trace_state = collector.finalize(
                    paths, coverage=tt.COVERAGE_MEASURED)
                new_state['trace'] = trace_state
            new_state['final'] = not live
            return ClaudeTaskManager._store_usage(
                meta, task_dir, usage, new_state,
                trace=trace_summary, privileged_ops=priv_ops)
        except Exception as e:
            # Ingestion is measurement; a failure here must cost the Build
            # nothing. Log and move on.
            legacy_log('workspace', f'[token-usage] build ingest failed for '
                  f'{meta.get("task_id")}: {type(e).__name__}: {e}',
                  file=sys.stderr)
            return None

    @staticmethod
    def _usage_row(meta):
        """(coverage, migrated usage or None) — all build_token_totals needs
        from one task.json. Small on purpose: _TASK_USAGE_FILES keeps one per
        task, and a whole parsed meta per task would cost ~100 MB."""
        if not isinstance(meta, dict):
            return None
        u = meta.get('usage') if isinstance(meta.get('usage'), dict) else {}
        cov = u.get('coverage') or tu.assistant_coverage(meta.get('assistant'))
        return cov, (tu.migrate(u) if tu.classes_total(u) else None)

    # Usage rows per task.json version: an unchanged file is a stat, not a
    # json.load, on every /metrics refresh (5k+ Builds took ~1 s to re-parse).
    _TASK_USAGE_FILES = poll_cache.ParsedFileCache(
        lambda meta: ClaudeTaskManager._usage_row(meta))

    @staticmethod
    def _scan_task_usage():
        """_usage_row for every task.json, re-reading only changed files."""
        cache = ClaudeTaskManager._TASK_USAGE_FILES
        ClaudeTaskManager.ensure_tasks_dir()
        try:
            entries = os.listdir(ClaudeTaskManager.TASKS_DIR)
        except OSError:
            return []
        paths = [os.path.join(ClaudeTaskManager.TASKS_DIR, e, 'task.json')
                 for e in entries]
        rows = [r for r in map(cache.get, paths) if r is not None]
        cache.retain(paths)
        return rows

    @staticmethod
    def build_token_totals(task_metas=None):
        """`(usage, coverage)` aggregated over every Build (#574).

        Read-only: sums what ingest_usage already persisted and never touches a
        transcript, so /metrics stays cheap enough to poll. `coverage` counts how
        many Builds are measurable at all, which is what stops a pile of
        uninstrumented zeros from reading as a real total.

        `task_metas` lets a caller hand in a task.json list it already scanned
        (#105) so one walk of the tasks directory serves both; `None` scans,
        through the per-file cache in _scan_task_usage."""
        agg = tu.empty_usage(source=tu.SOURCE_TRANSCRIPT)
        tasks = measured = not_instrumented = no_session = 0
        rows = (ClaudeTaskManager._scan_task_usage() if task_metas is None
                else map(ClaudeTaskManager._usage_row, task_metas))
        for row in rows:
            if row is None:
                continue
            cov, usage = row
            if cov == tu.COVERAGE_NOT_INSTRUMENTED:
                not_instrumented += 1
            elif cov == tu.COVERAGE_NO_SESSION:
                no_session += 1
            else:
                measured += 1
            if usage is not None:
                tu.add_usage(agg, usage)
                tasks += 1
        return (tu.public_block(agg, tasks=tasks),
                tu.coverage_summary(measured=measured,
                                    not_instrumented=not_instrumented,
                                    no_session_id=no_session))

    @staticmethod
    def usage_view(meta):
        """A Build's token ledger for the API: the four priceable classes apart,
        the per-model breakdown, and the coverage marker — never the private
        resume state. Always present, so a client can always tell 'measured 0'
        from 'not instrumented' (#574)."""
        if not _TOKEN_USAGE_AVAILABLE:
            return None
        u = meta.get('usage') if isinstance(meta.get('usage'), dict) else {}
        return tu.public_block(
            u,
            schema=tu.SCHEMA_VERSION,
            source=u.get('source') or tu.SOURCE_TRANSCRIPT,
            coverage=u.get('coverage') or tu.assistant_coverage(meta.get('assistant')),
            transcript_found=bool(u.get('transcript_found')),
            warnings=list(u.get('warnings') or []),
            updated_at=u.get('updated_at'),
            context_gauge=ClaudeTaskManager._build_gauge(u),
        )

    @staticmethod
    def _build_gauge(u):
        """Context/cache gauge (#946) for a Build's latest main-thread API
        call, from the records ingest_usage keeps. None when unavailable."""
        if not _CONTEXT_GAUGE_AVAILABLE:
            return None
        try:
            recent = [r for r in (u.get('recent_calls') or []) if isinstance(r, dict)]
            if not recent:
                return None
            records = [cg.make_record(r, r, model=r.get('model') or '', at=r.get('at'))
                       for r in recent[-2:]]
            last = records[-1]
            prev = records[-2] if len(records) > 1 else None
            return cg.gauge(last, prev, unit='call')
        except Exception:
            return None

    @staticmethod
    def _store_usage(meta, task_dir, usage, ingest_state,
                     trace=None, privileged_ops=None):
        """Persist a Build's usage ledger (and optional tool trace / privileged
        ops) in one locked read-modify-write."""
        def mutate(m):
            m['usage'] = usage
            if ingest_state is None:
                m.pop('usage_ingest', None)
            else:
                m['usage_ingest'] = ingest_state
            if trace is not None:
                m['trace'] = trace
            if privileged_ops is not None:
                m['privileged_ops'] = privileged_ops
        updated = ClaudeTaskManager._atomic_update_meta(task_dir, mutate)
        meta['usage'] = usage
        if ingest_state is None:
            meta.pop('usage_ingest', None)
        else:
            meta['usage_ingest'] = ingest_state
        if trace is not None:
            meta['trace'] = trace
        if privileged_ops is not None:
            meta['privileged_ops'] = privileged_ops
        return (updated or meta).get('usage')

    @staticmethod
    def _waiting_reason(meta, screen):
        """Why a `waiting-for-input` Build is parked: `trust_dialog`,
        `undelivered`, `question` or `idle`, in that precedence.

        `idle` means no question was detected, never that the work is done:
        parse_screen_prompt only knows Claude Code's menus and (y/n) markers,
        so an agent asking in prose reads as `idle`.
        """
        if meta.get('stalled_at_trust_dialog'):
            return 'trust_dialog'
        if meta.get('prompt_delivered') is False:
            return 'undelivered'
        try:
            return 'question' if parse_screen_prompt(screen) else 'idle'
        except Exception as e:
            legacy_log('workspace', f'[ClaudeTaskManager] prompt parse failed: {e}',
                  file=sys.stderr)
            return 'idle'

    @staticmethod
    def _refresh_waiting_reason(meta, task_dir, screen):
        """Keep the stored reason true while the status stays waiting.

        A reason's inputs move without a status change: the delivery thread and
        the reaper record `prompt_delivered`, the trust stall is noted or
        retracted, and a Build parked before this field existed has none. The
        reconciler already holds the screen, so this costs no tmux call and
        writes only on a change.

        Deliberately publishes no `task.status`: the status did not change,
        watchers and clients treat that event as a transition, and every list
        polls anyway.
        """
        cls = ClaudeTaskManager
        if cls._waiting_reason(meta, screen) == meta.get('waiting_reason'):
            return

        def mutate(m):
            if m.get('status') != 'waiting-for-input':
                return False
            m['waiting_reason'] = cls._waiting_reason(m, screen)

        try:
            updated = cls._atomic_update_meta(task_dir, mutate)
        except Exception as e:
            legacy_log('workspace', f'[ClaudeTaskManager] waiting_reason update failed: {e}',
                  file=sys.stderr)
            return
        cls._adopt_meta(meta, updated)

    @staticmethod
    def _apply_detected_prompt(meta, prompt):
        """A response that found a prompt in its wider capture must not call
        the Build `idle`: quick-reply buttons under an Idle label would be a
        false idle on a real question. Response-only, because the stored value
        comes from the visible screen and the next poll would undo a write."""
        if prompt and meta.get('waiting_reason') == 'idle':
            meta['waiting_reason'] = 'question'

    @staticmethod
    def _note_trust_stall(meta, task_dir, screen):
        """Record — or retract — `stalled_at_trust_dialog` for a live task.

        `waiting-for-input` is also the normal state of a task that finished
        its turn and went idle, so a Build wedged on Claude's folder-trust
        modal looks exactly like one that ran to completion. That ambiguity
        cost an orchestrator 12 hours of throughput across three Builds
        (#800); this makes the two states tell apart in the task record, for
        the dashboard and for anything polling the API.

        Writes only when the flag actually flips, so a steady screen — the
        overwhelmingly common case, on every poll of every task — costs
        nothing beyond the capture the reconciler already took.
        """
        stalled = ClaudeTaskManager._pane_shows_trust_dialog(screen)
        if stalled == bool(meta.get('stalled_at_trust_dialog')):
            return

        def mutate(m):
            if stalled:
                m['stalled_at_trust_dialog'] = True
            else:
                m.pop('stalled_at_trust_dialog', None)

        try:
            updated = ClaudeTaskManager._atomic_update_meta(task_dir, mutate)
        except Exception as e:
            legacy_log('workspace', f'[ClaudeTaskManager] trust-stall flag update failed: {e}',
                  file=sys.stderr)
            return
        if updated is None:
            return
        if stalled:
            meta['stalled_at_trust_dialog'] = True
        else:
            meta.pop('stalled_at_trust_dialog', None)

    @staticmethod
    def _reconcile_status(meta, task_dir):
        """If task.json says running but tmux session is gone, update status.
        Also check for waiting-for-input patterns in running tasks.

        A gone session resolves to `completed` or, when the pod restarted out
        from under the task, `terminated` (#792) — see boot_id().
        """
        current_status = meta.get('status', 'unknown')
        # Token accounting (#574) — best-effort, never blocking. Throttled while
        # the Build is live; runs once unthrottled after it goes terminal so the
        # final figure includes the last turn, then stops for good.
        ClaudeTaskManager.ingest_usage(meta, task_dir)

        # If task is already finished, no need to check further
        if current_status not in task_status.LIVE_STATUSES:
            return
        if meta.get('task_id') in ClaudeTaskManager._launching:
            return

        session_name = meta.get('tmux_session', '')
        if not session_name:
            return

        check = subprocess.run(
            ['tmux', 'has-session', '-t', session_name],
            capture_output=True, text=True,
        )

        # If tmux session is gone, the task is over. Check the persisted
        # exit_code first: a wrapper that wrote one did finish (non-zero ->
        # error, 0 -> completed), even across a pod restart. Only when no
        # exit_code was written do we fall back to boot_id (#792) to tell a
        # pod restart (`terminated`) from a normal disappearance (`completed`,
        # flagged `exit_code_missing` so callers can tell).
        if check.returncode != 0:
            exit_code = task_status.read_exit_code(task_dir)
            boot = ClaudeTaskManager.boot_id()
            task_boot = meta.get('boot_id') or ''
            wiped = bool(boot) and bool(task_boot) and task_boot != boot
            fields = {}
            if exit_code is not None and exit_code != 0:
                to_status = 'error'
                fields['error'] = f'agent exited with code {exit_code}'
                fields['failure_class'] = 'tool'
                auth = provider_auth.for_build(
                    meta, provider_auth.output_tail(task_dir), time.time())
                if auth:
                    fields['auth_required'] = auth
            elif exit_code is None and wiped:
                to_status = 'terminated'
                fields['termination_reason'] = 'pod_restart'
                fields['failure_class'] = 'infra'
            else:
                to_status = 'completed'
                if exit_code is None:
                    fields['exit_code_missing'] = True
            if exit_code is not None:
                fields['exit_code'] = exit_code
            updated, _ = ClaudeTaskManager._transition(
                task_dir, to_status, fields=fields or None)
            ClaudeTaskManager._adopt_meta(meta, updated)
            return

        # Session is alive. Adopt it into this boot if it predates us (#792):
        # task.json may have been written by an older image that never stamped
        # a boot, or by a process whose /tmp marker was unreadable. Stamping it
        # now means the NEXT restart is still detectable. Guarded, so this is
        # one write per task per boot rather than one per poll.
        boot = ClaudeTaskManager.boot_id()
        if boot and (meta.get('boot_id') or '') != boot:
            def adopt(m):
                m['boot_id'] = boot
            if ClaudeTaskManager._atomic_update_meta(task_dir, adopt) is not None:
                meta['boot_id'] = boot

        # Derive waiting-for-input from render *quiescence*
        # rather than scraping prompt text (which never worked across the
        # full-screen TUIs Claude/Ante/OpenCode render). While an agent works
        # it streams output / animates a spinner+timer, so the captured screen
        # keeps changing; once it finishes a turn or hits a prompt the screen
        # goes static. Stable for >= IDLE_WAITING_SECONDS ⇒ waiting-for-input.
        # `last_activity_at` (the moment the screen last changed) also lets the
        # dashboard show idle duration and escalate long-idle ("stale") tasks.
        capture_cmd = subprocess.run(
            ['tmux', 'capture-pane', '-t', session_name, '-p'],
            capture_output=True, text=True,
        )
        if capture_cmd.returncode != 0:
            return
        screen = strip_ansi(capture_cmd.stdout or '')
        # Before anything else: is this screen the folder-trust dialog? A Build
        # parked on it is otherwise indistinguishable from one that finished
        # and went idle — both read `waiting-for-input` (#800).
        ClaudeTaskManager._note_trust_stall(meta, task_dir, screen)
        digest = hashlib.sha1(screen.encode('utf-8', 'replace')).hexdigest()
        now = time.time()

        if digest != meta.get('pane_hash'):
            # Screen changed → activity. Record it, reset the idle clock, and
            # if we had flagged waiting, return to running.
            def note_activity(m):
                # Parked under us (#928): this screen is the session the
                # reaper just closed, and `running` would have nothing behind it.
                if m.get('status') not in task_status.LIVE_STATUSES:
                    return False
                m['pane_hash'] = digest
                m['last_activity_at'] = now

            updated, _ = ClaudeTaskManager._transition(
                task_dir, 'running', record=note_activity)
            ClaudeTaskManager._adopt_meta(meta, updated)
            return

        # Screen unchanged since the previous capture.
        if current_status == 'running':
            stable_since = meta.get('last_activity_at') or now
            # A screen that stopped on its provider's sign-in error is waiting
            # now, not after the idle window: the card should show at once.
            if now - stable_since >= IDLE_WAITING_SECONDS or \
                    provider_auth.for_build(meta, screen, now):
                updated, _ = ClaudeTaskManager._transition(
                    task_dir, 'waiting-for-input', screen=screen)
                ClaudeTaskManager._adopt_meta(meta, updated)
        elif current_status == 'waiting-for-input':
            ClaudeTaskManager._refresh_waiting_reason(meta, task_dir, screen)

    @staticmethod
    def _adopt_meta(meta, fresh):
        """Make a caller's in-memory task match what is on disk, including
        when another writer got there first."""
        if fresh is not None:
            meta.clear()
            meta.update(fresh)



