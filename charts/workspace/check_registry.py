"""Per-project deterministic check registry (#952).

Part of the harness-evidence epic (#948, arXiv:2605.13357): gives agents and
Build publishing a single declarative registry of test / lint / typecheck /
build commands with explicit timeouts. Timeouts are recorded distinctly as
``timed_out`` and NEVER counted as a pass.

## Precedence (no silent auto-execution)

1. In-repo ``.kc/checks.yaml`` (versioned alongside the code).
2. Confirmed ``checks`` list on the project record (``ProjectsManager``).
3. Auto-detected suggestions (``package.json``, ``Makefile``, ``pyproject.toml``,
   ``go.mod``, ``Cargo.toml``) — surfaced as ``suggested[]`` for human
   confirmation, NEVER executed until confirmed.

Pure stdlib + optional PyYAML (falls back to a minimal parser for simple
``checks:`` YAML lists when PyYAML is absent). Zero LLM classifiers.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import yaml as _yaml
except ImportError:  # pragma: no cover - fallback parser below handles simple YAML
    _yaml = None

# ── constants & bounds ───────────────────────────────────────────────────────

REPO_CONFIG_REL = os.path.join('.kc', 'checks.yaml')

CHECK_KINDS: Tuple[str, ...] = ('test', 'lint', 'typecheck', 'build')
CHECK_STATES: Tuple[str, ...] = ('passed', 'failed', 'timed_out', 'none')

DEFAULT_TIMEOUT = 300
MIN_TIMEOUT = 1
MAX_TIMEOUT = 3600
MAX_CHECKS = 32
MAX_RUN_LEN = 1000
MAX_TAIL_LINES = 80
MAX_TAIL_BYTES = 8192
MAX_STORED_RUNS = 10

_NAME_RE = re.compile(r'^[A-Za-z0-9_.:/-]{1,64}$')
_MAKE_TARGET_RE = re.compile(r'^([A-Za-z0-9_-]+)\s*:(?!=)')
_TESTING_HEADING_RE = re.compile(r'\n## Testing\b[\s\S]*$')

_NPM_PLACEHOLDER_RE = re.compile(r'no test specified', re.IGNORECASE)


class CheckError(ValueError):
    """Validation or lookup error for the check registry."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


# ── validation & normalization ───────────────────────────────────────────────

def normalize_checks(raw: Any) -> List[Dict[str, Any]]:
    """Validate and normalize a ``checks`` list. Raises ``CheckError`` on
    invalid entries."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise CheckError('bad_checks', 'checks must be a list of check objects')
    if len(raw) > MAX_CHECKS:
        raise CheckError('too_many_checks', f'at most {MAX_CHECKS} checks are allowed')

    out: List[Dict[str, Any]] = []
    seen: set = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise CheckError('bad_check', f'check #{idx + 1} must be an object')
        name = str(item.get('name') or '').strip()
        if not name or not _NAME_RE.match(name):
            raise CheckError(
                'bad_check_name',
                f'check #{idx + 1} has invalid name {name!r} (1-64 chars of [A-Za-z0-9_.:/-])')
        if name in seen:
            raise CheckError('duplicate_check', f'duplicate check name {name!r}')
        seen.add(name)

        run_cmd = item.get('run')
        if not isinstance(run_cmd, str) or not run_cmd.strip():
            raise CheckError('bad_check_run', f'check {name!r} requires a non-empty run command')
        run_cmd = run_cmd.strip()
        if len(run_cmd) > MAX_RUN_LEN:
            raise CheckError('bad_check_run', f'check {name!r} run command exceeds {MAX_RUN_LEN} chars')

        raw_timeout = item.get('timeout', DEFAULT_TIMEOUT)
        if raw_timeout is None:
            timeout = DEFAULT_TIMEOUT
        elif isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            raise CheckError('bad_check_timeout', f'check {name!r} timeout must be a number')
        else:
            timeout = int(raw_timeout)
            if timeout < MIN_TIMEOUT or timeout > MAX_TIMEOUT:
                raise CheckError(
                    'bad_check_timeout',
                    f'check {name!r} timeout must be between {MIN_TIMEOUT} and {MAX_TIMEOUT}s')

        kind = str(item.get('kind') or 'test').strip().lower()
        if kind not in CHECK_KINDS:
            raise CheckError(
                'bad_check_kind',
                f'check {name!r} kind must be one of {", ".join(CHECK_KINDS)}')

        required = True if 'required' not in item else bool(item.get('required'))

        out.append({
            'name': name,
            'run': run_cmd,
            'timeout': timeout,
            'kind': kind,
            'required': required,
        })
    return out


# ── YAML loading (.kc/checks.yaml) ───────────────────────────────────────────

def _parse_yaml_fallback(text: str) -> Any:
    """Minimal fallback parser for ``checks:\n  - name: ...`` when PyYAML is
    not installed. Handles JSON too (YAML 1.2 superset)."""
    stripped = text.strip()
    if not stripped:
        return {}
    if stripped.startswith('{') or stripped.startswith('['):
        return json.loads(stripped)

    checks: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    in_checks = False
    for raw_line in text.splitlines():
        line = raw_line.split('#', 1)[0].rstrip()
        if not line.strip():
            continue
        if re.match(r'^checks\s*:\s*$', line):
            in_checks = True
            continue
        if not in_checks:
            continue
        m_item = re.match(r'^\s*-\s+([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$', line)
        if m_item:
            current = {}
            checks.append(current)
            k, v = m_item.group(1), m_item.group(2).strip()
            current[k] = _coerce_scalar(v)
            continue
        m_kv = re.match(r'^\s+([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$', line)
        if m_kv and current is not None:
            k, v = m_kv.group(1), m_kv.group(2).strip()
            current[k] = _coerce_scalar(v)
    return {'checks': checks}


def _coerce_scalar(v: str) -> Any:
    if (len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"')):
        return v[1:-1]
    low = v.lower()
    if low == 'true':
        return True
    if low == 'false':
        return False
    if low in ('null', 'none', '~', ''):
        return None
    if re.match(r'^-?\d+$', v):
        return int(v)
    return v


def load_repo_checks(workdir: str) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str], Optional[str]]:
    """Load ``<workdir>/.kc/checks.yaml`` if present.

    Returns ``(checks_or_None, path_or_None, error_or_None)``.
    ``checks_or_None`` is ``None`` when the file does not exist (caller falls
    through to project config).
    """
    if not workdir or not os.path.isdir(workdir):
        return None, None, None
    cfg_path = os.path.join(workdir, REPO_CONFIG_REL)
    if not os.path.isfile(cfg_path):
        return None, None, None
    try:
        with open(cfg_path, 'r', encoding='utf-8') as f:
            text = f.read()
        data = _yaml.safe_load(text) if _yaml is not None else _parse_yaml_fallback(text)
    except Exception as e:
        return [], cfg_path, f'Failed to parse {REPO_CONFIG_REL}: {e}'
    if data is None:
        return [], cfg_path, None
    if not isinstance(data, dict) or 'checks' not in data:
        return [], cfg_path, f'{REPO_CONFIG_REL} must contain a top-level "checks" list'
    try:
        checks = normalize_checks(data.get('checks'))
    except CheckError as e:
        return [], cfg_path, f'{REPO_CONFIG_REL}: {e.detail}'
    return checks, cfg_path, None


# ── auto-detection (suggestions ONLY — never auto-run) ───────────────────────

def detect_suggestions(workdir: str) -> List[Dict[str, Any]]:
    """Propose candidate checks from standard repo manifests.

    Suggestions are strictly proposals for human confirmation and are NEVER
    executed automatically.
    """
    if not workdir or not os.path.isdir(workdir):
        return []
    out: List[Dict[str, Any]] = []
    seen_names: set = set()

    def propose(name: str, run: str, kind: str, timeout: int = DEFAULT_TIMEOUT) -> None:
        if name in seen_names or len(out) >= MAX_CHECKS:
            return
        seen_names.add(name)
        out.append({
            'name': name,
            'run': run,
            'timeout': timeout,
            'kind': kind,
            'required': True,
        })

    # 1. package.json scripts
    pkg_path = os.path.join(workdir, 'package.json')
    if os.path.isfile(pkg_path):
        try:
            with open(pkg_path, 'r', encoding='utf-8') as f:
                pkg = json.load(f)
            scripts = pkg.get('scripts') if isinstance(pkg, dict) else None
            if isinstance(scripts, dict):
                script_map = (
                    ('test', 'test', 'npm test'),
                    ('lint', 'lint', 'npm run lint'),
                    ('typecheck', 'typecheck', 'npm run typecheck'),
                    ('type-check', 'typecheck', 'npm run type-check'),
                    ('build', 'build', 'npm run build'),
                )
                for key, kind, cmd in script_map:
                    val = scripts.get(key)
                    if isinstance(val, str) and val.strip() and not _NPM_PLACEHOLDER_RE.search(val):
                        propose(key, cmd, kind)
        except (OSError, json.JSONDecodeError):
            pkg = None

    # 2. Makefile targets
    mk_path = os.path.join(workdir, 'Makefile')
    if os.path.isfile(mk_path):
        try:
            with open(mk_path, 'r', encoding='utf-8', errors='replace') as f:
                targets = set()
                for line in f:
                    m = _MAKE_TARGET_RE.match(line)
                    if m:
                        targets.add(m.group(1))
            for tgt, kind in (('test', 'test'), ('lint', 'lint'),
                              ('typecheck', 'typecheck'), ('build', 'build')):
                if tgt in targets:
                    propose(f'make-{tgt}' if tgt in seen_names else tgt, f'make {tgt}', kind)
        except OSError:
            targets = set()

    # 3. Python (pyproject.toml / pytest.ini)
    pyproj = os.path.join(workdir, 'pyproject.toml')
    pytest_ini = os.path.join(workdir, 'pytest.ini')
    if os.path.isfile(pyproj) or os.path.isfile(pytest_ini):
        has_pytest = os.path.isfile(pytest_ini)
        if not has_pytest and os.path.isfile(pyproj):
            try:
                with open(pyproj, 'r', encoding='utf-8', errors='replace') as f:
                    txt = f.read()
                has_pytest = 'pytest' in txt
            except OSError:
                has_pytest = False
        if has_pytest:
            propose('pytest', 'pytest', 'test')

    # 4. Go (go.mod)
    if os.path.isfile(os.path.join(workdir, 'go.mod')):
        propose('go-test', 'go test ./...', 'test')

    # 5. Rust (Cargo.toml)
    if os.path.isfile(os.path.join(workdir, 'Cargo.toml')):
        propose('cargo-test', 'cargo test', 'test')

    return out


def resolve_registry(
    workdir: str = '',
    project_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Resolve the active check registry in precedence order:
    1. ``<workdir>/.kc/checks.yaml``
    2. ``project_cfg['checks']``
    3. ``none`` (with auto-detected ``suggested[]`` proposals only).
    """
    repo_checks, repo_path, repo_err = load_repo_checks(workdir)
    if repo_checks is not None:
        return {
            'source': 'repo_yaml',
            'path': repo_path,
            'checks': repo_checks,
            'suggested': [],
            'error': repo_err,
        }

    proj_checks_raw = project_cfg.get('checks') if isinstance(project_cfg, dict) else None
    if isinstance(proj_checks_raw, list) and proj_checks_raw:
        try:
            proj_checks = normalize_checks(proj_checks_raw)
            return {
                'source': 'project',
                'path': None,
                'checks': proj_checks,
                'suggested': [],
                'error': None,
            }
        except CheckError as e:
            return {
                'source': 'project',
                'path': None,
                'checks': [],
                'suggested': [],
                'error': e.detail,
            }

    return {
        'source': 'none',
        'path': None,
        'checks': [],
        'suggested': detect_suggestions(workdir),
        'error': None,
    }


# ── execution ────────────────────────────────────────────────────────────────

def _clip_tail(stdout: str, stderr: str) -> str:
    combined = (stdout or '')
    if stderr:
        combined = (combined + ('\n' if combined and not combined.endswith('\n') else '') + stderr)
    if not combined:
        return ''
    lines = combined.splitlines()
    if len(lines) > MAX_TAIL_LINES:
        lines = lines[-MAX_TAIL_LINES:]
    text = '\n'.join(lines)
    encoded = text.encode('utf-8', errors='replace')
    if len(encoded) > MAX_TAIL_BYTES:
        text = encoded[-MAX_TAIL_BYTES:].decode('utf-8', errors='replace')
    return text


def run_checks(
    checks: Sequence[Dict[str, Any]],
    cwd: str,
    names: Optional[Sequence[str]] = None,
    *,
    source: str = 'repo_yaml',
    revision: str = '',
    revision_match: bool = True,
    runner: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Execute confirmed checks in ``cwd`` with per-check timeouts.

    Never counts a timeout as a pass: a timed-out check has ``status='timed_out'``,
    ``timed_out=True``, and ``exit_code=None``.
    """
    exec_fn = runner or subprocess.run
    all_checks = list(checks or ())
    if not all_checks:
        return {
            'state': 'none',
            'source': 'none',
            'revision': revision,
            'revision_match': bool(revision_match),
            'ran_at': time.time(),
            'results': [],
            'blocking_failures': [],
        }

    if names is not None:
        wanted = [str(n).strip() for n in names if str(n).strip()]
        by_name = {c['name']: c for c in all_checks}
        unknown = [n for n in wanted if n not in by_name]
        if unknown:
            raise CheckError('unknown_check', f'unknown check name(s): {", ".join(unknown)}')
        selected = [by_name[n] for n in wanted]
    else:
        selected = all_checks

    if not selected:
        return {
            'state': 'none',
            'source': source,
            'revision': revision,
            'revision_match': bool(revision_match),
            'ran_at': time.time(),
            'results': [],
            'blocking_failures': [],
        }

    results: List[Dict[str, Any]] = []
    for chk in selected:
        started = time.monotonic()
        timeout = int(chk.get('timeout') or DEFAULT_TIMEOUT)
        try:
            proc = exec_fn(
                ['bash', '-lc', chk['run']],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            dur_ms = max(0, round((time.monotonic() - started) * 1000))
            rc = int(proc.returncode)
            tail = _clip_tail(proc.stdout or '', proc.stderr or '')
            results.append({
                'name': chk['name'],
                'run': chk['run'],
                'kind': chk.get('kind', 'test'),
                'required': bool(chk.get('required', True)),
                'timeout': timeout,
                'status': 'passed' if rc == 0 else 'failed',
                'exit_code': rc,
                'duration_ms': dur_ms,
                'timed_out': False,
                'tail': tail,
            })
        except subprocess.TimeoutExpired as e:
            dur_ms = max(0, round((time.monotonic() - started) * 1000))
            out_s = e.stdout.decode('utf-8', 'replace') if isinstance(e.stdout, bytes) else (e.stdout or '')
            err_s = e.stderr.decode('utf-8', 'replace') if isinstance(e.stderr, bytes) else (e.stderr or '')
            tail = _clip_tail(out_s, err_s)
            if not tail:
                tail = f'Timed out after {timeout}s'
            results.append({
                'name': chk['name'],
                'run': chk['run'],
                'kind': chk.get('kind', 'test'),
                'required': bool(chk.get('required', True)),
                'timeout': timeout,
                'status': 'timed_out',
                'exit_code': None,
                'duration_ms': dur_ms,
                'timed_out': True,
                'tail': tail,
            })
        except OSError as e:
            dur_ms = max(0, round((time.monotonic() - started) * 1000))
            results.append({
                'name': chk['name'],
                'run': chk['run'],
                'kind': chk.get('kind', 'test'),
                'required': bool(chk.get('required', True)),
                'timeout': timeout,
                'status': 'failed',
                'exit_code': None,
                'duration_ms': dur_ms,
                'timed_out': False,
                'tail': f'Failed to launch check: {e}',
            })

    req_results = [r for r in results if r['required']]
    blocking = [r for r in req_results if r['status'] != 'passed']
    if any(r['status'] == 'timed_out' for r in req_results):
        state = 'timed_out'
    elif any(r['status'] == 'failed' for r in req_results):
        state = 'failed'
    elif not req_results and any(r['status'] == 'timed_out' for r in results):
        state = 'timed_out'
    elif not req_results and any(r['status'] == 'failed' for r in results):
        state = 'failed'
    else:
        state = 'passed'

    return {
        'state': state,
        'source': source,
        'revision': revision,
        'revision_match': bool(revision_match),
        'ran_at': time.time(),
        'results': results,
        'blocking_failures': blocking,
    }


def record_check_run_on_task(
    tasks_dir: str,
    task_id: str,
    run_result: Dict[str, Any],
    *,
    atomic_update_meta,
) -> None:
    """Persist a ``run_checks`` result onto ``task.json['check_runs']`` (bounded
    to ``MAX_STORED_RUNS``) so ``task_outcome`` can use it as first-class
    verification evidence."""
    if not task_id:
        return
    task_dir = os.path.join(tasks_dir, task_id)
    if not os.path.isfile(os.path.join(task_dir, 'task.json')):
        return

    # Store compact records (strip bulky tails on task.json; caller already gets full tails).
    compact = {
        'state': run_result.get('state'),
        'source': run_result.get('source'),
        'revision': run_result.get('revision') or '',
        'ran_at': run_result.get('ran_at') or time.time(),
        'results': [
            {
                'name': r.get('name'),
                'run': r.get('run'),
                'kind': r.get('kind'),
                'required': bool(r.get('required', True)),
                'status': r.get('status'),
                'exit_code': r.get('exit_code'),
                'duration_ms': r.get('duration_ms'),
                'timed_out': bool(r.get('timed_out')),
            }
            for r in (run_result.get('results') or [])
        ],
    }

    def mutate(m: Dict[str, Any]) -> None:
        runs = m.get('check_runs')
        if not isinstance(runs, list):
            runs = []
        runs.append(compact)
        m['check_runs'] = runs[-MAX_STORED_RUNS:]

    try:
        atomic_update_meta(task_dir, mutate)
    except Exception as e:
        print(f'[check-registry] failed to store check_runs for {task_id}: {e}',
              file=sys.stderr)


# ── formatting for brief, preamble, and PR body ──────────────────────────────

def format_brief_checks(registry: Optional[Dict[str, Any]]) -> List[str]:
    """Markdown lines for ``ProjectsManager._format_brief_markdown``."""
    if not isinstance(registry, dict):
        return []
    checks = registry.get('checks') or []
    suggested = registry.get('suggested') or []
    lines: List[str] = []
    if checks:
        src = registry.get('source') or 'registry'
        lines.append('')
        lines.append(f'## Checks ({len(checks)} · {src})')
        for c in checks[:12]:
            req = 'required' if c.get('required', True) else 'optional'
            lines.append(
                f"- `{c['name']}` ({c.get('kind', 'test')}, {req}, {c.get('timeout', DEFAULT_TIMEOUT)}s): "
                f"`{c['run']}`")
    elif suggested:
        lines.append('')
        lines.append(f'## Checks (unconfirmed suggestions: {len(suggested)})')
        for c in suggested[:6]:
            lines.append(f"- `{c['name']}` ({c.get('kind', 'test')}): `{c['run']}`")
    return lines


def format_preamble_checks(registry: Optional[Dict[str, Any]]) -> str:
    """Short Build prompt preamble describing the confirmed check registry."""
    if not isinstance(registry, dict):
        return ''
    checks = registry.get('checks') or []
    if not checks:
        return ''
    lines = ['[Project checks — call run_checks before finishing:]']
    for c in checks[:12]:
        req = 'required' if c.get('required', True) else 'optional'
        lines.append(
            f"- {c['name']} ({c.get('kind', 'test')}, {req}, timeout {c.get('timeout', DEFAULT_TIMEOUT)}s): "
            f"{c['run']}")
    return '\n'.join(lines) + '\n\n'


def _fmt_duration(ms: Any) -> str:
    if not isinstance(ms, (int, float)) or ms < 0:
        return '—'
    if ms < 1000:
        return f'{int(ms)}ms'
    s = ms / 1000.0
    if s < 60:
        return f'{s:.1f}s'
    return f'{int(s // 60)}m {int(s % 60):02d}s'


def render_pr_testing_table(
    checks_result: Dict[str, Any],
    *,
    override: Optional[Dict[str, Any]] = None,
) -> str:
    """Render the PR body ``## Testing`` section as a per-check table at the
    exact published revision (#952 #4)."""
    results = checks_result.get('results') or []
    state = checks_result.get('state') or 'none'
    rev = (checks_result.get('revision') or '')[:12]
    rev_note = f' at snapshot `{rev}`' if rev else ''
    lines = ['\n\n## Testing', '']
    if override:
        reason = override.get('reason') or 'human override'
        lines.append(f'> **Check override:** published with failing/timed-out required checks ({reason}).')
        lines.append('')
    lines.append(f'Verification state: **`{state}`**{rev_note} (`revision_match: {str(bool(checks_result.get("revision_match", True))).lower()}`).')
    lines.append('')
    lines.append('| Check | Kind | Required | Status | Exit | Duration |')
    lines.append('|---|---|---|---|---|---|')
    for r in results:
        st = r.get('status') or 'unknown'
        ec = 'timeout' if r.get('timed_out') else (str(r['exit_code']) if r.get('exit_code') is not None else '—')
        req = 'yes' if r.get('required', True) else 'no'
        lines.append(
            f"| `{r.get('name', '')}` | {r.get('kind', 'test')} | {req} | `{st}` | {ec} | {_fmt_duration(r.get('duration_ms'))} |"
        )
    return '\n'.join(lines)


def replace_testing_section(body: str, testing_section: str) -> str:
    """Replace an existing ``## Testing`` section in ``body`` or append it."""
    base = _TESTING_HEADING_RE.sub('', body or '').rstrip()
    return base + testing_section


def resolve_for_task(
    meta: Dict[str, Any],
    get_project_fn: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    project_for_workdir_fn: Optional[Callable[[str], str]] = None,
) -> Tuple[Dict[str, Any], str]:
    """Resolve the active check registry and working directory for a Build."""
    wt = meta.get('worktree') if isinstance(meta.get('worktree'), dict) else {}
    cwd = (wt.get('path') if isinstance(wt.get('path'), str) and wt.get('path') else None) \
        or (meta.get('workdir') if isinstance(meta.get('workdir'), str) else '') \
        or ''
    proj_id = (meta.get('project_id') or '').strip() if isinstance(meta.get('project_id'), str) else ''
    lookup_dir = (wt.get('repo_root') if isinstance(wt.get('repo_root'), str) and wt.get('repo_root') else None) or cwd
    if not proj_id and lookup_dir and project_for_workdir_fn is not None:
        try:
            proj_id = project_for_workdir_fn(lookup_dir) or ''
        except Exception as e:
            print(f'[check-registry] project lookup failed: {e}', file=sys.stderr)
            proj_id = ''
    proj_cfg = None
    if proj_id and get_project_fn is not None:
        try:
            proj_cfg = get_project_fn(proj_id)
        except Exception as e:
            print(f'[check-registry] project config load failed: {e}', file=sys.stderr)
            proj_cfg = None
    return resolve_registry(cwd, proj_cfg), cwd


def _head_revision(cwd: str) -> str:
    """``git rev-parse HEAD`` in ``cwd``, or ``''`` when it is not a git checkout.

    Pins a task check run to the commit it ran on (#1080) so the PR receipt and
    the Factory can tell "checked at this sha" from "checked at some point".
    Never raises: a missing git or a non-repo directory just means no pin.
    """
    if not cwd:
        return ''
    try:
        proc = subprocess.run(
            ['git', '-C', cwd, 'rev-parse', 'HEAD'],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        print(f'[check-registry] revision lookup failed in {cwd}: {e}', file=sys.stderr)
        return ''
    if proc.returncode != 0:
        return ''
    return proc.stdout.strip()


def run_task_checks_on_disk(
    tasks_dir: str,
    task_id: str,
    names: Optional[Sequence[str]] = None,
    *,
    atomic_update_meta,
    get_project_fn=None,
    project_for_workdir_fn=None,
    runner=None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Resolve and run a Build's registered checks in its worktree/workdir,
    recording the compact result on ``task.json['check_runs']``.

    ``revision`` is the worktree's HEAD at run time (#1080), so callers can
    tell whether a later commit made the run stale."""
    task_dir = os.path.join(tasks_dir, task_id)
    meta_path = os.path.join(task_dir, 'task.json')
    if not os.path.isfile(meta_path):
        return None, 'Task not found', 404
    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None, 'Task metadata unreadable', 500

    reg, cwd = resolve_for_task(meta, get_project_fn, project_for_workdir_fn)
    if reg.get('error'):
        return None, reg['error'], 400
    if not cwd or not os.path.isdir(cwd):
        return None, 'Build working directory is unavailable', 400
    try:
        res = run_checks(
            reg['checks'], cwd, names=names, source=reg['source'],
            revision=_head_revision(cwd), revision_match=True, runner=runner)
    except CheckError as e:
        return None, e.detail, 400

    if res['results']:
        record_check_run_on_task(
            tasks_dir, task_id, res, atomic_update_meta=atomic_update_meta)
    return {'task_id': task_id, 'registry': reg, **res}, None, 200


def publish_run_checks(
    meta: Dict[str, Any],
    snapshot_dir: str,
    revision: str,
    *,
    get_project_fn=None,
    project_for_workdir_fn=None,
    runner=None,
) -> Dict[str, Any]:
    """Run the project's confirmed checks at the exact publish snapshot
    revision (#952 #3). Returns ``{state: 'none', ...}`` when no registry is
    configured so existing users are never blocked."""
    proj_id = (meta.get('project_id') or '').strip() if isinstance(meta.get('project_id'), str) else ''
    if not proj_id and snapshot_dir and project_for_workdir_fn is not None:
        try:
            proj_id = project_for_workdir_fn(snapshot_dir) or ''
        except Exception as e:
            print(f'[check-registry] publish project lookup failed: {e}', file=sys.stderr)
            proj_id = ''
    proj_cfg = get_project_fn(proj_id) if (proj_id and get_project_fn) else None
    reg = resolve_registry(snapshot_dir, proj_cfg)
    if reg.get('error'):
        return {
            'state': 'failed',
            'source': reg['source'],
            'revision': revision,
            'revision_match': True,
            'ran_at': time.time(),
            'results': [],
            'blocking_failures': [{'name': '.kc/checks.yaml', 'status': 'failed', 'tail': reg['error']}],
            'error': reg['error'],
        }
    if not reg['checks']:
        return {
            'state': 'none',
            'source': 'none',
            'revision': revision,
            'revision_match': True,
            'ran_at': time.time(),
            'results': [],
            'blocking_failures': [],
        }
    return run_checks(
        reg['checks'], snapshot_dir, source=reg['source'],
        revision=revision, revision_match=True, runner=runner)
