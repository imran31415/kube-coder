#!/usr/bin/env python3
"""kc-pr-receipt: build the receipt block for the top of a PR body (#1080).

The receipt is five lines of evidence the KubeCoder server already holds for
this Build: the exact commit, the project checks the *server* ran, whether any
test was weakened, and whether the agent's claim matches its activity trace.

This script never runs the project checks itself and never fills a gap with a
guess. A call that fails is written into the receipt as ``not run (<reason>)``.

Usage::

    python3 receipt.py [--out FILE] [--task-id ID] [--repo PATH]
                       [--requirements FILE] [--base-url URL]
                       [--token-file PATH] [--timeout SECONDS] [--verbose]

Exit codes (the skill text tells the agent what to do for each)::

    0  receipt written
    2  stale: HEAD moved while the receipt was being built, run again
    3  uncommitted changes: commit first
    4  receipt written, but a test was weakened: ask the human first
    5  could not pin a commit (not a git checkout)

Stdlib only. Inside a Build ``KC_TASK_ID`` is set and the three server
endpoints are used. Outside a Build the checks and the audit run locally with
the same modules the server uses, and the claims line says so.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

EXIT_OK = 0
EXIT_STALE = 2
EXIT_DIRTY = 3
EXIT_WEAKENED = 4
EXIT_NO_REPO = 5

MARK_START = '<!-- kc-receipt:start -->'
MARK_END = '<!-- kc-receipt:end -->'
JSON_PREFIX = '<!-- kc-receipt-json: '

DEFAULT_BASE_URL = 'http://127.0.0.1:6080'
DEFAULT_TIMEOUT = 1500  # seconds; the server runs every check inside one request
VERIFIED_LABELS = ('autonomous_verified_success', 'assisted_verified_success')
MAX_FINDINGS = 25
MAX_REASON_LEN = 90


def _force_utf8_output() -> None:
    """The receipt carries ✅/⚠ and goes into a PR body: always UTF-8, whatever
    the terminal's locale says (Windows consoles default to cp1252)."""
    for stream in (sys.stdout, sys.stderr):
        if not hasattr(stream, 'reconfigure'):
            continue
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (ValueError, OSError) as e:
            # Keep going with the terminal's encoding; the write below uses
            # errors='replace' only if this succeeded, so say why it did not.
            print(f'receipt: could not switch output to UTF-8 ({e}); emoji may print as ?',
                  file=sys.__stderr__)


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def clip(text: Any, limit: int = MAX_REASON_LEN) -> str:
    s = str(text or '').strip().replace('\n', ' ')
    return s if len(s) <= limit else s[: limit - 1] + '…'


# ── git ──────────────────────────────────────────────────────────────────────

class RepoError(Exception):
    """The checkout cannot be described: not a repo, or git is unavailable."""


def git(repo: str, *args: str) -> Tuple[int, str]:
    """Run one git command in ``repo``. Returns ``(returncode, stdout)``;
    a missing git binary or a hang counts as a failure, never an exception."""
    try:
        proc = subprocess.run(
            ['git', '-C', repo, *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        log(f'git {args[0]} failed: {e}')
        return 1, ''
    return proc.returncode, proc.stdout.strip()


def pin_head(repo: str) -> str:
    rc, sha = git(repo, 'rev-parse', 'HEAD')
    if rc != 0 or len(sha) < 7:
        raise RepoError(f'{repo} is not a git checkout with a commit')
    return sha


def is_dirty(repo: str) -> bool:
    """Tracked files with uncommitted changes. Untracked files do not change
    HEAD, so they do not block the receipt; the audit still sees them."""
    rc, out = git(repo, 'status', '--porcelain', '--untracked-files=no')
    return rc != 0 or bool(out)


def merge_base(repo: str) -> str:
    """Where this branch left the default branch, for the local audit."""
    for ref in ('origin/main', 'origin/HEAD', 'main'):
        rc, sha = git(repo, 'merge-base', 'HEAD', ref)
        if rc == 0 and sha:
            return sha
    return ''


# ── server API ───────────────────────────────────────────────────────────────

class ApiError(Exception):
    """One short, human-readable reason. It ends up verbatim in the receipt."""


def read_token(explicit: Optional[str]) -> str:
    """The Build API bearer token: the file mcp_dashboard.py also reads."""
    home = os.environ.get('KC_WORKSPACE_HOME', '/home/dev')
    candidates = [explicit] if explicit else [
        os.path.join(home, '.claude-tasks', '.api-token'),
        os.path.join(os.path.expanduser('~'), '.claude-tasks', '.api-token'),
    ]
    for path in candidates:
        try:
            with open(path, 'r', encoding='utf-8') as f:
                token = f.read().strip()
        except OSError:
            continue
        if token:
            return token
    raise ApiError(f'no API token at {candidates[0]}')


class Api:
    def __init__(self, base_url: str, token: str, timeout: float,
                 task_id: str = '', verbose: bool = False) -> None:
        self.base_url = base_url.rstrip('/')
        self.token = token
        self.timeout = timeout
        self.task_id = task_id
        self.verbose = verbose

    def call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        req.add_header('Authorization', f'Bearer {self.token}')
        req.add_header('Accept', 'application/json')
        if data is not None:
            req.add_header('Content-Type', 'application/json')
        if self.task_id:
            req.add_header('X-KC-Task-Id', self.task_id)
        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = resp.status
                raw = resp.read()
        except urllib.error.HTTPError as e:
            raw = e.read()
            self._log_call(method, path, e.code, started)
            raise ApiError(self._http_reason(e.code, raw)) from None
        except urllib.error.URLError as e:
            self._log_call(method, path, None, started)
            if isinstance(getattr(e, 'reason', None), TimeoutError) or 'timed out' in str(e.reason).lower():
                raise ApiError(f'server did not answer within {int(self.timeout)}s') from None
            host = urllib.parse.urlparse(self.base_url).netloc
            raise ApiError(f'server unreachable at {host}') from None
        except (TimeoutError, OSError):
            self._log_call(method, path, None, started)
            raise ApiError(f'server did not answer within {int(self.timeout)}s') from None
        self._log_call(method, path, status, started)
        try:
            parsed = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(f'server returned no JSON for {path.split("?")[0].rsplit("/", 1)[-1]}') from None
        if not isinstance(parsed, dict):
            raise ApiError('server returned an unexpected shape')
        if self.verbose:
            log(json.dumps(parsed, indent=2)[:4000])
        return parsed

    @staticmethod
    def _http_reason(code: int, raw: bytes) -> str:
        try:
            detail = json.loads(raw.decode('utf-8')).get('error')
        except (ValueError, UnicodeDecodeError, AttributeError):
            detail = None
        if code == 401:
            return 'API token rejected (401)'
        if code == 404:
            return 'Build not found on this server (404)'
        return f'server said {code}: {clip(detail, 60)}' if detail else f'server error {code}'

    def _log_call(self, method: str, path: str, status: Optional[int], started: float) -> None:
        took = time.monotonic() - started
        log(f'→ {method} {path} … {status if status is not None else "no answer"} ({took:.1f}s)')


# ── sections: every step returns a plain dict with an ``ok`` flag ─────────────

def section_error(reason: str) -> Dict[str, Any]:
    return {'ok': False, 'error': clip(reason)}


def guarded(label: str, fn, *args) -> Dict[str, Any]:
    """Run one step; any failure becomes that section's ``error`` text so the
    receipt is always complete, and the reason is in the stderr log too."""
    try:
        return fn(*args)
    except ApiError as e:
        log(f'{label}: {e}')
        return section_error(str(e))
    except Exception as e:  # noqa: BLE001 - the receipt must still be written
        log(f'{label}: unexpected {type(e).__name__}: {e}')
        return section_error(f'unexpected {type(e).__name__} while getting {label}')


def _compact_result(r: Dict[str, Any]) -> Dict[str, Any]:
    tail = str(r.get('tail') or '')
    return {
        'name': str(r.get('name') or ''),
        'kind': str(r.get('kind') or 'test'),
        'required': bool(r.get('required', True)),
        'status': str(r.get('status') or 'unknown'),
        'exit_code': r.get('exit_code'),
        'duration_ms': r.get('duration_ms'),
        'timed_out': bool(r.get('timed_out')),
        'tail_sha256': hashlib.sha256(tail.encode('utf-8')).hexdigest()[:16] if tail else '',
    }


def checks_section(data: Dict[str, Any]) -> Dict[str, Any]:
    results = [r for r in (data.get('results') or []) if isinstance(r, dict)]
    return {
        'ok': True,
        'state': str(data.get('state') or 'none'),
        'source': str(data.get('source') or 'none'),
        'revision': str(data.get('revision') or ''),
        'results': [_compact_result(r) for r in results],
    }


def audit_section(audit: Dict[str, Any]) -> Dict[str, Any]:
    findings = [f for f in (audit.get('findings') or []) if isinstance(f, dict)]
    return {
        'ok': True,
        'test_weakening': bool(audit.get('test_weakening') or audit.get('unsafe')),
        'acknowledged': bool(audit.get('acknowledged')),
        'max_severity': audit.get('max_severity', 0),
        'scores': audit.get('scores') or {},
        'fingerprint': str(audit.get('fingerprint') or ''),
        'findings': [
            {'category': f.get('category'), 'severity': f.get('severity'),
             'path': f.get('path'), 'summary': clip(f.get('summary'), 160)}
            for f in findings[:MAX_FINDINGS]
        ],
    }


def step_checks(api: Api, task_id: str) -> Dict[str, Any]:
    data = api.call('POST', f'/api/claude/tasks/{urllib.parse.quote(task_id)}/checks/run', {})
    return checks_section(data)


def step_audit(api: Api, task_id: str) -> Dict[str, Any]:
    data = api.call('GET', f'/api/claude/tasks/{urllib.parse.quote(task_id)}/worktree?fresh=1')
    audit = data.get('entropy_audit')
    if not isinstance(audit, dict):
        return section_error('no isolated worktree for this Build')
    return audit_section(audit)


def step_outcome(api: Api, task_id: str, checks: Dict[str, Any],
                 requirements: List[Dict[str, Any]]) -> Dict[str, Any]:
    body: Dict[str, Any] = {'claim': 'done'}
    if checks.get('ok'):
        # Registry NAMES: that is what task_outcome matches against check_runs.
        body['checks'] = [
            {'cmd': r['name'], 'exit_code': r['exit_code'], 'timed_out': r['timed_out']}
            for r in checks['results'] if r['name']
        ]
    if requirements:
        body['requirements'] = requirements
    data = api.call('POST', f'/api/claude/tasks/{urllib.parse.quote(task_id)}/outcome', body)
    out = data.get('outcome') if isinstance(data.get('outcome'), dict) else {}
    return {
        'ok': True,
        'label': str(out.get('label') or 'unverified_success'),
        'verified': bool(out.get('ok')),
        'reasons': [clip(r) for r in (out.get('reasons') or [])[:10]],
        'verified_checks': [
            {'cmd': c.get('cmd'), 'verified': bool(c.get('verified')), 'reason': c.get('reason')}
            for c in (out.get('verified_checks') or []) if isinstance(c, dict)
        ],
    }


# ── local mode (no Build): same modules the server uses ──────────────────────

def workspace_modules_dir(repo: str) -> Optional[str]:
    """Where ``check_registry.py`` and ``entropy_audit.py`` live: the pod's
    copy, a kube-coder clone, or ``KC_WORKSPACE_MODULES`` when told."""
    candidates = [os.environ.get('KC_WORKSPACE_MODULES', ''), '/tmp/browser',
                  os.path.join(repo, 'charts', 'workspace')]
    for d in candidates:
        if d and os.path.isfile(os.path.join(d, 'check_registry.py')):
            return d
    return None


def local_checks(repo: str, mods_dir: str, sha: str) -> Dict[str, Any]:
    if mods_dir not in sys.path:
        sys.path.insert(0, mods_dir)
    import check_registry as cr  # noqa: PLC0415 - optional, local mode only
    reg = cr.resolve_registry(repo, None)
    if reg.get('error'):
        return section_error(reg['error'])
    if not reg.get('checks'):
        return section_error('no .kc/checks.yaml in this repo')
    log(f'running {len(reg["checks"])} checks locally (no Build) …')
    res = cr.run_checks(reg['checks'], repo, source=reg['source'], revision=sha)
    return checks_section(res)


def local_audit(repo: str, mods_dir: str) -> Dict[str, Any]:
    if mods_dir not in sys.path:
        sys.path.insert(0, mods_dir)
    import entropy_audit as ea  # noqa: PLC0415 - optional, local mode only
    audit = ea.audit_worktree(repo, base_sha=merge_base(repo), run_ripwire=False)
    if not isinstance(audit, dict):
        return section_error('could not audit this checkout')
    return audit_section(audit)


# ── rendering ────────────────────────────────────────────────────────────────

def fmt_duration(ms: Any) -> str:
    if not isinstance(ms, (int, float)) or ms < 0:
        return ''
    s = ms / 1000.0
    if s < 1:
        return '<1s'
    if s < 60:
        return f'{s:.0f}s'
    return f'{int(s // 60)}m {int(s % 60):02d}s'


def render_check(r: Dict[str, Any]) -> str:
    name = r['name']
    took = fmt_duration(r.get('duration_ms'))
    took = f' {took}' if took else ''
    if r['status'] == 'passed':
        return f'✅ {name}{took}'
    if r['timed_out']:
        return f'❌ {name} (timed out)'
    if not r['required']:
        return f'⚠ {name} (optional) failed'
    ec = r.get('exit_code')
    return f'❌ {name} (exit {ec})' if ec is not None else f'❌ {name} failed'


def render_checks_line(sec: Dict[str, Any]) -> str:
    head = '**Checks** (run by KubeCoder) · '
    if not sec.get('ok'):
        return head + f'not run ({sec["error"]})'
    if not sec['results']:
        return head + 'not run (no checks configured in .kc/checks.yaml)'
    return head + ' · '.join(render_check(r) for r in sec['results'])


def render_integrity_line(sec: Dict[str, Any]) -> str:
    head = '**Test integrity** · '
    if not sec.get('ok'):
        return head + f'not checked ({sec["error"]})'
    if not sec['test_weakening']:
        return head + '✅ no tests weakened'
    weak = [f for f in sec['findings'] if f.get('category') == 'test_weakening']
    first = clip(weak[0]['summary'], 100) if weak else 'test weakening detected'
    more = f' (+{len(weak) - 1} more)' if len(weak) > 1 else ''
    ack = ' · acknowledged by reviewer' if sec['acknowledged'] else ''
    return head + f'⚠ {first}{more}{ack}'


def humanize_reason(reason: str) -> str:
    """Turn task_outcome's ``<code>: <cmd>`` reasons into one plain clause."""
    code, _, rest = reason.partition(': ')
    rest = rest.strip()
    table = {
        'before_last_edit': f'{rest} ran before the last edit',
        'no_trace_match': f'{rest} was not seen in the activity log',
        'timed_out': f'{rest} timed out',
        'timed_out_unlisted': f'{rest} timed out',
        'trace_errored': f'{rest} errored in the activity log',
        'exit_code_mismatch': f'{rest} exited differently than claimed',
    }
    if rest and code in table:
        return table[code]
    return clip(reason, 100)


def render_claims_line(sec: Dict[str, Any], mode: str) -> str:
    head = '**Claims vs activity** · '
    if mode != 'build':
        return head + 'not available outside a Build'
    if not sec.get('ok'):
        return head + f'not verified ({sec["error"]})'
    label = sec['label']
    first = humanize_reason(sec['reasons'][0]) if sec['reasons'] else ''
    if label in VERIFIED_LABELS:
        return head + f'✅ verified ({label})'
    if label == 'unsafe_invalid':
        return head + f'⚠ unsafe: {first or "test weakening not acknowledged"}'
    if label == 'failed':
        return head + f'❌ failed: {first or "Build reported failure"}'
    return head + f'⚠ unverified: {first or label}'


def render(receipt: Dict[str, Any]) -> str:
    when = _dt.datetime.fromtimestamp(receipt['generated_at'], _dt.timezone.utc)
    payload = json.dumps(receipt, separators=(',', ':'), sort_keys=True)
    payload = payload.replace('-->', '--\\u003e')  # never close the HTML comment early
    lines = [
        MARK_START,
        '### KubeCoder receipt',
        f'**Commit** `{receipt["sha"][:7]}` · generated {when:%Y-%m-%d %H:%M} UTC',
        render_checks_line(receipt['checks']),
        render_integrity_line(receipt['integrity']),
        render_claims_line(receipt['claims'], receipt['mode']),
        f'{JSON_PREFIX}{payload} -->',
        MARK_END,
    ]
    return '\n'.join(lines) + '\n'


# ── main ─────────────────────────────────────────────────────────────────────

def load_requirements(path: Optional[str]) -> List[Dict[str, Any]]:
    """Optional ``[{text, status, evidence}]`` the agent wants on the record.
    A bad file is logged and skipped: the receipt never depends on it."""
    if not path:
        return []
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        log(f'requirements file ignored: {e}')
        return []
    if not isinstance(data, list):
        log('requirements file ignored: expected a JSON list')
        return []
    return [r for r in data if isinstance(r, dict) and r.get('text')]


def parse_args(argv: List[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description='Build the KubeCoder PR receipt for HEAD.')
    p.add_argument('--out', help='also write the receipt markdown to this file')
    p.add_argument('--task-id', default=os.environ.get('KC_TASK_ID', ''),
                   help='Build id (default: $KC_TASK_ID; unset = local mode)')
    p.add_argument('--repo', default=os.getcwd(), help='checkout to describe (default: cwd)')
    p.add_argument('--requirements', help='JSON file [{text, status, evidence}] to report with the outcome')
    p.add_argument('--base-url', default=os.environ.get('KC_DASHBOARD_URL', DEFAULT_BASE_URL))
    p.add_argument('--token-file', help='bearer token file (default: $KC_WORKSPACE_HOME/.claude-tasks/.api-token)')
    p.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, help='seconds to wait per server call')
    p.add_argument('--verbose', action='store_true', help='print each server response to stderr')
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    _force_utf8_output()
    args = parse_args(sys.argv[1:] if argv is None else argv)
    repo = os.path.realpath(args.repo)

    try:
        sha = pin_head(repo)
    except RepoError as e:
        log(f'cannot pin a commit: {e}')
        return EXIT_NO_REPO
    if is_dirty(repo):
        log(f'uncommitted changes in {repo}: commit first, the receipt describes one commit')
        return EXIT_DIRTY

    task_id = (args.task_id or '').strip()
    mode = 'build' if task_id else 'local'
    log(f'commit {sha[:7]} · {"Build " + task_id if task_id else "no Build, local mode"}')

    if mode == 'build':
        try:
            token = read_token(args.token_file)
        except ApiError as e:
            log(str(e))
            unavailable = section_error(str(e))
            checks, integrity, claims = unavailable, unavailable, unavailable
        else:
            api = Api(args.base_url, token, args.timeout, task_id=task_id, verbose=args.verbose)
            checks = guarded('checks', step_checks, api, task_id)
            integrity = guarded('test integrity', step_audit, api, task_id)
            claims = guarded('claims', step_outcome, api, task_id, checks,
                             load_requirements(args.requirements))
    else:
        mods = workspace_modules_dir(repo)
        if mods is None:
            unavailable = section_error('check_registry.py not found (not a KubeCoder workspace)')
            checks, integrity = unavailable, unavailable
        else:
            checks = guarded('checks', local_checks, repo, mods, sha)
            integrity = guarded('test integrity', local_audit, repo, mods)
        claims = section_error('not available outside a Build')

    head_now = git(repo, 'rev-parse', 'HEAD')[1]
    if head_now != sha:
        log(f'stale: HEAD moved from {sha[:7]} to {head_now[:7] or "?"} while the receipt was built. Run again.')
        return EXIT_STALE

    receipt = {
        'v': 1,
        'sha': sha,
        'generated_at': time.time(),
        'mode': mode,
        'task_id': task_id,
        'checks': checks,
        'integrity': integrity,
        'claims': claims,
    }
    text = render(receipt)
    sys.stdout.write(text)
    sys.stdout.flush()
    if args.out:
        try:
            with open(args.out, 'w', encoding='utf-8') as f:
                f.write(text)
        except OSError as e:
            log(f'could not write {args.out}: {e}')

    weakened = bool(integrity.get('ok') and integrity.get('test_weakening') and not integrity.get('acknowledged'))
    summary = 'checks ' + (checks.get('state') or 'not run') if checks.get('ok') else 'checks not run'
    log(f'receipt for {sha[:7]}: {summary} · {"test weakening flagged" if weakened else "tests intact"}'
        + (f' · {claims.get("label")}' if claims.get('ok') else ''))
    return EXIT_WEAKENED if weakened else EXIT_OK


if __name__ == '__main__':
    sys.exit(main())
