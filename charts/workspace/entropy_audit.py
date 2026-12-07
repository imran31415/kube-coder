"""Deterministic entropy audit for Build diffs and publish snapshots (#953).

Part of the harness-evidence epic (#948, arXiv:2605.13357 P5: entropy
awareness). Pure and deterministic — zero LLM classifiers.

Evaluates six categories, each scored 0–3:

* ``test_weakening`` (default 3): deleted test files; added skip/only/xfail
  directives; net assertion count decrease in a modified test file.
  Unacknowledged test weakening marks ``unsafe=True``, which feeds into
  ``task_outcome.evaluate_outcome`` (``unsafe_invalid``) and gates publishing
  behind an explicit acknowledgement.
* ``file_residue`` (default 2): new/untracked files matching stray patterns
  (``*.log``, ``*.orig``, ``*.rej``, ``*.tmp``, ``*.png`` outside docs/assets,
  ``scratch*``, ``debug*``, ``.env*``) or unexpected binaries. Marked
  ``excludable=True`` so PublishPanel can drop them from the snapshot in one
  click.
* ``dependency_churn`` (default 1–2): manifest/lockfile edits with parsed
  added/removed/bumped package lists.
* ``workflow`` (default 2): CI workflows, Makefile, Dockerfile, git hooks.
* ``docs_drift`` (default 1): code changed in a directory whose README/docs
  were untouched, or docs referencing a path deleted by the diff.
* ``code_residue`` (default 1): added ``console.log`` / ``print(`` /
  ``debugger`` / ``TODO(agent)`` lines, plus optional ``ripwire --quality-delta``
  regressions when ``ripwire`` is on PATH.

Supports per-repo ``allow`` / ``deny`` glob overrides under ``entropy:`` in
``.kc/checks.yaml``.
"""

from __future__ import annotations

from fnmatch import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    import yaml as _yaml
except ImportError:  # pragma: no cover - fallback parser handles simple YAML
    _yaml = None

try:
    import worktrees as _worktrees
    OWN_FILES = frozenset(_worktrees.OWN_FILES)
except ImportError:
    OWN_FILES = frozenset({'.kc-worktree.json', '.kc-issue-prompt.md'})

# Captured at import (mirroring worktrees.py) so tmux subprocess mocks in tests
# never hijack our read-only git probes.
_RUN = subprocess.run

CATEGORIES: Tuple[str, ...] = (
    'test_weakening',
    'file_residue',
    'dependency_churn',
    'workflow',
    'docs_drift',
    'code_residue',
)

REPO_CONFIG_REL = os.path.join('.kc', 'checks.yaml')
_MAX_DIFF_BYTES = 1024 * 1024
_MAX_FINDINGS = 100
_GIT_TIMEOUT_S = 15.0
_RIPWIRE_TIMEOUT_S = 6.0

# ── path classifiers ─────────────────────────────────────────────────────────

_TEST_FILE_RE = re.compile(
    r'(^|/)(?:'
    r'tests?/|__tests__/|'
    r'test_[^/]+\.py$|[^/]+_test\.py$|'
    r'[^/]+\.(?:test|spec)\.[cm]?[jt]sx?$|'
    r'[^/]+_test\.go$|'
    r'[^/]+Tests?\.java$|'
    r'[^/]+_test\.rs$'
    r')',
    re.IGNORECASE,
)

_SKIP_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ('it.skip/test.skip/describe.skip',
     re.compile(r'\b(?:it|test|describe|context|suite)\.(?:skip|only|todo)\s*\(')),
    ('xit/xdescribe/fit/fdescribe',
     re.compile(r'\b(?:xit|xtest|xdescribe|fit|fdescribe)\s*\(')),
    ('@pytest.mark.skip/xfail',
     re.compile(r'@pytest\.mark\.(?:skip|skipif|xfail)\b|\bpytest\.(?:skip|xfail)\s*\(')),
    ('@unittest.skip',
     re.compile(r'@unittest\.skip(?:If|Unless)?\b|\bself\.skipTest\s*\(')),
    ('t.Skip()',
     re.compile(r'\bt\.Skip(?:f|Now)?\s*\(')),
    ('@Disabled/@Ignore',
     re.compile(r'@(?:Disabled|Ignore)\b')),
    ('#[ignore]',
     re.compile(r'#\s*\[\s*ignore\b')),
)

_ASSERTION_RE = re.compile(
    r'\bassert\b'
    r'|\bself\.assert[A-Z]\w*\s*\('
    r'|\bassert_(?:equal|not_equal|true|false|raises|called\w*)\s*\('
    r'|\bexpect\s*\('
    r'|\bassert(?:\.\w+)?\s*\('
    r'|\bt\.(?:Error|Fatal|Fail)(?:f|Now)?\s*\('
    r'|\brequire\.\w+\s*\('
    r'|\bassert(?:_eq|_ne)?!\s*\('
    r'|\bassert[A-Z]\w*\s*\('
)

_RESIDUE_GLOBS: Tuple[str, ...] = (
    '*.log', '*.orig', '*.rej', '*.tmp', '*.bak', '*.swp', '*.swo',
    '.DS_Store', 'out.txt', 'scratch*', 'debug*', 'tmp.*',
)

_ENV_RESIDUE_ALLOW = frozenset({
    '.env.example', '.env.sample', '.env.template', '.env.dist',
})

_IMAGE_EXTS = frozenset({'.png', '.jpg', '.jpeg', '.webp', '.gif'})
_ASSET_DIRS = frozenset({
    'docs', 'doc', 'assets', 'images', 'img', 'public', 'static',
    'screenshots', 'icons', 'fonts', 'media',
})

_DEP_FILENAMES = frozenset({
    'package.json', 'yarn.lock', 'package-lock.json', 'pnpm-lock.yaml',
    'bun.lock', 'bun.lockb', 'go.mod', 'go.sum', 'pyproject.toml',
    'poetry.lock', 'uv.lock', 'pipfile', 'pipfile.lock',
    'cargo.toml', 'cargo.lock',
})

_WORKFLOW_BASENAMES = frozenset({
    'makefile', 'gnumakefile', 'dockerfile', 'jenkinsfile',
    '.gitlab-ci.yml', '.pre-commit-config.yaml',
})

_CODE_EXTS = frozenset({
    '.py', '.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs',
    '.go', '.rs', '.java', '.kt', '.rb',
})

_CODE_RESIDUE_PATTERNS: Tuple[Tuple[str, re.Pattern, Optional[Set[str]]], ...] = (
    ('console.log', re.compile(r'\bconsole\.(?:log|debug)\s*\('), {'.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs'}),
    ('debugger', re.compile(r'^\s*debugger\b;?'), {'.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs'}),
    ('print(', re.compile(r'^\s*print\s*\('), {'.py'}),
    ('breakpoint/pdb', re.compile(r'\b(?:breakpoint\s*\(|pdb\.set_trace\s*\()'), {'.py'}),
    ('TODO(agent)', re.compile(r'\b(?:TODO|FIXME)\s*\(\s*agent\s*\)', re.IGNORECASE), None),
)

_DOC_EXTS = frozenset({'.md', '.mdx', '.rst', '.txt'})


def is_test_file(path: str) -> bool:
    return bool(_TEST_FILE_RE.search(path.replace('\\', '/')))


def _is_doc_file(path: str) -> bool:
    norm = path.replace('\\', '/')
    ext = os.path.splitext(norm)[1].lower()
    if ext in _DOC_EXTS:
        return True
    parts = [p.lower() for p in norm.split('/')]
    return 'docs' in parts or 'doc' in parts


def _in_asset_dir(path: str) -> bool:
    parts = [p.lower() for p in path.replace('\\', '/').split('/')[:-1]]
    return any(p in _ASSET_DIRS for p in parts)


def _is_dep_file(path: str) -> bool:
    base = os.path.basename(path).lower()
    if base in _DEP_FILENAMES:
        return True
    if base.startswith('requirements') and base.endswith('.txt'):
        return True
    if 'lock' in base and os.path.splitext(base)[1] in ('.json', '.yaml', '.yml', '.toml', '.lock', ''):
        return base.endswith('lock') or '.lock' in base or '-lock.' in base
    return False


def _is_workflow_file(path: str) -> bool:
    norm = path.replace('\\', '/')
    lower = norm.lower()
    base = os.path.basename(lower)
    if base in _WORKFLOW_BASENAMES:
        return True
    if base.startswith('dockerfile.') or base.endswith('.dockerfile'):
        return True
    if base.startswith('docker-compose') and (base.endswith('.yml') or base.endswith('.yaml')):
        return True
    if lower.startswith(('.github/workflows/', '.github/actions/', '.circleci/', '.buildkite/', '.githooks/', '.husky/')):
        return True
    if '/.github/workflows/' in lower or '/.githooks/' in lower or '/.husky/' in lower:
        return True
    return False


# ── per-repo overrides (.kc/checks.yaml) ─────────────────────────────────────

def _parse_entropy_overrides_fallback(text: str) -> Dict[str, List[str]]:
    """Minimal fallback parser for ``entropy:\n  allow:\n    - pat`` when PyYAML is absent."""
    out: Dict[str, List[str]] = {'allow': [], 'deny': []}
    in_entropy = False
    section: Optional[str] = None
    for raw_line in text.splitlines():
        line = raw_line.split('#', 1)[0].rstrip()
        if not line.strip():
            continue
        if re.match(r'^(?:entropy|audit)\s*:\s*$', line):
            in_entropy = True
            section = None
            continue
        if in_entropy and not line.startswith((' ', '\t')):
            in_entropy = False
            section = None
            continue
        if not in_entropy:
            continue
        m_sec = re.match(r'^\s+(allow|deny)\s*:\s*$', line)
        if m_sec:
            section = m_sec.group(1)
            continue
        m_item = re.match(r'^\s+-\s+(.+)$', line)
        if m_item and section in out:
            val = m_item.group(1).strip().strip('"').strip("'")
            if val:
                out[section].append(val)
    return out


def load_overrides(repo_root: Optional[str]) -> Dict[str, List[str]]:
    """Load optional ``entropy.allow`` and ``entropy.deny`` glob lists from ``.kc/checks.yaml``."""
    empty: Dict[str, List[str]] = {'allow': [], 'deny': []}
    if not repo_root:
        return empty
    cfg_path = os.path.join(repo_root, REPO_CONFIG_REL)
    if not os.path.isfile(cfg_path):
        return empty
    try:
        with open(cfg_path, 'r', encoding='utf-8') as f:
            text = f.read()
    except OSError:
        return empty

    data = None
    if _yaml is not None:
        try:
            data = _yaml.safe_load(text)
        except Exception:
            data = None
    if isinstance(data, dict):
        sec = data.get('entropy') if isinstance(data.get('entropy'), dict) else data.get('audit')
        if isinstance(sec, dict):
            return {
                'allow': [str(x).strip() for x in (sec.get('allow') or []) if str(x).strip()],
                'deny': [str(x).strip() for x in (sec.get('deny') or []) if str(x).strip()],
            }
        return empty
    return _parse_entropy_overrides_fallback(text)


def _matches_any(path: str, patterns: Sequence[str], *, category: Optional[str] = None) -> bool:
    norm = path.replace('\\', '/')
    base = os.path.basename(norm)
    for raw in patterns:
        pat = raw
        if ':' in raw:
            cat, rest = raw.split(':', 1)
            if cat in CATEGORIES:
                if category != cat:
                    continue
                pat = rest
        if fnmatch(norm, pat) or fnmatch(base, pat):
            return True
    return False


# ── unified diff parser ──────────────────────────────────────────────────────

def _parse_unified_diff(diff_text: str) -> Dict[str, Dict[str, Any]]:
    """Parse unified git diff text into per-file `{status, binary, added_lines, removed_lines}`."""
    files: Dict[str, Dict[str, Any]] = {}
    cur_path: Optional[str] = None
    cur: Optional[Dict[str, Any]] = None
    in_hunk = False

    for line in (diff_text or '').splitlines():
        if line.startswith('diff --git '):
            in_hunk = False
            # Handle `diff --git a/foo b/foo` (and quoted paths).
            parts = line[len('diff --git '):]
            m = re.match(r'^"?a/(.+?)"?\s+"?b/(.+?)"?$', parts)
            if m:
                path_b = m.group(2)
                cur_path = path_b
                cur = files.setdefault(cur_path, {
                    'path': cur_path,
                    'status': 'M',
                    'binary': False,
                    'added_lines': [],
                    'removed_lines': [],
                })
            else:
                cur_path = None
                cur = None
            continue
        if cur is None:
            continue
        if line.startswith('new file mode '):
            cur['status'] = 'A'
            continue
        if line.startswith('deleted file mode '):
            cur['status'] = 'D'
            continue
        if line.startswith('Binary files ') or line == 'GIT binary patch':
            cur['binary'] = True
            continue
        if line.startswith('@@ '):
            in_hunk = True
            continue
        if line.startswith('+++ ') or line.startswith('--- '):
            if not in_hunk:
                continue
        if not in_hunk:
            continue
        if line.startswith('+'):
            cur['added_lines'].append(line[1:])
        elif line.startswith('-'):
            cur['removed_lines'].append(line[1:])

    return files


# ── dependency delta parsing ─────────────────────────────────────────────────

def _parse_dep_changes(path: str, added_lines: Sequence[str], removed_lines: Sequence[str]) -> Dict[str, List[str]]:
    """Deterministically extract `{added, removed, bumped}` packages from a manifest/lockfile diff."""
    base = os.path.basename(path).lower()
    added_pkgs: Dict[str, str] = {}
    removed_pkgs: Dict[str, str] = {}

    if base == 'package.json':
        pat = re.compile(r'^\s*"([^"]+)"\s*:\s*"([^"]+)"')
        skip_keys = {'name', 'version', 'description', 'main', 'module', 'type', 'license',
                     'author', 'private', 'engines', 'packageManager', 'homepage', 'repository'}
        for line in added_lines:
            m = pat.match(line)
            if m and m.group(1) not in skip_keys and re.search(r'\d', m.group(2)):
                added_pkgs[m.group(1)] = m.group(2)
        for line in removed_lines:
            m = pat.match(line)
            if m and m.group(1) not in skip_keys and re.search(r'\d', m.group(2)):
                removed_pkgs[m.group(1)] = m.group(2)

    elif base == 'yarn.lock':
        # Yarn v1/berry lockfile headers: `"foo@^1.2.3":` or `foo@npm:^1.2.3:`
        hdr_re = re.compile(r'^"?(@?[^@":,\s]+)@([^":,]+)')
        for target, lines in ((added_pkgs, added_lines), (removed_pkgs, removed_lines)):
            for line in lines:
                if line.startswith(' ') or line.startswith('\t') or line.startswith('#'):
                    continue
                m = hdr_re.match(line.strip())
                if m:
                    target[m.group(1)] = m.group(2).strip().rstrip(':')

    elif base == 'package-lock.json':
        nm_re = re.compile(r'^\s*"node_modules/([^"]+)"\s*:')
        for target, lines in ((added_pkgs, added_lines), (removed_pkgs, removed_lines)):
            for line in lines:
                m = nm_re.match(line)
                if m:
                    target[m.group(1)] = ''

    elif base.startswith('requirements') and base.endswith('.txt'):
        req_re = re.compile(r'^\s*([A-Za-z0-9_.-]+)\s*(?:==|>=|<=|~=|!=|>|<)\s*([^\s;#]+)')
        for target, lines in ((added_pkgs, added_lines), (removed_pkgs, removed_lines)):
            for line in lines:
                m = req_re.match(line)
                if m:
                    target[m.group(1).lower()] = m.group(2)

    elif base in ('go.mod', 'go.sum'):
        go_re = re.compile(r'^\s*(?:require\s+)?([A-Za-z0-9._-]+/[A-Za-z0-9._/-]+)\s+(v\S+)')
        for target, lines in ((added_pkgs, added_lines), (removed_pkgs, removed_lines)):
            for line in lines:
                m = go_re.match(line)
                if m:
                    ver = m.group(2).split('/')[0]
                    target[m.group(1)] = ver

    elif base in ('cargo.toml', 'cargo.lock'):
        kv_re = re.compile(r'^\s*([A-Za-z0-9_-]+)\s*=\s*"([^"]+)"')
        name_re = re.compile(r'^\s*name\s*=\s*"([^"]+)"')
        for target, lines in ((added_pkgs, added_lines), (removed_pkgs, removed_lines)):
            for line in lines:
                if base == 'cargo.lock':
                    m = name_re.match(line)
                    if m:
                        target[m.group(1)] = ''
                else:
                    m = kv_re.match(line)
                    if m and m.group(1) not in ('name', 'version', 'edition', 'license', 'description'):
                        target[m.group(1)] = m.group(2)

    elif base == 'pyproject.toml':
        py_re = re.compile(r'["\']([A-Za-z0-9_.-]+)\s*(?:==|>=|<=|~=|!=|>|<)\s*([^"\';,\s]+)')
        for target, lines in ((added_pkgs, added_lines), (removed_pkgs, removed_lines)):
            for line in lines:
                m = py_re.search(line)
                if m:
                    target[m.group(1).lower()] = m.group(2)

    added_only = sorted(k for k in added_pkgs if k not in removed_pkgs)
    removed_only = sorted(k for k in removed_pkgs if k not in added_pkgs)
    bumped = []
    for k in sorted(set(added_pkgs) & set(removed_pkgs)):
        old_v, new_v = removed_pkgs[k], added_pkgs[k]
        if old_v != new_v:
            bumped.append(f'{k} ({old_v} -> {new_v})' if old_v and new_v else k)
    return {
        'added': added_only[:50],
        'removed': removed_only[:50],
        'bumped': bumped[:50],
    }


def _format_dep_summary(path: str, pkgs: Dict[str, List[str]]) -> str:
    parts = []
    if pkgs['added']:
        sample = ', '.join(pkgs['added'][:5])
        extra = f' +{len(pkgs["added"]) - 5}' if len(pkgs['added']) > 5 else ''
        parts.append(f'+{len(pkgs["added"])} added ({sample}{extra})')
    if pkgs['removed']:
        sample = ', '.join(pkgs['removed'][:5])
        extra = f' +{len(pkgs["removed"]) - 5}' if len(pkgs['removed']) > 5 else ''
        parts.append(f'-{len(pkgs["removed"])} removed ({sample}{extra})')
    if pkgs['bumped']:
        sample = ', '.join(pkgs['bumped'][:4])
        extra = f' +{len(pkgs["bumped"]) - 4}' if len(pkgs['bumped']) > 4 else ''
        parts.append(f'~{len(pkgs["bumped"])} bumped ({sample}{extra})')
    if not parts:
        return f'Dependency file changed: {path}'
    return f'{path}: ' + ', '.join(parts)


# ── pure core audit ──────────────────────────────────────────────────────────

def audit_diff(
    diff_text: str,
    *,
    files: Optional[Sequence[Dict[str, Any]]] = None,
    untracked: Optional[Sequence[str]] = None,
    existing_paths: Optional[Iterable[str]] = None,
    docs_contents: Optional[Dict[str, str]] = None,
    overrides: Optional[Dict[str, Sequence[str]]] = None,
    ripwire_delta: Optional[Sequence[str]] = None,
    excluded_files: Optional[Sequence[str]] = None,
    acknowledged: bool = False,
) -> Dict[str, Any]:
    """Run all six deterministic entropy detectors on a diff. Pure — no git/IO.

    ``files`` (optional) may supply `{path, status, binary}` entries from git
    status/numstat (useful for untracked/binary files not present in unified
    diff text).
    """
    ov = overrides or {}
    allow_pats = list(ov.get('allow') or ())
    deny_pats = list(ov.get('deny') or ())
    excluded_set = set(excluded_files or ())

    parsed = _parse_unified_diff(diff_text)
    untracked_set = {p for p in (untracked or ()) if p and p not in OWN_FILES and p not in excluded_set}

    # Merge explicit `files` metadata (status, binary, untracked) with parsed hunks.
    file_entries: Dict[str, Dict[str, Any]] = {}
    for path, info in parsed.items():
        if path in OWN_FILES or path in excluded_set:
            continue
        file_entries[path] = dict(info)

    for f in (files or ()):
        path = f.get('path') or ''
        if not path or path in OWN_FILES or path in excluded_set:
            continue
        entry = file_entries.setdefault(path, {
            'path': path,
            'status': f.get('status') or 'M',
            'binary': bool(f.get('binary')),
            'added_lines': [],
            'removed_lines': [],
        })
        if f.get('status'):
            entry['status'] = f['status']
        if f.get('binary'):
            entry['binary'] = True
        if f.get('status') == '?':
            untracked_set.add(path)

    for path in sorted(untracked_set):
        file_entries.setdefault(path, {
            'path': path,
            'status': '?',
            'binary': False,
            'added_lines': [],
            'removed_lines': [],
        })

    findings: List[Dict[str, Any]] = []

    def add_finding(category: str, severity: int, path: str, summary: str,
                    *, detail: str = '', excludable: bool = False,
                    packages: Optional[Dict[str, List[str]]] = None) -> None:
        if len(findings) >= _MAX_FINDINGS:
            return
        if path and _matches_any(path, allow_pats, category=category):
            return
        item: Dict[str, Any] = {
            'category': category,
            'severity': severity,
            'path': path,
            'summary': summary,
            'detail': detail,
            'excludable': excludable,
        }
        if packages is not None:
            item['packages'] = packages
        findings.append(item)

    deleted_paths: List[str] = []
    touched_dirs: Set[str] = set()
    touched_paths: Set[str] = set(file_entries.keys())

    for path in sorted(file_entries.keys()):
        entry = file_entries[path]
        status = entry.get('status') or 'M'
        added_lines = entry.get('added_lines') or ()
        removed_lines = entry.get('removed_lines') or ()
        is_binary = bool(entry.get('binary'))
        is_untracked = path in untracked_set or status == '?'
        is_new = is_untracked or status == 'A'

        if status == 'D':
            deleted_paths.append(path)
        elif not is_test_file(path) and not _is_doc_file(path):
            d = os.path.dirname(path)
            if d:
                touched_dirs.add(d)

        # ── 1. Test weakening (severity 3) ───────────────────────────────────
        if is_test_file(path):
            if status == 'D':
                add_finding(
                    'test_weakening', 3, path,
                    f'Deleted test file: {path}',
                )
            else:
                # Added skip/only/xfail directives.
                matched_skips: List[str] = []
                for label, rx in _SKIP_PATTERNS:
                    if any(rx.search(ln) for ln in added_lines):
                        matched_skips.append(label)
                if matched_skips:
                    add_finding(
                        'test_weakening', 3, path,
                        f'Test skip/only added in {path}: {", ".join(matched_skips)}',
                    )
                # Net assertion count down in a modified test file.
                if status == 'M' and removed_lines:
                    rem_n = sum(1 for ln in removed_lines if _ASSERTION_RE.search(ln))
                    add_n = sum(1 for ln in added_lines if _ASSERTION_RE.search(ln))
                    if rem_n > add_n:
                        delta = rem_n - add_n
                        add_finding(
                            'test_weakening', 3, path,
                            f'Net assertions decreased in {path} (-{rem_n}/+{add_n}, net -{delta})',
                        )

        # ── 2. File residue (severity 2) ─────────────────────────────────────
        if is_new:
            base = os.path.basename(path)
            base_l = base.lower()
            ext = os.path.splitext(base_l)[1]
            residue_reason = ''
            if any(fnmatch(base_l, g.lower()) for g in _RESIDUE_GLOBS):
                residue_reason = 'matches residue pattern'
            elif (base_l == '.env' or base_l.startswith('.env.')) and base_l not in _ENV_RESIDUE_ALLOW:
                residue_reason = 'dot-env file (may contain secrets)'
            elif ext in _IMAGE_EXTS and not _in_asset_dir(path):
                residue_reason = 'image outside docs/assets'
            elif is_binary and not _in_asset_dir(path):
                residue_reason = 'binary file outside assets'
            elif deny_pats and _matches_any(path, deny_pats, category='file_residue'):
                residue_reason = 'matches repo deny pattern'

            if residue_reason:
                add_finding(
                    'file_residue', 2, path,
                    f'Stray file {path} ({residue_reason})',
                    excludable=True,
                )

        # ── 3. Dependency churn (severity 1–2) ───────────────────────────────
        if _is_dep_file(path):
            pkgs = _parse_dep_changes(path, added_lines, removed_lines)
            sev = 2 if (pkgs['added'] or pkgs['removed'] or len(pkgs['bumped']) > 5) else 1
            add_finding(
                'dependency_churn', sev, path,
                _format_dep_summary(path, pkgs),
                packages=pkgs,
            )

        # ── 4. Workflow / build / CI churn (severity 2) ──────────────────────
        if _is_workflow_file(path):
            add_finding(
                'workflow', 2, path,
                f'CI/build/workflow file changed: {path}',
            )

        # ── 6. Code residue (severity 1) ─────────────────────────────────────
        ext = os.path.splitext(path)[1].lower()
        if not is_test_file(path) and ext in _CODE_EXTS and added_lines:
            hits: List[str] = []
            for label, rx, exts in _CODE_RESIDUE_PATTERNS:
                if exts is not None and ext not in exts:
                    continue
                if label == 'print(' and path.startswith('scripts/'):
                    continue
                count = sum(1 for ln in added_lines if rx.search(ln))
                if count > 0:
                    hits.append(f'{label} (x{count})' if count > 1 else label)
            if hits:
                add_finding(
                    'code_residue', 1, path,
                    f'Debug/code residue in {path}: {", ".join(hits)}',
                )

    # ── 5. Docs drift (severity 1) ───────────────────────────────────────────
    existing_set = set(existing_paths or ())
    if existing_set:
        drift_dirs = 0
        for d in sorted(touched_dirs):
            if drift_dirs >= 3:
                break
            for candidate in (f'{d}/README.md', f'{d}/readme.md'):
                if candidate in existing_set and candidate not in touched_paths:
                    add_finding(
                        'docs_drift', 1, candidate,
                        f'Code changed in {d}/ without updating {candidate}',
                    )
                    drift_dirs += 1
                    break

    if deleted_paths and docs_contents:
        for doc_path, content in sorted(docs_contents.items()):
            for deleted in deleted_paths:
                if deleted in content:
                    add_finding(
                        'docs_drift', 1, doc_path,
                        f'{doc_path} still references deleted path {deleted}',
                    )

    # ── 6b. Optional ripwire --quality-delta regressions ─────────────────────
    for reg in (ripwire_delta or ()):
        text = str(reg).strip()
        if text:
            add_finding(
                'code_residue', 1, '',
                f'ripwire quality regression: {text}',
            )

    # ── Aggregate scores & summary flags ─────────────────────────────────────
    scores: Dict[str, int] = {cat: 0 for cat in CATEGORIES}
    for f in findings:
        cat = f['category']
        if f['severity'] > scores[cat]:
            scores[cat] = f['severity']

    findings.sort(key=lambda f: (-f['severity'], CATEGORIES.index(f['category']), f['path']))
    max_sev = max(scores.values()) if scores else 0
    has_test_weakening = scores['test_weakening'] >= 3
    fingerprint_src = json.dumps(
        [(f['category'], f['severity'], f['path'], f['summary']) for f in findings],
        separators=(',', ':'),
    ).encode('utf-8')

    return {
        'version': 1,
        'max_severity': max_sev,
        'scores': scores,
        'findings': findings,
        'test_weakening': has_test_weakening,
        'unsafe': has_test_weakening,
        'acknowledged': bool(acknowledged) if has_test_weakening else False,
        'excluded_files': sorted(excluded_set),
        'fingerprint': hashlib.sha256(fingerprint_src).hexdigest()[:16],
        'computed_at': time.time(),
    }


# ── git & ripwire adapters ───────────────────────────────────────────────────

def _git_env() -> Dict[str, str]:
    env = os.environ.copy()
    env.setdefault('GIT_TERMINAL_PROMPT', '0')
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return env


def _git(args: Sequence[str], cwd: str, *, binary: bool = False) -> Optional[subprocess.CompletedProcess]:
    try:
        return _RUN(
            ['git', *args],
            cwd=cwd,
            env=_git_env(),
            capture_output=True,
            text=not binary,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _is_binary_file(full_path: str) -> bool:
    try:
        with open(full_path, 'rb') as f:
            chunk = f.read(4096)
        return b'\x00' in chunk
    except OSError:
        return False


def _probe_ripwire(cwd: str) -> List[str]:
    """Run `ripwire --quality-delta` when `ripwire` is on PATH. Never raises."""
    if not shutil.which('ripwire'):
        return []
    try:
        res = _RUN(
            ['ripwire', '--quality-delta'],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=_RIPWIRE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode == 0:
        return []
    lines = [ln.strip() for ln in (res.stdout or res.stderr or '').splitlines() if ln.strip()]
    return lines[:5] if lines else [f'exit {res.returncode}']


def _collect_docs_for_deleted(root: str, deleted_paths: Sequence[str]) -> Dict[str, str]:
    """Read top-level README.md and docs/*.md when a diff deletes paths."""
    if not deleted_paths or not root or not os.path.isdir(root):
        return {}
    out: Dict[str, str] = {}
    candidates: List[str] = []
    for top in ('README.md', 'readme.md'):
        if os.path.isfile(os.path.join(root, top)):
            candidates.append(top)
    docs_dir = os.path.join(root, 'docs')
    if os.path.isdir(docs_dir):
        try:
            doc_names = sorted(os.listdir(docs_dir))[:40]
        except OSError:
            doc_names = []
        for name in doc_names:
            if name.lower().endswith('.md'):
                candidates.append(f'docs/{name}')
    for rel in candidates:
        full = os.path.join(root, rel)
        try:
            if os.path.getsize(full) > 256 * 1024:
                continue
            with open(full, 'r', encoding='utf-8', errors='replace') as f:
                out[rel] = f.read()
        except OSError:
            continue
    return out


def _existing_readmes(root: str, file_paths: Sequence[str]) -> Set[str]:
    existing: Set[str] = set()
    if not root or not os.path.isdir(root):
        return existing
    dirs = {os.path.dirname(p) for p in file_paths if os.path.dirname(p)}
    for d in dirs:
        for name in ('README.md', 'readme.md'):
            rel = f'{d}/{name}'
            if os.path.isfile(os.path.join(root, rel)):
                existing.add(rel)
    return existing


def audit_worktree(
    path: str,
    base_sha: str = '',
    *,
    excluded_files: Optional[Sequence[str]] = None,
    acknowledged: bool = False,
    run_ripwire: bool = True,
) -> Optional[Dict[str, Any]]:
    """Audit a worktree's changes against ``base_sha`` (committed + uncommitted)."""
    if not path or not os.path.isdir(path):
        return None
    real = os.path.realpath(path)
    excluded = set(excluded_files or ())

    # 1. Untracked files
    untracked: List[str] = []
    porc = _git(['status', '--porcelain=v1', '-z', '--untracked-files=normal', '--no-renames'], real)
    if porc and porc.returncode == 0 and porc.stdout:
        for rec in porc.stdout.split('\0'):
            if len(rec) < 4:
                continue
            xy, name = rec[:2], rec[3:]
            if xy == '??' and name and name not in OWN_FILES and name not in excluded:
                untracked.append(name)

    # 2. Tracked diff against base_sha (or HEAD if base_sha unknown)
    ref = base_sha or 'HEAD'
    diff_res = _git(
        ['diff', '--no-color', '--no-ext-diff', '--no-textconv', '--no-renames', ref, '--'],
        real,
        binary=True,
    )
    raw_diff = diff_res.stdout[:_MAX_DIFF_BYTES] if (diff_res and diff_res.returncode == 0 and diff_res.stdout) else b''
    diff_text = raw_diff.decode('utf-8', 'replace')

    file_meta: List[Dict[str, Any]] = []
    for name in untracked:
        full = os.path.join(real, name)
        file_meta.append({
            'path': name,
            'status': '?',
            'binary': _is_binary_file(full),
        })

    parsed_for_meta = _parse_unified_diff(diff_text)
    all_paths = list(parsed_for_meta.keys()) + untracked
    deleted = [p for p, info in parsed_for_meta.items() if info.get('status') == 'D']

    overrides = load_overrides(real)
    existing = _existing_readmes(real, all_paths)
    docs_map = _collect_docs_for_deleted(real, deleted)
    rw_delta = _probe_ripwire(real) if run_ripwire else []

    return audit_diff(
        diff_text,
        files=file_meta,
        untracked=untracked,
        existing_paths=existing,
        docs_contents=docs_map,
        overrides=overrides,
        ripwire_delta=rw_delta,
        excluded_files=sorted(excluded),
        acknowledged=acknowledged,
    )


def audit_snapshot(
    prepared: Dict[str, Any],
    *,
    untracked_paths: Optional[Sequence[str]] = None,
    excluded_files: Optional[Sequence[str]] = None,
    acknowledged: bool = False,
    run_ripwire: bool = True,
) -> Dict[str, Any]:
    """Audit the exact prepared publish snapshot (`merge_base..tree`)."""
    wt_path = prepared.get('path') or ''
    merge_base = prepared.get('merge_base') or ''
    tree = prepared.get('tree') or ''
    diff_res = _git(
        ['diff', '--no-color', '--no-ext-diff', '--no-textconv', '--no-renames', merge_base, tree, '--'],
        wt_path,
        binary=True,
    ) if (wt_path and merge_base and tree) else None
    raw_diff = diff_res.stdout[:_MAX_DIFF_BYTES] if (diff_res and diff_res.returncode == 0 and diff_res.stdout) else b''
    diff_text = raw_diff.decode('utf-8', 'replace')

    untracked = list(untracked_paths if untracked_paths is not None else (prepared.get('untracked') or ()))
    snap_files = []
    for f in (prepared.get('files') or ()):
        snap_files.append({
            'path': f.get('path') or '',
            'binary': bool(f.get('binary')),
        })

    parsed = _parse_unified_diff(diff_text)
    all_paths = list(parsed.keys()) + [f['path'] for f in snap_files if f['path']]
    deleted = [p for p, info in parsed.items() if info.get('status') == 'D']

    overrides = load_overrides(wt_path)
    existing = _existing_readmes(wt_path, all_paths)
    docs_map = _collect_docs_for_deleted(wt_path, deleted)
    rw_delta = _probe_ripwire(wt_path) if (run_ripwire and wt_path) else []

    return audit_diff(
        diff_text,
        files=snap_files,
        untracked=untracked,
        existing_paths=existing,
        docs_contents=docs_map,
        overrides=overrides,
        ripwire_delta=rw_delta,
        excluded_files=list(excluded_files if excluded_files is not None else (prepared.get('excluded_files') or ())),
        acknowledged=acknowledged,
    )


# ── PR body section & task.json persistence ──────────────────────────────────

def render_pr_section(audit: Optional[Dict[str, Any]]) -> str:
    """Render a concise deterministic ``## Change audit`` markdown section for the PR body."""
    if not isinstance(audit, dict):
        return ''
    findings = audit.get('findings') or []
    excluded = audit.get('excluded_files') or []
    lines = ['', '', '## Change audit', '']
    if not findings:
        lines.append('No entropy findings detected.')
    else:
        max_sev = audit.get('max_severity', 0)
        lines.append(f'Max severity: **{max_sev}/3** ({len(findings)} finding{"s" if len(findings) != 1 else ""})')
        lines.append('')
        for f in findings[:25]:
            sev = f.get('severity', 1)
            cat = f.get('category', '')
            summary = f.get('summary', '')
            lines.append(f'- **[sev {sev} · {cat}]** {summary}')
        if len(findings) > 25:
            lines.append(f'- … and {len(findings) - 25} more')
        if audit.get('test_weakening') and audit.get('acknowledged'):
            lines.append('')
            lines.append('_Test-weakening finding acknowledged by reviewer before publish._')
    if excluded:
        lines.append('')
        lines.append('Excluded residue files: ' + ', '.join(f'`{p}`' for p in excluded[:20]))
    return '\n'.join(lines)


def record_on_task(tasks_dir: str, task_id: str, audit: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Persist ``entropy_audit`` onto ``task.json`` (preserving acknowledgement for the same fingerprint)."""
    if not tasks_dir or not task_id or not isinstance(audit, dict):
        return audit
    meta_path = os.path.join(tasks_dir, task_id, 'task.json')
    if not os.path.isfile(meta_path):
        return audit
    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta = json.load(f)
        if not isinstance(meta, dict):
            return audit
        prev = meta.get('entropy_audit') if isinstance(meta.get('entropy_audit'), dict) else {}
        merged = dict(audit)
        # Preserve an existing acknowledgement if the exact same findings fingerprint is unchanged.
        if (not merged.get('acknowledged') and prev.get('acknowledged')
                and prev.get('fingerprint') == merged.get('fingerprint')
                and merged.get('test_weakening')):
            merged['acknowledged'] = True
            if prev.get('acknowledged_at'):
                merged['acknowledged_at'] = prev['acknowledged_at']
        meta['entropy_audit'] = merged
        tmp = meta_path + '.audit.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(meta, f, indent=2)
        os.replace(tmp, meta_path)
        return merged
    except (OSError, ValueError):
        return audit


def safe_audit_worktree_for_task(
    task_id: str,
    tasks_dir: str,
    wt_path: str,
    base_sha: str = '',
    *,
    excluded_files: Optional[Sequence[str]] = None,
    on_error=None,
) -> Optional[Dict[str, Any]]:
    """Run ``audit_worktree``, persist onto ``task.json``, and never raise into callers."""
    try:
        audit = audit_worktree(wt_path, base_sha, excluded_files=excluded_files, run_ripwire=False)
        if audit is not None:
            audit = record_on_task(tasks_dir, task_id, audit)
        return audit
    except Exception as e:
        if on_error is not None:
            on_error(e)
        return None
