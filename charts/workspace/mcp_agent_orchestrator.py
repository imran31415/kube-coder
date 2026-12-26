#!/usr/bin/env python3
"""MCP server exposing agent orchestration tools to running agents.

Allows any running agent (Claude, Ante, OpenCode) to spawn sub-agents,
monitor their progress, and collect results via MCP tools.

Protocol: JSON-RPC 2.0 over stdin/stdout (newline-delimited, same as
mcp_memory.py). Each request is one JSON line on stdin; each response
is one JSON line on stdout.

Lifecycle: read a line → dispatch → write a response line. EOF on stdin
exits cleanly.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
import uuid
from typing import Any, Dict, List, Optional

# Runtime catalog (#604) — the single declarative source of truth for which
# agent CLIs exist and how each is launched, shared with server.py so the
# headless and interactive launch paths cannot drift. A sibling module: this
# server runs as `python3 /tmp/browser/mcp_agent_orchestrator.py`, and the
# Dockerfile's `COPY charts/workspace/*.py` puts runtimes.py right beside it.
import runtimes

# The Build status vocabulary and the task.json lock (a sibling module, like
# runtimes): this process writes the same files as the dashboard server, so it
# has to obey the same transition table under the same lock.
import task_status
import provider_auth

# Isolated worktrees (#701): the same implementation the dashboard server uses,
# shipped beside this file. Guarded so an older image without it still spawns
# (un-isolated) sub-agents rather than failing to load the whole server.
try:
    import worktrees
except ImportError:  # pragma: no cover - ships beside this file
    worktrees = None

try:
    import worktree_conflicts
except ImportError:  # pragma: no cover - ships beside this file
    worktree_conflicts = None

try:
    import task_interventions as _ti
except ImportError:  # pragma: no cover - ships beside this file
    _ti = None

# Pod-boot identity (#792) — the same read-or-create /tmp marker the dashboard
# server stamps into task.json, so a sub-agent killed by a pod restart is
# reported `terminated` instead of `completed`. A sibling module like the two
# above; guarded identically so an older image still spawns agents.
try:
    import devcontainer
except ImportError:  # pragma: no cover - ships beside this file
    devcontainer = None

try:
    import task_outcome
except ImportError:  # pragma: no cover - ships beside this file
    task_outcome = None

try:
    import tool_trace
except ImportError:  # pragma: no cover - ships beside this file
    tool_trace = None

try:
    import check_registry
except ImportError:  # pragma: no cover - ships beside this file
    check_registry = None

# ───────────────────────────────────────────────────────────────────────────
# Constants
# ───────────────────────────────────────────────────────────────────────────
TASKS_DIR = '/home/dev/.claude-tasks'
_LOG = sys.stderr


_BOOT_ID: Optional[str] = None


def _boot_id() -> str:
    """Identity of this pod boot, '' when it cannot be determined.

    Cached: every tool call in this process must agree, or the same task would
    read as wiped on one call and finished on the next.
    """
    global _BOOT_ID
    if _BOOT_ID is None:
        try:
            _BOOT_ID = (devcontainer.boot_id() or '') if devcontainer else ''
        except Exception as e:   # pragma: no cover - defensive
            _log(f'boot_id unavailable: {e}')
            _BOOT_ID = ''
    return _BOOT_ID


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


# Resource guards. The agent-orchestrator MCP is available to every agent —
# including spawned ones — so without limits a recursive or looping agent
# could fork-bomb the (shared, multi-tenant) pod and burn unbounded API
# tokens. Overridable via env for ops tuning.
MAX_CONCURRENT_SUBAGENTS = _int_env('KC_MAX_SUBAGENTS', 8)
MAX_SPAWN_DEPTH = _int_env('KC_MAX_SPAWN_DEPTH', 3)
# Cap the output returned to the model when no explicit tail is requested,
# so a long-running agent's unbounded pane log can't blow up a response.
MAX_OUTPUT_BYTES = 256 * 1024


# ───────────────────────────────────────────────────────────────────────────
# Logging
# ───────────────────────────────────────────────────────────────────────────

def _log(msg: str) -> None:
    try:
        _LOG.write(f'[mcp_agent_orch] {msg}\n')
        _LOG.flush()
    except Exception:
        pass


# ───────────────────────────────────────────────────────────────────────────
# JSON-RPC framing
# ───────────────────────────────────────────────────────────────────────────
_OUT = sys.stdout


def _send(msg: Dict[str, Any]) -> None:
    line = json.dumps(msg, ensure_ascii=False, separators=(',', ':'))
    _OUT.write(line)
    _OUT.write('\n')
    _OUT.flush()


def _error(id_val: Any, code: int, message: str, data: Any = None) -> None:
    err: Dict[str, Any] = {'code': code, 'message': message}
    if data is not None:
        err['data'] = data
    _send({'jsonrpc': '2.0', 'id': id_val, 'error': err})


# ───────────────────────────────────────────────────────────────────────────
# Helpers
# ───────────────────────────────────────────────────────────────────────────

def _shell_quote(s: str) -> str:
    """Minimal safe quoting for bash -c argument injection."""
    if not s:
        return "''"
    if all(c.isalnum() or c in '/._-@:' for c in s):
        return s
    return "'" + s.replace("'", "'\\''") + "'"


def _task_dir(task_id: str) -> str:
    return os.path.join(TASKS_DIR, task_id)


def _meta_path(task_dir: str) -> str:
    return os.path.join(task_dir, 'task.json')


def _read_meta(task_dir: str) -> Optional[Dict[str, Any]]:
    path = _meta_path(task_dir)
    try:
        with open(path, 'r') as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def _write_meta(task_dir: str, meta: Dict[str, Any]) -> bool:
    path = _meta_path(task_dir)
    try:
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(meta, f, indent=2)
        os.rename(tmp, path)
        return True
    except OSError as e:
        _log(f'write_meta failed: {e}')
        return False


def _update_meta(task_dir: str, mutate) -> Optional[Dict[str, Any]]:
    """Read-modify-write an existing task.json under the task lock. Returns
    the file as it now stands, None if it is gone or could not be updated."""
    try:
        return task_status.atomic_update_meta(task_dir, mutate)
    except (OSError, ValueError) as e:
        _log(f'update_meta failed: {e}')
        return None


def _transition(task_dir: str, to: str, fields: Optional[Dict[str, Any]] = None,
                record=None):
    """End a sub-agent with status `to`. Returns `(meta, moved)`.

    The orchestrator's half of ClaudeTaskManager._transition: same table, same
    lock, so a terminal status never changes no matter which process got there
    first. `meta` is task.json as it now stands (None if it could not be
    updated) and `moved` says whether THIS call made the change. `record(m)`
    runs under the lock whether or not the status can move; `fields` are set
    only when it does.
    """
    moved = False

    def mutate(m):
        nonlocal moved
        if record is not None:
            record(m)
        if not task_status.can_transition(m.get('status'), to):
            return record is not None  # keep only what `record` wrote
        m['status'] = to
        m.update(fields or {})
        m.pop('waiting_for_input', None)
        m.pop('last_input_prompt', None)
        m.pop('waiting_reason', None)
        moved = True

    return _update_meta(task_dir, mutate), moved


def _adopt_meta(meta: Dict[str, Any], fresh: Optional[Dict[str, Any]]) -> None:
    """Make a caller's in-memory task match what is on disk, including when
    another writer got there first."""
    if fresh is not None:
        meta.clear()
        meta.update(fresh)


def _reconcile_status(meta: Dict[str, Any], task_dir: str) -> None:
    """Settle a dead session's status: completed | error | terminated."""
    if meta.get('status') not in task_status.LIVE_STATUSES:
        return
    session = meta.get('tmux_session', '')
    if not session:
        return
    check = subprocess.run(
        ['tmux', 'has-session', '-t', session],
        capture_output=True, text=True,
    )
    if check.returncode != 0:
        # Session gone → the wrapped CLI exited. Read the exit code the
        # spawn wrapper persisted so a crash (non-zero) is reported as
        # 'error' instead of being indistinguishable from a clean finish.
        exit_code = _read_exit_code(task_dir)
        boot, task_boot = _boot_id(), meta.get('boot_id') or ''
        now = time.time()
        fields: Dict[str, Any] = {'finished_at': now}
        if exit_code is not None and exit_code != 0:
            to = 'error'
            fields['error'] = f'agent exited with code {exit_code}'
            # Its provider refused it (#1142): say which and how to fix it,
            # so the parent can tell the user instead of retrying blind.
            auth = provider_auth.for_build(meta, provider_auth.output_tail(task_dir), now)
            if auth:
                fields['auth_required'] = auth
        elif exit_code is None and boot and task_boot and task_boot != boot:
            # No exit code AND the boot that launched it is gone: the pod
            # restarted and took the tmux session with it, so this agent never
            # ran to the end and never reported (#792). Its own status because
            # the recovery differs — a `completed` agent's work is done, a
            # `terminated` one's is unfinished and possibly uncommitted, and an
            # orchestrator has to be able to tell. The exit-code check comes
            # first deliberately: a wrapper that got far enough to write one
            # DID finish, restart or no restart.
            to = 'terminated'
            fields.update(
                error='terminated by a pod restart before it finished',
                terminated_at=now, termination_reason='pod_restart')
        else:
            to = 'completed'
        if exit_code is not None:
            fields['exit_code'] = exit_code
        updated, _ = _transition(task_dir, to, fields=fields)
        _adopt_meta(meta, updated)
        return
    # Alive, but born in an earlier boot (an older image never stamped one):
    # adopt it so the NEXT restart is still detectable. One write per boot.
    boot = _boot_id()
    if boot and (meta.get('boot_id') or '') != boot:
        def adopt(m):
            m['boot_id'] = boot

        _adopt_meta(meta, _update_meta(task_dir, adopt))


def _session_is_alive(session_name: str) -> bool:
    r = subprocess.run(
        ['tmux', 'has-session', '-t', session_name],
        capture_output=True, text=True,
    )
    return r.returncode == 0


def _output_log_path(task_dir: str) -> str:
    return os.path.join(task_dir, 'output.log')


def _read_output(task_dir: str, tail: Optional[int] = None) -> str:
    log_path = _output_log_path(task_dir)
    if not os.path.isfile(log_path):
        return '(no output available)'
    try:
        with open(log_path, 'r', errors='replace') as f:
            if tail is not None:
                lines = f.readlines()
                return ''.join(lines[-tail:])
            # No tail requested: still cap the payload to the last
            # MAX_OUTPUT_BYTES so an unbounded log can't blow up the
            # response sent to the model.
            try:
                size = os.fstat(f.fileno()).st_size
                if size > MAX_OUTPUT_BYTES:
                    f.seek(size - MAX_OUTPUT_BYTES)
                    return '(…output truncated…)\n' + f.read()
            except OSError:
                pass
            return f.read()
    except OSError:
        return '(read error)'


def _exit_code_path(task_dir: str) -> str:
    return task_status.exit_code_path(task_dir)


def _read_exit_code(task_dir: str) -> Optional[int]:
    """Read the wrapped CLI's exit status, if it has been written yet."""
    return task_status.read_exit_code(task_dir)


def _current_depth() -> int:
    """Nesting depth of the agent calling this MCP server (0 = top level)."""
    return _int_env('KC_AGENT_DEPTH', 0)


def _count_live_agent_sessions() -> int:
    """Count live tmux sessions named like agent tasks (claude-<id>).

    Covers both dashboard-created and spawned agents, giving a conservative
    pod-wide cap rather than a per-parent one.
    """
    r = subprocess.run(
        ['tmux', 'list-sessions', '-F', '#{session_name}'],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        return 0
    return sum(1 for name in r.stdout.splitlines() if name.startswith('claude-'))


def _append_sub_task_id(parent_task_id: str, child_task_id: str) -> None:
    """Record child lineage on the parent's task.json (best-effort)."""
    def append(m):
        subs = m.get('sub_task_ids') or []
        if child_task_id in subs:
            return False
        subs.append(child_task_id)
        m['sub_task_ids'] = subs

    _update_meta(_task_dir(parent_task_id), append)


def _assistant_command(assistant: str, prompt: str = '', headless: bool = True) -> str:
    """Build the shell command that launches an assistant, from the runtime
    catalog (charts/workspace/runtimes.py, #604).

    headless=True → a one-shot 'print' invocation that takes the prompt on
    the command line and EXITS when finished, so completion is detectable via
    session death + exit code (the orchestration default). headless=False →
    the bare interactive REPL; the caller pastes the prompt afterwards. Used
    for long-lived sessions a human will attach to.

    A runtime is headless-capable exactly when its catalog entry declares a
    `headless_args` template — there is no longer a separate `_HEADLESS_CAPABLE`
    set that can disagree with the branch bodies, which is the drift #604 names:
    a runtime launchable interactively could silently fall back to `claude` in
    headless mode. Anything with no genuine one-shot interface (kc-harness reads
    stdin) declares `headless_args: None` and gets its REPL, prompt pasted.

    Sub-agents run autonomously with no human to approve tool calls, so the
    headless templates carry each CLI's skip-approval flag. They run inside
    the same isolated per-user workspace pod the dashboard already trusts.

    Unknown ids fall back to `claude`, as before.
    """
    # Capability is judged on the id as REQUESTED, before the unknown-id
    # fallback below: an id this workspace doesn't know is not headless-capable,
    # so it gets Claude's REPL with the prompt pasted rather than a headless
    # Claude run it never asked for. Same disposition as before #604.
    use_headless = headless and runtimes.is_headless_capable(assistant)
    entry = runtimes.RUNTIMES.get(assistant)
    if entry is None:
        assistant, entry = 'claude', runtimes.RUNTIMES['claude']
    template = entry['headless_args'] if use_headless else (
        entry.get('orch_launch_args') or entry['launch_args'])
    return runtimes.render(
        assistant, template,
        quote=_shell_quote,
        model=runtimes.resolve_model(assistant, orchestrator=True),
        prompt=prompt if use_headless else '',
        arg=runtimes.resolve_arg(assistant),
    )


def _wait_pane_ready(session_name: str, min_delay: float = 1.5,
                     timeout: float = 15.0, interval: float = 1.0) -> None:
    """Wait until an interactive REPL pane looks initialized before pasting.

    Heuristic: after a short minimum delay, sample the pane and consider it
    ready once it's non-empty and unchanged across two consecutive samples
    (settled), bailing at `timeout`. Replaces a brittle fixed sleep that
    dropped prompts when CLI init was slow (first run / model download).
    """
    time.sleep(min_delay)
    deadline = time.time() + timeout
    prev = None
    while time.time() < deadline:
        r = subprocess.run(['tmux', 'capture-pane', '-p', '-t', session_name],
                           capture_output=True, text=True)
        cur = r.stdout.strip()
        if cur and cur == prev:
            return
        prev = cur
        time.sleep(interval)


# ───────────────────────────────────────────────────────────────────────────
# Tool implementations
# ───────────────────────────────────────────────────────────────────────────

# Derived from the runtime catalog (runtimes.py, #604) rather than re-listing
# the ids: this feeds the `spawn_agent` tool's `assistant` enum, and an enum
# that disagreed with what _assistant_command can actually launch is precisely
# the drift the catalog removes — an id accepted by the schema but with no
# command behind it, or a launchable runtime no agent can ask for.
# Opt-in runtimes the workspace didn't enable (LibreFang, #754) are left out
# entirely: a disabled runtime must be ABSENT from the options, not offered and
# then refused. Read at import, which is per MCP-server launch — the same
# lifetime as the env the flag arrives in.
_ASSISTANTS_LIST = [
    {'id': rid, 'label': entry['label']}
    for rid, entry in runtimes.RUNTIMES.items()
    if runtimes.is_enabled(rid)
]


def _tool_spawn_agent(args: Dict[str, Any]) -> Dict[str, Any]:
    """Spawn a sub-agent task in a new tmux session."""
    prompt = (args.get('prompt') or '').strip()
    if not prompt:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'prompt is required'}]}

    # No explicit assistant → honour the workspace default (KC_DEFAULT_ASSISTANT,
    # #395) so sub-agents on a trial workspace run on the free assistant too.
    # Only set on workspaces that opted in; vanilla leaves it unset and keeps the
    # historical 'ante' fallback (a keyless, always-available CLI).
    assistant = args.get('assistant') or os.environ.get('KC_DEFAULT_ASSISTANT') or 'ante'
    # Opt-in runtimes (#754): the tool's enum already omits one this workspace
    # didn't enable, but an MCP client may send any string — and for LibreFang
    # the flag also gates the boot-time setup, so launching it anyway would
    # spawn a session whose CLI has no config and no daemon. Refuse with the
    # reason instead, and say what this workspace does offer.
    if not runtimes.is_enabled(assistant):
        return {'isError': True, 'content': [{'type': 'text', 'text':
            f'spawn refused: the {assistant!r} assistant is not enabled in '
            'this workspace. Available: '
            + ', '.join(a['id'] for a in _ASSISTANTS_LIST) + '.'}]}
    # Default the sub-agent's working directory to the SPAWNING agent's cwd.
    # This MCP server is a stdio subprocess of the parent CLI, so os.getcwd()
    # is the directory the parent was launched in (its project) — a far better
    # default than a hardcoded path. Fall back to /home/dev if the requested
    # or inherited directory doesn't exist, so a bad value can't make the
    # sub-agent's `cd` fail and kill the session before it starts.
    workdir = (args.get('workdir') or '').strip()
    if not workdir:
        try:
            workdir = os.getcwd()
        except OSError:
            workdir = '/home/dev'
    if not os.path.isdir(workdir):
        workdir = '/home/dev'
    parent_task_id = args.get('parent_task_id') or os.environ.get('KC_TASK_ID')

    # Headless one-shot is the orchestration default: the agent exits when
    # done, so completion is detectable. 'interactive' keeps a long-lived
    # REPL for human attach. Assistants without a headless mode (kc-harness)
    # fall back to interactive regardless.
    requested_interactive = args.get('mode') == 'interactive'
    use_headless = (not requested_interactive) and runtimes.is_headless_capable(assistant)
    mode = 'headless' if use_headless else 'interactive'

    # Depth guard: refuse to spawn beyond MAX_SPAWN_DEPTH so a recursive
    # agent (a spawned agent that itself spawns) can't fork-bomb the pod
    # or burn unbounded API tokens. Depth is inherited via KC_AGENT_DEPTH.
    depth = _current_depth()
    if depth >= MAX_SPAWN_DEPTH:
        return {'isError': True, 'content': [{'type': 'text', 'text':
            f'spawn refused: max nesting depth {MAX_SPAWN_DEPTH} reached '
            f'(current depth {depth}). Do the work in this agent instead.'}]}

    # Concurrency guard: cap simultaneously-live agent sessions to protect
    # the shared pod's CPU/memory.
    live = _count_live_agent_sessions()
    if live >= MAX_CONCURRENT_SUBAGENTS:
        return {'isError': True, 'content': [{'type': 'text', 'text':
            f'spawn refused: {live} agent sessions already running '
            f'(max {MAX_CONCURRENT_SUBAGENTS}). Wait for some to finish.'}]}

    task_id = f"{int(time.time())}-{secrets.token_hex(4)}"
    session_name = f'claude-{task_id}'

    # Isolation (#701): the sub-agent gets its own worktree of the parent's
    # repository, branched from the parent's current commit, so a parent that
    # fans out N workers does not get N agents editing one checkout. Created
    # BEFORE the task directory, so a refusal leaves nothing behind.
    wt = None
    source_workdir = workdir
    if args.get('isolate') is True:
        wt, refusal = _isolate(workdir, task_id, (args.get('base_ref') or '').strip())
        if refusal:
            return {'isError': True, 'content': [{'type': 'text', 'text': refusal}]}
        workdir = wt['cwd']
        prompt = worktrees.isolation_note(wt) + prompt

    task_dir = _task_dir(task_id)
    os.makedirs(task_dir, mode=0o700, exist_ok=True)

    meta: Dict[str, Any] = {
        'task_id': task_id,
        'session_id': str(uuid.uuid4()),
        'prompt': prompt,
        # A recognizable name so spawned agents read as sub-agents (not
        # human tasks) in the flat dashboard list; the prompt drops to the
        # row subtitle. The dashboard also badges these via parent_task_id.
        'name': f'↳ sub-agent · {assistant}',
        'workdir': workdir,
        'status': 'running',
        'created_at': time.time(),
        # The boot that launched this sub-agent (#792) — what tells a session
        # that ended from one the pod restart wiped.
        'boot_id': _boot_id(),
        'tmux_session': session_name,
        'assistant': assistant,
        'mode': mode,
        'parent_task_id': parent_task_id,
        'depth': depth + 1,
        'sub_task_ids': [],
    }
    if wt:
        meta['worktree'] = worktrees.task_meta(wt, source_workdir)

    if not _write_meta(task_dir, meta):
        # No tmux session yet; only an isolated worktree to take back.
        _rollback_worktree(wt)
        return {'isError': True, 'content': [{'type': 'text', 'text': 'Failed to write task metadata'}]}

    # Write prompt file
    prompt_file = os.path.join(task_dir, 'prompt.txt')
    try:
        with open(prompt_file, 'w') as f:
            f.write(prompt)
    except OSError as e:
        _rollback_worktree(wt)
        return {'isError': True, 'content': [{'type': 'text', 'text': f'Failed to write prompt: {e}'}]}

    # Build the CLI command. In headless mode the prompt is on the command
    # line and the CLI exits when done; interactive mode launches the bare
    # REPL and the prompt is pasted below. Either way we wrap so the CLI's
    # exit status is persisted when the session ends — lets _reconcile_status
    # tell a crash (non-zero) apart from a clean finish.
    cli_cmd = _assistant_command(assistant, prompt, headless=use_headless)
    shell_cmd = task_status.launch_shell_command(workdir, cli_cmd, task_dir)

    # Spawn tmux session. KC_AGENT_DEPTH is bumped so the spawned agent's
    # own orchestrator MCP enforces the depth cap one level deeper.
    wt_env = []
    for k, v in (worktrees.session_env(wt) if wt else {}).items():
        wt_env += ['-e', f'{k}={v}']
    tmux_result = worktrees.launch_writer(workdir,
        ['tmux', 'new-session', '-d',
         '-s', session_name,
         '-x', '220', '-y', '50',
         '-e', f'KC_TASK_ID={task_id}',
         '-e', f'KC_AGENT_DEPTH={depth + 1}',
         *wt_env,
         'bash', '-lc', shell_cmd],
        runner=subprocess.run, capture_output=True, text=True,
    )
    if tmux_result.returncode != 0:
        record = None
        if wt and wt.get('created'):
            # Nothing ran in it: take it back, and say so on the record.
            _rollback_worktree(wt)
            rollback = {'removed_at': time.time(), 'rollback': True}
            record = lambda m: m.get('worktree', {}).update(rollback)
        _transition(task_dir, 'error', record=record,
                    fields={'error': tmux_result.stderr.strip()})
        return {'isError': True, 'content': [{'type': 'text', 'text': f'tmux failed: {tmux_result.stderr.strip()}'}]}

    # Pipe pane output to log file
    output_log = _output_log_path(task_dir)
    subprocess.run(
        ['tmux', 'pipe-pane', '-o', '-t', session_name,
         f'cat >> {_shell_quote(output_log)}'],
        capture_output=True, text=True,
    )

    # Record lineage on the parent so list_subagents and the dashboard can
    # surface the tree directly from the parent's task.json.
    if parent_task_id:
        _append_sub_task_id(parent_task_id, task_id)

    # Interactive mode only: paste the prompt once the REPL has initialized.
    # (Headless mode already carries the prompt on the command line.)
    if not use_headless:
        def _send_prompt():
            _wait_pane_ready(session_name)
            try:
                buf = f'prompt-{task_id}'
                subprocess.run(['tmux', 'load-buffer', '-b', buf, prompt_file],
                               capture_output=True, text=True, check=True)
                subprocess.run(['tmux', 'paste-buffer', '-b', buf, '-t', session_name],
                               capture_output=True, text=True, check=True)
                subprocess.run(['tmux', 'send-keys', '-t', session_name, 'Enter'],
                               capture_output=True, text=True)
                subprocess.run(['tmux', 'delete-buffer', '-b', buf],
                               capture_output=True, text=True)
            except Exception as e:
                _log(f'prompt paste failed for {task_id}: {e}')

        threading.Thread(target=_send_prompt, daemon=True).start()

    result = {
        'task_id': task_id,
        'tmux_session': session_name,
        'status': 'running',
        'assistant': assistant,
        'mode': mode,
    }
    if wt:
        result['worktree'] = {'path': wt['path'], 'branch': wt['branch'],
                              'port': wt.get('port')}
        # Branches are shared by every worktree of a repository, so the
        # parent merges the sub-agent's committed work from its own checkout.
        result['merge_hint'] = (f'when it finishes, merge its committed work '
                                f'from your checkout: git merge {wt["branch"]}')
    return {'content': [{'type': 'text', 'text': json.dumps(result)}]}


def _isolate(workdir: str, task_id: str, base_ref: str):
    """`(info, None)` or `(None, message)` — a worktree for one sub-agent."""
    if worktrees is None:
        return None, ('spawn refused: isolation is not available in this '
                      'workspace; spawn without isolate')
    home = os.environ.get('KC_WORKSPACE_HOME') or '/home/dev'
    root = worktrees.default_root()
    occupied = worktrees.default_occupancy()
    try:
        repo = worktrees.resolve_repo(workdir, home_root=home, wt_root=root)
        info = worktrees.ensure(
            repo, f'sub-{task_id}', wt_root=root, base_ref=base_ref or None,
            task_id=task_id, created_by='orchestrator',
            max_worktrees=_int_env('KC_MAX_WORKTREES', 20),
            is_owner_live=worktrees.default_is_owner_live,
            occupied_by=occupied,
            reclaim=worktrees.reclaimer(
                root, is_owner_live=worktrees.default_is_owner_live,
                owner_meta=worktrees.default_owner_meta,
                grace_s=_int_env('KC_WORKTREE_GRACE_S', 600),
                gc_days=_int_env('KC_WORKTREE_GC_DAYS', 7),
                # Making room must never take a worktree a live task is
                # working in, owner recorded or not (#791).
                occupied_by=occupied))
    except worktrees.WorktreeError as e:
        return None, f'spawn refused: {e.message}'
    return info, None


def _rollback_worktree(info) -> None:
    """Take back a worktree a failed spawn created. Never raises."""
    if not info or worktrees is None:
        return
    try:
        worktrees.rollback(info)
    except Exception as e:
        _log(f'worktree rollback failed for {info.get("path")}: {e}')


def _tool_get_agent_status(args: Dict[str, Any]) -> Dict[str, Any]:
    """Get the current status of a spawned agent task."""
    task_id = args.get('task_id', '')
    if not task_id:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'task_id is required'}]}
    task_dir = _task_dir(task_id)
    meta = _read_meta(task_dir)
    if meta is None:
        return {'isError': True, 'content': [{'type': 'text', 'text': f'Task {task_id} not found'}]}
    _reconcile_status(meta, task_dir)
    payload: Dict[str, Any] = {
        'task_id': meta['task_id'],
        'status': meta.get('status', 'unknown'),
        'assistant': meta.get('assistant', 'claude'),
        'mode': meta.get('mode', 'interactive'),
        'exit_code': meta.get('exit_code'),
        'created_at': meta.get('created_at'),
        'finished_at': meta.get('finished_at'),
        # Set only on 'terminated' (#792), so a recovering orchestrator
        # does not have to infer the cause from the status alone.
        'termination_reason': meta.get('termination_reason'),
        # Set only on 'waiting-for-input': question | trust_dialog |
        # undelivered | idle. `idle` means no question was detected, not
        # that the agent is done.
        'waiting_reason': meta.get('waiting_reason'),
        # Set when its provider refused it for want of a sign-in (#1142):
        # {provider, label, reason, fixable_in, help, ...}. Retrying will
        # fail the same way until the user signs in.
        'auth_required': provider_auth.current(meta),
        'prompt': (meta.get('prompt', '') or '')[:200],
    }
    if worktree_conflicts is not None and isinstance(meta.get('worktree'), dict):
        ov = worktree_conflicts.safe_for_task(
            task_id, TASKS_DIR,
            on_error=lambda e: _log(f'overlap check failed for {task_id}: {e}'),
        )
        if ov is not None:
            payload['overlaps'] = ov
    return {
        'content': [{'type': 'text', 'text': json.dumps(payload)}],
    }


def _tool_list_subagents(args: Dict[str, Any]) -> Dict[str, Any]:
    """List all sub-agents spawned by a parent task."""
    parent_task_id = args.get('parent_task_id') or os.environ.get('KC_TASK_ID')
    if not parent_task_id:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'parent_task_id is required'}]}

    sub_tasks: List[Dict[str, Any]] = []
    all_metas: List[Dict[str, Any]] = []
    try:
        entries = sorted(os.listdir(TASKS_DIR), reverse=True)
    except OSError:
        entries = []

    for entry in entries:
        task_dir = os.path.join(TASKS_DIR, entry)
        meta_path = _meta_path(task_dir)
        if not os.path.isfile(meta_path):
            continue
        meta = _read_meta(task_dir)
        if meta is None:
            continue
        meta.setdefault('task_id', entry)
        all_metas.append(meta)
        if meta.get('parent_task_id') != parent_task_id:
            continue
        _reconcile_status(meta, task_dir)
        row: Dict[str, Any] = {
            'task_id': meta['task_id'],
            'status': meta.get('status', 'unknown'),
            'assistant': meta.get('assistant', 'claude'),
            'created_at': meta.get('created_at'),
            'finished_at': meta.get('finished_at'),
            'waiting_reason': meta.get('waiting_reason'),
            'prompt': (meta.get('prompt', '') or '')[:200],
        }
        if isinstance(meta.get('worktree'), dict):
            row['worktree_branch'] = meta['worktree'].get('branch')
        sub_tasks.append(row)

    overlaps_by_task: Dict[str, Any] = {}
    if worktree_conflicts is not None and all_metas:
        try:
            overlaps_by_task = worktree_conflicts.for_tasks(all_metas, include_empty=True)
        except Exception:
            overlaps_by_task = {}

    merge_order: List[Dict[str, Any]] = []
    for row in sub_tasks:
        ov = overlaps_by_task.get(row['task_id'])
        if ov is not None:
            row['overlaps'] = ov
            if not merge_order and ov.get('merge_order'):
                merge_order = ov['merge_order']

    result: Dict[str, Any] = {
        'sub_tasks': sub_tasks,
        'count': len(sub_tasks),
    }
    if merge_order:
        result['merge_order'] = merge_order

    return {
        'content': [{'type': 'text', 'text': json.dumps(result)}],
    }


def _tool_get_agent_output(args: Dict[str, Any]) -> Dict[str, Any]:
    """Get the output log from a spawned agent task."""
    task_id = args.get('task_id', '')
    if not task_id:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'task_id is required'}]}
    task_dir = _task_dir(task_id)
    meta = _read_meta(task_dir)
    if meta is None:
        return {'isError': True, 'content': [{'type': 'text', 'text': f'Task {task_id} not found'}]}
    _reconcile_status(meta, task_dir)
    tail = args.get('tail')
    output = _read_output(task_dir, tail=tail)
    return {
        'content': [{'type': 'text', 'text': json.dumps({
            'task_id': task_id,
            'status': meta.get('status', 'unknown'),
            'output': output,
        })}],
    }


def _tool_wait_for_agent(args: Dict[str, Any]) -> Dict[str, Any]:
    """Block until a spawned agent task completes, then return its output.

    Note: this blocks the server's single-threaded request loop for up to
    `timeout` seconds, so no other tool call on the same MCP connection is
    serviced meanwhile. That's fine for the usual one-call-at-a-time MCP
    client, but avoid very long timeouts.
    """
    task_id = args.get('task_id', '')
    if not task_id:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'task_id is required'}]}
    poll_interval = args.get('poll_interval', 2.0)
    timeout = args.get('timeout', 300.0)
    tail = args.get('tail', 100)
    task_dir = _task_dir(task_id)
    deadline = time.time() + timeout

    while time.time() < deadline:
        meta = _read_meta(task_dir)
        if meta is None:
            return {'isError': True, 'content': [{'type': 'text', 'text': f'Task {task_id} not found'}]}
        _reconcile_status(meta, task_dir)
        status = meta.get('status', 'unknown')
        if status not in task_status.LIVE_STATUSES:
            output = _read_output(task_dir, tail=tail)
            return {
                'content': [{'type': 'text', 'text': json.dumps({
                    'task_id': task_id,
                    'status': status,
                    'output': output,
                })}],
            }
        time.sleep(poll_interval)

    return {
        'content': [{'type': 'text', 'text': json.dumps({
            'task_id': task_id,
            'status': 'timeout',
            'error': f'Task did not complete within {timeout}s timeout',
        })}],
    }


def _tool_wait_for_agents(args: Dict[str, Any]) -> Dict[str, Any]:
    """Block until ALL listed agent tasks reach a terminal state (or timeout),
    then return per-task status + output tail.

    The fan-in barrier for the documented spawn-many → collect pattern: one
    poll loop covers every child, so a caller doesn't serially block on each
    (which would stall this single-threaded server). Unknown task_ids are
    reported (status 'not-found'), not fatal.
    """
    task_ids = args.get('task_ids')
    if not isinstance(task_ids, list) or not task_ids:
        return {'isError': True, 'content': [{'type': 'text',
                'text': 'task_ids (a non-empty array) is required'}]}
    task_ids = [str(t) for t in task_ids]
    poll_interval = args.get('poll_interval', 2.0)
    timeout = args.get('timeout', 300.0)
    tail = args.get('tail', 100)
    deadline = time.time() + timeout

    def snapshot(tid):
        task_dir = _task_dir(tid)
        meta = _read_meta(task_dir)
        if meta is None:
            return {'task_id': tid, 'status': 'not-found'}
        _reconcile_status(meta, task_dir)
        status = meta.get('status', 'unknown')
        entry = {'task_id': tid, 'status': status}
        if meta.get('waiting_reason'):
            entry['waiting_reason'] = meta['waiting_reason']
        if provider_auth.current(meta):
            entry['auth_required'] = meta['auth_required']
        if status not in task_status.LIVE_STATUSES:
            entry['exit_code'] = meta.get('exit_code')
            if status == 'terminated':
                entry['termination_reason'] = meta.get('termination_reason')
            entry['output'] = _read_output(task_dir, tail=tail)
        return entry

    while True:
        results = [snapshot(t) for t in task_ids]
        pending = [r for r in results if r['status'] in task_status.LIVE_STATUSES]
        if not pending:
            return {'content': [{'type': 'text', 'text': json.dumps({
                'results': results, 'count': len(results), 'all_complete': True,
            })}]}
        if time.time() >= deadline:
            return {'content': [{'type': 'text', 'text': json.dumps({
                'results': results, 'count': len(results), 'all_complete': False,
                'timed_out': [r['task_id'] for r in pending],
            })}]}
        time.sleep(poll_interval)


def _tool_kill_agent(args: Dict[str, Any]) -> Dict[str, Any]:
    """Kill a spawned agent task. A finished one keeps the status it finished
    with, and that status is what comes back."""
    task_id = args.get('task_id', '')
    if not task_id:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'task_id is required'}]}
    task_dir = _task_dir(task_id)
    meta = _read_meta(task_dir)
    if meta is None:
        return {'isError': True, 'content': [{'type': 'text', 'text': f'Task {task_id} not found'}]}

    # Status first, so a reconcile can't mistake the session vanishing for a
    # finish. The kill is attempted even when the status could not move: a
    # crash between these two steps leaves a session only a retry can clean up.
    prev_status = meta.get('status') or 'unknown'
    updated, moved = _transition(task_dir, 'killed',
                                 fields={'killed_at': time.time()})
    session_name = (updated or meta).get('tmux_session', f'claude-{task_id}')
    subprocess.run(['tmux', 'kill-session', '-t', session_name],
                   capture_output=True, text=True)
    if _ti is not None and moved:
        _ti.record_event(
            task_dir, 'kill', actor='orchestrator',
            detail={'prev_status': prev_status, 'reason': str(args.get('reason') or '')[:200]},
        )
    status = updated.get('status', 'unknown') if updated else 'killed'
    return {
        'content': [{'type': 'text', 'text': json.dumps({
            'task_id': task_id,
            'status': status,
        })}],
    }


def _tool_report_outcome(args: Dict[str, Any]) -> Dict[str, Any]:
    """Record a Build's structured outcome report and cross-check it against
    the Build's tool trace (#951)."""
    if task_outcome is None:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'task_outcome module unavailable'}]}
    if not isinstance(args, dict):
        return {'isError': True, 'content': [{'type': 'text', 'text': 'arguments must be an object'}]}
    task_id = str(args.get('task_id') or os.environ.get('KC_TASK_ID') or '').strip()
    if not task_id or '/' in task_id or '\\' in task_id or '..' in task_id:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'task_id is required (or run inside a Build with KC_TASK_ID set)'}]}
    task_dir = os.path.join(TASKS_DIR, task_id)
    if not os.path.isfile(_meta_path(task_dir)):
        return {'isError': True, 'content': [{'type': 'text', 'text': f'Task not found: {task_id}'}]}
    try:
        report = task_outcome.validate_report(args)
    except task_outcome.OutcomeError as e:
        return {'isError': True, 'content': [{'type': 'text', 'text': e.detail}]}

    rows = tool_trace.load_trace(task_dir) if tool_trace is not None else []
    evaluated: Dict[str, Any] = {}

    def mutate(m):
        m['outcome_report'] = report
        if report.get('failure_class'):
            m['failure_class'] = report['failure_class']
        out = task_outcome.evaluate_outcome(m, rows)
        if out is not None:
            m['outcome'] = out
            evaluated.update(out)

    updated = _update_meta(task_dir, mutate)
    if updated is None:
        return {'isError': True, 'content': [{'type': 'text', 'text': f'Failed to update task {task_id}'}]}
    return {
        'content': [{'type': 'text', 'text': json.dumps({
            'task_id': task_id,
            'outcome': updated.get('outcome') or evaluated,
            'outcome_report': report,
        })}],
    }


PROJECTS_DIR = '/home/dev/.claude-projects'


def _load_project_cfg(project_id: str) -> Optional[Dict[str, Any]]:
    if not project_id or '/' in project_id or '..' in project_id:
        return None
    path = os.path.join(PROJECTS_DIR, f'{project_id}.json')
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def _tool_run_checks(args: Dict[str, Any]) -> Dict[str, Any]:
    """Run the project's confirmed checks in this Build's worktree (#952)."""
    if check_registry is None:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'check_registry module unavailable'}]}
    if not isinstance(args, dict):
        return {'isError': True, 'content': [{'type': 'text', 'text': 'arguments must be an object'}]}
    task_id = str(args.get('task_id') or os.environ.get('KC_TASK_ID') or '').strip()
    if not task_id or '/' in task_id or '\\' in task_id or '..' in task_id:
        return {'isError': True, 'content': [{'type': 'text', 'text': 'task_id is required (or run inside a Build with KC_TASK_ID set)'}]}
    names = args.get('names')
    if names is not None and not isinstance(names, list):
        return {'isError': True, 'content': [{'type': 'text', 'text': 'names must be a list of check names'}]}
    res, err, _ = check_registry.run_task_checks_on_disk(
        TASKS_DIR, task_id, names=names,
        atomic_update_meta=_update_meta,
        get_project_fn=_load_project_cfg,
    )
    if err:
        return {'isError': True, 'content': [{'type': 'text', 'text': err}]}
    return {'content': [{'type': 'text', 'text': json.dumps(res)}]}


# ───────────────────────────────────────────────────────────────────────────
# Tool registry
# ───────────────────────────────────────────────────────────────────────────
TOOLS: Dict[str, Any] = {
    'spawn_agent': {
        'handler': _tool_spawn_agent,
        'schema': {
            'name': 'spawn_agent',
            'description': 'Spawn a new sub-agent task in a tmux session. '
                           'Returns immediately with a task_id; use '
                           'get_agent_status / wait_for_agent to monitor. '
                           'Defaults to headless mode: the agent runs the '
                           'prompt to completion and exits, so wait_for_agent '
                           'returns its result. Capped by depth and '
                           'concurrency. Tell every sub-agent that writes code '
                           'to commit and push the moment it compiles, before '
                           'validating: this pod can restart, and a restart '
                           "loses uncommitted work and the agent's report "
                           'while a pushed branch survives (#792).',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'prompt': {'type': 'string', 'description': 'The task prompt/instructions'},
                    'assistant': {
                        'type': 'string',
                        'description': 'Which agent to spawn. Omit to use the '
                                       'workspace default assistant.',
                        # Derived, not re-listed: the hand-written copy of
                        # this id set could disagree with what the workspace
                        # actually offers, which is exactly what an opt-in
                        # runtime (#754) made possible.
                        'enum': [a['id'] for a in _ASSISTANTS_LIST],
                    },
                    'mode': {
                        'type': 'string',
                        'description': 'headless (default): one-shot, agent exits when done '
                                       'so completion is detectable. interactive: long-lived '
                                       'REPL for human attach. kc-harness is always interactive.',
                        'enum': ['headless', 'interactive'],
                        'default': 'headless',
                    },
                    'workdir': {'type': 'string', 'description': "Working directory for the sub-agent. Defaults to the spawning agent's own working directory (its project); pass an absolute path to override."},
                    'isolate': {'type': 'boolean', 'description': 'true: run the sub-agent in its OWN git worktree of that repository, on its own kc/sub-<id> branch with its own $PORT, branched from your current commit (commit first: uncommitted work is not carried over). Use when fanning out several agents over one repo so they cannot overwrite each other, then merge their branches.'},
                    'base_ref': {'type': 'string', 'description': 'With isolate: the branch, tag or commit to branch from instead of your current commit.'},
                    'parent_task_id': {'type': 'string', 'description': 'Parent task for lineage tracking (auto-inherited from env)'},
                },
                'required': ['prompt'],
            },
        },
    },
    'get_agent_status': {
        'handler': _tool_get_agent_status,
        'schema': {
            'name': 'get_agent_status',
            'description': 'Get the current status of a spawned agent task. '
                           'While waiting-for-input it also has waiting_reason '
                           '(question, trust_dialog, undelivered, or idle, '
                           'which means no question was detected, not done). '
                           'Statuses: '
                           'running, waiting-for-input, completed, error, '
                           'killed, or terminated — the last meaning a pod '
                           'restart wiped its session before it finished, so '
                           'its work is unfinished and its report never came. '
                           'Never treat terminated as success: re-run it, or '
                           'pick up whatever it pushed.',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'task_id': {'type': 'string', 'description': 'The task ID from spawn_agent'},
                },
                'required': ['task_id'],
            },
        },
    },
    'list_subagents': {
        'handler': _tool_list_subagents,
        'schema': {
            'name': 'list_subagents',
            'description': 'List all sub-agents spawned by a parent task.',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'parent_task_id': {'type': 'string', 'description': 'Parent task ID (defaults to current task from env)'},
                },
            },
        },
    },
    'get_agent_output': {
        'handler': _tool_get_agent_output,
        'schema': {
            'name': 'get_agent_output',
            'description': 'Get the full output log from a spawned agent task.',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'task_id': {'type': 'string', 'description': 'The task ID from spawn_agent'},
                    'tail': {'type': 'number', 'description': 'Only return last N lines', 'default': None},
                },
                'required': ['task_id'],
            },
        },
    },
    'wait_for_agent': {
        'handler': _tool_wait_for_agent,
        'schema': {
            'name': 'wait_for_agent',
            'description': 'Block until a spawned agent completes, then return its output. '
                           'Use for sequential orchestration patterns.',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'task_id': {'type': 'string', 'description': 'The task ID from spawn_agent'},
                    'timeout': {'type': 'number', 'description': 'Max seconds to wait', 'default': 300},
                    'poll_interval': {'type': 'number', 'description': 'Poll frequency in seconds', 'default': 2},
                    'tail': {'type': 'number', 'description': 'Lines of output to return', 'default': 100},
                },
                'required': ['task_id'],
            },
        },
    },
    'wait_for_agents': {
        'handler': _tool_wait_for_agents,
        'schema': {
            'name': 'wait_for_agents',
            'description': 'Block until ALL listed agents complete (or timeout), then '
                           'return per-task status + output. The fan-in barrier for '
                           'parallel fan-out → collect — one wait covers every child '
                           'instead of N serial wait_for_agent calls.',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'task_ids': {'type': 'array', 'items': {'type': 'string'},
                                 'description': 'Task IDs from spawn_agent to wait on'},
                    'timeout': {'type': 'number', 'description': 'Max seconds to wait', 'default': 300},
                    'poll_interval': {'type': 'number', 'description': 'Poll frequency in seconds', 'default': 2},
                    'tail': {'type': 'number', 'description': 'Lines of output per task', 'default': 100},
                },
                'required': ['task_ids'],
            },
        },
    },
    'kill_agent': {
        'handler': _tool_kill_agent,
        'schema': {
            'name': 'kill_agent',
            'description': 'Kill a running spawned agent task. Safe on a '
                           'finished agent: nothing changes and it returns '
                           'the status the agent finished with.',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'task_id': {'type': 'string', 'description': 'The task ID from spawn_agent'},
                },
                'required': ['task_id'],
            },
        },
    },
    'report_outcome': {
        'handler': _tool_report_outcome,
        'schema': {
            'name': 'report_outcome',
            'description': 'Report the structured verification outcome of this Build '
                           '(defaults to $KC_TASK_ID). The server deterministically '
                           'cross-checks claimed checks against tool_trace.jsonl after '
                           'the last edit. failure_class and attribution are required '
                           'whenever claim != "done".',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'task_id': {'type': 'string', 'description': 'Build task ID (defaults to $KC_TASK_ID)'},
                    'claim': {'type': 'string', 'enum': ['done', 'partial', 'blocked', 'failed']},
                    'requirements': {
                        'type': 'array',
                        'items': {
                            'type': 'object',
                            'properties': {
                                'text': {'type': 'string'},
                                'evidence': {'type': 'array', 'items': {'type': 'string'}},
                                'status': {'type': 'string', 'enum': ['met', 'unmet', 'unverified']},
                            },
                            'required': ['text', 'status'],
                        },
                    },
                    'checks': {
                        'type': 'array',
                        'items': {
                            'type': 'object',
                            'properties': {
                                'cmd': {'type': 'string'},
                                'exit_code': {'type': ['integer', 'null']},
                                'timed_out': {'type': 'boolean'},
                            },
                            'required': ['cmd'],
                        },
                    },
                    'limitations': {'type': 'array', 'items': {'type': 'string'}},
                    'failure_class': {
                        'type': 'string',
                        'enum': ['context', 'tool', 'feedback', 'verify', 'recovery', 'entropy', 'model', 'unknown'],
                    },
                    'attribution': {'type': 'string', 'description': 'Required when claim != done: observed X, expected Y, because Z'},
                },
                'required': ['claim'],
            },
        },
    },
    'run_checks': {
        'handler': _tool_run_checks,
        'schema': {
            'name': 'run_checks',
            'description': 'Run the project\'s confirmed checks (.kc/checks.yaml or project checks) '
                           'in this Build\'s worktree with their configured timeouts. Returns '
                           '{name, exit_code, duration_ms, timed_out, tail} per check and records '
                           'the results as verification evidence for report_outcome (#952).',
            'inputSchema': {
                'type': 'object',
                'properties': {
                    'task_id': {'type': 'string', 'description': 'Build task ID (defaults to $KC_TASK_ID)'},
                    'names': {
                        'type': 'array',
                        'items': {'type': 'string'},
                        'description': 'Optional subset of check names to run; omit to run all confirmed checks.',
                    },
                },
            },
        },
    },
}


# ───────────────────────────────────────────────────────────────────────────
# MCP dispatch
# ───────────────────────────────────────────────────────────────────────────

PROTOCOL_VERSION = '2024-11-05'
SUPPORTED_PROTOCOL_VERSIONS = ['2024-11-05', '2026-07-28']


def _negotiate_protocol_version(params: Any) -> str:
    """Echo back the protocol version the client asked for, when we speak it.

    The 2026-07-28 revision dropped the initialize handshake and moves the
    version onto `_meta`, so read both spellings. Anything we don't speak —
    or nothing at all — falls back to the version every shipping client
    (Claude Code, Codex, OpenCode, Ante) negotiates today.
    """
    want = None
    if isinstance(params, dict):
        want = params.get('protocolVersion')
        if not isinstance(want, str):
            meta = params.get('_meta')
            if isinstance(meta, dict):
                want = meta.get('io.modelcontextprotocol/protocolVersion')
    if isinstance(want, str) and want in SUPPORTED_PROTOCOL_VERSIONS:
        return want
    return PROTOCOL_VERSION


def _server_descriptor(params: Any) -> Dict[str, Any]:
    """The identity payload shared by `initialize` and `server/discover`."""
    return {
        'protocolVersion': _negotiate_protocol_version(params),
        'capabilities': {'tools': {}},
        'serverInfo': {'name': 'agent-orchestrator', 'version': '0.1.0'},
    }


def _handle_initialize(id_val: Any, params: Any) -> None:
    _send({'jsonrpc': '2.0', 'id': id_val, 'result': _server_descriptor(params)})


def _handle_discover(id_val: Any, params: Any) -> None:
    """`server/discover` (2026-07-28) — initialize's payload, no handshake.

    The stateless protocol has no handshake to carry the version, so the
    result also lists every version this server speaks.
    """
    result = _server_descriptor(params)
    result['supportedProtocolVersions'] = list(SUPPORTED_PROTOCOL_VERSIONS)
    _send({'jsonrpc': '2.0', 'id': id_val, 'result': result})


def _handle_list_tools(id_val: Any, params: Any) -> None:
    _send({
        'jsonrpc': '2.0',
        'id': id_val,
        'result': {
            'tools': [t['schema'] for t in TOOLS.values()],
        },
    })


def _handle_call_tool(id_val: Any, params: Any) -> None:
    if not isinstance(params, dict):
        _error(id_val, -32602, 'params must be an object')
        return
    name = params.get('name', '')
    args = params.get('arguments', {})
    tool = TOOLS.get(name)
    if tool is None:
        _error(id_val, -32601, f'Unknown tool: {name}')
        return
    try:
        result = tool['handler'](args)
        _send({'jsonrpc': '2.0', 'id': id_val, 'result': result})
    except Exception as e:
        _log(f'tool {name} error: {traceback.format_exc()}')
        _send({
            'jsonrpc': '2.0',
            'id': id_val,
            'result': {'isError': True, 'content': [{'type': 'text', 'text': f'{type(e).__name__}: {e}'}]},
        })


_HANDLERS = {
    'initialize': _handle_initialize,
    'server/discover': _handle_discover,
    'listTools': _handle_list_tools,
    'tools/list': _handle_list_tools,
    'tools/call': _handle_call_tool,
}


# ───────────────────────────────────────────────────────────────────────────
# Main loop
# ───────────────────────────────────────────────────────────────────────────

def main() -> int:
    _log('started')
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            _log(f'invalid JSON: {e} — line={line[:200]!r}')
            continue
        if not isinstance(msg, dict):
            continue
        method = msg.get('method', '')
        id_val = msg.get('id')
        params = msg.get('params')
        # Notifications (no id, e.g. notifications/initialized) need no reply —
        # JSON-RPC forbids responding to them at all.
        if id_val is None and method.startswith('notifications/'):
            continue
        handler = _HANDLERS.get(method)
        if handler:
            handler(id_val, params)
        elif id_val is not None:
            _error(id_val, -32601, f'Method not found: {method}')
    _log('exiting on EOF')
    return 0


if __name__ == '__main__':
    sys.exit(main())