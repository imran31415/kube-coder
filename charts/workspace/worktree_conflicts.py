"""Read-only overlap and merge-conflict prediction across parallel isolated Builds (#945).

Given active or retained isolated Builds on the same git repository:
1. Collects the files each worktree has changed (committed vs. its fork point
   plus uncommitted edits/untracked files, excluding kube-coder's own marker
   files).
2. Intersects changed-file sets for every pair of Builds on the same repo.
3. For every overlapping pair, predicts real textual merge conflicts without
   touching any worktree or holding the worktree lock:
   - `git merge-tree --write-tree --name-only -z <head_a> <head_b>` for
     committed branch tips (git >= 2.38).
   - `git merge-file -p` on temporary copies for overlapping files that still
     have uncommitted edits in either worktree, so in-progress Builds get
     conflict warnings before they commit.
4. Suggests a deterministic merge order that lands conflict-free / lowest-
   conflict branches first.

All git invocations are strictly read-only. Results are cached by
`(head_sha, index_mtime_ns, root_mtime_ns)` with a short TTL (`KC_WT_OVERLAP_TTL`,
default 10s), and branch-tip merge-tree results are cached by immutable
`(repo_root, head_a, head_b)`.
"""

import json
import os
import subprocess
import tempfile
import threading
import time

try:
    import task_status as _task_status
except ImportError:
    _task_status = None

try:
    import worktrees as _worktrees
    OWN_FILES = frozenset(_worktrees.OWN_FILES)
except ImportError:
    OWN_FILES = frozenset({
        '.kc-worktree.json',
        '.kc-issue-prompt.md',
    })

# Captured at import (mirroring worktrees.py) so tests that stub subprocess.run
# for tmux do not hijack our read-only git calls.
_RUN = subprocess.run

_GIT_TIMEOUT_S = 10.0
_CACHE_LOCK = threading.Lock()
_WT_CACHE = {}          # (real_path, base_sha) -> (monotonic_ts, sig, data)
_WT_CACHE_MAX = 256
_MERGE_TREE_CACHE = {}  # (real_repo, head_a, head_b) -> frozenset[str]
_MERGE_TREE_MAX = 512
_MERGE_FILE_CACHE = {}  # (real_repo, base_sha, path, sig_a, sig_b) -> bool
_MERGE_FILE_MAX = 512

_TERMINAL_STATUSES = (
    set(_task_status.TERMINAL_STATUSES)
    if _task_status is not None
    else {'completed', 'killed', 'error', 'terminated'}
)


def _overlap_ttl():
    raw = os.environ.get('KC_WT_OVERLAP_TTL', '10')
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 10.0


def clear_cache():
    """Drop all cached worktree change sets and merge predictions."""
    with _CACHE_LOCK:
        _WT_CACHE.clear()
        _MERGE_TREE_CACHE.clear()
        _MERGE_FILE_CACHE.clear()


def invalidate_path(path):
    """Invalidate cached change sets for a single worktree path (e.g. on status change)."""
    if not path:
        return
    real = os.path.realpath(path)
    with _CACHE_LOCK:
        for key in [k for k in _WT_CACHE if k[0] == real]:
            _WT_CACHE.pop(key, None)


def _git_env():
    env = os.environ.copy()
    env.setdefault('GIT_TERMINAL_PROMPT', '0')
    # Never let hooks or external diff tools execute during read-only probes.
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return env


def _git(args, cwd, *, binary=False, timeout=_GIT_TIMEOUT_S):
    try:
        return _RUN(
            ['git', *args],
            cwd=cwd,
            env=_git_env(),
            capture_output=True,
            text=not binary,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _stat_sig(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _worktree_git_dir(real_path):
    """Resolve the worktree's gitdir (for reading its index mtime without git)."""
    dot_git = os.path.join(real_path, '.git')
    if os.path.isdir(dot_git):
        return dot_git
    if os.path.isfile(dot_git):
        try:
            with open(dot_git, 'r', encoding='utf-8', errors='replace') as f:
                first = f.readline().strip()
            if first.startswith('gitdir:'):
                raw = first[len('gitdir:'):].strip()
                return raw if os.path.isabs(raw) else os.path.normpath(os.path.join(real_path, raw))
        except OSError:
            return None
    return None


def _worktree_signature(real_path, head_sha):
    gitdir = _worktree_git_dir(real_path)
    idx_sig = _stat_sig(os.path.join(gitdir, 'index')) if gitdir else None
    root_sig = _stat_sig(real_path)
    return (head_sha, idx_sig, root_sig)


def _head_sha(real_path):
    res = _git(['rev-parse', '--verify', '-q', 'HEAD'], real_path)
    if res and res.returncode == 0:
        return (res.stdout or '').strip()
    return ''


def _worktree_changes(path, base_sha='', *, fresh=False):
    """Return changed files for one worktree (committed vs base + uncommitted).

    Read-only; cached by `(real_path, base_sha)` with `(head_sha, index_mtime,
    root_mtime)` signature and `KC_WT_OVERLAP_TTL`.
    """
    real = os.path.realpath(path)
    if not os.path.isdir(real):
        return None

    head = _head_sha(real)
    sig = _worktree_signature(real, head)
    ttl = _overlap_ttl()
    now = time.monotonic()
    key = (real, base_sha or '')

    if not fresh and ttl > 0:
        with _CACHE_LOCK:
            hit = _WT_CACHE.get(key)
        if hit and hit[1] == sig and (now - hit[0]) < ttl:
            return hit[2]

    committed = set()
    if base_sha and head:
        # Three-dot diff lists files changed on this branch since the fork point.
        diff_res = _git(
            ['diff', '--name-only', '-z', '--no-renames', f'{base_sha}...HEAD'],
            real,
        )
        if not diff_res or diff_res.returncode != 0:
            diff_res = _git(
                ['diff', '--name-only', '-z', '--no-renames', base_sha, 'HEAD'],
                real,
            )
        if diff_res and diff_res.returncode == 0 and diff_res.stdout:
            for name in diff_res.stdout.split('\0'):
                if name and name not in OWN_FILES:
                    committed.add(name)

    uncommitted = set()
    porc = _git(
        ['status', '--porcelain=v1', '-z', '--untracked-files=normal', '--no-renames'],
        real,
    )
    if porc and porc.returncode == 0 and porc.stdout:
        for rec in porc.stdout.split('\0'):
            if len(rec) < 4:
                continue
            name = rec[3:]
            if name and name not in OWN_FILES:
                uncommitted.add(name)

    data = {
        'path': real,
        'head_sha': head,
        'committed': frozenset(committed),
        'uncommitted': frozenset(uncommitted),
        'all_files': frozenset(committed | uncommitted),
    }

    if ttl > 0:
        with _CACHE_LOCK:
            if len(_WT_CACHE) >= _WT_CACHE_MAX:
                _WT_CACHE.pop(next(iter(_WT_CACHE)), None)
            _WT_CACHE[key] = (now, sig, data)
    return data


def _merge_tree_conflicts(repo_root, head_a, head_b):
    """Run read-only `git merge-tree --write-tree --name-only -z` on two commits.

    Returns a frozenset of file paths that have real merge conflicts.
    """
    if not repo_root or not head_a or not head_b or head_a == head_b:
        return frozenset()
    real_repo = os.path.realpath(repo_root)
    a, b = (head_a, head_b) if head_a <= head_b else (head_b, head_a)
    key = (real_repo, a, b)
    with _CACHE_LOCK:
        hit = _MERGE_TREE_CACHE.get(key)
    if hit is not None:
        return hit

    res = _git(['merge-tree', '--write-tree', '--name-only', '-z', a, b], real_repo)
    conflicts = set()
    if res is not None and res.returncode == 1 and res.stdout:
        # Format with `--write-tree --name-only -z`:
        #   <tree-oid>\0<conflicted-path-1>\0...<conflicted-path-N>\0\0<messages>
        parts = res.stdout.split('\0')
        for part in parts[1:]:
            if not part:
                break
            if part not in OWN_FILES:
                conflicts.add(part)

    frozen = frozenset(conflicts)
    with _CACHE_LOCK:
        if len(_MERGE_TREE_CACHE) >= _MERGE_TREE_MAX:
            _MERGE_TREE_CACHE.pop(next(iter(_MERGE_TREE_CACHE)), None)
        _MERGE_TREE_CACHE[key] = frozen
    return frozen


def _merge_base(repo_root, ref_a, ref_b, fallback=''):
    if repo_root and ref_a and ref_b:
        res = _git(['merge-base', ref_a, ref_b], repo_root)
        if res and res.returncode == 0 and (res.stdout or '').strip():
            return res.stdout.strip()
    return fallback


def _show_blob(repo_root, rev, rel_path):
    """Return raw bytes of `rev:rel_path`, or None if absent at `rev`."""
    if not rev:
        return None
    res = _git(['show', f'{rev}:{rel_path}'], repo_root, binary=True)
    if res and res.returncode == 0:
        return res.stdout or b''
    return None


def _read_working_file(wt_path, rel_path):
    """Return `(exists, bytes_or_None)` safely confined inside `wt_path`."""
    real_root = os.path.realpath(wt_path)
    full = os.path.realpath(os.path.join(real_root, rel_path))
    if full != real_root and not full.startswith(real_root + os.sep):
        return False, None
    if not os.path.isfile(full):
        return False, None
    try:
        with open(full, 'rb') as f:
            return True, f.read()
    except OSError:
        return False, None


def _uncommitted_file_conflicts(repo_root, base_sha, rel_path, wt_a, wt_b):
    """Predict whether two worktrees' current contents of `rel_path` conflict.

    Uses read-only `git merge-file -p` on temporary files — touches no git
    index, writes no git objects, and holds no lock.
    """
    real_repo = os.path.realpath(repo_root)
    sig_a = _stat_sig(os.path.join(wt_a, rel_path))
    sig_b = _stat_sig(os.path.join(wt_b, rel_path))
    cache_key = (real_repo, base_sha or '', rel_path, sig_a, sig_b)
    with _CACHE_LOCK:
        hit = _MERGE_FILE_CACHE.get(cache_key)
    if hit is not None:
        return hit

    base_bytes = _show_blob(real_repo, base_sha, rel_path)
    exists_a, bytes_a = _read_working_file(wt_a, rel_path)
    exists_b, bytes_b = _read_working_file(wt_b, rel_path)

    conflict = False
    if exists_a and exists_b:
        if bytes_a == bytes_b:
            conflict = False
        elif base_bytes is None:
            # Both added the same new file with different content (add/add).
            conflict = True
        else:
            with tempfile.TemporaryDirectory(prefix='kc-merge-') as td:
                fa = os.path.join(td, 'a')
                fb = os.path.join(td, 'b')
                fo = os.path.join(td, 'base')
                with open(fa, 'wb') as f:
                    f.write(bytes_a)
                with open(fb, 'wb') as f:
                    f.write(bytes_b)
                with open(fo, 'wb') as f:
                    f.write(base_bytes)
                res = _git(['merge-file', '-p', fa, fo, fb], td, binary=True)
                conflict = bool(res is not None and res.returncode != 0)
    elif exists_a != exists_b:
        # One side deleted (or never created) while the other exists:
        # modify/delete conflict if the surviving side differs from base.
        surviving = bytes_a if exists_a else bytes_b
        conflict = (base_bytes is not None and surviving != base_bytes)
    else:
        conflict = False

    with _CACHE_LOCK:
        if len(_MERGE_FILE_CACHE) >= _MERGE_FILE_MAX:
            _MERGE_FILE_CACHE.pop(next(iter(_MERGE_FILE_CACHE)), None)
        _MERGE_FILE_CACHE[cache_key] = conflict
    return conflict


def _pair_conflicts(repo_root, build_a, changes_a, build_b, changes_b, overlap_files):
    """Return sorted conflicting file paths between two overlapping Builds."""
    if not overlap_files:
        return []

    head_a = changes_a['head_sha']
    head_b = changes_b['head_sha']

    # 1. Branch-tip conflict prediction via `git merge-tree --write-tree`.
    committed_conflicts = set(_merge_tree_conflicts(repo_root, head_a, head_b))

    # 2. Check any overlapping file with uncommitted edits on either side via
    #    read-only `git merge-file -p` so live in-progress edits are reflected
    #    accurately (both escalating new conflicts and clearing resolved ones).
    uncommitted_overlap = [
        p for p in overlap_files
        if p in changes_a['uncommitted'] or p in changes_b['uncommitted']
    ]
    if uncommitted_overlap:
        mbase = _merge_base(
            repo_root, head_a, head_b,
            fallback=build_a.get('base_sha') or build_b.get('base_sha') or '',
        )
        for rel_path in uncommitted_overlap:
            if _uncommitted_file_conflicts(
                repo_root, mbase, rel_path, changes_a['path'], changes_b['path']
            ):
                committed_conflicts.add(rel_path)
            else:
                committed_conflicts.discard(rel_path)

    return sorted(committed_conflicts)


def _is_ready_to_merge(build, changes):
    """True when a Build is finished or has commits ready without dirty files."""
    status = build.get('status') or ''
    if status == 'completed':
        return True
    if status in _TERMINAL_STATUSES:
        return bool(changes['committed']) and not changes['uncommitted']
    return False


def suggest_merge_order(builds, changes_by_id, peer_map):
    """Suggest a merge order across Builds on one repo minimizing conflicts.

    Lands conflict-free / ready branches first, then iteratively selects the
    remaining branch with the fewest conflicts against still-unmerged peers
    (tie-breaking by ready state, fewer overlaps, smaller changed-file count,
    and earlier creation time).
    """
    if len(builds) < 2:
        return []

    by_id = {b['task_id']: b for b in builds}
    conflict_adj = {b['task_id']: set() for b in builds}
    overlap_adj = {b['task_id']: set() for b in builds}

    for tid, peers in peer_map.items():
        if tid not in by_id:
            continue
        for p in peers:
            pid = p['task_id']
            if pid in by_id:
                overlap_adj[tid].add(pid)
                if p['conflict']:
                    conflict_adj[tid].add(pid)

    remaining = set(by_id.keys())
    ordered = []

    while remaining:
        def _rank(tid):
            b = by_id[tid]
            ch = changes_by_id[tid]
            rem_conflicts = len(conflict_adj[tid] & remaining)
            total_conflicts = len(conflict_adj[tid])
            total_overlaps = len(overlap_adj[tid])
            ready = _is_ready_to_merge(b, ch)
            # Clean (0-conflict) branches always come first; within each tier,
            # prefer ready branches, fewer conflicts/overlaps, smaller diffs.
            return (
                0 if total_conflicts == 0 else 1,
                rem_conflicts,
                0 if ready else 1,
                total_overlaps,
                len(ch['all_files']),
                b.get('created_at') or 0,
                tid,
            )

        pick = min(remaining, key=_rank)
        remaining.remove(pick)
        b = by_id[pick]
        ch = changes_by_id[pick]
        c_count = len(conflict_adj[pick])
        o_count = len(overlap_adj[pick])
        ready = _is_ready_to_merge(b, ch)
        if c_count == 0 and o_count == 0:
            reason = 'no overlaps or conflicts'
        elif c_count == 0:
            reason = f'clean merge ({o_count} file overlap{"s" if o_count != 1 else ""}, no conflicts)'
        else:
            reason = (
                f'conflicts with {c_count} build{"s" if c_count != 1 else ""}'
                ' — land earlier to minimize rebases'
                if remaining else
                f'conflicts with {c_count} build{"s" if c_count != 1 else ""} — rebase last'
            )
        ordered.append({
            'task_id': pick,
            'title': b.get('title') or pick,
            'branch': b.get('branch') or '',
            'status': b.get('status') or 'unknown',
            'ready': ready,
            'conflicts': c_count,
            'overlaps': o_count,
            'files_changed': len(ch['all_files']),
            'reason': reason,
        })

    return ordered


def _build_title(meta):
    name = (meta.get('name') or '').strip()
    if name:
        return name
    prompt = ' '.join((meta.get('prompt') or '').split())
    if prompt:
        return prompt if len(prompt) <= 60 else prompt[:59].rstrip() + '…'
    wt = meta.get('worktree') if isinstance(meta.get('worktree'), dict) else {}
    return wt.get('slug') or meta.get('task_id') or ''


def extract_build_ref(meta):
    """Normalize a task `meta` dict into a BuildRef, or None if not an active/retained isolated Build."""
    if not isinstance(meta, dict):
        return None
    wt = meta.get('worktree')
    if not isinstance(wt, dict):
        return None
    wt_path = wt.get('path') or ''
    repo_root = wt.get('repo_root') or ''
    if not wt_path or not repo_root:
        return None
    if not os.path.isdir(wt_path) or not os.path.isdir(repo_root):
        return None
    task_id = meta.get('task_id') or ''
    if not task_id:
        return None
    return {
        'task_id': task_id,
        'title': _build_title(meta),
        'branch': wt.get('branch') or '',
        'path': os.path.realpath(wt_path),
        'repo_root': os.path.realpath(repo_root),
        'repo_key': wt.get('repo_key') or os.path.realpath(repo_root),
        'base_sha': wt.get('base_sha') or '',
        'base_ref': wt.get('base_ref') or '',
        'status': meta.get('status') or 'unknown',
        'created_at': meta.get('created_at') or 0,
    }


def analyze_builds(builds, *, fresh=False, include_empty=False):
    """Analyze overlaps and predicted conflicts for a list of normalized BuildRefs.

    Returns `{task_id: report}` where each report contains `peers`,
    `has_conflict`, `conflict_count`, `overlap_count`, `merge_order`, and
    `computed_at`.
    """
    now = time.time()
    # Deduplicate by worktree path so a reused worktree never collides with itself;
    # prefer running/waiting tasks, then newest created_at.
    by_wt_path = {}
    for b in builds:
        if not b or not b.get('path') or not b.get('repo_root'):
            continue
        real_wt = os.path.realpath(b['path'])
        prev = by_wt_path.get(real_wt)
        if prev is None:
            by_wt_path[real_wt] = b
        else:
            prev_live = prev.get('status') in ('running', 'waiting-for-input')
            cur_live = b.get('status') in ('running', 'waiting-for-input')
            if (cur_live and not prev_live) or (
                cur_live == prev_live and (b.get('created_at') or 0) >= (prev.get('created_at') or 0)
            ):
                by_wt_path[real_wt] = b

    # Group by canonical repo_root so only Builds on the same repository compare.
    by_repo = {}
    for b in by_wt_path.values():
        repo_key = os.path.realpath(b['repo_root'])
        by_repo.setdefault(repo_key, []).append(b)

    reports = {}

    for repo_root, group in by_repo.items():
        if len(group) < 2:
            if include_empty and len(group) == 1:
                tid = group[0]['task_id']
                reports[tid] = {
                    'peers': [],
                    'has_conflict': False,
                    'conflict_count': 0,
                    'overlap_count': 0,
                    'merge_order': [],
                    'computed_at': now,
                }
            continue

        changes_by_id = {}
        active_group = []
        for b in group:
            ch = _worktree_changes(b['path'], b.get('base_sha') or '', fresh=fresh)
            if ch is None:
                continue
            changes_by_id[b['task_id']] = ch
            active_group.append(b)

        peer_map = {b['task_id']: [] for b in active_group}

        for i in range(len(active_group)):
            ba = active_group[i]
            ca = changes_by_id[ba['task_id']]
            if not ca['all_files']:
                continue
            for j in range(i + 1, len(active_group)):
                bb = active_group[j]
                cb = changes_by_id[bb['task_id']]
                if not cb['all_files']:
                    continue
                overlap = sorted(ca['all_files'] & cb['all_files'])
                if not overlap:
                    continue
                conflicting = _pair_conflicts(repo_root, ba, ca, bb, cb, overlap)
                is_conflict = bool(conflicting)
                severity = 'conflict' if is_conflict else 'overlap'

                peer_map[ba['task_id']].append({
                    'task_id': bb['task_id'],
                    'title': bb.get('title') or bb['task_id'],
                    'branch': bb.get('branch') or '',
                    'status': bb.get('status') or 'unknown',
                    'files': overlap,
                    'conflicting_files': conflicting,
                    'conflict': is_conflict,
                    'severity': severity,
                })
                peer_map[bb['task_id']].append({
                    'task_id': ba['task_id'],
                    'title': ba.get('title') or ba['task_id'],
                    'branch': ba.get('branch') or '',
                    'status': ba.get('status') or 'unknown',
                    'files': overlap,
                    'conflicting_files': conflicting,
                    'conflict': is_conflict,
                    'severity': severity,
                })

        has_any_overlap = any(peer_map[b['task_id']] for b in active_group)
        # Only compute merge order for builds that have actually changed files
        # when there are multiple builds with changes on the repo.
        changed_builds = [b for b in active_group if changes_by_id[b['task_id']]['all_files']]
        merge_order = (
            suggest_merge_order(changed_builds, changes_by_id, peer_map)
            if (has_any_overlap and len(changed_builds) >= 2)
            else []
        )

        for b in active_group:
            tid = b['task_id']
            peers = sorted(
                peer_map[tid],
                key=lambda p: (0 if p['conflict'] else 1, -len(p['files']), p['task_id']),
            )
            if not peers and not include_empty:
                continue
            conflict_count = sum(1 for p in peers if p['conflict'])
            reports[tid] = {
                'peers': peers,
                'has_conflict': conflict_count > 0,
                'conflict_count': conflict_count,
                'overlap_count': len(peers),
                'merge_order': merge_order if peers else [],
                'computed_at': now,
            }

    return reports


def load_task_metas(tasks_dir):
    """Read all `task.json` metadata dicts from `tasks_dir`. Never raises."""
    metas = []
    if not tasks_dir or not os.path.isdir(tasks_dir):
        return metas
    try:
        entries = sorted(os.listdir(tasks_dir), reverse=True)
    except OSError:
        return metas
    for entry in entries:
        meta_path = os.path.join(tasks_dir, entry, 'task.json')
        if not os.path.isfile(meta_path):
            continue
        try:
            with open(meta_path, 'r', encoding='utf-8') as f:
                meta = json.load(f)
            if isinstance(meta, dict):
                meta.setdefault('task_id', entry)
                metas.append(meta)
        except (OSError, json.JSONDecodeError):
            continue
    return metas


def for_tasks(metas, *, fresh=False, include_empty=False):
    """Compute overlap reports for a list of task `meta` dicts."""
    builds = []
    for meta in metas or ():
        ref = extract_build_ref(meta)
        if ref is not None:
            builds.append(ref)
    if not builds:
        return {}
    return analyze_builds(builds, fresh=fresh, include_empty=include_empty)


def for_task(task_id, tasks_dir, *, fresh=False):
    """Compute the overlap report for a single isolated Build.

    Filters to sibling Builds on the same repository before running any git
    command, so unrelated repos are never touched. Returns None when the task
    does not have an existing isolated worktree.
    """
    if not task_id or not tasks_dir:
        return None
    metas = load_task_metas(tasks_dir)
    target = None
    all_refs = []
    for meta in metas:
        ref = extract_build_ref(meta)
        if ref is None:
            continue
        all_refs.append(ref)
        if ref['task_id'] == task_id:
            target = ref
    if target is None:
        return None
    same_repo = [
        r for r in all_refs
        if r['repo_root'] == target['repo_root']
        and (r['task_id'] == task_id or r['path'] != target['path'])
    ]
    reports = analyze_builds(same_repo, fresh=fresh, include_empty=True)
    return reports.get(task_id)


def safe_for_task(task_id, tasks_dir, *, fresh=False, on_error=None):
    """Best-effort wrapper around `for_task` that never raises into API callers."""
    try:
        return for_task(task_id, tasks_dir, fresh=fresh)
    except Exception as e:
        if on_error is not None:
            on_error(e)
        return None


def attach_to_cards(cards, tasks_dir_or_metas, *, on_error=None):
    """Attach overlap reports (and stored entropy_audit summaries) to Mission Control cards in place."""
    if not cards or not tasks_dir_or_metas:
        return
    try:
        metas = (
            load_task_metas(tasks_dir_or_metas)
            if isinstance(tasks_dir_or_metas, str)
            else tasks_dir_or_metas
        )
        overlaps_by_task = for_tasks(metas)
    except Exception as e:
        if on_error is not None:
            on_error(e)
        return
    audits_by_task = {
        m['task_id']: m['entropy_audit']
        for m in metas
        if isinstance(m, dict) and m.get('task_id') and isinstance(m.get('entropy_audit'), dict)
    }
    interventions_by_task = {
        m['task_id']: m['interventions_summary']
        for m in metas
        if isinstance(m, dict) and m.get('task_id') and isinstance(m.get('interventions_summary'), dict)
    }
    for card in cards:
        if card.get('kind') == 'chat':
            continue
        ref_id = card.get('ref_id')
        if ref_id in overlaps_by_task:
            card['overlaps'] = overlaps_by_task[ref_id]
        if ref_id in audits_by_task:
            card['entropy_audit'] = audits_by_task[ref_id]
        if ref_id in interventions_by_task:
            s = interventions_by_task[ref_id]
            card['interventions_count'] = int(s.get('total') or 0)
            card['interventions_summary'] = s

