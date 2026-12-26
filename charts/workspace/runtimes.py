"""One declarative catalog of the agent runtimes this workspace can launch (#604).

Adding an agent CLI used to mean editing the same assistant id into a handful of
unrelated places: an `if assistant ==` branch in server.py that built the
interactive command, a second branch in mcp_agent_orchestrator.py that built the
headless one, a hand-maintained `_HEADLESS_CAPABLE` set that had to agree with
both, and a per-runtime model-default helper next to it. Four encodings of one
fact, which is three opportunities to drift — and they had drifted (see the
DIVERGENCE notes on `codex` and `deepseek-harness` below, each frozen by
tests/runtime_command_matrix_test.py).

This module is the single place a runtime id exists. Everything else derives
from it:

    RUNTIMES[id]['launch_args']       interactive REPL   (server.assistant_command)
    RUNTIMES[id]['orch_launch_args']  attachable sub-agent (orchestrator)
    RUNTIMES[id]['headless_args']     one-shot sub-agent   (orchestrator)
    RUNTIMES[id]['headless_capable']  derived: `headless_args` is not None
    RUNTIMES[id]['opt_in_env']        off unless the chart sets that env var

`opt_in_env` marks a runtime the workspace does NOT offer by default (#754):
the CLI is in the image, but nothing sets it up at boot and no picker lists it
until an operator turns the chart value on. It belongs here for the same reason
every other per-runtime fact does — the dashboard's picker, the orchestrator's
tool enum and the launch guard all need the same answer, and three copies of it
would drift.

`headless_capable` is no longer a separate set that can disagree with the
branch bodies — it IS the presence of a headless template, so a runtime cannot
claim a mode it has no command for. A runtime with no genuine one-shot mode
(kc-harness reads stdin) declares `headless_args: None` deliberately, and the
orchestrator falls back to pasting the prompt into its REPL.

## Template grammar

A template is a list of tokens joined with single spaces. Each token is either:

  * a literal string  — spliced verbatim, NEVER quoted. `"$PWD"` is a literal on
    purpose: the command is run under `bash -lc` and must expand at launch.
  * a placeholder     — MODEL / PROMPT / ARG resolve to a caller- or
    env-supplied value and are ALWAYS shell-quoted; SKIP / EFFORT splice
    pre-rendered argv fragments.
  * a nested list     — an optional group, emitted only when every placeholder
    inside it resolves non-empty. This is what makes `['--model', MODEL]`
    disappear entirely for a CLI that should pick its own default, instead of
    emitting a dangling flag.

Quoting is the renderer's job, once, rather than a per-branch obligation that
every new site has to remember against a hostile env var. `quote` is injected
rather than imported because the two callers ship different (both safe)
quoters — server.py uses `shlex.quote`, the orchestrator a narrower allowlist —
and #604 is a refactor that must not change a single emitted byte. Converging
them is a deliberate follow-up, not a side effect of this one.
"""

import os
import re
import shutil
import subprocess
import threading
import time

# ── Placeholders ─────────────────────────────────────────────────────────────
MODEL = '{{model}}'    # resolved model id (with `model_prefix`), shell-quoted
PROMPT = '{{prompt}}'  # the sub-agent's prompt, shell-quoted
ARG = '{{arg}}'        # one extra runtime-specific value (librefang's agent name)
SKIP = '{{skip}}'      # the CLI's skip-approvals flag, when the caller asked
EFFORT = '{{effort}}'  # pre-quoted argv from ClaudeTaskManager.effort_cli_args

_PLACEHOLDERS = (MODEL, PROMPT, ARG, SKIP, EFFORT)

# `librefang chat` / `librefang message` talk to the kernel daemon and panic
# ("there is no reactor running") when none is up, killing the tmux session
# instantly. `librefang start` self-daemonizes and is a no-op when already
# running; poll status briefly so the command doesn't run before the daemon's
# API binds. Declared once here because BOTH launch paths need it.
LIBREFANG_DAEMON_BOOTSTRAP = (
    'librefang status -q >/dev/null 2>&1 || { '
    'librefang start >/dev/null 2>&1 || true; '
    'for _ in 1 2 3 4 5 6 7 8 9 10; do '
    'librefang status -q >/dev/null 2>&1 && break; sleep 1; '
    'done; }; '
)

# Zen's free tool-capable model ids (#395, #1020). Owned here and imported by
# opencode_config.py so server.py, orchestrator, and start.sh never drift.
OPENCODE_ZEN_FREE_MODELS = (
    'deepseek-v4.1-flash-free',
    'big-pickle',
    'mimo-v2.6-flash-free',
    'nemotron-3.5-super-vl-free',
    'nemotron-3.5-lightning-free',
    'iceman-free',
    'hy4-flash-free',
    'flint-v1.1-free',
)
OPENCODE_ZEN_DEFAULT_MODEL = OPENCODE_ZEN_FREE_MODELS[0]

# DeepSeek Harness model ids, as advertised by a live `session/new`. The
# experimental vision model is left out of the default list — an operator who
# wants it sets KC_DSH_MODELS.
DSH_MODELS = ('deepseek-v4-flash', 'deepseek-v4-pro')
DSH_DEFAULT_MODEL = DSH_MODELS[0]

# Codex CLI default model picker lineup (OpenAI GPT-6 family, verified against
# @openai/codex 0.179.0). `default` stays first as the "let codex pick its
# own default" sentinel so existing workspaces keep working on any account tier.
CODEX_MODELS = (
    'default',
    'gpt-6.3-astra',
    'gpt-6.2-sol',
    'gpt-6.2-astra',
    'gpt-6.1-sol',
    'gpt-6.1-terra',
    'gpt-6-luna',
)

# OpenRouter curated model picker lineup (verified against OpenRouter's live
# /api/v1/models catalog). Default stays first unless overridden by
# KC_OPENROUTER_MODEL; operators can fully replace via KC_OPENROUTER_MODELS.
OPENROUTER_MODELS = (
    'anthropic/claude-sonnet-5.6',
    'anthropic/claude-opus-5.6',
    'google/gemini-helium',
    'google/gemini-4-neon',
    'openai/gpt-6.3-astra',
    'openai/gpt-6.2-sol',
    'deepseek/deepseek-v4.1-flash',
    'deepseek/deepseek-v4-pro',
    'z-ai/glm-5.3:free',
)
OPENROUTER_DEFAULT_MODEL = OPENROUTER_MODELS[0]

# Antigravity (#958) model ids, as `agy models` lists them without their
# effort suffix (`gemini-4-neon-medium` → `gemini-4-neon`; agy accepts the
# bare id with a separate `--effort`). Which of these an account may use
# depends on its plan, so the pickers follow the account's own listing
# (agy_model_choices, below); this tuple orders it, Neon first, and is the
# fallback when agy cannot be asked.
AGY_MODELS = (
    'gemini-4-neon',
    'gemini-helium',
    'gemini-4-hydrogen',
    'gemini-4-carbon',
    'gemini-pro-orchestrator-neon',
    'gemini-pro-orchestrator',
    'claude-opus-5-5',
    'claude-sonnet-5-5',
    'gemini-3.8-flash',
)
AGY_DEFAULT_MODEL = AGY_MODELS[0]

# The highest effort each model accepts. Verified against agy 1.6.4: Neon,
# Helium, and Hydrogen take low..xhigh; Carbon, Claude 5.5, and 3.8 Flash take
# low..high; Orchestrator models are bare (no `--effort`, capped at ''). A
# level above the model's own ceiling is a hard "invalid model selection" error
# rather than a silent clamp. A model missing here (an operator's
# KC_ANTIGRAVITY_MODELS pick) is capped at `high`, the level every adjustable
# Gemini model offers.
AGY_MODEL_EFFORT_CAP = {
    'gemini-4-neon': 'xhigh',
    'gemini-helium': 'xhigh',
    'gemini-4-hydrogen': 'xhigh',
    'gemini-4-carbon': 'high',
    'gemini-pro-orchestrator-neon': '',
    'gemini-pro-orchestrator': '',
    'claude-opus-5-5': 'high',
    'claude-sonnet-5-5': 'high',
    'gemini-3.8-flash': 'high',
}
AGY_FALLBACK_EFFORT_CAP = 'high'
_EFFORT_AXIS = ('low', 'medium', 'high', 'xhigh', 'max')

# ── What the signed-in account actually offers ──────────────────────────────
# The tables above are a guess about the plan. agy 1.5.24 on a Google sign-in
# can list Hydrogen alone, and the hard-coded Neon default then fails every
# turn with "invalid model selection (--model "gemini-4-neon" --effort
# "medium"): --effort is not supported for model "gemini-4-neon"" — agy's
# wording for a model it does not recognise at all. So `agy models` is the
# source of truth whenever it answers, and the tables are the fallback when it
# does not (no binary, not signed in, timeout).
#
# `agy models` prints `<id>\t<label>` lines, one per model×effort
# (`gemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)`), after a
# "Fetching available models..." banner. A bare id with no effort suffix is a
# model that takes no `--effort` at all.
AGY_DISCOVERY_TTL = 600        # seconds a successful listing is reused
AGY_DISCOVERY_FAIL_TTL = 60    # seconds before a failed listing is retried
AGY_DISCOVERY_TIMEOUT = 20     # seconds `agy models` may take
_AGY_ID_LINE = re.compile(r'^([a-z0-9][a-z0-9._-]*)\t')
_AGY_CACHE = {'at': None, 'models': None}
_AGY_CACHE_LOCK = threading.Lock()


def parse_agy_models(text):
    """`agy models` output → {model id: highest effort it lists, or ''}, in
    listing order. '' marks a model listed only bare (no `--effort`)."""
    out = {}
    for line in (text or '').splitlines():
        m = _AGY_ID_LINE.match(line)
        if not m:
            continue
        model, level = m.group(1), ''
        for lvl in _EFFORT_AXIS:
            if model.endswith('-' + lvl):
                model, level = model[:-len(lvl) - 1], lvl
                break
        prev = out.get(model)
        if prev is None or (level and (not prev or
                                       _EFFORT_AXIS.index(level) > _EFFORT_AXIS.index(prev))):
            out[model] = level
    return out


def agy_cached_models():
    """The last `agy models` answer without running agy; None if unknown."""
    return _AGY_CACHE['models']


def agy_account_models():
    """{model: effort ceiling} the signed-in agy account offers, listing order;
    None when agy cannot say. Cached (AGY_DISCOVERY_TTL), so a request path
    pays for at most one ~2s `agy models` run per ten minutes."""
    with _AGY_CACHE_LOCK:
        at, models = _AGY_CACHE['at'], _AGY_CACHE['models']
        ttl = AGY_DISCOVERY_TTL if models else AGY_DISCOVERY_FAIL_TTL
        if at is not None and time.monotonic() - at < ttl:
            return models
        models = None
        if shutil.which('agy'):
            try:
                proc = subprocess.run(
                    ['agy', 'models'], capture_output=True, text=True,
                    stdin=subprocess.DEVNULL, timeout=AGY_DISCOVERY_TIMEOUT)
                if proc.returncode == 0:
                    models = parse_agy_models(proc.stdout) or None
            except (OSError, subprocess.SubprocessError):
                models = None
        _AGY_CACHE['at'], _AGY_CACHE['models'] = time.monotonic(), models
        return models


def reset_agy_account_models(models=None):
    """Forget (or, for tests, preset) the cached account listing."""
    with _AGY_CACHE_LOCK:
        _AGY_CACHE['models'] = models
        _AGY_CACHE['at'] = time.monotonic() if models is not None else None


def agy_model_choices(pinned=''):
    """Model ids for the pickers, default first: the operator's pin, then the
    account's models (known ones in AGY_MODELS order, then any new ones agy
    lists). Falls back to the static AGY_MODELS when agy cannot be asked."""
    offered = agy_account_models()
    if offered:
        ordered = [m for m in AGY_MODELS if m in offered]
        ordered += [m for m in offered if m not in ordered]
    else:
        ordered = list(AGY_MODELS)
    pinned = (pinned or '').strip()
    return ([pinned] if pinned else []) + [m for m in ordered if m != pinned]


def agy_usable_model(model):
    """`model` when the account offers it (or agy cannot say); otherwise the
    account's default, so a thread saved on a model the plan no longer has —
    every thread created while Neon was the hard-coded default — keeps
    working instead of failing each turn. An operator's KC_ANTIGRAVITY_MODELS
    list is theirs to own (it may name a custom model agy does not list), so
    it turns the swap off."""
    model = (model or '').strip()
    if not model or (os.environ.get('KC_ANTIGRAVITY_MODELS') or '').strip():
        return model
    offered = agy_account_models()
    if not offered or model in offered:
        return model
    return agy_model_choices()[0]


def antigravity_effort(model, level):
    """The `--effort` value to hand agy for `model` at canonical `level`.

    '' when there is nothing safe to send: no model (agy picks its own, and
    its effort range is unknown here), no valid level, or a model the account
    listing shows without effort variants. Otherwise the level clamped DOWN to
    the model's ceiling — the listed one when `agy models` has answered, else
    AGY_MODEL_EFFORT_CAP — so a thread switched from Neon at xhigh to Carbon
    keeps working, at high. Reads the cached listing only; never runs agy.
    """
    model = (model or '').strip()
    level = (level or '').strip().lower()
    if not model or level not in _EFFORT_AXIS:
        return ''
    offered = agy_cached_models() or {}
    if model in offered:
        cap = offered[model]
    else:
        cap = AGY_MODEL_EFFORT_CAP.get(model, AGY_FALLBACK_EFFORT_CAP)
    if not cap:
        return ''
    if _EFFORT_AXIS.index(level) > _EFFORT_AXIS.index(cap):
        return cap
    return level


# The ACP bridge flags both DeepSeek Harness modes share. `--mcp default` is the
# curated dashboard+memory pair rather than the full boot-seeded set: ACP
# connects every declared server before publishing the session, so one slow npx
# server would be a dead session instead of a missing tool.
_ACP = ('--mcp', 'default')


RUNTIMES = {
    'claude': {
        'label': 'Claude Code',
        'auth_help': 'Connect Claude below using a subscription, or save an Anthropic API key.',
        # How a rejected sign-in is fixed (#1142): an in-page connect flow,
        # a Settings key field, a terminal command, or only an administrator.
        'auth_fix': {'label': 'Claude', 'connect': 'claude', 'key_var': 'ANTHROPIC_API_KEY'},
        # No env default and no prefix: Claude Code picks its own model unless a
        # per-launch pick arrives. `default` is the "let the CLI decide"
        # sentinel from the model list, so it must never become a --model flag.
        'model_env': None,
        'model_default': None,
        'model_sentinels': ('default',),
        'skip_permissions_flag': '--dangerously-skip-permissions',
        'launch_args': ['claude', SKIP, ['--model', MODEL]],
        # Sub-agents run unattended, so headless always skips approvals.
        'headless_args': ['claude', '--dangerously-skip-permissions', '-p', PROMPT],
        # Session pinning (#574) and resume (#588) are stateful process control
        # — they depend on what THIS CLI build advertises — so they stay a
        # registered hook rather than a template the catalog pretends to own.
        'launch_hook': 'claude_session_args',
    },
    'ante': {
        'label': 'Ante CLI',
        'auth_help': 'Save the key for the provider configured in Ante. To select a provider or sign in, open the workspace terminal and run ante.',
        'auth_fix': {'command': 'ante', 'infer_key': True},
        'model_env': None,
        'model_default': None,
        'skip_permissions_flag': '--yolo',
        'launch_args': ['ante', SKIP],
        'headless_args': ['ante', '--yolo', '-p', PROMPT],
    },
    # Antigravity — Google's `agy` CLI (#958). Two ways in: a Gemini API key
    # (GEMINI_API_KEY plus `modelProvider: "gemini"` in agy's settings.json,
    # both written by Settings) or a Google sign-in (`agy acp --login`, also
    # driven from Settings). Listed whenever its binary is resolvable.
    #
    # EFFORT renders only next to an explicit model: agy rejects an effort its
    # model does not offer ("invalid model selection") instead of clamping, so
    # the level is clamped per model (antigravity_effort) and nothing is sent
    # when the model is left to the CLI.
    'antigravity': {
        'label': 'Antigravity',
        'auth_help': 'Save a Gemini API key below, or sign in with Google in Settings.',
        'auth_fix': {'connect': 'antigravity', 'key_var': 'GEMINI_API_KEY'},
        'model_env': 'KC_ANTIGRAVITY_MODEL',
        'model_default': None,
        'skip_permissions_flag': '--dangerously-skip-permissions',
        'launch_args': ['agy', SKIP, ['--model', MODEL], EFFORT],
        'headless_args': ['agy', '--dangerously-skip-permissions',
                          ['--model', MODEL], '-p', PROMPT],
    },
    # Codex — OpenAI's CLI. The pod is externally sandboxed (k8s), so the
    # skip flag is the documented bypass rather than a permissions opt-out.
    'codex': {
        'label': 'Codex',
        'auth_help': 'Open the workspace terminal and run codex login --device-auth to connect your ChatGPT account, or use codex login --with-api-key to configure an OpenAI API key through stdin.',
        # --device-auth: the browser callback of plain `codex login` listens
        # inside the pod, where the user's browser cannot reach it.
        'auth_fix': {'command': 'codex login --device-auth'},
        'model_env': 'KC_CODEX_MODEL',
        'model_default': None,
        'model_sentinels': ('default',),
        'skip_permissions_flag': '--dangerously-bypass-approvals-and-sandbox',
        'launch_args': ['codex', SKIP, ['--model', MODEL], EFFORT],
        # DIVERGENCE (pre-existing, frozen deliberately): the orchestrator's
        # interactive codex ALWAYS bypasses — a sub-agent has no human to answer
        # an approval menu — spells the model flag `-m` rather than `--model`
        # (a codex alias, same effect), and threads no reasoning effort. Stated
        # here as three template differences instead of being rediscovered from
        # two hand-written branches.
        'orch_launch_args': ['codex', '--dangerously-bypass-approvals-and-sandbox',
                             ['-m', MODEL]],
        # `codex exec` is the one-shot non-interactive mode. --skip-git-repo-check
        # so it runs in any workdir; no --json, because the orchestrator captures
        # the tmux pane as text and exec prints its final message to stdout.
        'headless_args': ['codex', 'exec',
                          '--dangerously-bypass-approvals-and-sandbox',
                          '--skip-git-repo-check', ['-m', MODEL], PROMPT],
    },
    # DeepSeek Harness (#639) — driven over its ACP JSON-RPC server via
    # acp_bridge.py, never the `dsh` CLI directly: `dsh` ships no usable REPL
    # (the `tui` profile is not among the bundles the npm package installs) and
    # `--profile headless` is one-shot prose with no tool output, so its only
    # real structured surface is the bidirectional JSON-RPC server.
    #
    #   headless    one prompt in, events out, exits when the turn settles —
    #               exactly the print-mode contract the orchestrator needs to
    #               detect completion by session death + exit code.
    #   interactive `--serve`, one long-lived ACP session fed by tmux paste.
    #
    # `--format stream-json` in BOTH, because both consumers capture the tmux
    # pane as TEXT: that renderer interleaves human-readable lines with the
    # JSONL, so a parent agent's get_agent_output returns something readable.
    #
    # `auto_approve` is deliberately a NO-OP (no skip_permissions_flag): ACP's
    # permission requests are JSON-RPC calls that must be answered within the
    # turn, and a tmux pane cannot put that question to a user. The bridge
    # always auto-approves — the pod is the sandbox. Documented in
    # docs/llm-setup.md so it isn't a surprise.
    'deepseek-harness': {
        'label': 'DeepSeek Harness',
        'auth_help': 'Save or replace your DeepSeek API key below.',
        'auth_fix': {'key_var': 'DEEPSEEK_API_KEY'},
        'model_env': 'KC_DSH_MODEL',
        'model_default': DSH_DEFAULT_MODEL,
        # DIVERGENCE (pre-existing, frozen deliberately): the orchestrator omits
        # the model default, so a sub-agent runs whatever the bridge falls back
        # to while a Build tab runs DSH_DEFAULT_MODEL. Declaring it as an
        # explicit override is the point — it was previously invisible, spread
        # across two files.
        'orch_model_default': None,
        'skip_permissions_flag': None,
        # `pretty`, not `stream-json`: a Build pane is read by a person on both
        # surfaces (ttyd on web, TerminalView on mobile) and parsed by neither,
        # so the JSON half printed every event twice (#639). The orchestrator
        # templates below keep stream-json — their output IS read by a machine.
        'launch_args': ['python3', '/tmp/browser/acp_bridge.py', '--serve',
                        '--format', 'pretty', '--cwd', '"$PWD"', *_ACP,
                        ['--model', MODEL], EFFORT],
        # Same flags, different ORDER — the fingerprint of two hand-written
        # implementations of one fact, kept byte-identical for now.
        'orch_launch_args': ['python3', '/tmp/browser/acp_bridge.py', '--serve',
                             '--cwd', '"$PWD"', '--format', 'stream-json', *_ACP,
                             ['--model', MODEL]],
        # printf keeps the prompt off argv and out of `ps`, and its format string
        # is a literal '%s' so a prompt containing % is inert.
        'headless_args': ['printf', '%s', PROMPT, '|',
                          'python3', '/tmp/browser/acp_bridge.py',
                          '--cwd', '"$PWD"', '--format', 'stream-json', *_ACP,
                          ['--model', MODEL]],
    },
    # LibreFang — open-source agent OS. Tasks talk to its registry-bundled
    # "coder" agent; KC_LIBREFANG_AGENT overrides it for a user-supplied
    # manifest. The CLI picks up whatever provider key is in the environment.
    #
    # OPT-IN (#754): off unless the chart sets assistant.librefang.enabled,
    # which is also what makes start.sh seed its home and pre-warm its kernel
    # daemon. Without that boot work the CLI exists but has no config and no
    # daemon, so offering it would mean offering a dead option — hence one
    # flag gates the setup and the listing together.
    'librefang': {
        'label': 'LibreFang',
        'opt_in_env': 'KC_LIBREFANG_ENABLED',
        'auth_help': 'Save the key for the provider used by your LibreFang agent. If the provider needs changing, configure it in the workspace terminal.',
        'auth_fix': {'command': 'librefang chat', 'infer_key': True},
        'model_env': None,
        'model_default': None,
        'arg_env': 'KC_LIBREFANG_AGENT',
        'arg_default': 'coder',
        'skip_permissions_flag': None,
        'shell_prefix': LIBREFANG_DAEMON_BOOTSTRAP,
        'launch_args': ['librefang', 'chat', ARG],
        'headless_args': ['librefang', 'message', ARG, PROMPT],
    },
    'opencode-openrouter': {
        'label': 'OpenRouter',
        'auth_help': 'Save or replace your OpenRouter API key below. This agent runs OpenCode with OpenRouter.',
        'auth_fix': {'key_var': 'OPENROUTER_API_KEY'},
        'model_env': 'KC_OPENROUTER_MODEL',
        'model_default': OPENROUTER_DEFAULT_MODEL,
        'model_prefix': 'openrouter/',
        'skip_permissions_flag': None,
        'launch_args': ['opencode', '--model', MODEL],
        'headless_args': ['opencode', 'run', '--auto', '--model', MODEL, PROMPT],
    },
    'opencode-deepseek': {
        'label': 'DeepSeek',
        'auth_help': 'Save or replace your DeepSeek API key below. This agent runs OpenCode with DeepSeek.',
        'auth_fix': {'key_var': 'DEEPSEEK_API_KEY'},
        'model_env': 'KC_DEEPSEEK_MODEL',
        'model_default': 'deepseek-chat',
        'model_prefix': 'deepseek/',
        'skip_permissions_flag': None,
        'launch_args': ['opencode', '--model', MODEL],
        'headless_args': ['opencode', 'run', '--auto', '--model', MODEL, PROMPT],
    },
    # OpenCode Zen (#395) — OpenCode's hosted gateway of free coding models.
    # The provider id prefix must match the custom stanza start.sh writes into
    # opencode.json. `free` drives the "free" marker in the picker;
    # `training_disclosure` drives the UI note that Zen may train on submissions.
    'opencode-zen': {
        'label': 'OpenCode Zen',
        'auth_help': 'Save or replace your OpenCode Zen API key below. If Zen was not enabled when the workspace started, ask the workspace administrator to enable its gateway configuration.',
        'auth_fix': {'key_var': 'OPENCODE_API_KEY'},
        'free': True,
        'training_disclosure': True,
        'model_env': 'KC_OPENCODE_ZEN_MODEL',
        'model_default': OPENCODE_ZEN_DEFAULT_MODEL,
        'model_prefix': 'opencode-zen/',
        'skip_permissions_flag': None,
        'launch_args': ['opencode', '--model', MODEL],
        'headless_args': ['opencode', 'run', '--auto', '--model', MODEL, PROMPT],
    },
    # kc-harness — thin in-pod LLM tool-call loop at /tmp/browser/harness.py.
    # `headless_args: None` is a truthful capability declaration, not a gap: the
    # harness reads its prompt from stdin (tmux paste), so there is no one-shot
    # argv form to offer. The orchestrator pastes instead of pretending.
    'kc-harness': {
        'label': 'Opensource GPU',
        'auth_help': 'This agent uses the workspace fallback endpoint. If that endpoint requires authentication, ask the workspace administrator to update its provider configuration.',
        'auth_fix': {'admin': True},
        'model_env': None,
        'model_default': None,
        'skip_permissions_flag': None,
        'launch_args': ['python3', '/tmp/browser/harness.py'],
        'headless_args': None,
    },
}


def is_headless_capable(assistant):
    """True when the runtime declares a real one-shot command.

    Replaces the hand-maintained `_HEADLESS_CAPABLE` set: the capability is now
    the presence of the template that implements it, so the two cannot drift.
    An unknown id is not headless-capable — the caller falls back safely.
    """
    entry = RUNTIMES.get(assistant)
    return bool(entry and entry.get('headless_args'))


def is_enabled(assistant, *, env=None):
    """Whether this workspace OFFERS the runtime at all (#754).

    Independent of the downstream gates: `is_headless_capable` asks what a
    runtime can do, the pickers ask whether its binary resolves and whether a
    provider key is set. This asks the prior question — is the runtime part of
    this workspace in the first place.

    Runtimes without an `opt_in_env` are always offered (the historical
    behaviour, unchanged). An opt-in runtime is offered only when its env var
    is truthy, so a workspace that never asked for it sees the option absent
    rather than present-and-broken. Unknown ids are left to the callers'
    own fallbacks.
    """
    import os
    env = os.environ if env is None else env
    key = (RUNTIMES.get(assistant) or {}).get('opt_in_env')
    if not key:
        return True
    return (env.get(key) or '').strip().lower() in ('1', 'true', 'yes', 'on')


def resolve_model(assistant, override='', *, env=None, orchestrator=False):
    """The model id to splice into a command, prefix included ('' for none).

    Precedence: an explicit per-launch `override`, then the runtime's env var,
    then its declared default. A value matching one of the runtime's
    `model_sentinels` (Claude's `default`) resolves to '' so it never becomes a
    flag. `orchestrator=True` honours an `orch_model_default` override where the
    two launch paths genuinely disagree today.
    """
    import os
    env = os.environ if env is None else env
    entry = RUNTIMES.get(assistant)
    if not entry:
        return ''
    default = entry.get('model_default')
    if orchestrator and 'orch_model_default' in entry:
        default = entry['orch_model_default']
    model = (override or '').strip()
    if not model:
        env_key = entry.get('model_env')
        model = (env.get(env_key) if env_key else '') or default or ''
    if not model or model in (entry.get('model_sentinels') or ()):
        return ''
    return (entry.get('model_prefix') or '') + model


def resolve_arg(assistant, *, env=None):
    """The runtime's one extra declared value (librefang's agent name), '' if it
    declares none."""
    import os
    env = os.environ if env is None else env
    entry = RUNTIMES.get(assistant) or {}
    key = entry.get('arg_env')
    return ((env.get(key) if key else '') or entry.get('arg_default') or '')


def _resolve(token, values):
    """A placeholder's rendered text, or None when `token` is a literal."""
    return values.get(token) if token in _PLACEHOLDERS else None


def _render_tokens(template, values):
    out = []
    for token in template:
        if isinstance(token, (list, tuple)):
            # Optional group: every placeholder inside must resolve non-empty,
            # else the whole group (flag included) disappears.
            inner = _render_tokens(token, values)
            if all(_resolve(t, values) for t in token if t in _PLACEHOLDERS):
                out.extend(inner)
            continue
        resolved = _resolve(token, values)
        if resolved is None:
            out.append(token)          # literal — never quoted
        elif resolved:
            out.append(resolved)
    return out


def render(assistant, template, *, quote, model='', prompt='', arg='',
           skip=(), effort=()):
    """Render one template into a shell command string.

    `quote` is the caller's shell-quoting function, applied to every
    placeholder-derived value and never to a literal token. `skip` and `effort`
    are already-rendered argv fragments (the CLI's skip-approvals flag, and
    ClaudeTaskManager.effort_cli_args' pre-quoted pair) and are spliced as-is.
    A runtime's declared `shell_prefix` (LibreFang's daemon bootstrap) is
    prepended to the finished command.
    """
    values = {
        MODEL: quote(model) if model else '',
        # PROMPT is quoted unconditionally, so an EMPTY prompt still emits `''`
        # and stays a present-but-empty argument. Dropping it would turn
        # `claude -p ''` into a bare `claude -p`, which reads the prompt from
        # stdin instead — a hang, not a no-op. Every other placeholder is
        # allowed to vanish, because for those "absent" is the intended meaning.
        PROMPT: quote(prompt),
        ARG: quote(arg) if arg else '',
        SKIP: ' '.join(skip),
        EFFORT: ' '.join(effort),
    }
    cmd = ' '.join(_render_tokens(template, values))
    prefix = (RUNTIMES.get(assistant) or {}).get('shell_prefix') or ''
    return prefix + cmd
