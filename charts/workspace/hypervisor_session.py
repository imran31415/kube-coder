#!/usr/bin/env python3
"""Structured agent sessions for the Hypervisor chat.

This replaces the old "run the CLI in a tmux pane and screen-scrape it"
mechanism. That approach was fundamentally fragile: a TUI has interactive
menus a paste-only chat can't answer (the bypass/permission/API-key dialogs),
and its rendered pane (box-drawing tables, ANSI, wrapping) can't be reliably
un-scraped into clean chat.

Instead, each Hypervisor thread is a **structured agent session**:

  * The selected CLI is run in its machine-readable streaming mode over pipes
    (no TTY, no tmux) — for Claude that's `claude -p --output-format
    stream-json`, which emits JSON events (assistant text, tool_use,
    tool_result, result) and renders no interactive dialogs by construction.
  * A small per-CLI **adapter** normalizes that native output into ONE
    canonical event schema (see EVENT SCHEMA below).
  * Canonical events are appended to an append-only `events.jsonl` per thread
    — the durable transcript. The frontend renders these events and never sees
    a terminal.

Adding a new assistant means writing one adapter; the server + frontend never
change. Claude and kc-harness are first-class; every other CLI gets a clean
non-TTY line fallback (plain prose, never a garbled pane).

EVENT SCHEMA (one JSON object per line in events.jsonl):
    {
      "seq":  int,          # monotonic per thread, starts at 1
      "ts":   float,        # unix seconds
      "role": "user" | "assistant" | "system",
      "type": "message" | "tool_call" | "tool_result" | "error" | "status",
      # by type:
      #   message      -> "text": str
      #   tool_call    -> "tool": {"name": str, "input": dict}, "tool_id": str
      #   tool_result  -> "tool_use_id": str, "text": str, "is_error": bool
      #   error        -> "text": str
      #   status       -> "status": "running"|"idle"|"error" ("turn" lifecycle)
      #   choice       -> "options": [str, ...], "question": str (optional)
    }

The `choice` event is how the agent asks the user to pick between a few options
(rendered as clickable buttons in the chat). It is NOT emitted by any adapter —
instead, when the agent ends an assistant message with a ```choice fenced block
(instructed via the preamble), _append() splits that message into a prose
`message` + a `choice` event centrally, downstream of every adapter. So the
picker works identically for Claude and every fallback CLI, and clients stay
pure renderers.

Persistence lives under /home/dev/.claude-tasks/hypervisor/<thread_id>/:
    thread.json   — metadata (title, assistant, workdir, status, session ids)
    events.jsonl  — canonical transcript (append-only)
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Set

# Token accounting (#574) — shared with server.py's Build ingestion so both paths
# speak one vocabulary (four priceable classes, per-model breakdown, coverage
# marker, schema version). Colocated module, same delivery as this file.
import token_usage as tu
import poll_cache
import context_gauge as cg

# Blocking-wait detection (#747). Shared with the PreToolUse hook that denies
# these calls — same module is both the library and the hook entrypoint, so the
# guard and the after-the-fact notice cannot drift apart.
import wait_guard
import task_status
# Runtime catalog (#604): Antigravity's per-model effort ceiling (#958) lives
# there so the chat adapter and the Build launch clamp it identically.
import runtimes
import hypervisor_ports

# Explicit provider failures only. A generic exit, timeout, or failing tool
# does not establish that this agent needs credentials. Do not probe files:
# runtimes may authenticate through their own keychains or local providers.
_AUTH_FAILURE = re.compile(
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


def is_auth_failure(text):
    return isinstance(text, str) and bool(_AUTH_FAILURE.search(text))


def annotate_auth_error(event):
    if event.get('type') == 'error' and is_auth_failure(event.get('text')):
        return dict(event, auth_required=True)
    return event


def auth_failure_events(events, returncode, auth_failed):
    """Add recovery metadata without throwing away the adapter's diagnostics."""
    if not returncode or not auth_failed:
        return events
    if any(event.get('type') == 'error' for event in events):
        return [dict(event, auth_required=True) if event.get('type') == 'error'
                else event for event in events]
    return [*events, {'role': 'system', 'type': 'error', 'auth_required': True,
                     'text': 'Authentication required. Sign in or update the agent credentials.'}]

# ───────────────────────────────────────────────────────────────────────────
# Paths / constants
# ───────────────────────────────────────────────────────────────────────────
# The workspace home is the PVC-mounted /home/dev, where the CLIs' config,
# credentials (Claude oauth in ~/.claude.json, ~/.ante, …) and the task store
# live. This is HARDCODED to match server.py's TASKS_DIR — the server process
# itself may run with a different $HOME (e.g. /home/ubuntu), so keying storage
# or the CLI subprocess env off os.environ['HOME'] would land in an ephemeral,
# config-less home. We store threads next to the tasks and force HOME=/home/dev
# on every spawned CLI so it finds its subscription/oauth + seeded MCP config.
WORKSPACE_HOME = '/home/dev'
HYPERVISOR_DIR = os.path.join(WORKSPACE_HOME, '.claude-tasks', 'hypervisor')

# User-set provider keys (managed by server.py's ProviderKeysManager) are stored
# as one JSON on the PVC and overlaid onto every CLI subprocess's env at spawn,
# so a key set in Settings takes effect on the next turn with no restart. This
# module can't import server.py (server imports us), so we read the same file
# directly — keep _PROVIDER_KEY_VARS in sync with ProviderKeysManager.ALLOWED.
# `$KC_PROVIDER_KEYS_FILE` overrides the path, exactly as it does for
# server.py's ProviderKeysManager — the two read the same file and must agree
# about where it is, or a test that redirects one still reads the workspace's
# real keys through the other.
_PROVIDER_KEYS_FILE = (
    (os.environ.get('KC_PROVIDER_KEYS_FILE') or '').strip()
    or os.path.join(WORKSPACE_HOME, '.claude-tasks', 'provider-keys.json'))
_PROVIDER_KEY_VARS = ('OPENROUTER_API_KEY', 'DEEPSEEK_API_KEY',
                      'ANTHROPIC_API_KEY', 'OPENAI_API_KEY', 'OPENCODE_API_KEY',
                      'GEMINI_API_KEY')


def _provider_key_overlay() -> Dict[str, str]:
    """{VAR: value} for the provider keys the user has set, or {} if none."""
    try:
        with open(_PROVIDER_KEYS_FILE) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: data[k] for k in _PROVIDER_KEY_VARS
            if isinstance(data.get(k), str) and data[k].strip()}

# Strip ANSI/VT escape sequences from fallback CLI output so a non-structured
# assistant still reads as clean prose, never raw terminal control codes.
_ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|[\x00-\x08\x0b\x0c\x0e-\x1f]')

# Per-turn wall-clock ceiling for a fallback CLI (Claude manages its own).
FALLBACK_TURN_TIMEOUT = float(os.environ.get('KC_HYPERVISOR_FALLBACK_TIMEOUT', '180'))

# Size ceiling for a thread's runner.log — the bounded on-disk capture of the
# CLI subprocess's stderr + per-turn runner diagnostics (issue: hypervisor
# observability). Capped so the PVC can't grow unbounded; when exceeded we keep
# the tail (the recent, relevant lines) and drop the head. Env-overridable.
try:
    RUNNER_LOG_MAX_BYTES = int(os.environ.get('KC_HYPERVISOR_RUNNER_LOG_MAX', str(256 * 1024)))
except ValueError:
    RUNNER_LOG_MAX_BYTES = 256 * 1024

# The Hypervisor gives Claude a MINIMAL, curated MCP set — `dashboard` (the
# workspace UI actions: metrics/tasks/apps + create_task/pin_app/gated kill…)
# and `memory` — instead of the full seeded config (playwright,
# sequential-thinking, spine, …). A headless `claude -p` turn connects MCP
# servers asynchronously and doesn't wait long; with the full set the dashboard
# tools frequently weren't ready before the turn finished and Claude fell back
# to bash. Two lightweight stdio servers connect fast and reliably. Passed via
# --mcp-config/--strict-mcp-config so it overrides ~/.claude.json for this run
# only (the Build tab keeps the full set).
#
# HOME=/home/dev is still forced below, but it is no longer what keeps the
# dashboard MCP's REST calls from 401-ing: the MCP used to resolve its bearer
# token from $HOME and now resolves it from the workspace home directly. That
# difference is why this path worked while board workers — which never forced
# HOME — failed on every board tool (#633).
# PreToolUse guard (#747, #780). Passed inline via --settings so it applies to
# CHAT turns only — the user's terminal `claude`, dispatched Build tasks and
# sub-agents all keep their own settings and are unaffected. Blocking a wait is
# only correct where a turn boundary exists to lose it; a Build runs in tmux
# and survives, so waiting (or backgrounding a subagent) there is legitimate.
#
# Registered for the three tools that can lose work to the boundary: Bash
# (foreground blocking waits, #747), Agent/Task (background subagents die with
# the turn's process, #780 — background is that tool's DEFAULT) and Monitor
# (same death as #378, now denied at arm time). wait_guard fails open on every
# error path, so a broken guard degrades to today's behaviour rather than to a
# chat that cannot run commands.
_HYPERVISOR_SETTINGS = json.dumps({'hooks': {
    'PreToolUse': [{
        'matcher': 'Bash|Agent|Task|Monitor',
        'hooks': [{'type': 'command',
                   'command': 'python3 /tmp/browser/wait_guard.py'}],
    }],
}})

_HYPERVISOR_MCP_CONFIG = json.dumps({'mcpServers': {
    'dashboard': {'type': 'stdio', 'command': 'python3',
                  'args': ['/tmp/browser/mcp_dashboard.py']},
    'memory': {'type': 'stdio', 'command': 'python3',
               'args': [os.path.join(WORKSPACE_HOME, '.claude-memory', 'mcp_memory.py')]},
}})


def _now() -> float:
    return time.time()


def _log(msg: str) -> None:
    try:
        sys.stderr.write(f'[hypervisor_session] {msg}\n')
        sys.stderr.flush()
    except Exception:
        pass


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub('', text or '')


# A ```choice fenced block turns into a clickable multiple-choice picker. We
# parse it centrally (see _expand_choices, called from _append) so it works for
# every harness, not per-adapter. First non-bullet line is an optional question;
# `-`/`*`/`1.`/`1)` lines are the options.
_CHOICE_FENCE_RE = re.compile(r'```choice[^\n]*\n(.*?)```', re.DOTALL)
_CHOICE_OPT_RE = re.compile(r'^(?:[-*]|\d+[.)])\s+(.+)$')


def _parse_choice_body(body: str) -> Optional[Dict[str, Any]]:
    options: List[str] = []
    question = ''
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _CHOICE_OPT_RE.match(line)
        if m:
            options.append(m.group(1).strip())
        elif not options:
            question = f'{question} {line}'.strip()
    if not options:
        return None
    ev: Dict[str, Any] = {'role': 'assistant', 'type': 'choice', 'options': options}
    if question:
        ev['question'] = question
    return ev


def _expand_choices(partial: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Split an assistant message containing a ```choice fence into a prose
    `message` + a canonical `choice` event. Non-message or fence-free partials
    pass through unchanged — so this is a safe no-op for everything else."""
    if partial.get('role') != 'assistant' or partial.get('type') != 'message':
        return [partial]
    text = partial.get('text') or ''
    if '```choice' not in text:
        return [partial]
    out: List[Dict[str, Any]] = []
    last = 0
    for m in _CHOICE_FENCE_RE.finditer(text):
        before = text[last:m.start()].strip()
        if before:
            out.append({'role': 'assistant', 'type': 'message', 'text': before})
        choice = _parse_choice_body(m.group(1))
        # Unparseable fence (no options) → keep the raw text so nothing is lost.
        out.append(choice or {'role': 'assistant', 'type': 'message',
                              'text': m.group(0)})
        last = m.end()
    rest = text[last:].strip()
    if rest:
        out.append({'role': 'assistant', 'type': 'message', 'text': rest})
    return out or [partial]


# ───────────────────────────────────────────────────────────────────────────
# Adapters — translate a CLI's native turn into canonical events.
#
# An adapter is three callables sharing a per-thread `ctx` dict (persisted in
# thread.json under "adapter"):
#   build(ctx, text, first) -> {argv, cwd, env, stdin, shell}
#   parse(ctx, line)        -> list[partial canonical events]   (per stdout line)
#   finalize(ctx, rc)       -> list[partial canonical events]   (on process exit)
# "partial" = the event dict without seq/ts (the session stamps those).
# ───────────────────────────────────────────────────────────────────────────


# ── Reasoning effort (#362) ─────────────────────────────────────────────────
# Canonical 5-stop axis, ascending. Each assistant honours up to a native
# ceiling; a higher pick clamps DOWN to that ceiling. Assistants absent from
# EFFORT_CAP have no usable per-thread effort knob (nothing is injected).
# NB: this cap table MUST mirror server.ClaudeTaskManager._EFFORT_CAP — a unit
# test asserts the two stay in lockstep (they live in separate modules because
# server imports this one, not vice-versa).
EFFORT_LEVELS = ('low', 'medium', 'high', 'xhigh', 'max')
EFFORT_CAP = {'claude': 'xhigh', 'codex': 'xhigh', 'kc-harness': 'high',
              'deepseek-harness': 'max', 'antigravity': 'xhigh'}


def native_effort(assistant: str, canonical: str) -> str:
    """Map a per-thread canonical effort to the concrete level to hand
    `assistant`'s CLI, clamped to its native ceiling. Returns '' when the
    assistant has no knob or the level is unset/unknown (inject nothing)."""
    lvl = (canonical or '').strip().lower()
    cap = EFFORT_CAP.get(assistant, '')
    if not cap or lvl not in EFFORT_LEVELS:
        return ''
    return cap if EFFORT_LEVELS.index(lvl) > EFFORT_LEVELS.index(cap) else lvl


class Adapter:
    kind = 'base'

    def build(self, ctx: Dict[str, Any], text: str, first: bool) -> Dict[str, Any]:
        raise NotImplementedError

    def parse(self, ctx: Dict[str, Any], line: str) -> List[Dict[str, Any]]:
        return []

    def finalize(self, ctx: Dict[str, Any], rc: int) -> List[Dict[str, Any]]:
        return []


# Background watchers (issue #378): each Hypervisor turn is its OWN `claude -p`
# process, so a `Bash run_in_background` poll loop, a `Monitor`, or a background
# `Agent` subagent (#780 — background is that tool's default) armed mid-turn
# dies (or is orphaned untracked) the moment the turn ends — the next turn's
# fresh process resumes the transcript but not the background-task registry, and
# the agent gets only a misleading "no completion record / may have been
# stopped" ghost notification. The wait_guard PreToolUse hook denies the
# Agent/Monitor shapes before they run; this tracker is the fail-open BACKSTOP
# (and still the primary path for Bash backgrounds, which are legitimate for
# same-turn collection). We can't keep lost watchers alive, but we can be
# truthful about them: track arms during the turn, persist the lost ones in the
# adapter ctx at turn end, and open the NEXT turn with a system-prompt notice
# telling the agent exactly what died and how to wait across turns instead.
_LOST_WATCHERS_SHOWN = 5  # cap the per-notice list; the rest is "+N more"


def _describe_bg_watcher(name: str, tool_input: Any) -> str:
    """One short human/agent-readable line for an armed background watcher."""
    d = tool_input if isinstance(tool_input, dict) else {}
    if name == 'Bash':
        what = d.get('description') or d.get('command') or ''
        label = 'Bash background command'
    elif name in wait_guard.AGENT_TOOLS:
        what = d.get('description') or d.get('prompt') or ''
        label = 'Background subagent'
    else:
        what = d.get('description') or d.get('command') or d.get('condition') or ''
        label = name
    what = ' '.join(str(what).split())
    if len(what) > 120:
        what = what[:117] + '...'
    return f'{label}: {what}' if what else label


def _track_bg_watchers(ctx: Dict[str, Any],
                       events: List[Dict[str, Any]]) -> None:
    """Record any background watcher armed by this turn's tool calls."""
    for e in events:
        if e.get('type') != 'tool_call':
            continue
        tool = e.get('tool') or {}
        name = tool.get('name') or ''
        d = tool.get('input') if isinstance(tool.get('input'), dict) else {}
        if ((name == 'Bash' and d.get('run_in_background'))
                or name == 'Monitor'
                or (name in wait_guard.AGENT_TOOLS
                    and wait_guard.background_agent_reason(d))):
            ctx.setdefault('_turn_bg_watchers', []).append(
                _describe_bg_watcher(name, d))


def _lost_watcher_note(lost: List[str]) -> str:
    shown = lost[:_LOST_WATCHERS_SHOWN]
    listing = '; '.join(shown)
    if len(lost) > len(shown):
        listing += f'; +{len(lost) - len(shown)} more'
    return (
        '[Hypervisor turn-boundary notice] Background watchers you armed last '
        'turn did NOT survive it — each Hypervisor turn runs in a fresh '
        'headless CLI process, so Bash run_in_background commands, Monitors '
        'and background Agent subagents die when the turn ends. Any "no '
        'completion record / may have been stopped" task notification about '
        'them means exactly that; the user did not stop anything. '
        f'Lost: {listing}. If you were waiting on a condition, re-check it '
        'directly now. A lost subagent may have left real partial work on '
        'disk (edited files, worktree branches) — check before redoing it '
        'from scratch, and do NOT report its task as finished. To wait across '
        'turns, arm a runner-owned watcher with the dashboard `watch` tool '
        '(it polls after your turn ends and posts the outcome into this '
        'chat), or use create_task (tmux-backed, survives turns).'
    )


# Foreground blocking waits (issue #747). #378 above made a LOST background
# watcher honest, and the preambles say to arm a `watch` instead — but neither
# closes the third door, which is the one agents actually walk through once
# they learn background waiters die: blocking in the FOREGROUND for the rest
# of the turn. Nothing dies, so _track_bg_watchers never sees it and no
# corrective notice ever fires, while the chat is frozen for the duration (the
# user cannot interject and sees an unexplained spinner) and the wait burns
# against the turn timeout — if it trips, the turn dies and takes the awaited
# result with it, which is strictly worse than the background case a `watch`
# would have survived. Detect the shape, and tell the agent on the next turn.
_FG_WAIT_SHOWN = 5

# Detection lives in wait_guard so the PreToolUse hook that BLOCKS these
# calls and the notice that reports them can never disagree about what counts.
_FG_WAIT_PATTERNS = wait_guard.FG_WAIT_PATTERNS   # re-exported for tests
_foreground_wait_reason = wait_guard.foreground_wait_reason
_background_agent_reason = wait_guard.background_agent_reason


def _describe_fg_wait(reason: str, tool_input: Any) -> str:
    """One short line naming the blocking wait and why it was flagged."""
    d = tool_input if isinstance(tool_input, dict) else {}
    what = ' '.join(str(d.get('description') or d.get('command') or '').split())
    if len(what) > 120:
        what = what[:117] + '...'
    return f'{reason}: {what}' if what else reason


def _track_fg_waits(ctx: Dict[str, Any],
                    events: List[Dict[str, Any]]) -> None:
    """Record any foreground blocking wait this turn's tool calls performed."""
    for e in events:
        if e.get('type') != 'tool_call':
            continue
        tool = e.get('tool') or {}
        if (tool.get('name') or '') != 'Bash':
            continue
        d = tool.get('input') if isinstance(tool.get('input'), dict) else {}
        reason = _foreground_wait_reason(d)
        if reason:
            ctx.setdefault('_turn_fg_waits', []).append(
                _describe_fg_wait(reason, d))


def _fg_wait_note(waits: List[str]) -> str:
    shown = waits[:_FG_WAIT_SHOWN]
    listing = '; '.join(shown)
    if len(waits) > len(shown):
        listing += f'; +{len(waits) - len(shown)} more'
    return (
        '[Hypervisor turn-boundary notice] Last turn you waited by BLOCKING '
        f'inside the turn: {listing}. Do not wait this way. It freezes the '
        'chat for the whole wait — the user cannot interject and sees only an '
        'unexplained spinner — and it spends the turn timeout, so a wait that '
        'outlasts it kills the turn AND loses the result you were waiting '
        'for. Knowing that background waiters die at the turn boundary is not '
        'a reason to wait in the foreground instead; it is a reason not to '
        'wait inside a turn at all. Arm a runner-owned watcher with the '
        'dashboard `watch` tool (kind task / command / file) and END your '
        'turn: the runner keeps polling after the turn is over and posts the '
        'outcome into this chat, so nothing is lost and the user stays free '
        'to talk to you in the meantime.'
    )


# In-flight background workflows (issue #462): the Workflow tool launches a
# multi-agent run in the background of the turn, and the headless CLI stays
# alive waiting for its completion notification — so when the CLI process dies
# early (crash, OOM kill, server restart mid-turn) the run is killed mid-flight
# with tokens already spent, and nothing tells the user or the next turn's
# agent. Unlike Bash/Monitor watchers the loss IS salvageable: every run
# persists a journal + script on disk and can be resumed with resumeFromRunId.
# We track launches from the turn's own event stream (the Workflow tool_result
# carries the run id, transcript dir and script path), decide "died mid-run"
# from the journal (agents started > results recorded — the only interruption
# state assertable from disk; a completed run leaves no terminal journal
# record), and surface BOTH a user-visible chat notice and a next-turn system
# prompt notice telling the agent how to resume instead of silently re-running.
_WF_RESULT_FIELDS = (
    ('run_id', re.compile(r'Run ID:\s*(wf_[A-Za-z0-9-]+)')),
    ('transcript_dir', re.compile(r'Transcript dir:\s*(\S+)')),
    ('script_path', re.compile(r'Script file:\s*(\S+)')),
)


def _track_workflow_calls(ctx: Dict[str, Any],
                          events: List[Dict[str, Any]]) -> None:
    """Remember this turn's Workflow tool_use ids (with the workflow's name,
    when it was invoked by name) so the matching tool_result can be resolved
    into an in-flight run record."""
    for e in events:
        if e.get('type') != 'tool_call':
            continue
        tool = e.get('tool') or {}
        if tool.get('name') != 'Workflow' or not e.get('tool_id'):
            continue
        d = tool.get('input') if isinstance(tool.get('input'), dict) else {}
        name = d.get('name') if isinstance(d.get('name'), str) else ''
        ctx.setdefault('_turn_wf_calls', {})[e['tool_id']] = name


def _resolve_workflow_results(ctx: Dict[str, Any],
                              events: List[Dict[str, Any]]) -> None:
    """Match tool_results to tracked Workflow calls; a successful launch (the
    result text carries `Run ID: wf_…`) is recorded as one of this turn's
    in-flight runs, with the on-disk paths needed for loss reporting."""
    calls = ctx.get('_turn_wf_calls')
    if not calls:
        return
    for e in events:
        if e.get('type') != 'tool_result':
            continue
        use_id = e.get('tool_use_id')
        if use_id not in calls:
            continue
        name = calls.pop(use_id)
        if e.get('is_error'):
            continue  # launch failed — nothing running to lose
        run: Dict[str, Any] = {'name': name}
        text = e.get('text') or ''
        for key, rx in _WF_RESULT_FIELDS:
            m = rx.search(text)
            if m:
                run[key] = m.group(1)
        if run.get('run_id'):
            ctx.setdefault('_turn_workflows', []).append(run)


def _workflow_journal_counts(transcript_dir: Any) -> Optional[tuple]:
    """(agents started, results recorded) from a run's journal.jsonl, or None
    when the journal can't be read."""
    if not transcript_dir or not isinstance(transcript_dir, str):
        return None
    started = results = 0
    try:
        with open(os.path.join(transcript_dir, 'journal.jsonl')) as f:
            for line in f:
                try:
                    o = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = o.get('type') if isinstance(o, dict) else None
                if t == 'started':
                    started += 1
                elif t == 'result':
                    results += 1
    except OSError:
        return None
    return started, results


def _reap_turn_workflows(ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Check this turn's launched workflow runs against their journals now
    that the turn's CLI process is gone. Runs that died mid-agent are promoted
    to ctx['lost_workflows'] (persisted; consumed by the next build()) and
    returned so the caller can post user-visible notices. A run whose journal
    shows every started agent finished is treated as complete — its completion
    notification never surfaces in the event stream, so the journal is the
    only signal that distinguishes it from an interrupted one."""
    lost: List[Dict[str, Any]] = []
    ctx.pop('_turn_wf_calls', None)
    for run in ctx.pop('_turn_workflows', None) or []:
        counts = _workflow_journal_counts(run.get('transcript_dir'))
        if counts is None:
            continue
        started, results = counts
        if started > results:
            run['agents_started'], run['agents_done'] = started, results
            lost.append(run)
    if lost:
        ctx['lost_workflows'] = (ctx.get('lost_workflows') or []) + lost
    return lost


def _interrupted_workflow_events(
        runs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """User-visible chat notices for workflow runs that died with the turn —
    run id + journal path so the work is findable, and the resume hint that
    makes the interruption salvageable instead of a silent full re-run."""
    out = []
    for r in runs:
        label = f'"{r["name"]}" ' if r.get('name') else ''
        journal = os.path.join(r.get('transcript_dir') or '?', 'journal.jsonl')
        out.append({
            'role': 'system', 'type': 'message',
            'text': (f'⚠️ Background workflow {label}(run {r.get("run_id")}) '
                     f'was interrupted — {r.get("agents_done", 0)} of '
                     f'{r.get("agents_started", 0)} subagents had finished '
                     f'when the turn\'s process died. Completed results are '
                     f'preserved in {journal}. Ask me to resume the run to '
                     f'salvage them instead of starting over.')})
    return out


def _lost_workflow_note(runs: List[Dict[str, Any]]) -> str:
    """Next-turn system-prompt notice for the agent: which runs died, where
    their state lives, and how to resume them."""
    parts = []
    for r in runs:
        journal = os.path.join(r.get('transcript_dir') or '?', 'journal.jsonl')
        parts.append(f'{r.get("name") or "workflow"} run {r.get("run_id")} '
                     f'(script: {r.get("script_path") or "?"}, '
                     f'journal: {journal})')
    return (
        '[Hypervisor turn-boundary notice] Background Workflow run(s) you '
        'launched were killed when a previous turn\'s CLI process died before '
        'they completed — no completion notification will ever arrive, and '
        'you must NOT report them as finished. Lost: ' + '; '.join(parts) +
        '. The user has already been shown an interruption notice in the '
        'chat. Completed subagent results persist in each journal; to salvage '
        'them instead of re-running from scratch, resume with '
        'Workflow({scriptPath: "<script>", resumeFromRunId: "<run id>"}) — '
        'completed agents return cached results (inspect journal.jsonl first; '
        'cached results may themselves be empty).'
    )


class ClaudeAdapter(Adapter):
    """`claude -p --output-format stream-json` — full structured transport.

    Multi-turn continuity uses `--resume <session_id>`: turn 1 has no session
    id; we capture it from the stream's init/result event and resume on every
    later turn. Restart-safe — the id lives in thread.json and Claude persists
    the session on disk.
    """

    kind = 'claude'

    def build(self, ctx, text, first):
        # A stopped turn skips finalize, so stale same-turn watcher/workflow
        # tracking may linger; a fresh turn always starts with a clean list.
        # (Work from a user stop was genuinely killpg'd — no notice owed.)
        ctx.pop('_turn_bg_watchers', None)
        ctx.pop('_turn_wf_calls', None)
        ctx.pop('_turn_workflows', None)
        # Foreground waits are the opposite case (#747): a stopped turn means
        # the user sat through the block and gave up on it, which is the
        # behaviour most worth correcting — so promote rather than drop. (A
        # killed background watcher owes no notice; an interrupted foreground
        # wait owes one precisely because the user had to intervene.)
        interrupted = ctx.pop('_turn_fg_waits', None)
        if interrupted:
            ctx['fg_waits'] = (ctx.get('fg_waits') or []) + interrupted
        # The model is read fresh from this turn's own assistant events (#574) —
        # a stale one would misattribute usage after an in-chat model switch.
        ctx.pop('_turn_model', None)
        # Context/cache gauge (#946): the last main-thread API call's usage and
        # the one-off system-prompt notes are per-turn, so start clean.
        ctx.pop('_turn_last_call', None)
        ctx.pop('_turn_sys_notes', None)
        argv = [
            'claude', '-p', text,
            '--output-format', 'stream-json',
            '--verbose',
            '--permission-mode', 'bypassPermissions',
            # Curated 2-server MCP set that connects fast enough for a headless
            # turn (see _HYPERVISOR_MCP_CONFIG). --strict-mcp-config makes it the
            # ONLY set for this run, overriding ~/.claude.json.
            '--mcp-config', _HYPERVISOR_MCP_CONFIG,
            '--strict-mcp-config',
            # Denies foreground blocking waits (#747) and background
            # subagents/Monitors that would die at the turn boundary (#780).
            '--settings', _HYPERVISOR_SETTINGS,
        ]
        sid = ctx.get('claude_session_id')
        sys_prompt: List[str] = []
        if sid:
            argv += ['--resume', sid]
        elif ctx.get('preamble'):
            # Role/context note goes into the system prompt, not the user turn,
            # so it never shows up as a chat bubble or pollutes the title.
            sys_prompt.append(ctx['preamble'])
        # Watchers lost at the previous turn boundary (#378): deliver the
        # truthful notice via the system prompt — same channel as the preamble,
        # so it never renders as a chat bubble — then clear it (one notice per
        # loss, not an echo on every later turn).
        lost = ctx.pop('lost_bg_watchers', None)
        if lost:
            sys_prompt.append(_lost_watcher_note(lost))
        # Foreground blocking waits from the previous turn (#747): same
        # one-shot system-prompt channel, different lesson — nothing died, the
        # agent simply froze the chat instead of arming a watch.
        fg_waits = ctx.pop('fg_waits', None)
        if fg_waits:
            sys_prompt.append(_fg_wait_note(fg_waits))
        # Workflow runs killed by an earlier CLI/server death (#462): same
        # one-shot system-prompt channel — the agent learns which runs died
        # and how to resume them before it answers "is that still going?".
        lost_wf = ctx.pop('lost_workflows', None)
        if lost_wf:
            sys_prompt.append(_lost_workflow_note(lost_wf))
        if sys_prompt:
            argv += ['--append-system-prompt', '\n\n'.join(sys_prompt)]
            # Remember which one-off notes rode this turn (#946): they change
            # the cached prefix, which is the likeliest reason its cache went
            # cold. The preamble only rides a first turn, which is already
            # explained by "first turn".
            ctx['_turn_sys_notes'] = [k for k, v in (
                ('lost_watchers', lost), ('fg_waits', fg_waits),
                ('lost_workflows', lost_wf)) if v]
        # Per-thread model (#308): read fresh each turn so an in-chat switch
        # takes effect on the next turn and carries across --resume. `default`
        # (and '') mean "let Claude Code pick" — omit the flag.
        model = (ctx.get('model') or '').strip()
        if model and model != 'default':
            argv += ['--model', model]
        # Headless `claude -p` silently prefers ANTHROPIC_API_KEY when it's set,
        # which routes to pay-per-use API billing (and fails outright when that
        # balance is empty). Drop it so the session uses the workspace's Claude
        # subscription (oauth) — the same credential the interactive Build tab
        # uses, where the "use this API key?" prompt defaults to No.
        env = {k: v for k, v in os.environ.items()
               if k not in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN')}
        env['HOME'] = WORKSPACE_HOME
        # Reasoning effort (#362): the env var is the cleanest delivery — no argv
        # change, and it wins over --effort/settings.json. Read fresh each turn so
        # a mid-session switch takes effect. Claude Code tops at xhigh, so `max`
        # arrives here already clamped by native_effort.
        eff = native_effort('claude', ctx.get('effort'))
        if eff:
            env['CLAUDE_CODE_EFFORT_LEVEL'] = eff
        return {'argv': argv, 'cwd': ctx.get('workdir') or WORKSPACE_HOME, 'env': env}

    def parse(self, ctx, line):
        line = line.strip()
        if not line:
            return []
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            return []
        t = o.get('type')
        out: List[Dict[str, Any]] = []
        if t == 'system' and o.get('subtype') == 'init':
            if o.get('session_id'):
                ctx['claude_session_id'] = o['session_id']
            return []
        if t == 'assistant':
            # Remember the serving model (#574). The terminal `result` event's
            # `modelUsage` normally names it per model, but when only the
            # top-level `usage` is present this is the sole per-turn model
            # signal — and pricing is per-model.
            msg_model = (o.get('message', {}) or {}).get('model')
            if isinstance(msg_model, str) and msg_model.strip():
                ctx['_turn_model'] = msg_model.strip()
            # Context gauge (#946): each main-thread assistant event carries
            # its API call's usage; the LAST one is how full the window is now
            # (the result event sums every call in the turn, which overstates
            # it). Subagent events (parent_tool_use_id set) run in their own
            # context and are skipped.
            if not o.get('parent_tool_use_id'):
                call = tu.classes_from_api_usage(
                    (o.get('message', {}) or {}).get('usage'))
                if call['input'] or call['cache_read'] or call['cache_write']:
                    call['model'] = (msg_model.strip()
                                     if isinstance(msg_model, str) else '')
                    ctx['_turn_last_call'] = call
            # Shared with the session-log parser so the live stream and the
            # durable log normalize to byte-identical canonical events.
            events = _claude_assistant_events(
                (o.get('message', {}) or {}).get('content'))
            _track_bg_watchers(ctx, events)
            _track_fg_waits(ctx, events)
            _track_workflow_calls(ctx, events)
            return events
        if t == 'user':
            events = _claude_user_events((o.get('message', {}) or {}).get('content'))
            _resolve_workflow_results(ctx, events)
            return events
        if t == 'result':
            if o.get('session_id'):
                ctx['claude_session_id'] = o['session_id']
            # Product metrics (#363): the terminal `result` event carries the
            # turn's authoritative cumulative token usage. Stash it on ctx so the
            # runner's finalize can fold it into the thread's running total —
            # this is the ONLY place token usage is exposed, and it's per-turn
            # cumulative (not per-chunk), so no double counting. Any adapter may
            # set ctx['_turn_usage'] to a token_usage v2 dict; only Claude
            # reports it today, others simply contribute 0 (which is why the
            # coverage marker exists — see token_usage.assistant_coverage).
            #
            # #574: the four token classes are kept APART here (fresh input,
            # cache read, cache write, output) because they bill at very
            # different rates, and the per-model breakdown rides along —
            # `modelUsage` is preferred over the top-level `usage`, which covers
            # only the primary model and omits side-calls.
            usage = tu.usage_from_stream_result(o, ctx.get('_turn_model') or '')
            if usage is not None:
                ctx['_turn_usage'] = usage
            if o.get('subtype') not in (None, 'success'):
                raw = _stringify(o.get('result') or o.get('subtype'))
                out.append({'role': 'system', 'type': 'error',
                            'text': _claude_result_error_text(raw)})
            return out
        return []

    def finalize(self, ctx, rc):
        # The turn's CLI process is gone, taking every armed background watcher
        # with it (#378). Promote them to lost_bg_watchers — ctx is persisted to
        # thread.json, so the next turn's build() (even after a server restart)
        # opens with the truthful notice instead of a silent loss.
        armed = ctx.pop('_turn_bg_watchers', None)
        if armed:
            ctx['lost_bg_watchers'] = (ctx.get('lost_bg_watchers') or []) + armed
        # Foreground blocking waits this turn performed (#747). They did not
        # die — they ran to completion and froze the chat while they did — so
        # the next turn gets a different note, but via the same persisted ctx.
        waited = ctx.pop('_turn_fg_waits', None)
        if waited:
            ctx['fg_waits'] = (ctx.get('fg_waits') or []) + waited
        # Workflow runs launched this turn whose journal shows agents still
        # unfinished died with the process (#462) — tell the USER now (chat
        # notice with run id + journal path) and the AGENT next turn
        # (ctx['lost_workflows'] → build()'s system-prompt notice).
        out = _interrupted_workflow_events(_reap_turn_workflows(ctx))
        if rc not in (0, None):
            out.append({'role': 'system', 'type': 'error',
                        'text': f'claude exited with code {rc}'})
        return out


class FallbackAdapter(Adapter):
    """Best-effort non-TTY adapter for CLIs without a structured mode.

    Runs the assistant's shell command with the user's text on stdin, no TTY
    (TERM=dumb, NO_COLOR), captures stdout, strips ANSI, and emits it as one
    assistant message. Not multi-turn aware (each turn is stateless), but the
    output is always clean prose — never a scraped/garbled pane. Deepen into a
    real structured adapter per CLI over time.
    """

    kind = 'fallback'

    def build(self, ctx, text, first):
        cli_cmd = ctx.get('cli_cmd') or 'cat'
        stdin = text if not (first and ctx.get('preamble')) \
            else (ctx['preamble'] + '\n\n' + text)
        env = dict(os.environ)
        env.update({'TERM': 'dumb', 'NO_COLOR': '1', 'CI': '1',
                    'HOME': WORKSPACE_HOME})
        # Reasoning effort (#362): kc-harness talks an OpenAI-compatible endpoint,
        # so harness.py forwards KC_EFFORT as the request's `reasoning_effort`.
        # Gated on the assistant — the fallback adapter also serves knob-less CLIs
        # (librefang), which get nothing. native_effort clamps xhigh/max → high.
        eff = native_effort(ctx.get('assistant', ''), ctx.get('effort'))
        if eff:
            env['KC_EFFORT'] = eff
        return {'argv': ['bash', '-lc', cli_cmd],
                'cwd': ctx.get('workdir') or WORKSPACE_HOME,
                'env': env, 'stdin': stdin + '\n', 'timeout': FALLBACK_TURN_TIMEOUT,
                'buffer_stdout': True}

    def finalize_buffered(self, ctx, rc, stdout):
        text = strip_ansi(stdout or '').strip()
        if not text:
            if rc not in (0, None):
                return [{'role': 'system', 'type': 'error',
                         'text': f'{ctx.get("assistant", "assistant")} exited '
                                 f'with code {rc} and no output'}]
            return [{'role': 'assistant', 'type': 'message',
                     'text': '_(no output)_'}]
        return [{'role': 'assistant', 'type': 'message', 'text': text}]


# ── Structured-CLI adapters (ante, opencode) ────────────────────────────────
# Both emit line-delimited JSON with a resumable session id, so they slot into
# the same pattern as Claude — the correct headless flow, NOT the interactive
# REPL the fallback would run. Schemas validated live in-pod (2026-07-13):
#   ante:     assistant text arrives as event.AgentMessage (inner = a string).
#   opencode: text arrives as a `text` event's part.text; step_start/step_finish
#             are noise; a `type:"error"` event carries provider errors (e.g.
#             "Key limit exceeded"), which we surface cleanly.
# Parsing stays permissive with a raw-stdout fallback so a version bump can't
# blank the chat.
_TEXT_FIELDS = ('text', 'content', 'message', 'output_text', 'response')


def _lift_text(inner: Any) -> str:
    if isinstance(inner, str):
        return inner
    if isinstance(inner, dict):
        for f in _TEXT_FIELDS:
            v = inner.get(f)
            if isinstance(v, str) and v.strip():
                return v
            if isinstance(v, list):  # Claude-style content blocks
                t = _stringify(v)
                if t.strip():
                    return t
    return ''


def _dig_session_id(o: Any) -> Optional[str]:
    """Find a session id in common shapes: session_id / sessionID / session.id."""
    if not isinstance(o, dict):
        return None
    for k in ('session_id', 'sessionID', 'sessionId'):
        if isinstance(o.get(k), str):
            return o[k]
    sess = o.get('session')
    if isinstance(sess, dict) and isinstance(sess.get('id'), str):
        return sess['id']
    return None


class _StructuredCliAdapter(Adapter):
    """Base for line-delimited-JSON CLIs: permissive parse + raw-text fallback."""

    kind = 'structured'

    def _reset_turn(self, ctx):
        ctx['_emitted'] = False
        ctx['_raw'] = []

    def parse(self, ctx, line):
        if not line.strip():
            return []
        try:
            o = json.loads(line.strip())
        except json.JSONDecodeError:
            ctx.setdefault('_raw', []).append(line.rstrip('\n'))  # → raw fallback
            return []
        # Valid JSON that isn't an object (a bare array, string or number) is
        # still not an event — every _parse_obj below indexes it as a mapping.
        # Treat it as raw text like any other unrecognized line rather than
        # letting an AttributeError take down the whole turn.
        if not isinstance(o, dict):
            ctx.setdefault('_raw', []).append(line.rstrip('\n'))
            return []
        return self._parse_obj(ctx, o)

    def _parse_obj(self, ctx, o):
        raise NotImplementedError

    def finalize(self, ctx, rc):
        # If structured content was recognized this turn, we're done. Otherwise
        # surface the raw stdout so the response is never lost to a schema miss.
        if ctx.get('_emitted'):
            return []
        raw = strip_ansi('\n'.join(ctx.get('_raw', []) or [])).strip()
        if raw:
            return [{'role': 'assistant', 'type': 'message', 'text': raw}]
        if rc not in (0, None):
            return [{'role': 'system', 'type': 'error',
                     'text': f'{self.kind} exited with code {rc}'}]
        return []


class AnteAdapter(_StructuredCliAdapter):
    """`ante -p --output-format json --permission-mode yolo` (headless).

    Ante wraps each event as {"event": {"<Type>": <inner>}}; assistant text is
    an `AgentMessage` (inner is the text string). Multi-turn via `-r <id>`.
    """

    kind = 'ante'
    _NOISE = frozenset({'ExtensionRefreshed', 'InfoBlockStart', 'InfoBlockAppend',
                        'InfoBlockEnd', 'UserInput', 'TurnStart', 'TurnEnd',
                        'SessionEnd', 'Usage', 'UsageUpdate', 'TokenUsage',
                        'Reasoning'})

    def build(self, ctx, text, first):
        self._reset_turn(ctx)
        argv = ['ante', '-p', text, '--output-format', 'json',
                '--permission-mode', 'yolo']
        sid = ctx.get('ante_session_id')
        if sid:
            argv += ['-r', sid]
        elif ctx.get('preamble'):
            argv += ['--append-system-prompt', ctx['preamble']]
        return {'argv': argv, 'cwd': ctx.get('workdir') or WORKSPACE_HOME}

    def _parse_obj(self, ctx, o):
        ev = o.get('event')
        if not isinstance(ev, dict) or not ev:
            return []
        k = next(iter(ev))
        inner = ev[k] if isinstance(ev[k], dict) else ev[k]
        if k == 'SessionStart':
            sid = _dig_session_id(inner if isinstance(inner, dict) else {})
            if sid:
                ctx['ante_session_id'] = sid
            return []
        if k in self._NOISE:
            return []
        lk = k.lower()
        d = inner if isinstance(inner, dict) else {}
        if 'error' in lk:
            ctx['_emitted'] = True
            return [{'role': 'system', 'type': 'error',
                     'text': _lift_text(inner) or _stringify(inner) or 'ante error'}]
        if 'tool' in lk and 'result' in lk:
            ctx['_emitted'] = True
            return [{'role': 'system', 'type': 'tool_result',
                     'tool_use_id': d.get('id') or d.get('tool_call_id') or '',
                     'is_error': bool(d.get('is_error') or d.get('error')),
                     'text': _stringify(d.get('output') or d.get('result')
                                        or d.get('content'))}]
        if 'tool' in lk and (d.get('name') or d.get('tool')):
            ctx['_emitted'] = True
            return [{'role': 'assistant', 'type': 'tool_call',
                     'tool_id': d.get('id', ''),
                     'tool': {'name': d.get('name') or d.get('tool') or 'tool',
                              'input': d.get('input') or d.get('arguments') or {}}}]
        if 'delta' in lk:  # skip partial-text spam; full events carry the text
            return []
        txt = _lift_text(inner)
        if txt:
            ctx['_emitted'] = True
            return [{'role': 'assistant', 'type': 'message', 'text': txt}]
        return []


class OpencodeAdapter(_StructuredCliAdapter):
    """`opencode run --format json` (headless); multi-turn via `-s <session_id>`."""

    kind = 'opencode'
    _NOISE = frozenset({'step_start', 'step_finish'})

    def build(self, ctx, text, first):
        self._reset_turn(ctx)
        msg = text if not (first and ctx.get('preamble')) \
            else ctx['preamble'] + '\n\n' + text
        argv = ['opencode', 'run', msg, '--format', 'json', '--auto']  # #1021
        # Model resolution (#308). The workspace-configured default lives in
        # cli_cmd (assistant_command builds `opencode --model '<provider>/<model>'`,
        # e.g. `openrouter/anthropic/claude-sonnet-4` or `deepseek/deepseek-chat`).
        # A per-thread switch stores just the provider-native model id in
        # ctx['model'] (e.g. `deepseek/deepseek-chat-v3-0324:free` for OpenRouter,
        # `deepseek-reasoner` for native DeepSeek); we keep the same opencode
        # provider prefix and swap the model, so the switcher never has to know
        # the prefix. Read fresh each turn so a mid-session switch takes effect.
        base = None
        m = re.search(r"--model\s+'?([^'\s]+)", ctx.get('cli_cmd', '') or '')
        if m:
            base = m.group(1)
        selected = (ctx.get('model') or '').strip()
        if selected:
            prefix = base.split('/', 1)[0] if base else 'openrouter'
            argv += ['--model', f'{prefix}/{selected}']
        elif base:
            argv += ['--model', base]
        sid = ctx.get('opencode_session_id')
        if sid:
            argv += ['-s', sid]
        return {'argv': argv, 'cwd': ctx.get('workdir') or WORKSPACE_HOME}

    def _parse_obj(self, ctx, o):
        sid = _dig_session_id(o)
        if sid:
            ctx['opencode_session_id'] = sid
        t = str(o.get('type') or o.get('event') or '').lower()
        if t in self._NOISE:
            return []
        if t == 'error':
            err = o.get('error') or {}
            msg = (err.get('data') or {}).get('message') or err.get('message') \
                or _stringify(err) or 'opencode error'
            ctx['_emitted'] = True
            return [{'role': 'system', 'type': 'error', 'text': msg}]
        part = o.get('part') if isinstance(o.get('part'), dict) else {}
        if 'tool' in t:
            name = o.get('tool') or o.get('name') or part.get('tool')
            if 'result' in t or o.get('state') == 'completed':
                out = o.get('output') or o.get('result') or part.get('output')
                if out is not None:
                    ctx['_emitted'] = True
                    return [{'role': 'system', 'type': 'tool_result',
                             'tool_use_id': o.get('callID') or o.get('id') or '',
                             'is_error': bool(o.get('error')),
                             'text': _stringify(out)}]
            if name:
                ctx['_emitted'] = True
                return [{'role': 'assistant', 'type': 'tool_call',
                         'tool_id': o.get('callID') or o.get('id') or '',
                         'tool': {'name': name,
                                  'input': o.get('input') or o.get('args') or {}}}]
            return []
        if t == 'text':
            txt = _lift_text(part) or _lift_text(o)
            if txt:
                ctx['_emitted'] = True
                return [{'role': 'assistant', 'type': 'message', 'text': txt}]
        return []


class CodexAdapter(_StructuredCliAdapter):
    """`codex exec --json` (headless); multi-turn via `codex exec resume <id>`.

    Codex (OpenAI) emits JSONL, captured empirically:
      {"type":"thread.started","thread_id":"<uuid>"}   → session id (for resume)
      {"type":"turn.started"} / {"type":"item.started",...}   → in-progress noise
      {"type":"item.completed","item":{"id":..,"type":"<t>",..}}   → the payload
      {"type":"turn.completed"|"turn.failed",...}      → turn outcome
    Transient top-level {"type":"error","message":"Reconnecting..."} lines are
    connection-retry notices, NOT turn outcomes — only `turn.failed` is terminal,
    so we deliberately drop the top-level error chatter.

    Auth is ChatGPT OAuth (`codex login` once in the pod; creds under $CODEX_HOME
    which start.sh persists on the PVC) — no API key. The pod is externally
    sandboxed (k8s), so we pass --dangerously-bypass-approvals-and-sandbox (its
    documented use is exactly an externally-sandboxed environment).

    NOTE: item rendering is intentionally minimal (agent message + error) pending
    an in-pod capture of the full item.type vocabulary (reasoning / command /
    file-change items) — same empirical-refinement path ante/opencode took.
    """

    kind = 'codex'
    def _opts(self, ctx, resume=False):
        opts = ['--json', '--skip-git-repo-check',
                '--dangerously-bypass-approvals-and-sandbox']
        # exec resume has no -C option. Popen's cwd keeps both paths in the
        # thread's folder without passing an unsupported resume flag.
        if not resume:
            opts += ['-C', ctx.get('workdir') or WORKSPACE_HOME]
        # A per-thread model (#308) wins over the pod default (KC_CODEX_MODEL);
        # read fresh each turn so a mid-session switch takes effect. Codex has no
        # in-chat model list by default (its ids move fast) — this only fires
        # when an operator populates KC_CODEX_MODELS.
        model = (ctx.get('model') or os.environ.get('KC_CODEX_MODEL', '')).strip()
        if model:
            opts += ['--model', model]
        # Reasoning effort (#362): codex takes it as a `-c` config override. The
        # value is a fixed enum (low/medium/high/xhigh — `max` clamps to xhigh),
        # so it's injection-safe. Read fresh each turn for mid-session switching.
        eff = native_effort('codex', ctx.get('effort'))
        if eff:
            opts += ['-c', f'model_reasoning_effort="{eff}"']
        return opts

    def build(self, ctx, text, first):
        self._reset_turn(ctx)
        sid = ctx.get('codex_session_id')
        if sid:
            argv = ['codex', 'exec', 'resume', *self._opts(ctx, resume=True), sid, text]
        else:
            prompt = (ctx['preamble'] + '\n\n' + text) \
                if (first and ctx.get('preamble')) else text
            argv = ['codex', 'exec', *self._opts(ctx), prompt]
        return {'argv': argv, 'cwd': ctx.get('workdir') or WORKSPACE_HOME}

    def _parse_obj(self, ctx, o):
        t = str(o.get('type') or '')
        if t == 'thread.started':
            tid = o.get('thread_id')
            if isinstance(tid, str):
                ctx['codex_session_id'] = tid
            return []
        if t == 'turn.failed':
            err = o.get('error') if isinstance(o.get('error'), dict) else {}
            ctx['_emitted'] = True
            return [{'role': 'system', 'type': 'error',
                     'text': err.get('message') or _stringify(o.get('error'))
                             or 'codex turn failed'}]
        if t == 'item.completed':
            item = o.get('item') if isinstance(o.get('item'), dict) else {}
            it = str(item.get('type') or '')
            if 'error' in it:
                ctx['_emitted'] = True
                return [{'role': 'system', 'type': 'error',
                         'text': _lift_text(item) or item.get('message')
                                 or 'codex error'}]
            # The agent's chat message (agent_message / assistant_message /
            # message / text). Internal-step items (reasoning, command_execution,
            # file_change, …) carry no such marker and are skipped for now.
            if any(s in it for s in ('message', 'text', 'agent', 'assistant')):
                txt = _lift_text(item)
                if txt:
                    ctx['_emitted'] = True
                    return [{'role': 'assistant', 'type': 'message', 'text': txt}]
            return []
        return []  # turn.started / item.started / turn.completed / retry chatter


class DeepseekHarnessAdapter(_StructuredCliAdapter):
    """DeepSeek Harness (`dsh`) via the ACP bridge (issue #639).

    Unlike every other adapter here, this one does NOT spawn the assistant's
    CLI directly. `dsh`'s structured surface is ACP — a bidirectional JSON-RPC
    server that asks the client questions mid-turn — and the shared process
    runner is one-way by construction (write stdin, read stdout, wait). So we
    spawn `acp_bridge.py`, which owns the protocol and re-emits it as the
    line-delimited stream this class already knows how to parse. See that
    file's module docstring for why the split is where it is; everything below
    is a straight mapping of its small envelope onto canonical events.

    The harness's own prose-only mode (`--profile headless`) is deliberately
    not used: it would render as FallbackAdapter-grade text with no tool cards,
    which is the thing this whole path exists to avoid.

    Multi-turn via the ACP session id, carried in ctx across turns. The bridge
    falls back to a fresh session when an old id can no longer be resumed, and
    reports whichever id it actually used — so ctx always tracks reality rather
    than what we asked for.
    """

    kind = 'deepseek-harness'

    # Canonical effort → the harness's own vocabulary, which is off/low/high/max
    # (captured from a live `session/new`'s advertised `reasoning_effort`
    # option). `high` is the harness's DEFAULT and its documented "balance for
    # most tasks", so the canonical default maps onto it 1:1 and canonical
    # `medium` rounds up to it rather than down to `low` — understating effort
    # is the more surprising failure. `off` is never selected: a user who picks
    # a level is asking for reasoning, not for none.
    _EFFORT_NATIVE = {'low': 'low', 'medium': 'high', 'high': 'high',
                      'xhigh': 'max', 'max': 'max'}

    @staticmethod
    def _bridge_path() -> str:
        """The bridge ships beside this module (both land in /tmp/browser at
        pod boot), so resolve it relatively — that works in the pod and in a
        checkout without either hard-coding a runtime path."""
        return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'acp_bridge.py')

    def build(self, ctx, text, first):
        self._reset_turn(ctx)
        workdir = ctx.get('workdir') or WORKSPACE_HOME
        argv = [sys.executable or 'python3', self._bridge_path(),
                '--cwd', workdir]
        # The same curated two servers Claude gets (--mcp-config above), which
        # is what the Hypervisor preamble promises the agent it has. Without
        # this a dsh thread is told it has `dashboard` tools and has none.
        argv += ['--mcp', _HYPERVISOR_MCP_CONFIG]
        sid = ctx.get('dsh_session_id')
        if sid:
            argv += ['--session', sid]
        # A per-thread model (#308) wins over the pod default; read fresh each
        # turn so a mid-session switch takes effect. The bridge resolves the
        # friendly id ("deepseek-v4-pro") against what the session actually
        # advertises, so nothing here needs to know the harness's encoded
        # provider/model pair form.
        model = (ctx.get('model') or os.environ.get('KC_DSH_MODEL', '')).strip()
        if model:
            argv += ['--model', model]
        eff = self._EFFORT_NATIVE.get(
            native_effort('deepseek-harness', ctx.get('effort')), '')
        if eff:
            argv += ['--effort', eff]
        # The preamble rides on the FIRST turn's prompt: ACP has no
        # append-system-prompt equivalent, and re-sending it every turn would
        # both waste context and break the KV-cache prefix the harness keeps
        # across turns of one session.
        stdin = text if not (first and ctx.get('preamble')) \
            else ctx['preamble'] + '\n\n' + text
        return {'argv': argv, 'cwd': workdir, 'stdin': stdin + '\n'}

    def _parse_obj(self, ctx, o):
        t = str(o.get('type') or '')
        if t == 'session':
            sid = o.get('sessionId')
            if isinstance(sid, str) and sid:
                ctx['dsh_session_id'] = sid
            return []
        if t in ('message', 'thought'):
            txt = o.get('text')
            if not isinstance(txt, str) or not txt.strip():
                return []
            ctx['_emitted'] = True
            # Reasoning is rendered as an ordinary message for now: the
            # canonical schema has no `thought` type, and silently dropping it
            # would lose the only visible sign that a long turn is working.
            return [{'role': 'assistant', 'type': 'message', 'text': txt}]
        if t == 'tool_call':
            ctx['_emitted'] = True
            inp = o.get('input')
            return [{'role': 'assistant', 'type': 'tool_call',
                     'tool_id': str(o.get('id') or ''),
                     'tool': {'name': o.get('name') or o.get('title') or 'tool',
                              'input': inp if isinstance(inp, dict) else {}}}]
        if t == 'tool_result':
            ctx['_emitted'] = True
            return [{'role': 'system', 'type': 'tool_result',
                     'tool_use_id': str(o.get('id') or ''),
                     'is_error': bool(o.get('is_error')),
                     'text': _stringify(o.get('text'))}]
        if t == 'error':
            ctx['_emitted'] = True
            return [{'role': 'system', 'type': 'error',
                     'text': _stringify(o.get('text')) or 'deepseek-harness error'}]
        # `usage` is context-window telemetry, not token spend, and `done` only
        # settles the turn — neither belongs in the transcript. Marking the turn
        # as emitted on `done` stops a clean but silent turn (a tool-only turn,
        # say) from falling through to the raw-stdout fallback.
        if t == 'done':
            ctx['_emitted'] = True
        return []


# Antigravity — Google's `agy` CLI (#958). Its print mode is a real structured
# transport, verified against agy 1.5.15 in-pod:
#
#   agy -p <prompt> --output-format stream-json [--conversation <id>]
#
#   {"event":"init","conversation_id":"<uuid>","init":{"model":..,"cwd":..}}
#   {"event":"step_update","step_update":{"conversation_id":..,"step_index":N,
#       "state":"ACTIVE"|"DONE","step_type":"agent_response"|"tool"|...,
#       "text_delta":"..","tool_info":{"name","parameters","output","error"},
#       "usage":{..}}}
#   {"event":"result","result":{"conversation_id":..,"status":"SUCCESS"|"ERROR",
#       "response":"..","error":"..","usage":{"input_tokens",..}}}
#
# Signed out, agy prints a Google sign-in URL on stderr and waits a minute for a
# pasted code when its stdin is a terminal or /dev/null; with a closed pipe it
# fails at once ("authentication required"). The adapter therefore always hands
# it an empty stdin, so a missing login is an immediate, recognisable error
# rather than a minute-long hang.
_AGY_AUTH_HINT = (
    'Antigravity could not authenticate ({reason}). Save a Gemini API key or '
    'sign in with Google in Settings → Provider API keys, then send your '
    'message again.')


def _agy_auth_reason(raw: str) -> str:
    if re.search(r'API_KEY_INVALID|API key not valid', raw, re.IGNORECASE):
        return 'the Gemini API key was rejected'
    if 'GEMINI_API_KEY' in raw:
        return 'no Gemini API key is set'
    return 'it is not signed in'
# Errors that mean "no usable credential", beyond the generic _AUTH_FAILURE
# vocabulary: a key the Gemini API rejects, and agy refusing to start because
# settings.json asks for an API key the environment does not carry.
_AGY_AUTH_ERR_RE = re.compile(
    r'API_KEY_INVALID|API key not valid|GEMINI_API_KEY environment variable is not set'
    r'|authentication (?:failed|required)|Please sign in', re.IGNORECASE)
_AGY_MISSING_CONVERSATION_RE = re.compile(r'conversation "[^"]*" not found')


def _agy_classes(u: Any) -> Dict[str, int]:
    """One agy `usage` block → the four token classes (see
    token_usage.usage_from_agy_result for why input minus cache_read)."""
    got = tu.usage_from_agy_result({'usage': u}) if isinstance(u, dict) else None
    if not got:
        return tu.zero_classes()
    return {c: int(got.get(c) or 0) for c in tu.CLASSES}


class AntigravityAdapter(_StructuredCliAdapter):
    """`agy -p --output-format stream-json` (headless); multi-turn via
    `--conversation <id>` (the id arrives on the first `init` event).

    Text streams as `text_delta` fragments of an `agent_response` step; they
    are joined per step and emitted once the step settles, the same
    granularity Claude's adapter emits whole assistant messages at. A `tool`
    step becomes a tool_call + tool_result pair keyed by its step index.
    """

    kind = 'antigravity'

    def build(self, ctx, text, first):
        self._reset_turn(ctx)
        ctx['_agy_steps'] = {}
        ctx.pop('_agy_final_error', None)
        ctx.pop('_agy_text', None)
        ctx.pop('_turn_model', None)
        ctx.pop('_turn_last_call', None)
        workdir = ctx.get('workdir') or WORKSPACE_HOME
        sid = ctx.get('agy_conversation_id')
        # agy has no append-system-prompt; the preamble rides the opening
        # prompt of a NEW conversation only, as for codex and dsh.
        prompt = text if (sid or not (first and ctx.get('preamble'))) \
            else ctx['preamble'] + '\n\n' + text
        argv = ['agy', '-p', prompt, '--output-format', 'stream-json',
                # The pod is the sandbox; a headless turn has nobody to answer
                # agy's request-review permission prompts.
                '--dangerously-skip-permissions']
        # A per-thread model (#308) wins over the pod default; read fresh each
        # turn so a mid-session switch takes effect on the next turn.
        # agy_usable_model swaps a model the account no longer offers (a
        # thread saved on the old hard-coded Neon default) for its default.
        model = runtimes.agy_usable_model(
            ctx.get('model') or os.environ.get('KC_ANTIGRAVITY_MODEL', ''))
        if model:
            argv += ['--model', model]
        # Reasoning effort (#362), clamped first to the assistant ceiling and
        # then to the model's own range — agy errors rather than clamping.
        eff = runtimes.antigravity_effort(
            model, native_effort('antigravity', ctx.get('effort')))
        if eff:
            argv += ['--effort', eff]
        if sid:
            argv += ['--conversation', sid]
        env = dict(os.environ)
        env.update({'TERM': 'dumb', 'NO_COLOR': '1'})
        return {'argv': argv, 'cwd': workdir, 'env': env, 'stdin': ''}

    def _remember_conversation(self, ctx, cid):
        if isinstance(cid, str) and cid.strip():
            ctx['agy_conversation_id'] = cid.strip()

    def _flush_text(self, ctx, idx, final_delta=''):
        """Emit the joined text of one agent_response step (once)."""
        steps = ctx.setdefault('_agy_steps', {})
        st = steps.setdefault(str(idx), {'text': '', 'done': False})
        if st['done']:
            return []
        acc = st['text']
        if final_delta:
            # Tolerate a DONE event that repeats the whole text rather than
            # carrying only the last fragment.
            acc = final_delta if final_delta.startswith(acc) else acc + final_delta
        st['done'] = True
        st['text'] = ''
        if not acc.strip():
            return []
        ctx['_emitted'] = True
        ctx['_agy_text'] = True
        return [{'role': 'assistant', 'type': 'message', 'text': acc}]

    def _tool_events(self, ctx, su, idx):
        info = su.get('tool_info') if isinstance(su.get('tool_info'), dict) else {}
        name = info.get('name') or su.get('tool_name') or ''
        steps = ctx.setdefault('_agy_steps', {})
        st = steps.setdefault(str(idx), {'text': '', 'done': False})
        tool_id = f'agy-{idx}'
        params = info.get('parameters')
        out: List[Dict[str, Any]] = []
        done = su.get('state') == 'DONE'
        # The call is shown as soon as its name and parameters are known, so a
        # long-running command reads as "running" rather than invisible.
        if name and not st.get('called') and (params is not None or done):
            st['called'] = True
            out.append({'role': 'assistant', 'type': 'tool_call', 'tool_id': tool_id,
                        'tool': {'name': name,
                                 'input': params if isinstance(params, dict) else {}}})
        if done and st.get('called') and not st.get('done'):
            st['done'] = True
            err = info.get('error') if isinstance(info.get('error'), dict) else None
            text = (err.get('message') or _stringify(err)) if err else _stringify(info.get('output'))
            out.append({'role': 'system', 'type': 'tool_result', 'tool_use_id': tool_id,
                        'is_error': bool(err), 'text': text})
        if out:
            ctx['_emitted'] = True
        return out

    def _error_event(self, ctx, raw):
        raw = _stringify(raw) or 'antigravity turn failed'
        ev = {'role': 'system', 'type': 'error', 'text': raw}
        if _AGY_MISSING_CONVERSATION_RE.search(raw):
            # agy no longer has this conversation (its store was cleared).
            # Forget it so the next message starts a fresh one.
            ctx.pop('agy_conversation_id', None)
            ev['text'] = ('Antigravity could not find this chat\'s earlier '
                          'conversation, so it has no memory of it. Send your '
                          'message again to start a new one.')
        elif _AGY_AUTH_ERR_RE.search(raw) or is_auth_failure(raw):
            ev['auth_required'] = True
            ev['text'] = _AGY_AUTH_HINT.format(reason=_agy_auth_reason(raw))
            ev['detail'] = raw
        return ev

    def _parse_obj(self, ctx, o):
        event = o.get('event')
        if event == 'init':
            self._remember_conversation(ctx, o.get('conversation_id'))
            init = o.get('init') if isinstance(o.get('init'), dict) else {}
            if isinstance(init.get('model'), str) and init['model'].strip():
                ctx['_turn_model'] = init['model'].strip()
            return []
        if event == 'step_update':
            su = o.get('step_update') if isinstance(o.get('step_update'), dict) else {}
            self._remember_conversation(ctx, su.get('conversation_id'))
            idx = su.get('step_index', 0)
            kind = su.get('step_type')
            if isinstance(su.get('usage'), dict):
                call = _agy_classes(su['usage'])
                if call['input'] or call['cache_read']:
                    call['model'] = ctx.get('_turn_model') or ''
                    ctx['_turn_last_call'] = call
            if kind == 'agent_response':
                delta = su.get('text_delta') if isinstance(su.get('text_delta'), str) else ''
                if su.get('state') == 'DONE':
                    return self._flush_text(ctx, idx, delta)
                st = ctx.setdefault('_agy_steps', {}).setdefault(
                    str(idx), {'text': '', 'done': False})
                if not st['done']:
                    st['text'] += delta
                return []
            if kind == 'tool':
                return self._tool_events(ctx, su, idx)
            return []  # user_input / checkpoint / error_message (result has it)
        if event == 'result':
            r = o.get('result') if isinstance(o.get('result'), dict) else {}
            self._remember_conversation(ctx, r.get('conversation_id'))
            usage = tu.usage_from_agy_result(r, ctx.get('_turn_model') or '')
            if usage is not None:
                ctx['_turn_usage'] = usage
            out: List[Dict[str, Any]] = []
            # Any step whose DONE never arrived still owns its streamed text.
            for idx in list((ctx.get('_agy_steps') or {}).keys()):
                st = ctx['_agy_steps'][idx]
                if st.get('text') and not st.get('done'):
                    out += self._flush_text(ctx, idx)
            status = str(r.get('status') or '')
            if status and status != 'SUCCESS':
                # Returned from finalize rather than here: the runner's
                # auth_failure_events then finds this error in the final batch
                # and marks it, instead of appending a second, generic notice
                # because agy's stderr also said "authentication required".
                ctx['_agy_final_error'] = self._error_event(ctx, r.get('error') or status)
            elif not ctx.get('_agy_text'):
                resp = r.get('response')
                if isinstance(resp, str) and resp.strip():
                    out.append({'role': 'assistant', 'type': 'message', 'text': resp})
            ctx['_emitted'] = True
            return out
        return []

    def finalize(self, ctx, rc):
        ctx.pop('_agy_steps', None)
        ctx.pop('_agy_text', None)
        final_error = ctx.pop('_agy_final_error', None)
        if final_error:
            return [final_error]
        if ctx.get('_emitted'):
            return []
        # No result event at all: agy died before reporting (bad flag, crash).
        # Surface its raw output, and read an auth failure out of it.
        raw = strip_ansi('\n'.join(ctx.get('_raw', []) or [])).strip()
        if raw and (_AGY_AUTH_ERR_RE.search(raw) or is_auth_failure(raw)):
            return [self._error_event(ctx, raw)]
        return super().finalize(ctx, rc)


_ADAPTERS: Dict[str, Adapter] = {
    'claude': ClaudeAdapter(),
    'ante': AnteAdapter(),
    'opencode': OpencodeAdapter(),
    'codex': CodexAdapter(),
    'deepseek-harness': DeepseekHarnessAdapter(),
    'antigravity': AntigravityAdapter(),
    'fallback': FallbackAdapter(),
}


def _adapter_for(assistant: str) -> Adapter:
    if assistant == 'claude':
        return _ADAPTERS['claude']
    if assistant == 'ante':
        return _ADAPTERS['ante']
    if assistant == 'codex':
        return _ADAPTERS['codex']
    if assistant == 'deepseek-harness':
        return _ADAPTERS['deepseek-harness']
    if assistant == 'antigravity':
        return _ADAPTERS['antigravity']
    if assistant.startswith('opencode'):
        return _ADAPTERS['opencode']
    return _ADAPTERS['fallback']


def _stringify(v: Any) -> str:
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        parts = []
        for b in v:
            if isinstance(b, dict) and b.get('type') == 'text':
                parts.append(b.get('text', ''))
            elif isinstance(b, dict):
                parts.append(_stringify(b.get('content') or b.get('text') or ''))
            else:
                parts.append(str(b))
        return '\n'.join(p for p in parts if p)
    try:
        return json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(v)


# A `claude -p` turn that dies for lack of a working credential (no subscription
# login and no valid ANTHROPIC_API_KEY) surfaces the provider's raw error, which
# reads as a broken app to a first-time user (#494). Detect that narrow case and
# swap in a plain-language "connect Claude" message; anything else passes through
# verbatim so real failures aren't swallowed.
_CLAUDE_AUTH_ERR_RE = re.compile(
    r'invalid api key|authentication[_ ]error|\bunauthorized\b|\b401\b'
    r'|oauth token (?:has )?expired|please run [`\'"]?/?login'
    r'|credit balance is too low|not (?:logged in|authenticated)'
    r'|no (?:valid )?(?:api key|credentials|auth)',
    re.IGNORECASE)

CLAUDE_AUTH_NEEDED_MSG = (
    "Claude isn't connected yet, so this build can't run. Connect your Claude "
    "account (Pro/Max sign-in — no key needed) or paste an ANTHROPIC_API_KEY in "
    "Settings → Provider keys, then send your request again. New here? The "
    "onboarding walkthrough has a one-click connect step."
)


def _claude_result_error_text(raw: str) -> str:
    """Map a Claude result-error string to the friendly connect prompt when it's
    an auth/credential failure, else return it unchanged (#494)."""
    if raw and _CLAUDE_AUTH_ERR_RE.search(raw):
        return CLAUDE_AUTH_NEEDED_MSG
    return raw


# ───────────────────────────────────────────────────────────────────────────
# Activity view — a normalized observability timeline over events.jsonl
# ───────────────────────────────────────────────────────────────────────────

# Map a tool name to a semantic category so the activity view can call out the
# high-signal side-effects — sub-builds, sub-agents, apps, memory — as
# first-class entries instead of undifferentiated "tool" rows. Built-in tools
# (Task, Bash, Edit…) arrive bare; the curated dashboard/memory MCP tools arrive
# namespaced as mcp__<server>__<tool>, so we classify on the un-namespaced base.
_MCP_NAME_RE = re.compile(r'^mcp__[^_]+__(.+)$')
_TOOL_CATEGORIES = {
    'create_task': 'build',        # spins up a background task/build
    'Task': 'subagent',            # Claude's built-in sub-agent spawn
    'pin_app': 'app',
    'show_app_preview': 'app',
    'add_memory': 'memory',
    'search_memory': 'memory',
    'list_memory': 'memory',
    'delete_memory': 'memory',
    'send_task_message': 'task',
    'kill_task': 'task',
    'get_task': 'task',
    'get_task_output': 'task',
    'list_tasks': 'task',
}


def _tool_base_name(name: Optional[str]) -> str:
    """The un-namespaced tool name: mcp__dashboard__create_task -> create_task,
    Bash -> Bash."""
    if not name:
        return ''
    m = _MCP_NAME_RE.match(name)
    return m.group(1) if m else name


def _classify_tool(name: Optional[str]) -> str:
    """Semantic category for a tool call: build | subagent | app | memory |
    task | tool. Drives the activity view's grouping/badges."""
    return _TOOL_CATEGORIES.get(_tool_base_name(name), 'tool')


def _extract_task_id(text: Optional[str]) -> Optional[str]:
    """Pull the created task_id out of a create_task tool result. The result is
    the (pretty-printed) JSON body of POST /api/claude/tasks, which carries
    task_id; fall back to a regex if it isn't cleanly parseable."""
    if not text:
        return None
    try:
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get('task_id'), str):
            return data['task_id']
    except (json.JSONDecodeError, ValueError):
        pass
    m = re.search(r'"task_id"\s*:\s*"([^"]+)"', text)
    return m.group(1) if m else None


def build_activity(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure transform of an events.jsonl list into a user-facing activity view
    (issue: hypervisor observability). Deterministic and side-effect free so
    it's trivially unit-testable.

    Produces:
      * timeline — ordered entries (seq-sorted) of the operationally interesting
        events: tool calls (each paired with its result + duration + ok/error
        status, and a semantic `category`), standalone errors, and status
        transitions. Plain chat messages are the transcript itself, so they're
        counted but not repeated here.
      * counts   — {tool_calls, tool_results, tool_errors, errors, messages,
        builds, subagents}.

    Each tool entry carries a `category` (build | subagent | app | memory |
    task | tool) so the UI can surface the high-signal side-effects. A `build`
    entry additionally carries the created `task_id` (for a deep-link); a
    `subagent` entry carries `subagent_type` + `description` from its input.

    A tool_call is matched to its tool_result by tool_id == tool_use_id. An
    unmatched call stays 'pending' (turn still running or the CLI never
    returned a result); an unmatched result is surfaced as its own orphan entry
    so nothing is silently dropped.
    """
    timeline: List[Dict[str, Any]] = []
    pending: Dict[str, int] = {}  # tool_id -> index into timeline
    counts = {'tool_calls': 0, 'tool_results': 0, 'tool_errors': 0,
              'errors': 0, 'messages': 0, 'builds': 0, 'subagents': 0}

    for e in sorted(events, key=lambda x: x.get('seq', 0)):
        etype = e.get('type')
        seq = e.get('seq')
        ts = e.get('ts')
        if etype == 'message':
            counts['messages'] += 1
        elif etype == 'tool_call':
            counts['tool_calls'] += 1
            tool = e.get('tool') or {}
            tool_id = e.get('tool_id')
            name = tool.get('name')
            tool_input = tool.get('input')
            category = _classify_tool(name)
            entry = {
                'kind': 'tool',
                'seq': seq,
                'ts': ts,
                'tool': name,
                'label': _tool_base_name(name),
                'category': category,
                'input': tool_input,
                'tool_id': tool_id,
                'status': 'pending',
                'result_text': None,
                'result_seq': None,
                'duration_ms': None,
                # Filled per-category below / at result time.
                'task_id': None,
                'subagent_type': None,
                'description': None,
            }
            if category == 'build':
                counts['builds'] += 1
            elif category == 'subagent':
                counts['subagents'] += 1
                if isinstance(tool_input, dict):
                    st = tool_input.get('subagent_type')
                    desc = tool_input.get('description')
                    entry['subagent_type'] = st if isinstance(st, str) else None
                    entry['description'] = desc if isinstance(desc, str) else None
            timeline.append(entry)
            if tool_id is not None:
                pending[tool_id] = len(timeline) - 1
        elif etype == 'tool_result':
            counts['tool_results'] += 1
            is_error = bool(e.get('is_error'))
            if is_error:
                counts['tool_errors'] += 1
            use_id = e.get('tool_use_id')
            idx = pending.pop(use_id, None) if use_id is not None else None
            if idx is not None:
                entry = timeline[idx]
                entry['status'] = 'error' if is_error else 'ok'
                entry['result_text'] = e.get('text')
                entry['result_seq'] = seq
                if isinstance(ts, (int, float)) and isinstance(entry.get('ts'), (int, float)):
                    entry['duration_ms'] = max(0, round((ts - entry['ts']) * 1000))
                # A successful sub-build carries the created task_id in its
                # result — lift it so the UI can deep-link to the task.
                if entry.get('category') == 'build' and not is_error:
                    entry['task_id'] = _extract_task_id(e.get('text'))
            else:
                # Result with no matching call — keep it visible.
                timeline.append({
                    'kind': 'tool_result_orphan',
                    'seq': seq,
                    'ts': ts,
                    'tool_use_id': use_id,
                    'status': 'error' if is_error else 'ok',
                    'result_text': e.get('text'),
                })
        elif etype == 'error':
            counts['errors'] += 1
            timeline.append({
                'kind': 'error', 'seq': seq, 'ts': ts, 'text': e.get('text'),
            })
        elif etype == 'status':
            timeline.append({
                'kind': 'status', 'seq': seq, 'ts': ts,
                'status': e.get('status'),
            })
        # 'choice' and any unknown types are chat-surface concerns, not activity.

    return {'timeline': timeline, 'counts': counts}


def build_messageable(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure transform of an events.jsonl list into a clean, *sendable* view of a
    turn — the "messageable projection" (issue #306, shared with the CarPlay
    work #301). A raw turn interleaves assistant prose with `tool_call` /
    `tool_result` JSON that is meaningless in a chat/voice channel; this collapses
    all of that tool churn to a COUNT and keeps only the human-readable prose,
    the pending `choice` picker, and any errors.

    Sibling to build_activity(): same seq-sorted single pass, but where
    build_activity produces an operator timeline, this produces what a person on
    the other end of WhatsApp/voice should actually receive. Deterministic and
    side-effect free (trivially unit-testable), and — crucially — it does NOT
    touch the event schema: it's a read-only consumer.

    Returns:
      * text        — assistant/system prose joined on blank lines (user turns
                      are the person's own input, so they're excluded).
      * choice      — the LAST pending {options, question} picker, or None.
      * errors      — list of error strings surfaced during the turn.
      * counts      — {tool_calls, tool_results, tool_errors, messages, errors}.
      * has_prose   — whether any assistant/system prose was produced (lets the
                      caller fall back to a tool-count summary for a turn that
                      only ran tools and said nothing — never send an empty body).
    """
    prose: List[str] = []
    choice: Optional[Dict[str, Any]] = None
    errors: List[str] = []
    counts = {'tool_calls': 0, 'tool_results': 0, 'tool_errors': 0,
              'messages': 0, 'errors': 0}
    for e in sorted(events, key=lambda x: x.get('seq', 0)):
        etype = e.get('type')
        if etype == 'message':
            # The person's own inbound isn't part of what we send back.
            if e.get('role') == 'user':
                continue
            text = (e.get('text') or '').strip()
            if text:
                counts['messages'] += 1
                prose.append(text)
        elif etype == 'tool_call':
            counts['tool_calls'] += 1
        elif etype == 'tool_result':
            counts['tool_results'] += 1
            if e.get('is_error'):
                counts['tool_errors'] += 1
        elif etype == 'error':
            counts['errors'] += 1
            text = (e.get('text') or '').strip()
            if text:
                errors.append(text)
                prose.append(f'⚠️ {text}')
        elif etype == 'choice':
            opts = [o for o in (e.get('options') or []) if isinstance(o, str)]
            if opts:
                choice = {'options': opts, 'question': e.get('question') or ''}
    return {
        'text': '\n\n'.join(prose).strip(),
        'choice': choice,
        'errors': errors,
        'counts': counts,
        'has_prose': bool(prose),
    }


def summarize_tool_activity(counts: Dict[str, Any]) -> str:
    """A one-line, human-readable summary of a turn's tool churn — e.g.
    "ran 3 commands" — for a streamed progress ping or a footer on an otherwise
    tool-only turn. Empty string when nothing ran."""
    n = counts.get('tool_calls', 0)
    if not n:
        return ''
    return f'ran {n} command{"s" if n != 1 else ""}'


def hypervisor_health() -> Dict[str, Any]:
    """Global hypervisor runner health: how many turns are live right now, which
    threads they belong to and whether their subprocess is still alive, plus a
    per-thread last-status + recent-error snapshot. Read-only; safe to call from
    an auth-gated GET. Bounded — only scans thread listing metadata, not full
    transcripts."""
    with _RUNLOCK:
        running_ids = [tid for tid, v in _RUNNING.items() if v]
        proc_alive = {tid: (p.poll() is None)
                      for tid, p in _PROCS.items()}
    threads = []
    try:
        listed = HypervisorSession.list()
    except Exception:
        listed = []
    total_recent_errors = 0
    for summ in listed:
        tid = summ.get('id')
        errs = 0
        try:
            evs = HypervisorSession(tid).read_events()
            errs = sum(1 for e in evs[-100:] if e.get('type') == 'error')
        except Exception:
            errs = 0
        total_recent_errors += errs
        threads.append({
            'id': tid,
            'title': summ.get('title'),
            'status': summ.get('status'),
            'running': tid in running_ids,
            'subprocess_alive': proc_alive.get(tid, False),
            'recent_errors': errs,
        })
    return {
        'running_count': len(running_ids),
        'subprocess_count': sum(1 for a in proc_alive.values() if a),
        'recent_error_count': total_recent_errors,
        'threads': threads,
    }


# ───────────────────────────────────────────────────────────────────────────
# Claude Code JSONL session log — locate + parse into canonical events
#
# Every Claude turn (both the interactive Build-tab tasks AND our headless
# `claude -p` threads) is durably recorded by Claude Code itself, one JSON
# object per line, under ~/.claude/projects/<escaped-cwd>/<session_id>.jsonl.
# That log is a cleaner, complete source than the live pipe capture: it never
# drops a turn to a server restart or a truncated stream, and it carries the
# full assistant text + every tool_use / tool_result.
#
# We normalize it into the SAME canonical event shape the live ClaudeAdapter
# emits (below helpers are shared by both), so the frontend renders it with no
# special-casing. `HypervisorSession.transcript()` prefers this log when the
# thread is idle and falls back to the live events.jsonl capture otherwise.
# ───────────────────────────────────────────────────────────────────────────
# Content-record types in the log that carry no chat content (titles, mode
# switches, file snapshots, queue bookkeeping, …) — skipped by the parser.
_LOG_CONTENT_TYPES = frozenset({'user', 'assistant'})


def _claude_assistant_events(content: Any) -> List[Dict[str, Any]]:
    """Assistant content blocks → canonical `message` / `tool_call` events.
    `thinking` and any other block types are intentionally dropped. Shared by
    the live ClaudeAdapter stream parser and the session-log parser so both
    produce byte-identical event shapes."""
    out: List[Dict[str, Any]] = []
    for b in content or []:
        if not isinstance(b, dict):
            continue
        bt = b.get('type')
        if bt == 'text' and b.get('text', '').strip():
            out.append({'role': 'assistant', 'type': 'message', 'text': b['text']})
        elif bt == 'tool_use':
            out.append({'role': 'assistant', 'type': 'tool_call',
                        'tool_id': b.get('id', ''),
                        'tool': {'name': b.get('name', 'tool'),
                                 'input': b.get('input', {})}})
    return out


def _claude_user_events(content: Any) -> List[Dict[str, Any]]:
    """User content → canonical events. A string is a real user turn; a block
    list is Claude feeding tool results back (each → a `tool_result` event)."""
    if isinstance(content, str):
        text = content.strip()
        return [{'role': 'user', 'type': 'message', 'text': content}] if text else []
    out: List[Dict[str, Any]] = []
    for b in content or []:
        if not isinstance(b, dict):
            continue
        bt = b.get('type')
        if bt == 'tool_result':
            out.append({'role': 'system', 'type': 'tool_result',
                        'tool_use_id': b.get('tool_use_id', ''),
                        'is_error': bool(b.get('is_error')),
                        'text': _stringify(b.get('content'))})
        elif bt == 'text' and b.get('text', '').strip():
            out.append({'role': 'user', 'type': 'message', 'text': b['text']})
    return out


def claude_project_dir(workdir: str) -> str:
    """~/.claude/projects/<escaped-cwd> for a working directory. Claude Code
    slugifies the cwd by replacing every non-alphanumeric character with '-'
    (verified against on-disk dirs, e.g. /home/dev/.worktrees/kc →
    -home-dev--worktrees-kc)."""
    slug = re.sub(r'[^A-Za-z0-9]', '-', workdir or '')
    return os.path.join(WORKSPACE_HOME, '.claude', 'projects', slug)


def locate_claude_session_log(workdir: str,
                              session_id: Optional[str] = None) -> Optional[str]:
    """Path to a Claude Code JSONL session log, or None if there isn't one.

    Prefers the exact <session_id>.jsonl (deterministic — we know a thread's
    Claude session id). Absent an id, falls back to the most-recently-modified
    .jsonl in the project dir (the last session Claude opened for that cwd)."""
    proj = claude_project_dir(workdir)
    if session_id:
        p = os.path.join(proj, f'{session_id}.jsonl')
        return p if os.path.isfile(p) else None
    try:
        logs = [os.path.join(proj, n) for n in os.listdir(proj)
                if n.endswith('.jsonl')]
    except OSError:
        return None
    if not logs:
        return None
    return max(logs, key=lambda p: os.path.getmtime(p))


def parse_claude_session_log(path: str) -> List[Dict[str, Any]]:
    """Parse a Claude Code JSONL session log into an ordered list of canonical
    partial events (the same schema every adapter emits — role/type/text/tool/
    tool_use_id/…). ```choice fences in assistant prose are expanded into
    `choice` events, exactly as the live append path does, so quick-reply
    pickers still render. Non-conversational record types, sub-agent
    (`isSidechain`) lines, and synthetic (`isMeta`) lines are skipped. A
    malformed line is tolerated, never fatal — a partial log still renders."""
    out: List[Dict[str, Any]] = []
    try:
        f = open(path)
    except OSError:
        return out
    with f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(o, dict):
                continue
            if o.get('isSidechain') or o.get('isMeta'):
                continue
            t = o.get('type')
            if t not in _LOG_CONTENT_TYPES:
                continue
            content = (o.get('message') or {}).get('content')
            partials = (_claude_assistant_events(content) if t == 'assistant'
                        else _claude_user_events(content))
            for p in partials:
                out.extend(_expand_choices(p))
    return out


# ───────────────────────────────────────────────────────────────────────────
# HypervisorSession — one chat thread backed by a runner + events.jsonl
# ───────────────────────────────────────────────────────────────────────────

# In-process registry of live runner threads, keyed by thread_id, so status
# reflects a running turn even before its events land.
_RUNNING: Dict[str, bool] = {}
# Live subprocess handle for the turn currently running in each thread, so a
# user-issued stop can terminate it. Registered once Popen succeeds and cleared
# in _run_turn's finally. Guarded by _RUNLOCK.
_PROCS: Dict[str, subprocess.Popen] = {}
# Thread ids the user asked to stop; lets _run_turn record a clean "stopped"
# marker (instead of a spurious error) and skip the adapter's finalize.
_STOPPING: set = set()
# Monotonic per-thread turn counter, bumped as each turn is dispatched. Cross-
# turn watchers are stamped with the value current at arm time so a stop can
# disarm the turn it is actually stopping and leave older watchers alone
# (#669). Process-local and never persisted: after a restart the counter
# restarts at 0, so pre-restart watchers no longer match a live turn and a
# stop leaves them running — the safe direction to fail.
_TURN_SEQ: Dict[str, int] = {}
_RUNLOCK = threading.Lock()


def _turn_seq(thread_id: str) -> int:
    """The turn number currently running on a thread (0 if none has run)."""
    with _RUNLOCK:
        return _TURN_SEQ.get(thread_id, 0)


# Watchers a stop disarmed, handed from stop() to the runner's finally so the
# notice rides the same "⏹ Stopped by user." marker instead of racing it.
_STOPPED_WATCHERS: Dict[str, List[Dict[str, Any]]] = {}

# Turns a stop halted (#838). A Board approval the agent prepared in one of
# them must not arm its completion watcher when it is approved later; one from
# any other turn still does. Process-local like _TURN_SEQ, and deliberately not
# in thread.json: the runner rewrites that file without a lock, so a stop that
# wrote it could put back a stale status, and every write there reorders the
# chat list unless it passes touch=False.
_STOPPED_TURNS: Dict[str, Set[int]] = {}


def _product_contribution(meta: Any) -> Optional[Dict[str, Any]]:
    """What one thread.json adds to HypervisorSession.product_totals, kept
    per file version by _PRODUCT_FILES so unchanged threads are not re-parsed
    on every /metrics poll. Read-only once built: the cache shares it."""
    if not isinstance(meta, dict):
        return None
    prod = meta.get('product') or {}
    # Read-only migration: a pre-#574 thread.json is interpreted as v1 here
    # without being rewritten (the next turn persists v2).
    tok = tu.migrate(prod.get('tokens'))
    return {
        'deleted': meta.get('deleted_at') is not None,
        'instrumented': tu.is_thread_instrumented(meta.get('assistant')),
        'tokens': tok if tu.classes_total(tok) else None,
        'skills': tuple((name, int(count or 0))
                        for name, count in (prod.get('skills') or {}).items()),
    }


_PRODUCT_FILES = poll_cache.ParsedFileCache(_product_contribution)


def _thread_gauge(meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The context/cache gauge (#946) for a thread's latest measured turn, or
    None. Pure read of the turn records `_run_turn` keeps in `product`; never
    raises, so a malformed record can't break the thread summary."""
    try:
        prod = meta.get('product') if isinstance(meta.get('product'), dict) else {}
        return cg.gauge(prod.get('last_turn'), prod.get('prev_turn'), unit='turn')
    except Exception:
        return None


def _disarmed_note(watchers: List[Dict[str, Any]]) -> str:
    """The tail naming watchers a stop disarmed (#669).

    A silent disarm is unrecoverable for both sides: the agent was told to end
    its turn and wait for a notification that will now never arrive, and the
    user has no way to know the "tell me when X" they set up is gone. Naming
    them makes the loss a decision rather than a mystery.
    """
    labels = []
    for w in watchers:
        label = (w.get('note') or '').strip() or \
            f"{w.get('kind') or 'watcher'} {w.get('target') or ''}".strip()
        labels.append(label[:80])
    if not labels:
        return ''
    n = len(labels)
    return ('\nAlso disarmed %d cross-turn watcher%s set up by this turn: %s'
            % (n, '' if n == 1 else 's', '; '.join(labels)))


# ───────────────────────────────────────────────────────────────────────────
# Turn-complete observers (issue #306 — Conversation Gateway)
#
# A turn ends in exactly ONE place: _run_turn's `finally` block, which flips
# meta status back to 'idle'. That single transition is the hook every outbound
# channel (WhatsApp today, voice/SMS later) needs to deliver a finished turn.
# The gateway registers ONE observer here; the runner is otherwise unchanged —
# the finally block just fans out the thread_id to whoever registered. Observers
# run synchronously on the runner thread AFTER status is persisted, are wrapped
# so a raised exception can never perturb the turn, and must return promptly
# (spin up their own thread for slow work). Registration is idempotent.
# ───────────────────────────────────────────────────────────────────────────
_TURN_OBSERVERS: List[Callable[[str], None]] = []
_OBSERVER_LOCK = threading.Lock()


def register_turn_observer(cb: Callable[[str], None]) -> None:
    """Register a callable invoked with a thread_id whenever that thread's turn
    transitions status → idle. Idempotent (the same callable registers once)."""
    with _OBSERVER_LOCK:
        if cb not in _TURN_OBSERVERS:
            _TURN_OBSERVERS.append(cb)


def unregister_turn_observer(cb: Callable[[str], None]) -> None:
    with _OBSERVER_LOCK:
        try:
            _TURN_OBSERVERS.remove(cb)
        except ValueError:
            pass


def _notify_turn_complete(thread_id: str) -> None:
    """Fan the status→idle transition out to every registered observer. Never
    raises — a misbehaving observer must not break the runner's finally."""
    with _OBSERVER_LOCK:
        observers = list(_TURN_OBSERVERS)
    for cb in observers:
        try:
            cb(thread_id)
        except Exception as e:  # never perturb the runner
            _log(f'turn observer error: {type(e).__name__}: {e}')


# Product metrics (#363): a leading `/name` is the composer's convention for
# invoking a skill / custom slash command (the `/` picker lists exactly these).
# The `(?=\s|$)` boundary keeps a bare filesystem path like `/home/dev/x` from
# being mistaken for a command.
_SLASH_CMD_RE = re.compile(r'^/([a-z0-9][a-z0-9-]*)(?=\s|$)')


def _slash_command_name(text: str) -> Optional[str]:
    """The skill/slash-command name a user turn invokes, or None."""
    m = _SLASH_CMD_RE.match((text or '').strip())
    return m.group(1) if m else None


class HypervisorSession:
    def __init__(self, thread_id: str):
        self.id = thread_id
        self.dir = os.path.join(HYPERVISOR_DIR, thread_id)
        self.meta_path = os.path.join(self.dir, 'thread.json')
        self.events_path = os.path.join(self.dir, 'events.jsonl')
        # Bounded capture of the CLI subprocess's stderr + per-turn runner
        # diagnostics, so a stalled/failed turn is debuggable from the UI
        # without attaching to stderr. Serialized by _runner_log_lock because
        # the stderr-drain thread and the runner thread both write to it.
        self.runner_log_path = os.path.join(self.dir, 'runner.log')
        self._runner_log_lock = threading.Lock()

    # ── lifecycle ──────────────────────────────────────────────────────────
    @classmethod
    def create(cls, assistant: str, workdir: str, cli_cmd: str,
               preamble: str = '', title: str = '',
               model: str = '', persona: str = '',
               project_id: str = '', effort: str = '') -> 'HypervisorSession':
        os.makedirs(HYPERVISOR_DIR, exist_ok=True)
        thread_id = f'{int(time.time())}-{uuid.uuid4().hex[:8]}'
        self = cls(thread_id)
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        adapter = _adapter_for(assistant)
        meta = {
            'id': thread_id,
            'title': (title or 'New chat')[:80],
            'assistant': assistant,
            'adapter_kind': adapter.kind,
            'workdir': workdir,
            'status': 'idle',
            'created_at': _now(),
            'updated_at': _now(),
            # Optional persona binding (AI CTO, #465). Absent/'' → a plain
            # Hypervisor thread, behaving exactly as before. 'cto' threads carry
            # a project_id whose brief was baked into the preamble at creation
            # and whose id rides KC_PROJECT_ID on every turn.
            'persona': persona or '',
            'project_id': project_id or '',
            # adapter ctx — carries per-thread state (session ids, preamble,
            # and the selected model when the adapter honours one — #308).
            'adapter': {
                'assistant': assistant,
                'workdir': workdir,
                'cli_cmd': cli_cmd,
                'preamble': preamble,
                'model': model or '',
                # Per-thread reasoning effort (#362), canonical level. Read fresh
                # each turn by the adapter and mapped to its CLI's native knob.
                'effort': effort or '',
            },
        }
        self._write_meta(meta)
        open(self.events_path, 'a').close()
        return self

    @classmethod
    def get(cls, thread_id: str) -> Optional['HypervisorSession']:
        self = cls(thread_id)
        if not os.path.isfile(self.meta_path):
            return None
        return self

    @classmethod
    def list(cls, include_deleted: bool = False,
             only_deleted: bool = False) -> List[Dict[str, Any]]:
        """List threads, newest first.

        Soft-deleted threads (meta carrying ``deleted_at``) are hidden by
        default. ``only_deleted`` returns just the tombstones (the "Recently
        deleted" view); ``include_deleted`` returns both.
        """
        if not os.path.isdir(HYPERVISOR_DIR):
            return []
        out = []
        # One _RUNLOCK acquisition for the whole listing (it used to be one
        # per thread, via status(), which queued the chat list behind every
        # other scan holding that lock).
        running = cls.live_turn_ids()
        for tid in os.listdir(HYPERVISOR_DIR):
            s = cls(tid)
            m = s.read_meta()
            if not m:
                continue
            is_deleted = m.get('deleted_at') is not None
            if only_deleted and not is_deleted:
                continue
            if is_deleted and not (include_deleted or only_deleted):
                continue
            out.append(s.summary(m, running=tid in running))
        # Tombstones sort by when they were deleted; live threads by activity.
        key = 'deleted_at' if only_deleted else 'updated_at'
        out.sort(key=lambda t: t.get(key) or 0, reverse=True)
        return out

    @classmethod
    def product_totals(cls) -> Dict[str, Any]:
        """Aggregate per-thread product metrics (#363) across live (non-deleted)
        threads: chat counts, token usage, and skill invocations. Reads only the
        small thread.json metas — never the big events.jsonl — so it stays cheap
        enough for every /metrics poll. Memory recalls live in the memory store,
        not threads, and are joined in by the caller.

        chats.active counts threads with a turn ACTUALLY running now (the live
        _RUNNING registry, via is_turn_live), not meta['status'] which can stick
        at 'running' after a crash. tokens.per_session_avg divides by the number
        of threads that reported any usage, so adapters that report none don't
        dilute the average.

        Token shape (#574): `total` / `input` / `output` / `per_session_avg` keep
        their pre-#574 meanings exactly — `input` is still every input-side token
        combined — so nothing downstream shifts under its readers. The
        class-separated figures Phase 2 needs live in `tokens.threads` (the four
        priceable classes apart, plus the un-splittable v1 residue and a
        per-model breakdown), and `tokens.coverage` says how many threads are
        measurable at all, so a 0 from an uninstrumented assistant is never
        mistaken for a measured zero."""
        total = active = 0
        token_sessions = 0
        measured = not_instrumented = 0
        agg = tu.empty_usage(source=tu.SOURCE_STREAM)
        skills: Dict[str, int] = {}
        if os.path.isdir(HYPERVISOR_DIR):
            # One look at the live registry for the whole scan, not one
            # _RUNLOCK acquisition per thread: with hundreds of threads and
            # several pollers that lock was the queue every request sat in.
            running = cls.live_turn_ids()
            paths = []
            for tid in os.listdir(HYPERVISOR_DIR):
                path = os.path.join(HYPERVISOR_DIR, tid, 'thread.json')
                paths.append(path)
                # Parsed once per file version (see _product_contribution).
                c = _PRODUCT_FILES.get(path)
                if c is None or c['deleted']:
                    continue
                total += 1
                if tid in running:
                    active += 1
                if c['instrumented']:
                    measured += 1
                else:
                    not_instrumented += 1
                if c['tokens'] is not None:
                    tu.add_usage(agg, c['tokens'])
                    token_sessions += 1
                for name, count in c['skills']:
                    skills[name] = skills.get(name, 0) + count
            _PRODUCT_FILES.retain(paths)
        threads = tu.public_block(agg, sessions=token_sessions)
        tok_total = threads['total']
        # Pre-#574 meanings, preserved: `input` is fresh + cache read + cache
        # write + the un-splittable v1 residue, i.e. all input-side tokens.
        tok_input = tok_total - threads['output']
        per_session_avg = int(round(tok_total / token_sessions)) if token_sessions else 0
        return {
            'chats': {'total': total, 'active': active},
            'tokens': {'total': tok_total, 'input': tok_input,
                       'output': threads['output'],
                       'per_session_avg': per_session_avg,
                       'schema': tu.SCHEMA_VERSION,
                       'threads': threads,
                       'coverage': tu.coverage_summary(
                           measured=measured,
                           not_instrumented=not_instrumented)},
            'skills': {'invocations_by_name': skills},
        }

    def delete(self) -> None:
        """Soft-delete: stamp ``deleted_at`` so the thread drops out of the
        default listing but its files (thread.json + events.jsonl) survive for
        `revive()`. A separate `purge_deleted()` hard-removes old tombstones so
        the PVC doesn't grow unbounded. Mirrors MemoryManager.soft_delete."""
        m = self.read_meta()
        if m is None:
            return
        m['deleted_at'] = int(_now())
        # Preserve the thread's original activity ordering across a
        # delete→restore round-trip: don't let _write_meta bump updated_at.
        self._write_meta(m, touch=False)
        # A deleted thread must not keep polling or inject notifications
        # (#402) — ALL of them, not just one turn's (#669).
        WATCHERS.cancel_thread(self.id)
        with _RUNLOCK:
            _TURN_SEQ.pop(self.id, None)
            _STOPPED_WATCHERS.pop(self.id, None)
            _STOPPED_TURNS.pop(self.id, None)

    def revive(self) -> bool:
        """Clear ``deleted_at`` so a soft-deleted thread reappears in the
        default listing. Returns False if the thread is missing or wasn't
        deleted. Leaves ``updated_at`` untouched so restore preserves order."""
        m = self.read_meta()
        if m is None or m.get('deleted_at') is None:
            return False
        m.pop('deleted_at', None)
        self._write_meta(m, touch=False)
        return True

    def hard_delete(self) -> None:
        """Irreversibly remove the thread directory. Used by `purge_deleted`
        for old tombstones — the pre-soft-delete behaviour."""
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    @classmethod
    def purge_deleted(cls, older_than_days: Optional[float] = None) -> Dict[str, Any]:
        """Hard-delete soft-deleted threads to bound disk use.

        Without this, `delete()` tombstones dirs forever. Removes every thread
        whose ``deleted_at`` is set and (if given) older than the cutoff.
        Idempotent — a call with nothing to purge is a cheap no-op. Mirrors
        MemoryManager.purge_deleted (server.py). Returns a count."""
        if not os.path.isdir(HYPERVISOR_DIR):
            return {'purged': 0}
        cutoff = None
        if older_than_days is not None:
            cutoff = _now() - float(older_than_days) * 86400.0
        purged = 0
        for tid in list(os.listdir(HYPERVISOR_DIR)):
            s = cls.get(tid)
            if not s:
                continue
            m = s.read_meta()
            if not m:
                continue
            deleted_at = m.get('deleted_at')
            if deleted_at is None:
                continue
            if cutoff is not None and float(deleted_at) >= cutoff:
                continue
            s.hard_delete()
            purged += 1
        return {'purged': purged}

    # ── meta ───────────────────────────────────────────────────────────────
    def read_meta(self) -> Optional[Dict[str, Any]]:
        try:
            with open(self.meta_path) as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return None

    def _write_meta(self, meta: Dict[str, Any], touch: bool = True) -> None:
        # `touch=False` persists a metadata change (soft-delete/revive) without
        # bumping updated_at, so a delete→restore round-trip keeps the thread's
        # place in the activity-sorted list.
        if touch:
            meta['updated_at'] = _now()
        tmp = self.meta_path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(meta, f, indent=2)
        os.replace(tmp, self.meta_path)

    def current_turn(self) -> int:
        """This thread's turn number; `0` if none has run in this process."""
        return _turn_seq(self.id)

    def turn_was_stopped(self, turn: Optional[int]) -> bool:
        """Whether a stop halted `turn`. None is work no agent turn owns."""
        with _RUNLOCK:
            return turn in _STOPPED_TURNS.get(self.id, ())

    def status(self) -> str:
        with _RUNLOCK:
            if _RUNNING.get(self.id):
                return 'running'
        m = self.read_meta() or {}
        return m.get('status', 'idle')

    @staticmethod
    def live_turn_ids() -> Set[str]:
        """Every thread with a turn running right now — the same signal as
        is_turn_live, read under ONE _RUNLOCK acquisition, for scans that would
        otherwise take the lock once per thread."""
        with _RUNLOCK:
            return {tid for tid, v in _RUNNING.items() if v}

    @staticmethod
    def is_turn_live(thread_id: str) -> bool:
        """True only when a turn is ACTUALLY running right now, per the live
        in-process _RUNNING registry — never trusts meta['status'], which can
        get stuck at 'running' forever after a crash mid-turn (#462), because
        nothing reconciles it outside of server startup. Mirrors the same
        signal WatcherManager._default_deliver already relies on, for the
        identical reason (see its docstring below). Consumers that must not
        be pinned indefinitely by a stale thread.json — e.g. the Walkie-Talkie
        preview's busy flag (#474) — should call this instead of status()."""
        with _RUNLOCK:
            return bool(_RUNNING.get(thread_id))

    def set_title(self, title: str) -> Optional[Dict[str, Any]]:
        """Rename the chat. Marks the title as user-set (`title_custom`) so the
        first-message auto-title in send() never clobbers a manual rename.
        Returns the updated summary, or None if the thread is gone."""
        meta = self.read_meta()
        if meta is None:
            return None
        meta['title'] = (title or '').strip()[:80] or 'New chat'
        meta['title_custom'] = True
        self._write_meta(meta)
        return self.summary(meta)

    def set_model(self, model: str) -> Optional[Dict[str, Any]]:
        """Switch the thread's model (#308). Stored in the adapter ctx so the
        next turn's build() reads it; takes effect from the next turn on (a
        running turn already spawned keeps its model). Returns the updated
        summary, or None if the thread is gone. Left untouched (updated_at not
        bumped) so a mid-session model tweak doesn't reorder the chat list."""
        meta = self.read_meta()
        if meta is None:
            return None
        ctx = meta.setdefault('adapter', {})
        ctx['model'] = (model or '').strip()
        self._write_meta(meta, touch=False)
        return self.summary(meta)

    def set_effort(self, effort: str) -> Optional[Dict[str, Any]]:
        """Switch the thread's reasoning effort (#362), twin of set_model. Stored
        in the adapter ctx so the next turn's build() reads it; a running turn
        already spawned keeps its effort. Left untouched (updated_at not bumped)
        so a mid-session effort tweak doesn't reorder the chat list. Returns the
        updated summary, or None if the thread is gone."""
        meta = self.read_meta()
        if meta is None:
            return None
        ctx = meta.setdefault('adapter', {})
        ctx['effort'] = (effort or '').strip()
        self._write_meta(meta, touch=False)
        return self.summary(meta)

    def set_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        """(Re)bind the thread to a project, or clear the binding with '' (#358).

        Stored on the thread meta, which _run_turn re-reads every turn, so the
        next turn exports the new KC_PROJECT_ID — and with it the project's
        memory namespace scope (#359). Like set_model/set_effort this leaves
        updated_at alone so re-filing a chat doesn't reorder the chat list.
        Returns the updated summary, or None if the thread is gone."""
        meta = self.read_meta()
        if meta is None:
            return None
        meta['project_id'] = (project_id or '').strip()
        self._write_meta(meta, touch=False)
        return self.summary(meta)

    def set_board(self, board_id: str, item_id: str = '') -> Optional[Dict[str, Any]]:
        """(Re)bind the thread to one item on an external board (#588/#589).

        Same mechanism and same reasoning as set_project: stored on the thread
        meta, which _run_turn re-reads each turn, so the next turn exports
        KC_BOARD_ID / KC_BOARD_ITEM_ID. touch=False so binding an item doesn't
        reorder the chat list. Returns the updated summary, or None if the
        thread is gone."""
        meta = self.read_meta()
        if meta is None:
            return None
        meta['board_id'] = (board_id or '').strip()
        meta['board_item_id'] = (str(item_id) or '').strip()
        self._write_meta(meta, touch=False)
        return self.summary(meta)

    def summary(self, meta: Optional[Dict[str, Any]] = None,
                running: Optional[bool] = None) -> Dict[str, Any]:
        """The thread's list/API view. `running` is the caller's own read of
        the live registry (HypervisorSession.list passes one snapshot for the
        whole listing); together with `meta` it spares status() a second
        thread.json read and a _RUNLOCK acquisition per thread."""
        m = meta or self.read_meta() or {}
        if running is None:
            status = self.status()
        else:
            status = 'running' if running else m.get('status', 'idle')
        return {
            'id': self.id,
            'title': m.get('title', 'New chat'),
            'assistant': m.get('assistant'),
            # The per-thread model when the adapter honours one ('' otherwise),
            # so the switcher reflects a reopened thread's choice (#308).
            'model': (m.get('adapter') or {}).get('model') or '',
            # Per-thread reasoning effort (#362), canonical level ('' when the
            # assistant has no knob) — so a reopened thread reflects its choice.
            'effort': (m.get('adapter') or {}).get('effort') or '',
            'status': status,
            'created_at': m.get('created_at'),
            'updated_at': m.get('updated_at'),
            # Persona binding (#465) — '' for a plain Hypervisor thread, 'cto'
            # for an AI-CTO thread. Surfaced so the thread list can filter CTO
            # vs. Chat and badge them. project_id is set on any thread bound to
            # a project — CTO threads bind at creation, plain chats can be filed
            # into one at any time (#358) — and '' when unbound.
            'persona': m.get('persona') or '',
            'project_id': m.get('project_id') or '',
            # The folder the thread was created in (#637) — fixed for the
            # thread's lifetime. Surfaced so the sidebar can show it and the
            # Folder picker can reflect the open thread instead of silently
            # showing the new-chat default.
            'workdir': m.get('workdir') or '',
            # Board binding (#588/#589) — '' unless this thread is working one
            # item on an external board, which is what lets /board render a
            # per-item chat without a second thread store.
            'board_id': m.get('board_id') or '',
            'board_item_id': m.get('board_item_id') or '',
            # Present (unix seconds) only on soft-deleted threads — lets the UI
            # render/sort the "Recently deleted" section.
            'deleted_at': m.get('deleted_at'),
            # Context-window + prompt-cache gauge for the latest turn (#946),
            # derived from the turn records the runner keeps; None until a
            # measured turn has finished.
            'context_gauge': _thread_gauge(m),
        }

    # ── events ─────────────────────────────────────────────────────────────
    def read_events(self, since_seq: int = 0) -> List[Dict[str, Any]]:
        out = []
        try:
            with open(self.events_path) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if e.get('seq', 0) > since_seq:
                        out.append(annotate_auth_error(e))
        except OSError:
            pass
        return out

    def transcript(self, since_seq: int = 0) -> Dict[str, Any]:
        """The thread's render-ready transcript + its `source`.

        Prefers Claude Code's own JSONL **session log** (canonical, complete,
        restart-proof) for an idle Claude thread, re-stamped with contiguous
        seq/ts so the frontend's cursor still works. Falls back to the live
        `events.jsonl` **capture** (the successor to tmux pane scraping) while a
        turn is streaming, for a non-Claude adapter, or whenever the log can't
        be located/parsed — so a transcript always renders.

        Hypervisor-only system notices (turn errors, "⏹ Stopped by user")
        can't appear in Claude's log, so any trailing ones from the capture are
        carried over onto the log-sourced transcript."""
        capture = self.read_events()
        log_events = self._session_log_events()
        if log_events is None:
            return {'events': [e for e in capture if e.get('seq', 0) > since_seq],
                    'source': 'capture'}
        stamped = self._stamp(log_events + self._trailing_notices(capture))
        return {'events': [e for e in stamped if e.get('seq', 0) > since_seq],
                'source': 'session_log'}

    @staticmethod
    def _trailing_notices(capture: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The hypervisor-synthetic notices (errors / stop markers) at the very
        END of the capture — the ones the log has no record of and that belong
        to the latest turn. tool_results ARE in the log, so only plain system
        messages + errors qualify.

        Only the trailing contiguous run counts. Taking EVERY system notice in
        the capture re-appended a long-past "⏹ Stopped by user." to the tail of
        every later transcript, so one genuine stop made every healthy turn
        after it look aborted (#532). A notice from an earlier turn was already
        shown at the time and has no correct position in the log's ordering, so
        it is dropped rather than replayed at the end."""
        out: List[Dict[str, Any]] = []
        for e in reversed(capture):
            if e.get('role') != 'system' or e.get('type') not in ('error', 'message'):
                break
            out.append(dict(e))
        out.reverse()
        return out

    def _session_log_events(self) -> Optional[List[Dict[str, Any]]]:
        """Parsed Claude session-log events for this thread, or None when the
        log shouldn't/can't be used (non-Claude, still streaming, no id, or the
        file is missing/empty). None means 'fall back to the live capture'."""
        meta = self.read_meta() or {}
        if meta.get('adapter_kind') != 'claude':
            return None
        # A live turn is still being written; the capture streams it best.
        if self.status() == 'running':
            return None
        ctx = meta.get('adapter', {}) or {}
        sid = ctx.get('claude_session_id')
        if not sid:
            return None
        path = locate_claude_session_log(ctx.get('workdir') or WORKSPACE_HOME, sid)
        if not path:
            return None
        events = parse_claude_session_log(path)
        return events or None

    @staticmethod
    def _stamp(partials: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Assign contiguous seq (1..N) + a ts to partial events for delivery.
        The log has no seq of its own; the frontend re-fetches the full
        transcript each poll (since=0), so simple positional numbering is
        correct and stable."""
        out = []
        for i, p in enumerate(partials, start=1):
            e = dict(p)
            e['seq'] = i
            e.setdefault('ts', _now())
            out.append(e)
        return out

    def _next_seq(self) -> int:
        last = 0
        try:
            with open(self.events_path) as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            last = max(last, json.loads(line).get('seq', 0))
                        except json.JSONDecodeError:
                            pass
        except OSError:
            pass
        return last + 1

    _append_lock = threading.Lock()

    def _append(self, partials: List[Dict[str, Any]]) -> None:
        if not partials:
            return
        # Expand any ```choice fence in an assistant message into a prose
        # message + a canonical choice event (harness-agnostic — every adapter's
        # output funnels through here).
        expanded: List[Dict[str, Any]] = []
        for p in partials:
            expanded.extend(_expand_choices(p))
        if not expanded:
            return
        with self._append_lock:
            seq = self._next_seq()
            with open(self.events_path, 'a') as f:
                for p in expanded:
                    e = dict(p)
                    e['seq'] = seq
                    e['ts'] = _now()
                    f.write(json.dumps(e, ensure_ascii=False) + '\n')
                    seq += 1

    # ── turns ──────────────────────────────────────────────────────────────
    def send(self, text: str) -> None:
        """Record a user turn and spawn the runner for the assistant's reply."""
        text = (text or '').strip()
        if not text:
            return
        meta = self.read_meta()
        if not meta:
            return
        first = not self._has_assistant_turn()
        # Title from the first user message — unless the user already renamed
        # the chat by hand (title_custom), in which case leave it alone.
        if (first and not meta.get('title_custom')
                and meta.get('title', 'New chat') in ('New chat', '')):
            meta['title'] = text[:80]
        self._append([{'role': 'user', 'type': 'message', 'text': text}])
        # Product metrics (#363): count a slash-command turn as a skill
        # invocation, keyed by name, in the thread's own metadata (folded into
        # the write below — no extra I/O). Aggregated across threads by
        # product_totals().
        skill = _slash_command_name(text)
        if skill:
            skills = meta.setdefault('product', {}).setdefault('skills', {})
            skills[skill] = int(skills.get(skill, 0)) + 1
        meta['status'] = 'running'
        self._write_meta(meta)
        with _RUNLOCK:
            _RUNNING[self.id] = True
            _TURN_SEQ[self.id] = _TURN_SEQ.get(self.id, 0) + 1
        threading.Thread(target=self._run_turn, args=(text, first, meta),
                         daemon=True).start()

    def stop(self) -> bool:
        """Terminate the turn currently running in this thread, if any.

        Returns True if a *live* turn was found and signalled, False if the
        thread was already idle or its CLI had already exited on its own (both
        safe no-ops). Sends SIGTERM to the CLI's process group, escalating to
        SIGKILL after a short grace period; the runner thread's finally clause
        records the "stopped" marker and resets status to idle.

        Only a stop that actually terminates live work marks the thread in
        _STOPPING — a stop landing in the sliver between the CLI exiting and
        the runner's finally clearing the registry would otherwise stamp a
        naturally-completed turn as "⏹ Stopped by user." (#532).
        """
        # Stopping disarms the cross-turn watchers THIS turn armed (#402,
        # narrowed by #669): the user is halting this work, so its pending
        # "tell me when X" polls must not fire later. Watchers from EARLIER
        # turns are left alone — a stop means "stop this turn", not "forget
        # every long-running thing I asked you to keep an eye on". Still runs
        # ahead of the early returns below, so an idle stop disarms the last
        # turn's watchers exactly as #402 intended; only the announcement
        # needs a live turn to ride on.
        with _RUNLOCK:
            seq = _TURN_SEQ.get(self.id, 0)
            _STOPPED_TURNS.setdefault(self.id, set()).add(seq)
        disarmed = WATCHERS.cancel_thread(self.id, turn_seq=seq)
        with _RUNLOCK:
            proc = _PROCS.get(self.id)
            running = bool(_RUNNING.get(self.id))
            if not running and proc is None:
                return False
            # The CLI already exited by itself: the turn is finishing normally
            # and its output is a real answer. Nothing left to kill — don't
            # flag it as user-stopped. poll() is non-blocking and Popen caches
            # the returncode, so the runner's own wait()/communicate() is
            # unaffected.
            if proc is not None and proc.poll() is not None:
                return False
            _STOPPING.add(self.id)
            # Only once we know a real turn is being stopped — the early
            # returns above must not leave a stash for a later turn's marker.
            if disarmed:
                _STOPPED_WATCHERS[self.id] = disarmed
        if proc is None:
            # Turn is registered but its Popen hasn't been created yet (tiny
            # window in _run_turn); the stop flag above makes the runner skip
            # finalize once it lands.
            return True
        self._signal_group(proc, signal.SIGTERM)
        # Give it a moment to exit on SIGTERM, then force-kill. Bounded so the
        # request handler never hangs.
        for _ in range(30):  # ~3s total
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is None:
            self._signal_group(proc, signal.SIGKILL)
        return True

    @staticmethod
    def _signal_group(proc: subprocess.Popen, sig: int) -> None:
        try:
            os.killpg(os.getpgid(proc.pid), sig)
        except (ProcessLookupError, PermissionError, OSError):
            # Group gone or unavailable — fall back to the direct child.
            try:
                proc.send_signal(sig)
            except (ProcessLookupError, OSError):
                pass

    def _stop_requested(self) -> bool:
        with _RUNLOCK:
            return self.id in _STOPPING

    def _has_assistant_turn(self) -> bool:
        for e in self.read_events():
            if e.get('role') == 'assistant':
                return True
        return False

    # ── runner diagnostics (bounded runner.log) ─────────────────────────────
    def append_runner_log(self, text: str) -> None:
        """Append `text` to the bounded runner.log, keeping only the tail once
        it grows past RUNNER_LOG_MAX_BYTES. Never raises — best-effort logging
        must not perturb a turn."""
        if not text:
            return
        line = text if text.endswith('\n') else text + '\n'
        try:
            with self._runner_log_lock:
                with open(self.runner_log_path, 'a', encoding='utf-8',
                          errors='replace') as f:
                    f.write(line)
                self._cap_runner_log_locked()
        except OSError:
            pass

    def _cap_runner_log_locked(self) -> None:
        """Trim runner.log back to the last RUNNER_LOG_MAX_BYTES when it grows
        past 1.5x the cap. The 1.5x hysteresis is important: the streaming path
        can drive one append per stderr line, and trimming on every append once
        over the cap would make each append O(n) (an O(n^2) chatty turn). We
        instead let it overshoot by 50%, then rewrite once — O(1) amortized.
        Drops the now-partial leading line and prepends a truncation marker so
        the retained tail stays line-valid and honest. Caller must hold
        _runner_log_lock. File size stays bounded at ~1.5x the cap."""
        try:
            if os.path.getsize(self.runner_log_path) <= int(RUNNER_LOG_MAX_BYTES * 1.5):
                return
            with open(self.runner_log_path, 'rb') as f:
                f.seek(-RUNNER_LOG_MAX_BYTES, os.SEEK_END)
                tail = f.read()
        except OSError:
            return
        nl = tail.find(b'\n')
        if nl != -1:
            tail = tail[nl + 1:]
        marker = b'[runner.log truncated - older lines dropped]\n'
        try:
            with open(self.runner_log_path, 'wb') as f:
                f.write(marker + tail)
        except OSError:
            pass

    def read_runner_log(self, tail_bytes: int = 16384) -> str:
        """Return the last `tail_bytes` bytes of runner.log as text (empty if
        absent). Trims a partial leading line so the result starts on a line
        boundary — used by the activity endpoint's raw-log tail."""
        try:
            size = os.path.getsize(self.runner_log_path)
            with open(self.runner_log_path, 'rb') as f:
                if size > tail_bytes:
                    f.seek(-tail_bytes, os.SEEK_END)
                data = f.read()
        except OSError:
            return ''
        if size > tail_bytes:
            nl = data.find(b'\n')
            if nl != -1:
                data = data[nl + 1:]
        return data.decode('utf-8', errors='replace')

    def _drain_stderr(self, proc: subprocess.Popen, auth_failed=None, provider_unavailable=None) -> None:
        """Continuously drain the CLI subprocess's stderr into runner.log.

        REQUIRED for the streaming path: the caller consumes proc.stdout in a
        loop and never reads stderr, so a chatty CLI that writes past the
        stderr pipe buffer (~64 KB) would block on write while we wait on
        stdout that never comes — a real deadlock that surfaced as a 'hung
        chat'. Draining stderr here removes that, and persists the diagnostics
        the UI needs to explain a failed/stalled turn."""
        try:
            for line in proc.stderr:
                self.append_runner_log(line.rstrip('\n'))
                if auth_failed is not None and is_auth_failure(line):
                    auth_failed.set()
                if provider_unavailable is not None and re.search(
                        r"Provider '[^']+' is unavailable; using 'local' instead", line):
                    provider_unavailable.set()
        except (OSError, ValueError):
            pass

    def _run_turn(self, text: str, first: bool, meta: Dict[str, Any]) -> None:
        adapter = _adapter_for(meta.get('assistant', ''))
        ctx = meta.get('adapter', {})
        try:
            spec = adapter.build(ctx, text, first)
            # Force HOME=/home/dev on every spawned CLI so it finds its config /
            # credentials regardless of the server process's own $HOME.
            env = dict(spec.get('env') or os.environ)
            # Overlay any user-set provider keys (store wins over pod env). For
            # Claude this only re-adds ANTHROPIC_API_KEY if the user explicitly
            # set one — the adapter's default env drops it so oauth is used.
            env.update(_provider_key_overlay())
            env['HOME'] = WORKSPACE_HOME
            # The thread id rides the CLI's env (inherited by its stdio MCP
            # servers), so the dashboard MCP's `watch` tool can arm a cross-turn
            # watcher on THIS thread without any explicit id plumbing (#402).
            env['KC_HYPERVISOR_THREAD_ID'] = self.id
            # A caller-supplied thread ID is not an authenticated runner association.
            import approval_auth
            env['KC_RUNNER_CONTEXT'] = approval_auth.issue_context(self.id)
            # A project-bound thread (#465 for CTO, #358 for a plain chat)
            # exports its project so the dashboard MCP's project tools
            # (get_project_brief / update_project) know which project this turn
            # is about without explicit plumbing — and so memory injection
            # scopes retrieval to that project's namespace (#359).
            project_id = meta.get('project_id')
            if project_id:
                env['KC_PROJECT_ID'] = project_id
            # A board-bound thread (#588/#589) exports the board and item it is
            # working, so the dashboard MCP's board tools resolve them with no
            # explicit plumbing — exactly as KC_PROJECT_ID does above. The item
            # id is the board's GLOBAL id, so it stays unambiguous across
            # projects on the same tracker.
            board_id = meta.get('board_id')
            if board_id:
                env['KC_BOARD_ID'] = board_id
            board_item_id = meta.get('board_item_id')
            if board_item_id:
                env['KC_BOARD_ITEM_ID'] = str(board_item_id)
            proc = subprocess.Popen(
                spec['argv'],
                cwd=spec.get('cwd') or WORKSPACE_HOME,
                env=env,
                stdin=subprocess.PIPE if spec.get('stdin') is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                bufsize=1,
                # Own process group so stop() can signal the whole tree (the CLI
                # may spawn children of its own) with a single killpg.
                start_new_session=True,
            )
            with _RUNLOCK:
                _PROCS[self.id] = proc
            self.append_runner_log(
                f'--- turn start ({time.strftime("%Y-%m-%d %H:%M:%S")}) '
                f'assistant={meta.get("assistant")} cwd={spec.get("cwd") or WORKSPACE_HOME} ---')
            buffered = spec.get('buffer_stdout')
            stdin_data = spec.get('stdin')
            # Streaming path writes+closes stdin up front so it can then read
            # stdout in a loop. The buffered path must NOT pre-close stdin —
            # communicate() writes and closes it itself, and closing it here
            # first makes communicate()'s flush raise "I/O operation on closed
            # file", failing every stdin-fed fallback turn. So hand stdin to
            # communicate(input=…) instead (see the buffered branch below).
            if stdin_data is not None and not buffered:
                try:
                    proc.stdin.write(stdin_data)
                    proc.stdin.close()
                except (BrokenPipeError, OSError):
                    pass

            if buffered:
                # Fallback path: collect stdout, then emit once. communicate()
                # drains BOTH pipes, so stderr can't deadlock here — capture it
                # into runner.log instead of discarding it. Passing input=
                # feeds+closes stdin exactly once (fixes the double-close above).
                timed_out = False
                try:
                    out, err = proc.communicate(input=stdin_data,
                                                timeout=spec.get('timeout'))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    proc.kill()
                    out, err = proc.communicate()
                    self._append([{'role': 'system', 'type': 'error',
                                   'text': 'assistant timed out'}])
                    self.append_runner_log('runner: assistant timed out; process killed')
                if err:
                    self.append_runner_log(err)
                # A user stop kills the process; its partial/garbled output isn't
                # a real answer, so skip finalize and let the stopped marker land.
                if not self._stop_requested():
                    final = adapter.finalize_buffered(ctx, proc.returncode, out)
                    self._append(auth_failure_events(
                        final, proc.returncode, not timed_out and is_auth_failure(err)))
            else:
                # Streaming path: parse each stdout line into canonical events.
                # We consume stdout here and NEVER read stderr in this loop, so a
                # chatty CLI could fill the stderr pipe and deadlock — drain it
                # concurrently into runner.log (see _drain_stderr).
                auth_failed = threading.Event()
                provider_unavailable = threading.Event() if isinstance(adapter, AnteAdapter) else None
                stderr_thread = threading.Thread(
                    target=self._drain_stderr, args=(proc, auth_failed, provider_unavailable), daemon=True)
                stderr_thread.start()
                tool_activity = False
                for line in proc.stdout:
                    partials = adapter.parse(ctx, line)
                    tool_activity = tool_activity or any(
                        e.get('type') in ('tool_call', 'tool_result') for e in partials)
                    self._append(partials)
                proc.wait()
                stderr_thread.join(timeout=2)
                if not self._stop_requested():
                    final = adapter.finalize(ctx, proc.returncode)
                    if (proc.returncode and provider_unavailable is not None
                            and provider_unavailable.is_set() and not tool_activity):
                        final.append({'role': 'system', 'type': 'error', 'setup_required': True,
                                      'text': 'Ante could not use its configured provider and its local fallback failed. Check the provider and credentials in Ante setup.'})
                    # stderr can include a tool's own login failure. Once tools
                    # ran, rely on structured provider errors rather than
                    # inferring agent authentication from incidental stderr.
                    self._append(auth_failure_events(
                        final, proc.returncode, auth_failed.is_set() and not tool_activity))
        except FileNotFoundError:
            self._append([{'role': 'system', 'type': 'error',
                           'text': f'assistant binary not found: {meta.get("assistant")}'}])
            self.append_runner_log(f'runner: assistant binary not found: {meta.get("assistant")}')
        except Exception as e:  # never crash the server thread
            _log(f'turn error: {type(e).__name__}: {e}')
            self.append_runner_log(f'runner error: {type(e).__name__}: {e}')
            self._append([{'role': 'system', 'type': 'error',
                           'text': f'{type(e).__name__}: {e}'}])
        finally:
            with _RUNLOCK:
                _RUNNING.pop(self.id, None)
                _PROCS.pop(self.id, None)
                stopped = self.id in _STOPPING
                _STOPPING.discard(self.id)
                disarmed = _STOPPED_WATCHERS.pop(self.id, None)
            if stopped:
                self._append([{'role': 'system', 'type': 'message',
                               'text': '⏹ Stopped by user.'
                                       + _disarmed_note(disarmed or [])}])
            m = self.read_meta() or meta
            # Product metrics (#363): fold this turn's token usage into the
            # thread's running total before persisting. The adapter stashes a
            # per-turn cumulative token_usage v2 dict on ctx (Claude only,
            # today); `turns` counts only turns that actually reported usage, so
            # the per-session average isn't diluted by adapters that report none.
            #
            # #574: migrate the persisted total before adding to it. A pre-#574
            # thread.json holds v1 — one collapsed `input` that mixed fresh,
            # cache-read and cache-write — so migrate() moves it to
            # `legacy_input_combined` rather than silently re-labelling it as
            # fresh input (which would overstate cost by ~10x once priced). It
            # still counts toward the token TOTAL, so no figure jumps.
            usage = ctx.pop('_turn_usage', None)
            turn_model = ctx.pop('_turn_model', None)
            last_call = ctx.pop('_turn_last_call', None)
            sys_notes = ctx.pop('_turn_sys_notes', None)
            if isinstance(usage, dict):
                prod = m.setdefault('product', {})
                tok = tu.migrate(prod.get('tokens'))
                tok.setdefault('source', tu.SOURCE_STREAM)
                tok['coverage'] = tu.thread_coverage(m.get('assistant'))
                prod['tokens'] = tu.add_usage(tok, usage)
                prod['turns'] = int(prod.get('turns', 0)) + 1
                # Context/cache gauge (#946): keep this turn's own split (the
                # ledger above only keeps the running sum) plus the previous
                # turn's, which is all the gauge compares.
                cg.shift(prod, cg.make_record(
                    usage, last_call, model=turn_model or '',
                    at=time.time(), notes=sys_notes))
            m['adapter'] = ctx  # persist any session id the adapter captured
            m['status'] = 'idle'
            self._write_meta(m)
            # Single turn-complete hook: fan the status→idle transition out to
            # any registered observer (the Conversation Gateway's outbound
            # delivery, issue #306). Best-effort; never perturbs the runner.
            _notify_turn_complete(self.id)


def reconcile_stale_running_threads() -> List[str]:
    """Repair threads left stuck in status 'running' by a server death
    mid-turn (issue #462). Run once at server startup, BEFORE any new turn can
    start — at that point no runner threads exist, so a meta status of
    'running' is definitively stale: the turn's CLI process (and any
    background Workflow run it was keeping alive) died with the old server,
    but _run_turn's `finally` never ran, so nothing flipped the status back
    and the chat shows the "waiting" spinner forever.

    For each stale thread: scan the final turn's events for Workflow launches,
    flag the runs whose journal shows agents started but not finished, append
    user-visible interruption notices to the transcript, arm the next-turn
    agent notice (ctx['lost_workflows'] → build()'s system prompt), and set
    status back to 'idle'. Returns the repaired thread ids. Never raises — a
    malformed thread is skipped, not fatal to startup."""
    repaired: List[str] = []
    try:
        tids = os.listdir(HYPERVISOR_DIR)
    except OSError:
        return repaired
    for tid in tids:
        try:
            s = HypervisorSession.get(tid)
            meta = s.read_meta() if s else None
            if not meta or meta.get('status') != 'running':
                continue
            with _RUNLOCK:
                if _RUNNING.get(tid):
                    continue  # genuinely live turn — not ours to touch
            ctx = meta.setdefault('adapter', {})
            # Workflow launches from the FINAL turn only (events after the
            # last real user message): earlier turns' runs either completed or
            # were already flagged at their own turn boundary. Completion
            # notifications never appear in the capture, so a user-role
            # message is always a genuine turn start.
            events = s.read_events()
            last_user = 0
            for e in events:
                if e.get('role') == 'user' and e.get('type') == 'message':
                    last_user = max(last_user, e.get('seq', 0))
            tail = [e for e in events if e.get('seq', 0) >= last_user]
            _track_workflow_calls(ctx, tail)
            _resolve_workflow_results(ctx, tail)
            lost = _reap_turn_workflows(ctx)
            s._append([{'role': 'system', 'type': 'message',
                        'text': ('⚠️ This turn was interrupted — the '
                                 'workspace server restarted while it was '
                                 'still running.')}]
                      + _interrupted_workflow_events(lost))
            meta['status'] = 'idle'
            # touch=False: repair must not reorder the chat list by activity.
            s._write_meta(meta, touch=False)
            repaired.append(tid)
        except Exception as e:
            _log(f'reconcile of thread {tid} failed: {type(e).__name__}: {e}')
    return repaired


# ───────────────────────────────────────────────────────────────────────────
# Cross-turn watchers (issue #402) — the runner-owned watch primitive
#
# The #378/#384 work made watcher loss *honest* (arm-time warning + truthful
# turn-boundary notice) but left the capability gap: a per-turn `claude -p`
# process cannot wait for anything past its own turn. This section closes it.
# The SERVER process is long-lived, so it owns the poll loop: an in-turn agent
# arms a watcher (via the dashboard MCP `watch` tool → POST
# /api/hypervisor/threads/{id}/watchers), the WatcherManager evaluates the
# condition on its own schedule, and when it fires (or times out) it injects a
# follow-up user turn into the thread — the same send() path the Conversation
# Gateway uses for inbound messages — so the agent gets a GENUINE notification
# on a real next turn, with no manual re-polling and no ghost notifications.
#
# Watcher kinds:
#   task    — a Claude Task API task id reaching a terminal/attention status
#             (completed | error | killed | waiting-for-input). The most common
#             real-world wait ("tell me when the build task finishes").
#   command — a shell predicate run by the runner; fires when it exits 0.
#   file    — a path appearing, disappearing, or its mtime changing.
#   port    — a NEW loopback dev-server port appears (diffed against an arm-time
#             baseline). Powers the first-win auto-preview (issue #484): on fire
#             it appends a `show_app_preview` embed straight into the transcript
#             — no agent turn, no LLM discretion — so a live preview surfaces in
#             chat the moment a build's dev server comes up. A timeout expires
#             silently (nothing came up = nothing to show), so it is safe to arm
#             by default alongside every dispatched build.
#
# Persistence: one watchers.json per thread dir, scanned every tick — so
# watchers survive turn boundaries by construction (they never lived in the
# turn process) AND runner restarts (state is re-read from disk; no in-memory
# registry to lose). Thread stop()/delete() cancels its watchers.
# ───────────────────────────────────────────────────────────────────────────
WATCH_TICK = float(os.environ.get('KC_HYPERVISOR_WATCH_TICK', '5'))
WATCH_KINDS = ('task', 'command', 'file', 'port', 'board_run')
WATCH_MIN_INTERVAL, WATCH_MAX_INTERVAL, WATCH_DEFAULT_INTERVAL = 5.0, 600.0, 20.0
WATCH_MIN_TIMEOUT, WATCH_MAX_TIMEOUT, WATCH_DEFAULT_TIMEOUT = 10.0, 86400.0, 3600.0
# Guard rail: a runaway agent can't accumulate unbounded poll loops per thread.
WATCH_MAX_PER_THREAD = int(os.environ.get('KC_HYPERVISOR_WATCH_MAX', '8'))
# Ceiling for one `command`-kind predicate run, so a hung predicate can't stall
# the tick loop for long.
WATCH_COMMAND_TIMEOUT = 10.0
# Task statuses that complete a `task` watcher. waiting-for-input is included
# deliberately: interactive (Build-tab) tasks keep their tmux REPL alive after
# finishing the work, so quiescence → waiting-for-input IS their "done / needs
# you" signal; only headless tasks ever reach completed.
WATCH_TASK_FIRE_STATUSES = task_status.QUIESCENT_STATUSES
_WATCH_ACTIVE_STATES = ('armed', 'fired', 'timeout')
# States in which a watcher is still going to tell its chat about the target
# (#929): not yet checked true, or true and waiting for the thread to go idle.
# These are also the states a re-arm of the same (kind, target) collapses onto.
_WATCH_OWNING_STATES = ('armed', 'fired')
# The longest reply a chat-level Feed row quotes (#929).
WATCH_REPLY_MAX_CHARS = 300
# A thread id as create() mints it and the thread routes accept it. No `/`,
# so a recorded `origin_thread_id` cannot walk out of HYPERVISOR_DIR.
_SAFE_ID_RE = re.compile(r'[A-Za-z0-9_-]{1,64}')


def _clamp(value: Any, lo: float, hi: float, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


class WatcherManager:
    """Owns every thread's cross-turn watchers: arm/list/cancel, the periodic
    evaluation tick, and outcome delivery back into the thread.

    Deterministic core: tick(now) is synchronous and side-effect-complete, so
    tests drive it directly with a fake clock — start() merely wraps it in a
    daemon-thread loop and hooks turn completion for prompt delivery."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loop_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        # Injected by server.py at startup (this module can't import server).
        # Returns a task's status string, or None when the task doesn't exist.
        self._task_status: Optional[Callable[[str], Optional[str]]] = None
        self._board_run: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None
        # `port` watchers' providers; None when unwired (outside a real pod).
        # See set_ports_provider.
        self._ports: Optional[Callable[[], Any]] = None
        self._port_kind: Optional[Callable[[int], Optional[str]]] = None
        # Delivery seams — tests replace these to observe/steer injection.
        # `_deliver` injects a follow-up text turn (task/command/file watchers);
        # `_deliver_embed` appends a live-preview embed straight into the
        # transcript (port watchers), no agent turn.
        self._deliver: Callable[[str, str], Optional[bool]] = self._default_deliver
        self._deliver_embed: Callable[[str, Dict[str, Any]], Optional[bool]] = \
            self._default_deliver_embed
        # Chat-owned Builds (#929), injected by server.py. `_on_reply(thread,
        # task, text)` posts the chat-level Feed row once the turn a `task`
        # watcher started has answered; `_on_release(thread, task)` hands a
        # Build its own alerts back when the chat can no longer report it.
        self._on_reply: Optional[Callable[[str, str, str], Any]] = None
        self._on_release: Optional[Callable[[str, str], Any]] = None

    # ── wiring ─────────────────────────────────────────────────────────────
    def set_task_status_provider(self, fn: Callable[[str], Optional[str]]) -> None:
        self._task_status = fn

    def set_board_run_provider(self, fn) -> None:
        self._board_run = fn

    def set_ports_provider(self, fn: Callable[[], Any], kind: Optional[Callable] = None) -> None:
        """Wire `port` watchers. `fn()` returns the listening loopback dev-server
        ports (ints), infrastructure and agent CLI ports already filtered out;
        `kind(port)` says whether one serves a page yet (hypervisor_ports)."""
        self._ports, self._port_kind = fn, kind

    def set_task_notifier(self, on_reply: Optional[Callable[[str, str, str], Any]] = None,
                          on_release: Optional[Callable[[str, str], Any]] = None) -> None:
        """Wire the Feed side of chat-owned Builds (#929). Both run outside
        the watcher lock, after the watcher state they follow from is saved."""
        self._on_reply = on_reply
        self._on_release = on_release

    def start(self) -> None:
        """Start the background tick loop (idempotent) and register for
        turn-complete events so a fired watcher is delivered the moment its
        thread goes idle instead of waiting for the next tick."""
        with self._lock:
            if self._loop_thread is not None:
                return
            self._loop_thread = threading.Thread(
                target=self._loop, name='hypervisor-watchers', daemon=True)
            self._loop_thread.start()
        register_turn_observer(self._on_turn_complete)

    def _loop(self) -> None:
        while not self._stop_event.wait(WATCH_TICK):
            try:
                self.tick()
            except Exception as e:  # the loop must survive anything
                _log(f'watcher tick failed: {type(e).__name__}: {e}')

    def _on_turn_complete(self, thread_id: str) -> None:
        # Runs on the runner thread — do the (possibly send()-spawning) work on
        # a throwaway thread so the observer returns promptly.
        threading.Thread(target=self._tick_thread_safe, args=(thread_id,),
                         daemon=True).start()

    def _tick_thread_safe(self, thread_id: str) -> None:
        try:
            with self._lock:
                effects = self._tick_thread(thread_id, _now())
            self._run_effects(effects)
        except Exception as e:
            _log(f'watcher delivery for {thread_id} failed: '
                 f'{type(e).__name__}: {e}')

    @staticmethod
    def _run_effects(effects: List[Callable[[], Any]]) -> None:
        """Run Feed side effects collected under the lock, once it is
        released: they call back into server.py, whose task reads can reach
        `owns_task`, and one failing must not cost the rest."""
        for effect in effects or ():
            try:
                effect()
            except Exception as e:
                _log(f'watcher side effect failed: {type(e).__name__}: {e}')

    # ── persistence ────────────────────────────────────────────────────────
    @staticmethod
    def _path(thread_id: str) -> str:
        return os.path.join(HYPERVISOR_DIR, thread_id, 'watchers.json')

    def _load(self, thread_id: str) -> List[Dict[str, Any]]:
        try:
            with open(self._path(thread_id)) as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return []
        return data if isinstance(data, list) else []

    def _save(self, thread_id: str, items: List[Dict[str, Any]]) -> None:
        path = self._path(thread_id)
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(items, f, indent=2)
        os.replace(tmp, path)

    # ── public API (arm / list / cancel) ───────────────────────────────────
    def arm(self, thread_id: str, kind: str, target: str, note: str = '',
            interval: Any = None, timeout: Any = None,
            turn_seq: Optional[int] = None) -> Dict[str, Any]:
        """Arm a watcher on a thread. Raises ValueError on bad input (the
        HTTP layer maps that to a 400). Returns the persisted watcher.

        `turn_seq` names the owning turn when it is not the one running now:
        a Board run belongs to the turn that requested it, however much later
        the user approved it (#838)."""
        kind = (kind or '').strip()
        target = (target or '').strip()
        if kind not in WATCH_KINDS:
            raise ValueError(f'kind must be one of {", ".join(WATCH_KINDS)}')
        if not target:
            raise ValueError('target is required')
        session = HypervisorSession.get(thread_id)
        meta = session.read_meta() if session else None
        if meta is None or meta.get('deleted_at') is not None:
            raise ValueError('thread not found')
        now = _now()
        w: Dict[str, Any] = {
            'id': f'w{int(now)}-{uuid.uuid4().hex[:6]}',
            'kind': kind,
            'target': target,
            'note': (note or '').strip()[:300],
            'interval': _clamp(interval, WATCH_MIN_INTERVAL, WATCH_MAX_INTERVAL,
                               WATCH_DEFAULT_INTERVAL),
            'timeout': _clamp(timeout, WATCH_MIN_TIMEOUT, WATCH_MAX_TIMEOUT,
                              WATCH_DEFAULT_TIMEOUT),
            'created_at': now,
            'last_check_at': 0.0,
            'state': 'armed',
            'outcome': '',
            # Which turn armed this (#669). stop() cancels only its own turn's
            # watchers, so a "tell me when CI goes green" armed three turns ago
            # survives an unrelated interrupt.
            'turn_seq': _turn_seq(thread_id) if turn_seq is None else turn_seq,
        }
        w['deadline'] = now + w['timeout']
        if kind == 'file':
            # Baseline snapshot so "change" is relative to arm time.
            w['baseline_exists'] = os.path.exists(target)
            if w['baseline_exists']:
                try:
                    w['baseline_mtime'] = os.path.getmtime(target)
                except OSError:
                    w['baseline_exists'] = False
        elif kind == 'port':
            # Baseline snapshot so "new port" is relative to arm time — a dev
            # server already listening when the build was dispatched must not
            # false-fire the preview.
            w['baseline_ports'] = self._current_ports()
        with self._lock:
            items = self._load(thread_id)
            if kind == 'board_run':
                prior = next((x for x in items if x.get('kind') == kind and x.get('target') == target), None)
                if prior:
                    return prior
            else:
                # Idempotent per (kind, target) while one is still live
                # (#929): create_task auto-arms a `task` watcher on its build,
                # and an agent that arms its own must not get a second
                # delivery. The caller's note is the better description.
                prior = next((x for x in items
                              if x.get('kind') == kind and x.get('target') == target
                              and x.get('state') in _WATCH_OWNING_STATES), None)
                if prior:
                    if w['note'] and w['note'] != prior.get('note'):
                        prior['note'] = w['note']
                        self._save(thread_id, items)
                    return prior
            active = sum(1 for x in items if x.get('state') in _WATCH_ACTIVE_STATES)
            if active >= WATCH_MAX_PER_THREAD:
                raise ValueError(
                    f'watcher limit reached ({WATCH_MAX_PER_THREAD} active per '
                    'thread); cancel one first')
            items.append(w)
            self._save(thread_id, items)
        return w

    def list(self, thread_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            return self._load(thread_id)

    def owns_task(self, thread_id: str, task_id: str) -> bool:
        """Whether chat `thread_id` is going to report Build `task_id` (#929):
        the thread exists, is not deleted, and holds a `task` watcher on the
        Build that has not yet been delivered (`armed` / `fired`).

        Recorded state only (thread.json + watchers.json), never transcript
        text. Takes NO lock, on purpose: a tick holds `_lock` while it asks
        server.py for a task's status, and that read can settle the task and
        call back here. `_save` replaces watchers.json atomically, so a
        lock-free read sees one whole version. Never raises; any doubt is
        False, which keeps the Build's own alerts."""
        try:
            thread_id = (thread_id or '').strip()
            task_id = (task_id or '').strip()
            if not thread_id or not task_id or not _SAFE_ID_RE.fullmatch(thread_id):
                return False
            session = HypervisorSession.get(thread_id)
            meta = session.read_meta() if session else None
            if meta is None or meta.get('deleted_at') is not None:
                return False
            return any(w.get('kind') == 'task' and w.get('target') == task_id
                       and w.get('state') in _WATCH_OWNING_STATES
                       for w in self._load(thread_id))
        except Exception:
            return False

    def _release(self, thread_id: str, w: Dict[str, Any]) -> Optional[Callable[[], Any]]:
        """The fallback for a `task` watcher that will not report its Build
        after all (#929): an effect that lets server.py re-emit the Build's own
        Feed rows from its task.json. None for any other kind."""
        on_release = self._on_release
        target = w.get('target') or ''
        if w.get('kind') != 'task' or on_release is None or not target:
            return None
        return lambda: on_release(thread_id, target)

    def cancel(self, thread_id: str, watcher_id: str) -> bool:
        """Cancel one watcher (armed or fired-but-undelivered). Returns whether
        anything changed."""
        effects = []
        with self._lock:
            items = self._load(thread_id)
            hit = False
            for w in items:
                if w.get('id') == watcher_id and \
                        w.get('state') in _WATCH_ACTIVE_STATES:
                    if w.get('state') in _WATCH_OWNING_STATES:
                        effects.append(self._release(thread_id, w))
                    w['state'] = 'cancelled'
                    w['cancelled_at'] = _now()
                    hit = True
            if hit:
                self._save(thread_id, items)
        self._run_effects([e for e in effects if e])
        return hit

    def cancel_thread(self, thread_id: str,
                      turn_seq: Optional[int] = None) -> List[Dict[str, Any]]:
        """Cancel a thread's active watchers. Never raises — called from paths
        that must not fail. Returns the watchers it cancelled.

        ``turn_seq`` scopes the sweep to the watchers armed by that turn (#669),
        which is what a user-issued stop means: halt THIS work, not every
        "tell me when X" the thread ever set up. Deleting a thread passes None
        and takes them all — a deleted thread must not keep polling at all.
        """
        try:
            effects = []
            with self._lock:
                items = self._load(thread_id)
                hit = []
                for w in items:
                    if w.get('state') not in _WATCH_ACTIVE_STATES:
                        continue
                    if turn_seq is not None and \
                            int(w.get('turn_seq') or 0) != turn_seq:
                        continue
                    if w.get('state') in _WATCH_OWNING_STATES:
                        effects.append(self._release(thread_id, w))
                    w['state'] = 'cancelled'
                    w['cancelled_at'] = _now()
                    hit.append(dict(w))
                if hit:
                    self._save(thread_id, items)
            self._run_effects([e for e in effects if e])
            return hit
        except Exception as e:
            _log(f'watcher cancel_thread {thread_id} failed: '
                 f'{type(e).__name__}: {e}')
            return []

    # ── evaluation tick ────────────────────────────────────────────────────
    def tick(self, now: Optional[float] = None) -> None:
        """One evaluation pass over every thread's watchers: check due armed
        watchers, expire past-deadline ones, deliver fired/timeout outcomes to
        idle threads. Synchronous and deterministic (given `now`)."""
        now = _now() if now is None else now
        try:
            thread_ids = os.listdir(HYPERVISOR_DIR)
        except OSError:
            return
        for tid in thread_ids:
            try:
                with self._lock:
                    effects = self._tick_thread(tid, now)
                self._run_effects(effects)
            except Exception as e:  # one broken thread must not stall the rest
                _log(f'watcher tick for {tid} failed: {type(e).__name__}: {e}')

    def _tick_thread(self, thread_id: str, now: float) -> List[Callable[[], Any]]:
        """Evaluate + deliver one thread's watchers. Caller holds _lock, and
        runs the returned Feed effects (#929) once it has let go of it."""
        items = self._load(thread_id)
        if not items:
            return []
        changed, effects = self._settle_replies(thread_id, items)
        for w in items:
            if w.get('state') != 'armed':
                continue
            if now >= w.get('deadline', 0):
                # Explicit timeout outcome, distinguishable from a fire.
                w['state'] = 'timeout'
                w['fired_at'] = now
                w['outcome'] = (f'timed out after {int(w.get("timeout", 0))}s '
                                'without the condition firing')
                # The chat stops owning the Build here (#929); whatever state
                # the Build is in now, it reports it itself.
                effects.append(self._release(thread_id, w))
                changed = True
                continue
            if now - w.get('last_check_at', 0) < w.get('interval', WATCH_DEFAULT_INTERVAL):
                continue
            w['last_check_at'] = now
            changed = True
            fired, outcome = self._evaluate(w, now)
            if fired:
                w['state'] = 'fired'
                w['fired_at'] = now
                w['outcome'] = outcome
        for w in items:
            if w.get('state') not in ('fired', 'timeout'):
                continue
            if w.get('kind') == 'port':
                # Port watchers deliver a deterministic preview embed on fire,
                # and expire SILENTLY on timeout — a build that never opened a
                # port has nothing to preview, and a "watcher timed out" note
                # would just be chat noise (the task watcher still reports the
                # build's completion).
                if w.get('state') == 'fired':
                    delivered = self._deliver_embed(thread_id, w)
                else:
                    delivered = True
            else:
                # A fired `task` watcher starts the turn whose answer becomes
                # the chat-level Feed row (#929): note where that turn's events
                # begin before the delivery appends the first of them.
                reply_since = (self._reply_since(thread_id)
                               if w.get('kind') == 'task' and w.get('state') == 'fired'
                               else None)
                delivered = self._deliver(thread_id, self._notification_text(w))
                if delivered is True and reply_since is not None:
                    w['reply'] = {'state': 'pending', 'since': reply_since,
                                  'turn': _turn_seq(thread_id)}
            if delivered is True:
                w['state'] = 'delivered'
                w['delivered_at'] = now
                changed = True
            elif delivered is None:  # thread gone/deleted — drop, don't retry
                if w.get('state') == 'fired':
                    effects.append(self._release(thread_id, w))
                w['state'] = 'cancelled'
                w['cancelled_at'] = now
                changed = True
            # False → thread busy; keep state and retry on a later tick / on
            # the turn-complete hook.
        if changed:
            self._save(thread_id, items)
        return [e for e in effects if e]

    # ── chat-level notification (#929) ─────────────────────────────────────
    @staticmethod
    def _reply_since(thread_id: str) -> Optional[int]:
        """The seq the next appended event will get, or None without a
        thread (the delivery will drop it anyway)."""
        session = HypervisorSession.get(thread_id)
        return session._next_seq() if session else None

    @staticmethod
    def _turn_reply(events: List[Dict[str, Any]], since: int) -> tuple:
        """(reply text, ok) for the turn whose first event has seq `since`:
        the injected watcher message, up to the next user message. `ok` only
        when the agent said something and the turn raised no error event."""
        turn = sorted((e for e in events if e.get('seq', 0) >= since),
                      key=lambda e: e.get('seq', 0))
        prose, failed = [], False
        for i, e in enumerate(turn):
            if i and e.get('role') == 'user' and e.get('type') == 'message':
                break  # the next turn
            if e.get('type') == 'error':
                failed = True
            elif (e.get('type') == 'message' and e.get('role') == 'assistant'
                  and (e.get('text') or '').strip()):
                prose.append(e['text'].strip())
        text = '\n\n'.join(prose)
        return text, bool(text) and not failed

    def _settle_replies(self, thread_id: str,
                        items: List[Dict[str, Any]]) -> tuple:
        """Settle each delivered `task` watcher whose turn has ended (#929).

        Turns on a thread run one at a time and `_TURN_SEQ` numbers them, so a
        recorded turn below the current number has ended, and the current one
        has ended once nothing is running. A recorded turn ABOVE it is from
        before a server restart: its outcome is unknown, so it falls back. A
        good reply → `_on_reply`; an error, an empty or stopped turn, or a
        thread that has gone → `_on_release`, so the Build reports itself.
        Returns (changed, effects). Caller holds _lock."""
        pending = [w for w in items if w.get('kind') == 'task'
                   and isinstance(w.get('reply'), dict)
                   and w['reply'].get('state') == 'pending']
        if not pending:
            return False, []
        session = HypervisorSession.get(thread_id)
        meta = session.read_meta() if session else None
        current = _turn_seq(thread_id)
        with _RUNLOCK:
            running = bool(_RUNNING.get(thread_id))
        events = None
        changed, effects = False, []
        for w in pending:
            reply = w['reply']
            turn = int(reply.get('turn') or 0)
            text, ok = '', False
            if meta is not None and meta.get('deleted_at') is None:
                if turn == current and running:
                    continue  # still answering
                if turn <= current:
                    if events is None:
                        events = session.read_events()
                    text, ok = self._turn_reply(events, int(reply.get('since') or 0))
                    ok = ok and not session.turn_was_stopped(turn)
            on_reply, target = self._on_reply, w.get('target') or ''
            if ok and on_reply is not None:
                body = text[:WATCH_REPLY_MAX_CHARS]
                effects.append(lambda t=target, b=body: on_reply(thread_id, t, b))
                reply['state'] = 'notified'
            else:
                effects.append(self._release(thread_id, w))
                reply['state'] = 'fallback'
            reply['settled_at'] = _now()
            changed = True
        return changed, effects

    def _evaluate(self, w: Dict[str, Any], now: Optional[float] = None) -> tuple:
        """(fired, outcome) for one armed watcher. Exceptions bubble to the
        per-thread guard in tick() — a transient error skips the pass rather
        than mis-firing."""
        kind, target = w.get('kind'), w.get('target', '')
        if kind == 'board_run':
            if self._board_run is None:
                return False, ''
            run = self._board_run(target)
            if run is None:
                return True, f'Board run {target} is no longer available. Open Board to check.'
            if run.get('status') == 'running':
                return False, ''
            return True, (f'Board run {target} finished with status {run.get("status")}. '
                          'Check the persisted Board card and review outcomes; completion does not approve tracker changes.')
        if kind == 'task':
            if self._task_status is None:
                return False, ''  # provider not wired (shouldn't happen in-pod)
            status = self._task_status(target)
            if status is None:
                return True, f'task {target} no longer exists'
            if status in WATCH_TASK_FIRE_STATUSES:
                return True, f'task {target} reached status "{status}"'
            return False, ''
        if kind == 'command':
            try:
                rc = subprocess.run(
                    ['bash', '-lc', target], capture_output=True,
                    timeout=WATCH_COMMAND_TIMEOUT,
                ).returncode
            except (subprocess.TimeoutExpired, OSError):
                return False, ''
            return (rc == 0, 'command exited 0' if rc == 0 else '')
        if kind == 'file':
            exists = os.path.exists(target)
            if not w.get('baseline_exists'):
                return (exists, f'path {target} now exists' if exists else '')
            if not exists:
                return True, f'path {target} was removed'
            try:
                mtime = os.path.getmtime(target)
            except OSError:
                return True, f'path {target} was removed'
            if mtime != w.get('baseline_mtime'):
                return True, f'path {target} was modified'
            return False, ''
        if kind == 'port':
            if self._ports is None:
                return False, ''  # provider not wired (shouldn't happen in-pod)
            baseline = set(w.get('baseline_ports') or [])
            new = sorted(p for p in self._current_ports() if p not in baseline)
            port = hypervisor_ports.pick_new_port(
                w, new, _now() if now is None else now, self._port_kind)
            if port is not None:
                w['detected_port'] = port
                return True, f'a dev server is now listening on port {port}'
            return False, ''
        return False, ''

    def _current_ports(self) -> List[int]:
        """Snapshot of listening dev-server ports via the wired provider. Never
        raises — a provider hiccup yields an empty snapshot (no false fire)."""
        if self._ports is None:
            return []
        try:
            return sorted(int(p) for p in self._ports())
        except Exception:
            return []

    @staticmethod
    def _notification_text(w: Dict[str, Any]) -> str:
        head = ('[Hypervisor watcher timeout]' if w.get('state') == 'timeout'
                else '[Hypervisor watcher fired]')
        note = w.get('note') or ''
        note_part = f' You armed it for: {note}.' if note else ''
        return (f'{head} Your {w.get("kind")} watcher {w.get("id")} on '
                f'"{w.get("target")}" — {w.get("outcome")}.{note_part} This is '
                'an automated cross-turn notification from the workspace '
                'runner, not the user. Check the result and report the outcome '
                '(and continue any follow-up you promised).')

    # ── delivery ───────────────────────────────────────────────────────────
    @staticmethod
    def _default_deliver(thread_id: str, text: str) -> Optional[bool]:
        """Inject the outcome as a follow-up turn. True = delivered; False =
        thread busy, retry later; None = thread gone/deleted, drop.

        Busy-ness is keyed off the live in-process _RUNNING registry, not
        meta['status'] — a crash mid-turn leaves a stale 'running' in
        thread.json, and delivery must not defer forever on it."""
        session = HypervisorSession.get(thread_id)
        meta = session.read_meta() if session else None
        if meta is None or meta.get('deleted_at') is not None:
            return None
        with _RUNLOCK:
            if _RUNNING.get(thread_id):
                return False
        session.send(text)
        return True

    @staticmethod
    def _default_deliver_embed(thread_id: str,
                               w: Dict[str, Any]) -> Optional[bool]:
        """Append a live-preview embed straight into the transcript. True =
        delivered; None = thread gone/deleted, drop.

        Unlike _default_deliver this does NOT spawn an agent turn and does NOT
        defer on a busy thread: the embed is a pair of appended assistant events
        (a short prose line + a `show_app_preview` tool_call the SPA renders as
        an inline iframe — see web/src/routes/hypervisor/transcript.ts). This is
        the deterministic heart of the first-win auto-preview (#484): the live
        app surfaces in chat with zero LLM discretion."""
        session = HypervisorSession.get(thread_id)
        meta = session.read_meta() if session else None
        if meta is None or meta.get('deleted_at') is not None:
            return None
        port = w.get('detected_port')
        if not isinstance(port, int) or port <= 0:
            return None  # nothing concrete to embed — drop rather than misfire
        session._append([
            {'role': 'assistant', 'type': 'message',
             'text': f'🚀 Your app is live on port {port} — here it is:'},
            {'role': 'assistant', 'type': 'tool_call',
             'tool': {'name': 'mcp__dashboard__show_app_preview',
                      'input': {'port': port}},
             'tool_id': f'autopreview-{w.get("id", "")}'},
        ])
        return True


# Module singleton — the one poll-loop owner. server.py wires the task-status
# provider and calls start() at boot; HypervisorSession.stop()/delete() cancel
# through it.
WATCHERS = WatcherManager()
