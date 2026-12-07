"""Structured tool/action trace & privileged-ops audit for Builds (#950).

Part of the harness-evidence epic (#948, arXiv:2605.13357 P2: traceable
mediation). Builds run an interactive Claude CLI in a tmux pane with a pinned
``--session-id`` (#574), so the Claude JSONL transcript sits at a known path
and is already scanned incrementally by ``token_usage._scan_file``.

This module hooks into that same incremental pass (zero extra transcript reads)
to derive three deterministic artefacts per Build:

1. ``tool_trace.jsonl`` in the task directory — one compact JSON row per tool
   call, paired with its ``tool_result`` (``duration_ms``, ``is_error``,
   ``interrupted``, Bash ``exit_code``, ``files``, deterministic ``action``
   class, clipped one-line ``summary``). Never stores full file contents, and
   strictly bounded to ``MAX_TRACE_ROWS`` rows so a 10k-call Build cannot bloat
   the task directory.
2. ``trace`` summary counts on ``task.json``:
   ``{coverage, tool_calls, tool_errors, interrupted, edits, runs,
   last_edit_at, last_run_at, by_action, truncated}``.
   Non-Claude assistants without transcript ingestion are stamped
   ``coverage: 'none'`` rather than an empty, falsely clean trace.
3. ``privileged_ops[]`` on ``task.json`` (bounded to ``MAX_PRIVILEGED_OPS``):
   rows matching a deterministic high-risk pattern list (``rm -rf``,
   ``git push --force/-f``, ``git reset --hard``, ``sudo``,
   ``kubectl delete|apply``, ``docker push``, ``npm publish``,
   ``curl/wget ... | sh``, writes outside the Build's workdir/worktree) so a
   skip-permissions (``auto_approve``) Build can be audited at a glance.

It also projects ``tool_trace.jsonl`` into the exact ``build_activity`` shape
used by Hypervisor chats and the Mission Control detail drawer, so Builds and
chats render identically.

## Robustness & Idempotency

* Never raises on malformed transcripts, missing files or bad inputs.
* Only reads ``tool_use`` from ``assistant`` records and ``tool_result`` from
  ``user`` records (ignoring Claude's ``api-request-blob`` echoes, which repeat
  older content blocks without timestamps).
* Re-ingest is idempotent: per-file running state + ``on_reset`` callbacks keep
  re-scans, appended polls (including calls whose result arrives on a later
  poll) and cold rescans after losing resume state converging to the same
  counts, rows and privileged-ops list.
"""

from datetime import datetime, timezone
import json
import os
import re
import shlex
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ── constants & bounds ───────────────────────────────────────────────────────

TRACE_FILENAME = 'tool_trace.jsonl'

COVERAGE_MEASURED = 'measured'
COVERAGE_NONE = 'none'
COVERAGE_NO_SESSION = 'no_session_id'

#: Hard cap on rows retained in tool_trace.jsonl per Build so a 10k-call Build
#: cannot bloat the task directory. Counts in task.json still reflect every
#: call observed across the transcript.
MAX_TRACE_ROWS = 2000

#: Maximum length of a row's one-line summary or error preview.
MAX_SUMMARY_LEN = 160
MAX_ERROR_LEN = 160
MAX_FILE_PATH_LEN = 240
MAX_FILES_PER_ROW = 8

#: Hard cap on privileged_ops persisted in task.json.
MAX_PRIVILEGED_OPS = 50

#: Hard cap on unresolved pending tool calls retained in private ingest state.
MAX_PENDING_TRACKED = 256

#: Valid deterministic action classes.
ACTION_CLASSES: Tuple[str, ...] = (
    'read', 'edit', 'run', 'search', 'spawn', 'memory', 'web', 'other',
)

# ── action class & activity category lookup tables ───────────────────────────
# Deterministic lookup tables (no LLM classifiers).

_MCP_NAME_RE = re.compile(r'^mcp__([^_]+(?:_[^_]+)*)__(.+)$')

_ACTION_TABLE: Dict[str, str] = {
    # read
    'Read': 'read',
    'NotebookRead': 'read',
    'LS': 'read',
    'View': 'read',
    'ListDir': 'read',
    'ReadFile': 'read',
    'get_task': 'read',
    'get_task_output': 'read',
    'list_tasks': 'read',
    'list_apps': 'read',
    # edit
    'Edit': 'edit',
    'Write': 'edit',
    'MultiEdit': 'edit',
    'NotebookEdit': 'edit',
    'Replace': 'edit',
    'WriteFile': 'edit',
    'EditFile': 'edit',
    'Patch': 'edit',
    # run
    'Bash': 'run',
    'KillShell': 'run',
    'BashOutput': 'run',
    'TaskOutput': 'run',
    'Monitor': 'run',
    'RunCommand': 'run',
    'Terminal': 'run',
    # search
    'Grep': 'search',
    'Glob': 'search',
    'ToolSearch': 'search',
    'LSP': 'search',
    'Find': 'search',
    'Search': 'search',
    'Ripgrep': 'search',
    # spawn
    'Agent': 'spawn',
    'Task': 'spawn',
    'TaskCreate': 'spawn',
    'TaskUpdate': 'spawn',
    'TaskStop': 'spawn',
    'SendMessage': 'spawn',
    'Subagent': 'spawn',
    'create_task': 'spawn',
    'send_task_message': 'spawn',
    'kill_task': 'spawn',
    'spawn_subagent': 'spawn',
    # memory
    'add_memory': 'memory',
    'search_memory': 'memory',
    'list_memory': 'memory',
    'list_memories': 'memory',
    'get_memory': 'memory',
    'delete_memory': 'memory',
    'update_memory': 'memory',
    'memory_search': 'memory',
    'memory_add': 'memory',
    'memory_get': 'memory',
    'memory_list': 'memory',
    'memory_delete': 'memory',
    'memory_update': 'memory',
    'memory_write': 'memory',
    'memory_read': 'memory',
    # web
    'WebFetch': 'web',
    'WebSearch': 'web',
}

# Mirrors hypervisor_session._TOOL_CATEGORIES so ActivityPanel and Mission
# Control render Builds and chats with the same category badges.
_ACTIVITY_CATEGORIES: Dict[str, str] = {
    'create_task': 'build',
    'Task': 'subagent',
    'Agent': 'subagent',
    'pin_app': 'app',
    'show_app_preview': 'app',
    'add_memory': 'memory',
    'search_memory': 'memory',
    'list_memory': 'memory',
    'delete_memory': 'memory',
    'memory_search': 'memory',
    'memory_add': 'memory',
    'memory_get': 'memory',
    'memory_list': 'memory',
    'memory_delete': 'memory',
    'send_task_message': 'task',
    'kill_task': 'task',
    'get_task': 'task',
    'get_task_output': 'task',
    'list_tasks': 'task',
}

_EDIT_TOOLS = frozenset({
    'Edit', 'Write', 'MultiEdit', 'NotebookEdit', 'Replace', 'WriteFile',
    'EditFile', 'Patch',
})
_FILE_PATH_TOOLS = _EDIT_TOOLS | frozenset({'Read', 'NotebookRead', 'View', 'ReadFile'})
_SEARCH_PATH_TOOLS = frozenset({'Grep', 'Glob', 'LS', 'ListDir', 'Find'})
_RUN_TOOLS = frozenset({'Bash', 'RunCommand', 'Terminal'})

# ── privileged-ops patterns ──────────────────────────────────────────────────

_PRIV_RULE_LABELS: Dict[str, str] = {
    'rm_rf': 'rm -rf',
    'git_push_force': 'git push --force',
    'git_reset_hard': 'git reset --hard',
    'sudo': 'sudo',
    'kubectl_mutate': 'kubectl delete/apply',
    'docker_push': 'docker push',
    'npm_publish': 'npm publish',
    'pipe_to_shell': 'curl/wget | sh',
    'outside_workdir': 'write outside workdir',
}

# Split a shell command into rough simple-command segments on control operators.
# Not a full POSIX parser, but handles newlines, ;, &&, ||, |, and subshells
# cleanly enough for deterministic pattern matching without false positives.
_CMD_SPLIT_RE = re.compile(r'(?:\r?\n|&&|\|\||[;|`]|\$\()')
_CMD_LEADING_WRAPPER_RE = re.compile(
    r'^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+|env\s+(?:-\S+\s+)*|command\s+|exec\s+|nohup\s+|time\s+)+'
)
_SUDO_CMD_RE = re.compile(
    r'(?:^|[\n;&|`(])\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*sudo(?:\s|$)'
)
_PIPE_TO_SH_RE = re.compile(
    r'(?:^|[\n;&|`(])\s*(?:sudo\s+)?(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:env\s+)?(?:/[A-Za-z0-9_./-]+/)?(?:ba|z|da|k|a)?sh(?:\s|$)'
)
_KUBECTL_MUTATE_RE = re.compile(
    r'\bkubectl\b(?:\s+(?:--[a-zA-Z0-9-]+(?:=\S+|\s+\S+)?|-[a-zA-Z]\s+\S+))*\s+(?:delete|apply)\b'
)
_DOCKER_PUSH_RE = re.compile(
    r'\bdocker\b(?:\s+buildx\s+build\b[^\n;&|]*--push\b|\s+push\b)'
)
_NPM_PUBLISH_RE = re.compile(
    r'\b(?:npm|pnpm|yarn)\b(?:\s+--[a-zA-Z0-9-]+(?:=\S+)?)*\s+publish\b'
)
_GIT_PUSH_FORCE_RE = re.compile(
    r'\bgit\b(?:\s+(?:-C\s+\S+|--git-dir(?:=\S+|\s+\S+)|--work-tree(?:=\S+|\s+\S+)|-c\s+\S+))*\s+push\b([^\n;&|]*)'
)
_GIT_RESET_HARD_RE = re.compile(
    r'\bgit\b(?:\s+(?:-C\s+\S+|--git-dir(?:=\S+|\s+\S+)|--work-tree(?:=\S+|\s+\S+)|-c\s+\S+))*\s+reset\b([^\n;&|]*)'
)
_FORCE_FLAG_RE = re.compile(r'(?:^|\s)(?:--force(?:-with-lease|-if-includes)?|-[a-zA-Z]*f[a-zA-Z]*)(?:\s|$)')
_HARD_FLAG_RE = re.compile(r'(?:^|\s)--hard(?:\s|$)')
_EXIT_CODE_RE = re.compile(r'^(?:Error:\s*)?Exit code\s+(-?\d+)\b')
_INTERRUPTED_MARKERS = (
    '[Tool call interrupted',
    'Request interrupted by user',
)


# ── basic helpers ────────────────────────────────────────────────────────────

def _split_mcp(name: Optional[str]) -> Tuple[str, str]:
    """Return ``(server, tool_base)`` for ``mcp__<server>__<tool>``, or
    ``('', name)`` for built-in tools."""
    if not isinstance(name, str) or not name:
        return '', ''
    if name.startswith('mcp__'):
        parts = name.split('__', 2)
        if len(parts) == 3 and parts[1] and parts[2]:
            return parts[1], parts[2]
    m = _MCP_NAME_RE.match(name)
    if m:
        return m.group(1), m.group(2)
    return '', name


def tool_base_name(name: Optional[str]) -> str:
    """Un-namespaced tool name (``mcp__dashboard__create_task`` -> ``create_task``)."""
    return _split_mcp(name)[1]


def classify_action(name: Optional[str]) -> str:
    """Deterministic action class: read|edit|run|search|spawn|memory|web|other."""
    server, base = _split_mcp(name)
    if not base:
        return 'other'
    direct = _ACTION_TABLE.get(base)
    if direct:
        return direct
    srv_low = server.lower()
    base_low = base.lower()
    if srv_low == 'memory' or base_low.startswith('memory_') or base_low.endswith('_memory'):
        return 'memory'
    if srv_low in ('playwright', 'browser', 'web') or base_low.startswith(('browser_', 'web_')):
        return 'web'
    return 'other'


def activity_category(name: Optional[str]) -> str:
    """Activity panel category matching hypervisor_session._classify_tool."""
    server, base = _split_mcp(name)
    if not base:
        return 'tool'
    cat = _ACTIVITY_CATEGORIES.get(base)
    if cat:
        return cat
    if server.lower() == 'memory':
        return 'memory'
    return 'tool'


def _clip(text: Any, max_len: int = MAX_SUMMARY_LEN) -> str:
    if not isinstance(text, str):
        return ''
    # First non-empty line, collapsed to single spaces.
    first = ''
    for line in text.splitlines():
        s = ' '.join(line.split())
        if s:
            first = s
            break
    if not first:
        return ''
    if len(first) <= max_len:
        return first
    return first[:max_len - 1] + '…'


def parse_iso_epoch(v: Any) -> Optional[float]:
    """ISO-8601 timestamp -> float unix seconds (preserving ms), or None."""
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        dt = datetime.fromisoformat(v.strip().replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, OverflowError):
        return None


def _normalize_roots(allowed_roots: Optional[Sequence[str]]) -> List[str]:
    roots: List[str] = []
    for raw in (allowed_roots or ()):
        if not isinstance(raw, str) or not raw.strip():
            continue
        p = os.path.normpath(raw.strip())
        if p not in roots:
            roots.append(p)
        try:
            rp = os.path.realpath(p)
        except OSError:
            rp = p
        if rp and rp not in roots:
            roots.append(rp)
    return roots


def _resolve_path(path: str, workdir: str) -> str:
    expanded = os.path.expanduser(path.strip())
    if not os.path.isabs(expanded) and workdir:
        expanded = os.path.join(workdir, expanded)
    return os.path.normpath(expanded)


def _path_within_roots(path: str, workdir: str, roots: Sequence[str]) -> bool:
    """True when ``path`` resolves inside any allowed root directory."""
    if not roots:
        return True
    resolved = _resolve_path(path, workdir)
    candidates = [resolved]
    try:
        rp = os.path.realpath(resolved)
        if rp != resolved:
            candidates.append(rp)
    except OSError:
        rp = resolved
    for cand in candidates:
        for root in roots:
            if root == os.sep:
                return True
            if cand == root or cand.startswith(root + os.sep):
                return True
    return False


def _display_path(path: str, workdir: str) -> str:
    """Relativize a path inside workdir for concise display; keep outside paths
    absolute so out-of-workdir accesses stay obvious."""
    if not isinstance(path, str) or not path.strip():
        return ''
    raw = path.strip()
    if workdir and os.path.isabs(raw):
        norm_wd = os.path.normpath(workdir)
        norm_p = os.path.normpath(raw)
        if norm_p == norm_wd:
            return '.'
        if norm_p.startswith(norm_wd + os.sep):
            rel = norm_p[len(norm_wd) + 1:]
            return rel[:MAX_FILE_PATH_LEN]
    return raw[:MAX_FILE_PATH_LEN]


def _extract_summary_and_files(
    tool_name: str,
    tool_input: Any,
    workdir: str = '',
) -> Tuple[str, List[str]]:
    """Produce a concise single-line summary and list of touched files.

    Never reads or returns full file contents (``content``, ``new_string``,
    ``old_string`` are deliberately ignored).
    """
    if not isinstance(tool_input, dict):
        return _clip(str(tool_input) if tool_input is not None else ''), []

    base = tool_base_name(tool_name)
    files: List[str] = []

    def add_file(val: Any) -> None:
        if isinstance(val, str) and val.strip() and len(files) < MAX_FILES_PER_ROW:
            disp = _display_path(val, workdir)
            if disp and disp not in files:
                files.append(disp)

    if base in _FILE_PATH_TOOLS:
        for k in ('file_path', 'notebook_path', 'path'):
            add_file(tool_input.get(k))
        summary = _clip(files[0] if files else '')
        return summary, files

    if base in _SEARCH_PATH_TOOLS:
        add_file(tool_input.get('path'))
        pat = tool_input.get('pattern') or tool_input.get('query') or ''
        if isinstance(pat, str) and pat.strip():
            summary = _clip(f'{pat.strip()} ({files[0]})' if files else pat.strip())
        else:
            summary = _clip(files[0] if files else '')
        return summary, files

    if base in _RUN_TOOLS:
        cmd = tool_input.get('command') or tool_input.get('cmd') or ''
        return _clip(cmd), files

    if base in ('Agent', 'Task', 'Subagent'):
        desc = tool_input.get('description') or tool_input.get('prompt') or ''
        return _clip(desc), files

    if base in ('WebFetch', 'WebSearch'):
        val = tool_input.get('url') or tool_input.get('query') or ''
        return _clip(val), files

    # Generic deterministic key priority (never touches file body fields).
    for key in ('command', 'file_path', 'notebook_path', 'path', 'pattern',
                'query', 'url', 'description', 'prompt', 'name', 'key',
                'message', 'namespace', 'port'):
        val = tool_input.get(key)
        if key in ('file_path', 'notebook_path', 'path'):
            add_file(val)
        if isinstance(val, str) and val.strip():
            return _clip(val), files
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return _clip(str(val)), files
    return '', files


def _extract_result_text(block: Dict[str, Any]) -> str:
    content = block.get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get('text'), str):
                parts.append(item['text'])
        return '\n'.join(parts)
    return ''


def _parse_bash_exit_code(result_text: str, tur: Any) -> Optional[int]:
    """Parse Bash exit code from error text ('Exit code N') or explicit numeric
    field. Returns None when unknown — NEVER assumes 0."""
    if isinstance(tur, dict):
        for k in ('exitCode', 'exit_code'):
            v = tur.get(k)
            if isinstance(v, int) and not isinstance(v, bool):
                return v
    for candidate in (result_text, tur if isinstance(tur, str) else ''):
        if not candidate:
            continue
        m = _EXIT_CODE_RE.match(candidate.lstrip())
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                return None
    return None


def _is_interrupted(result_text: str, tur: Any) -> bool:
    if isinstance(tur, dict) and bool(tur.get('interrupted')):
        return True
    for marker in _INTERRUPTED_MARKERS:
        if marker in result_text:
            return True
        if isinstance(tur, str) and marker in tur:
            return True
    return False


def _extract_created_task_id(text: str) -> Optional[str]:
    if not text:
        return None
    try:
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get('task_id'), str):
            return data['task_id']
    except (json.JSONDecodeError, ValueError):
        data = None
    m = re.search(r'"task_id"\s*:\s*"([^"]+)"', text)
    return m.group(1) if m else None


# ── privileged-ops detection ─────────────────────────────────────────────────

def _strip_leading_wrappers(segment: str) -> str:
    s = segment.strip().lstrip('(').strip()
    s = _CMD_LEADING_WRAPPER_RE.sub('', s)
    if s.startswith('sudo '):
        # Strip sudo and its short flags (e.g. -u root, -E, -n)
        parts = s.split()
        i = 1
        while i < len(parts) and parts[i].startswith('-'):
            if parts[i] in ('-u', '-g', '-C', '-h', '-p', '-r', '-t', '-U') and i + 1 < len(parts):
                i += 2
            else:
                i += 1
        s = ' '.join(parts[i:])
    return s.strip()


def _detect_rm_rf_segment(segment: str) -> Tuple[bool, List[str]]:
    """Return ``(is_rm_rf, target_args)`` for one simple command segment."""
    s = _strip_leading_wrappers(segment)
    if not s:
        return False, []
    try:
        tokens = shlex.split(s, posix=True)
    except ValueError:
        tokens = s.split()
    if not tokens:
        return False, []
    cmd = os.path.basename(tokens[0])
    # Handle `xargs rm -rf ...`
    idx = 1
    if cmd == 'xargs':
        while idx < len(tokens) and tokens[idx].startswith('-'):
            if tokens[idx] in ('-I', '-n', '-P', '-L', '-d', '-s') and idx + 1 < len(tokens):
                idx += 2
            else:
                idx += 1
        if idx >= len(tokens):
            return False, []
        cmd = os.path.basename(tokens[idx])
        idx += 1
    if cmd != 'rm':
        return False, []

    has_r = False
    has_f = False
    targets: List[str] = []
    after_dd = False
    for tok in tokens[idx:]:
        if after_dd:
            targets.append(tok)
            continue
        if tok == '--':
            after_dd = True
            continue
        if tok.startswith('--'):
            if tok == '--recursive':
                has_r = True
            elif tok == '--force':
                has_f = True
        elif tok.startswith('-') and len(tok) > 1:
            flags = tok[1:]
            if 'r' in flags or 'R' in flags:
                has_r = True
            if 'f' in flags:
                has_f = True
        else:
            targets.append(tok)
    return (has_r and has_f), targets


def detect_privileged_op(
    tool_name: str,
    tool_input: Any,
    workdir: str = '',
    allowed_roots: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Deterministic privileged-operation check for a single tool call.

    Returns ``{'rule': primary, 'rules': [...], 'label': ...}`` when any
    high-risk pattern matches, else ``None``.
    """
    if not isinstance(tool_input, dict):
        return None
    base = tool_base_name(tool_name)
    roots = _normalize_roots(allowed_roots if allowed_roots is not None
                             else ([workdir] if workdir else []))
    rules: List[str] = []

    def add_rule(r: str) -> None:
        if r not in rules:
            rules.append(r)

    if base in _EDIT_TOOLS:
        for key in ('file_path', 'notebook_path', 'path'):
            target = tool_input.get(key)
            if isinstance(target, str) and target.strip() and roots:
                if not _path_within_roots(target, workdir, roots):
                    add_rule('outside_workdir')
                    break

    elif base in _RUN_TOOLS:
        cmd = tool_input.get('command') or tool_input.get('cmd') or ''
        if not isinstance(cmd, str) or not cmd.strip():
            return None

        if _PIPE_TO_SH_RE.search(cmd):
            add_rule('pipe_to_shell')
        if _SUDO_CMD_RE.search(cmd):
            add_rule('sudo')
        if _KUBECTL_MUTATE_RE.search(cmd):
            add_rule('kubectl_mutate')
        if _DOCKER_PUSH_RE.search(cmd):
            add_rule('docker_push')
        if _NPM_PUBLISH_RE.search(cmd):
            add_rule('npm_publish')

        for m in _GIT_PUSH_FORCE_RE.finditer(cmd):
            if _FORCE_FLAG_RE.search(m.group(1) or ''):
                add_rule('git_push_force')
                break
        for m in _GIT_RESET_HARD_RE.finditer(cmd):
            if _HARD_FLAG_RE.search(m.group(1) or ''):
                add_rule('git_reset_hard')
                break

        for seg in _CMD_SPLIT_RE.split(cmd):
            is_rm_rf, targets = _detect_rm_rf_segment(seg)
            if is_rm_rf:
                add_rule('rm_rf')
                if roots:
                    for tgt in targets:
                        if tgt and not _path_within_roots(tgt, workdir, roots):
                            add_rule('outside_workdir')
                            break

    if not rules:
        return None

    labels = [
        'outside workdir' if (r == 'outside_workdir' and 'rm_rf' in rules)
        else _PRIV_RULE_LABELS.get(r, r)
        for r in rules
    ]
    # Keep rm_rf primary when paired with outside_workdir so the badge reads
    # "rm -rf · write outside workdir".
    return {
        'rule': rules[0],
        'rules': rules,
        'label': ' · '.join(labels),
    }


# ── empty / public summaries ─────────────────────────────────────────────────

def empty_trace(coverage: str = COVERAGE_MEASURED) -> Dict[str, Any]:
    return {
        'coverage': coverage,
        'tool_calls': 0,
        'tool_errors': 0,
        'interrupted': 0,
        'edits': 0,
        'runs': 0,
        'last_edit_at': None,
        'last_run_at': None,
        'by_action': {},
        'truncated': False,
    }


def trace_path(task_dir: str) -> str:
    return os.path.join(task_dir, TRACE_FILENAME)


def load_trace(task_dir: Optional[str], limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Read ``tool_trace.jsonl`` from ``task_dir``, never raising."""
    if not task_dir:
        return []
    path = trace_path(task_dir)
    if not os.path.isfile(path):
        return []
    rows: List[Dict[str, Any]] = []
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
    except OSError as e:
        print(f'[tool-trace] failed to read {path}: {e}', file=sys.stderr)
        return []
    if limit is not None and limit > 0 and len(rows) > limit:
        return rows[-limit:]
    return rows


def _write_trace_atomic(task_dir: str, rows: List[Dict[str, Any]]) -> bool:
    if not task_dir or not os.path.isdir(task_dir):
        return False
    dst = trace_path(task_dir)
    tmp = os.path.join(task_dir, f'.{TRACE_FILENAME}.tmp.{os.getpid()}')
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')
        os.replace(tmp, dst)
        return True
    except OSError as e:
        print(f'[tool-trace] failed to write {dst}: {e}', file=sys.stderr)
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError as cleanup_err:
            print(f'[tool-trace] temp cleanup failed: {cleanup_err}', file=sys.stderr)
        return False


# ── incremental collector (plugs into token_usage.ingest) ────────────────────

def _empty_file_stats() -> Dict[str, Any]:
    return {
        'tool_calls': 0,
        'tool_errors': 0,
        'interrupted': 0,
        'edits': 0,
        'runs': 0,
        'last_edit_at': None,
        'last_run_at': None,
        'by_action': {},
        'pending': {},
        'privileged_ops': [],
    }


def _copy_file_stats(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return _empty_file_stats()
    base = _empty_file_stats()
    for k in ('tool_calls', 'tool_errors', 'interrupted', 'edits', 'runs'):
        v = raw.get(k)
        base[k] = int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else 0
    for k in ('last_edit_at', 'last_run_at'):
        v = raw.get(k)
        base[k] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if isinstance(raw.get('by_action'), dict):
        base['by_action'] = {
            str(k): int(v) for k, v in raw['by_action'].items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
        }
    if isinstance(raw.get('pending'), dict):
        base['pending'] = {
            str(k): dict(v) for k, v in list(raw['pending'].items())[-MAX_PENDING_TRACKED:]
            if isinstance(v, dict)
        }
    if isinstance(raw.get('privileged_ops'), list):
        base['privileged_ops'] = [
            dict(op) for op in raw['privileged_ops'][:MAX_PRIVILEGED_OPS]
            if isinstance(op, dict)
        ]
    return base


class TraceCollector:
    """Single-pass incremental trace collector wired into ``token_usage.ingest``.

    Usage:
        collector = TraceCollector(task_dir, workdir=..., allowed_roots=...,
                                   prev_state=state.get('trace'), main_path=main)
        usage, new_state = tu.ingest(paths, state, coverage=...,
                                     on_record=collector.on_record,
                                     on_reset=collector.on_reset)
        trace_summary, priv_ops, trace_state = collector.finalize(paths)
    """

    def __init__(
        self,
        task_dir: str,
        workdir: str = '',
        allowed_roots: Optional[Sequence[str]] = None,
        prev_state: Optional[Dict[str, Any]] = None,
        main_path: Optional[str] = None,
        max_rows: int = MAX_TRACE_ROWS,
    ) -> None:
        self.task_dir = task_dir
        self.workdir = workdir or ''
        self.allowed_roots = _normalize_roots(
            allowed_roots if allowed_roots is not None
            else ([self.workdir] if self.workdir else [])
        )
        self.main_path = main_path or ''
        self.max_rows = max(1, int(max_rows))

        prev = prev_state if isinstance(prev_state, dict) else {}
        prev_files = prev.get('files') if isinstance(prev.get('files'), dict) else {}
        self._file_stats: Dict[str, Dict[str, Any]] = {
            str(p): _copy_file_stats(fs) for p, fs in prev_files.items()
        }
        self._rows_loaded = False
        self._rows: List[Dict[str, Any]] = []
        self._row_index: Dict[str, int] = {}
        self._dirty = False
        self._reset_paths: set = set()

    def _ensure_rows_loaded(self) -> None:
        if self._rows_loaded:
            return
        self._rows_loaded = True
        self._rows = load_trace(self.task_dir)
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        self._row_index = {}
        for idx, row in enumerate(self._rows):
            rid = row.get('id')
            if isinstance(rid, str) and rid:
                self._row_index[rid] = idx

    def _source_tag(self, path: str) -> str:
        if self.main_path and path == self.main_path:
            return 'main'
        return os.path.basename(path) or 'transcript'

    def on_reset(self, path: str) -> None:
        """Called by ``token_usage._scan_file`` when a file is scanned from 0
        (first scan, rewrite, shrink, or lost resume state)."""
        self._file_stats[path] = _empty_file_stats()
        self._reset_paths.add(path)
        self._ensure_rows_loaded()
        tag = self._source_tag(path)
        before = len(self._rows)
        # Drop rows belonging to this reset file (or all rows if no source tag).
        self._rows = [
            r for r in self._rows
            if r.get('_src') not in (path, tag) and (r.get('_src') is not None or path != self.main_path)
        ]
        if len(self._rows) != before:
            self._rebuild_index()
            self._dirty = True

    def on_record(self, path: str, obj: Dict[str, Any], line_at: int) -> None:
        """Observe one parsed JSON dict line from ``path`` during usage scan."""
        rec_type = obj.get('type')
        # Ignore Claude's api-request-blob echoes (which duplicate earlier
        # tool_use / tool_result blocks without timestamps) and progress lines.
        if rec_type not in ('assistant', 'user', None):
            return
        msg = obj.get('message')
        if not isinstance(msg, dict):
            return
        content = msg.get('content')
        if not isinstance(content, list):
            return

        role = msg.get('role')
        ts_raw = obj.get('timestamp') if isinstance(obj.get('timestamp'), str) else ''
        ts_epoch = parse_iso_epoch(ts_raw)
        tur = obj.get('toolUseResult')
        fs = self._file_stats.setdefault(path, _empty_file_stats())

        for block_idx, block in enumerate(content):
            if not isinstance(block, dict):
                continue
            btype = block.get('type')
            if btype == 'tool_use' and rec_type in ('assistant', None) and role in ('assistant', None):
                self._handle_tool_use(path, fs, block, ts_raw, ts_epoch, line_at, block_idx)
            elif btype == 'tool_result' and rec_type in ('user', None) and role in ('user', None):
                self._handle_tool_result(path, fs, block, ts_epoch, tur)

    def _handle_tool_use(
        self,
        path: str,
        fs: Dict[str, Any],
        block: Dict[str, Any],
        ts_raw: str,
        ts_epoch: Optional[float],
        line_at: int,
        block_idx: int,
    ) -> None:
        self._ensure_rows_loaded()
        raw_id = block.get('id')
        call_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else f'@{line_at}:{block_idx}'
        if call_id in self._row_index or call_id in fs['pending']:
            return

        tool_name = str(block.get('name') or 'unknown')
        tool_input = block.get('input')
        action = classify_action(tool_name)
        summary, files = _extract_summary_and_files(tool_name, tool_input, self.workdir)
        priv = detect_privileged_op(tool_name, tool_input, self.workdir, self.allowed_roots)

        # Update per-file exact counts (never capped by MAX_TRACE_ROWS).
        fs['tool_calls'] += 1
        fs['by_action'][action] = fs['by_action'].get(action, 0) + 1
        if action == 'edit':
            fs['edits'] += 1
            if ts_epoch is not None and (fs['last_edit_at'] is None or ts_epoch >= fs['last_edit_at']):
                fs['last_edit_at'] = ts_epoch
        elif action == 'run':
            fs['runs'] += 1
            if ts_epoch is not None and (fs['last_run_at'] is None or ts_epoch >= fs['last_run_at']):
                fs['last_run_at'] = ts_epoch

        if priv is not None and len(fs['privileged_ops']) < MAX_PRIVILEGED_OPS:
            fs['privileged_ops'].append({
                'id': call_id,
                'ts': ts_raw,
                'ts_epoch': ts_epoch,
                'tool': tool_name,
                'rule': priv['rule'],
                'rules': priv['rules'],
                'label': priv['label'],
                'summary': summary,
            })

        pending_entry: Dict[str, Any] = {
            'tool': tool_name,
            'action': action,
            'ts_epoch': ts_epoch,
        }
        fs['pending'][call_id] = pending_entry
        if len(fs['pending']) > MAX_PENDING_TRACKED:
            oldest = next(iter(fs['pending']))
            fs['pending'].pop(oldest, None)

        if len(self._rows) < self.max_rows:
            row: Dict[str, Any] = {
                'id': call_id,
                'ts': ts_raw,
                'ts_epoch': ts_epoch,
                'tool': tool_name,
                'action': action,
                'summary': summary,
                'is_error': False,
                'interrupted': False,
                'duration_ms': None,
                'exit_code': None,
                'files': files,
                'status': 'pending',
                '_src': self._source_tag(path),
            }
            if priv is not None:
                row['privileged'] = priv
            if self.main_path and path != self.main_path:
                row['subagent'] = True
            if isinstance(tool_input, dict) and activity_category(tool_name) == 'subagent':
                st = tool_input.get('subagent_type')
                if isinstance(st, str) and st.strip():
                    row['subagent_type'] = st.strip()[:80]
            self._row_index[call_id] = len(self._rows)
            self._rows.append(row)
            self._dirty = True

    def _handle_tool_result(
        self,
        path: str,
        fs: Dict[str, Any],
        block: Dict[str, Any],
        ts_epoch: Optional[float],
        tur: Any,
    ) -> None:
        self._ensure_rows_loaded()
        use_id = block.get('tool_use_id')
        if not isinstance(use_id, str) or not use_id.strip():
            return
        use_id = use_id.strip()

        pending = fs['pending'].pop(use_id, None)
        idx = self._row_index.get(use_id)
        if pending is None and idx is None:
            return
        # If the stored row already resolved, don't double-count its error.
        if idx is not None and self._rows[idx].get('status') in ('ok', 'error'):
            return

        is_error = bool(block.get('is_error'))
        result_text = _extract_result_text(block)
        interrupted = _is_interrupted(result_text, tur)
        timed_out = isinstance(tur, dict) and tur.get('timedOutAfterMs') is not None

        if is_error:
            fs['tool_errors'] += 1
        if interrupted:
            fs['interrupted'] += 1

        if idx is None:
            return

        row = self._rows[idx]
        row['is_error'] = is_error
        row['interrupted'] = interrupted
        row['status'] = 'error' if is_error else 'ok'
        if timed_out:
            row['timed_out'] = True

        call_ts = row.get('ts_epoch')
        if call_ts is None and isinstance(pending, dict):
            call_ts = pending.get('ts_epoch')
        if isinstance(ts_epoch, (int, float)) and isinstance(call_ts, (int, float)):
            row['duration_ms'] = max(0, round((ts_epoch - call_ts) * 1000))

        if row.get('action') == 'run' or tool_base_name(row.get('tool')) in _RUN_TOOLS:
            row['exit_code'] = _parse_bash_exit_code(result_text, tur)

        if is_error:
            err_preview = _clip(result_text or (tur if isinstance(tur, str) else ''), MAX_ERROR_LEN)
            if err_preview:
                row['error'] = err_preview

        if isinstance(tur, dict):
            fp = tur.get('filePath')
            if isinstance(fp, str) and fp.strip() and not row.get('files'):
                disp = _display_path(fp, self.workdir)
                if disp:
                    row['files'] = [disp]

        if activity_category(row.get('tool')) == 'build' and not is_error:
            tid = _extract_created_task_id(result_text)
            if tid:
                row['task_id'] = tid

        self._dirty = True

    def finalize(
        self,
        paths: Sequence[str],
        coverage: str = COVERAGE_MEASURED,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any]]:
        """Persist ``tool_trace.jsonl`` if changed and return
        ``(trace_summary, privileged_ops, trace_ingest_state)``."""
        active_files: Dict[str, Dict[str, Any]] = {}
        summary = empty_trace(coverage=coverage)
        by_action: Dict[str, int] = {}
        priv_ops: List[Dict[str, Any]] = []

        for p in paths:
            fs = self._file_stats.get(p) or _empty_file_stats()
            active_files[p] = fs
            summary['tool_calls'] += fs['tool_calls']
            summary['tool_errors'] += fs['tool_errors']
            summary['interrupted'] += fs['interrupted']
            summary['edits'] += fs['edits']
            summary['runs'] += fs['runs']
            if fs['last_edit_at'] is not None:
                if summary['last_edit_at'] is None or fs['last_edit_at'] > summary['last_edit_at']:
                    summary['last_edit_at'] = fs['last_edit_at']
            if fs['last_run_at'] is not None:
                if summary['last_run_at'] is None or fs['last_run_at'] > summary['last_run_at']:
                    summary['last_run_at'] = fs['last_run_at']
            for act, cnt in fs['by_action'].items():
                by_action[act] = by_action.get(act, 0) + cnt
            priv_ops.extend(fs['privileged_ops'])

        summary['by_action'] = by_action
        summary['truncated'] = summary['tool_calls'] > self.max_rows

        priv_ops.sort(key=lambda o: o.get('ts_epoch') or 0)
        if len(priv_ops) > MAX_PRIVILEGED_OPS:
            priv_ops = priv_ops[:MAX_PRIVILEGED_OPS]

        # Write tool_trace.jsonl on any change, or ensure it exists when a
        # measured transcript was found.
        if self._dirty or (paths and not os.path.isfile(trace_path(self.task_dir))):
            self._ensure_rows_loaded()
            # Keep chronological call order across main + subagent transcripts.
            self._rows.sort(key=lambda r: (r.get('ts_epoch') is None, r.get('ts_epoch') or 0))
            if len(self._rows) > self.max_rows:
                self._rows = self._rows[:self.max_rows]
            _write_trace_atomic(self.task_dir, self._rows)

        return summary, priv_ops, {'files': active_files}


# ── projection to build_activity & Mission Control timeline ──────────────────

def build_activity(
    rows: Iterable[Dict[str, Any]],
    trace_summary: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Project ``tool_trace.jsonl`` rows into the exact ``build_activity`` shape
    that ``hypervisor_session.build_activity`` emits, so ``ActivityPanel`` and
    Mission Control render Builds and chats the same way."""
    timeline: List[Dict[str, Any]] = []
    counts = {
        'tool_calls': 0,
        'tool_results': 0,
        'tool_errors': 0,
        'interrupted': 0,
        'errors': 0,
        'messages': 0,
        'builds': 0,
        'subagents': 0,
        'edits': 0,
        'runs': 0,
    }

    for seq, row in enumerate(rows or (), start=1):
        if not isinstance(row, dict):
            continue
        tool = row.get('tool') or 'tool'
        base = tool_base_name(tool)
        cat = activity_category(tool)
        action = row.get('action') or classify_action(tool)
        status = row.get('status') or ('error' if row.get('is_error') else 'ok')
        summary = row.get('summary') or ''

        counts['tool_calls'] += 1
        if status in ('ok', 'error'):
            counts['tool_results'] += 1
        if status == 'error' or row.get('is_error'):
            counts['tool_errors'] += 1
        if row.get('interrupted'):
            counts['interrupted'] += 1
        if cat == 'build':
            counts['builds'] += 1
        elif cat == 'subagent':
            counts['subagents'] += 1
        if action == 'edit':
            counts['edits'] += 1
        elif action == 'run':
            counts['runs'] += 1

        entry: Dict[str, Any] = {
            'kind': 'tool',
            'seq': seq,
            'ts': row.get('ts_epoch'),
            'tool': tool,
            'label': base,
            'category': cat,
            'action': action,
            # Passing summary as string input makes ActivityPanel's primaryArg()
            # and server._mc_primary_arg() render the exact summary verbatim.
            'input': summary,
            'tool_id': row.get('id'),
            'status': status,
            'result_text': row.get('error'),
            'result_seq': None,
            'duration_ms': row.get('duration_ms'),
            'exit_code': row.get('exit_code'),
            'interrupted': bool(row.get('interrupted')),
            'files': row.get('files') or [],
            'privileged': row.get('privileged'),
            'task_id': row.get('task_id'),
            'subagent_type': row.get('subagent_type'),
            'description': summary if cat == 'subagent' else None,
        }
        timeline.append(entry)

    # Prefer the exact uncapped counts from task.json when available.
    if isinstance(trace_summary, dict) and trace_summary.get('tool_calls', 0) > counts['tool_calls']:
        counts['tool_calls'] = int(trace_summary['tool_calls'])
        counts['tool_errors'] = int(trace_summary.get('tool_errors') or counts['tool_errors'])
        counts['interrupted'] = int(trace_summary.get('interrupted') or counts['interrupted'])
        counts['edits'] = int(trace_summary.get('edits') or counts['edits'])
        counts['runs'] = int(trace_summary.get('runs') or counts['runs'])

    return {'timeline': timeline, 'counts': counts}


def activity_to_mc_entries(
    activity_timeline: Iterable[Dict[str, Any]],
    make_entry,
    primary_arg,
) -> List[Dict[str, Any]]:
    """Convert a ``build_activity`` timeline (from either a chat or a Build
    trace) into normalized Mission Control drawer timeline entries."""
    out: List[Dict[str, Any]] = []
    for e in activity_timeline or ():
        kind = e.get('kind')
        if kind == 'tool':
            is_sub = e.get('category') == 'subagent'
            if is_sub:
                text = (f"Sub-agent · {e['subagent_type']}"
                        if e.get('subagent_type') else 'Sub-agent')
                detail = e.get('description') or primary_arg(e.get('input')) or ''
            else:
                text = f"Using {e.get('label') or e.get('tool') or 'tool'}"
                detail = primary_arg(e.get('input'))
            link = (f"build:{e['task_id']}"
                    if e.get('category') == 'build' and e.get('task_id')
                    else None)
            entry = make_entry(
                e.get('ts'), 'subagent' if is_sub else 'tool', text,
                detail=detail, link=link, status=e.get('status') or 'ok',
            )
            if e.get('duration_ms') is not None:
                entry['duration_ms'] = e['duration_ms']
            if e.get('action'):
                entry['action'] = e['action']
            if e.get('exit_code') is not None:
                entry['exit_code'] = e['exit_code']
            if e.get('interrupted'):
                entry['interrupted'] = True
            if e.get('status') == 'error' and e.get('result_text'):
                entry['error'] = _clip(e['result_text'], MAX_ERROR_LEN)
            if e.get('privileged'):
                entry['privileged'] = e['privileged']
            out.append(entry)
        elif kind == 'error':
            out.append(make_entry(
                e.get('ts'), 'error', e.get('text') or 'Error', status='error'))
        elif kind == 'status':
            out.append(make_entry(
                e.get('ts'), 'status', str(e.get('status') or 'status'), status='muted'))
    return out


def task_timeline(
    meta: Dict[str, Any],
    card: Dict[str, Any],
    children: Sequence[Tuple[str, Dict[str, Any]]],
    task_dir: Optional[str],
    make_entry,
    primary_arg,
    max_entries: int = 100,
) -> List[Dict[str, Any]]:
    """Build the Mission Control timeline for a Build/sub-agent card, combining
    lifecycle anchors (start, spawned sub-agents, waiting, end) with tool calls
    from ``tool_trace.jsonl`` in the same shape as chat timelines."""
    start = make_entry(meta.get('created_at'), 'start', 'Started',
                       detail=meta.get('prompt', ''))
    middle: List[Dict[str, Any]] = []

    rows = load_trace(task_dir)
    if rows:
        act = build_activity(rows, meta.get('trace'))
        middle.extend(activity_to_mc_entries(act['timeline'], make_entry, primary_arg))

    if task_dir:
        import task_interventions as _ti
        middle.extend(_ti.timeline_entries(task_dir, make_entry))

    for child_id, child in children:
        middle.append(make_entry(
            child.get('created_at'), 'subagent',
            f"Spawned sub-agent — {child.get('name') or child_id}",
            detail=child.get('prompt', ''),
            link=f'subagent:{child_id}',
        ))

    tail: List[Dict[str, Any]] = []
    if card.get('state') == 'waiting':
        prompt = card.get('waiting_prompt') or {}
        idle = card.get('waiting_reason') == 'idle'
        tail.append(make_entry(
            card.get('waiting_since'), 'waiting',
            'Turn ended, no question detected' if idle else 'Waiting on your input',
            detail=prompt.get('question') or '', status='pending',
        ))
    outcome = card.get('outcome')
    if outcome and card.get('finished_at'):
        tail.append(make_entry(
            card['finished_at'], 'end', outcome['detail'],
            status='ok' if outcome['ok'] else 'error',
        ))

    middle.sort(key=lambda e: e.get('at') or 0)
    budget = max(0, max_entries - 1 - len(tail))
    if len(middle) > budget:
        middle = middle[-budget:] if budget > 0 else []

    entries = [start] + middle + tail
    if not rows:
        # Preserve exact pre-#950 ordering when there is no trace.
        entries.sort(key=lambda e: e.get('at') or 0)
    return entries


def allowed_roots_for_meta(meta: Dict[str, Any]) -> List[str]:
    """Return the Build's allowed write root directories (workdir + worktree)."""
    roots: List[str] = []
    wd = meta.get('workdir')
    if isinstance(wd, str) and wd.strip():
        roots.append(wd.strip())
    wt = meta.get('worktree')
    if isinstance(wt, dict):
        wtp = wt.get('path')
        if isinstance(wtp, str) and wtp.strip():
            roots.append(wtp.strip())
    return _normalize_roots(roots)


def trace_view(meta: Dict[str, Any], is_instrumented_fn) -> Dict[str, Any]:
    """Public ``trace`` block for API responses (task list/detail, Mission Control)."""
    t = meta.get('trace') if isinstance(meta.get('trace'), dict) else None
    if t is not None:
        return dict(t)
    assistant = meta.get('assistant') or ''
    if not is_instrumented_fn(assistant):
        return empty_trace(coverage=COVERAGE_NONE)
    return empty_trace(coverage=COVERAGE_NO_SESSION if not meta.get('claude_session_id') else COVERAGE_MEASURED)


def task_activity_payload(meta: Dict[str, Any], task_dir: str, is_instrumented_fn) -> Dict[str, Any]:
    """Full ``/api/claude/tasks/<id>/activity`` response matching
    ``/api/hypervisor/threads/<id>/activity``."""
    trace_summary = trace_view(meta, is_instrumented_fn)
    rows = load_trace(task_dir)
    act = build_activity(rows, trace_summary)
    return {
        'task_id': meta.get('task_id') or os.path.basename(task_dir),
        'trace': trace_summary,
        'auto_approve': bool(meta.get('auto_approve')),
        'privileged_ops': list(meta.get('privileged_ops') or []),
        'timeline': act['timeline'],
        'counts': act['counts'],
    }
