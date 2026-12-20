"""Agent Spend attribution — per project, task/thread, assistant, and day (#573, Phase 3).

Joins token usage (#574) and workspace-plane estimated cost (#573 Phase 2) with
the workspace's own project registry, Hypervisor threads, and autonomous Builds:

* **Per project**: threads carry ``project_id``; Builds carry ``project_id``
  (stamped at creation) and/or ``workdir`` (matched against registered project
  workdirs by longest prefix, including linked git worktrees). Anything that
  cannot be attributed to a project lands in the explicit ``"unattributed"``
  bucket — never silently dropped.
* **Per task / thread**: ranked breakdown of individual Builds and chats with
  their project, assistant, coverage marker, token counts, and estimated cost.
* **Per assistant**: makes partial coverage visible (e.g. Claude measured,
  Antigravity threads measured, Codex/OpenCode/DSH not instrumented) so a $0
  assistant is never mistaken for a measured zero.
* **Per day**: UTC ``YYYY-MM-DD`` rollup so spend trends and daily windows
  (Phase 4 caps) share one aggregation primitive.

Read-only and failure-isolated: reads only ``thread.json`` and ``task.json``
metadata via ``poll_cache.ParsedFileCache`` — never re-scans transcripts.
"""

import contextlib
from datetime import datetime, timedelta, timezone
import os
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import poll_cache
import token_pricing as tp
import token_usage as tu

#: Explicit bucket for threads/Builds that do not belong to any project.
UNATTRIBUTED_PROJECT_ID = 'unattributed'
UNATTRIBUTED_PROJECT_NAME = 'Unattributed'

#: Fallback day bucket when a record lacks any usable timestamp.
UNKNOWN_DAY = 'unknown'

#: Default and maximum number of individual task/thread rows returned.
DEFAULT_ITEM_LIMIT = 50
MAX_ITEM_LIMIT = 500


def _ts_to_float(v: Any) -> Optional[float]:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        if v == v and v not in (float('inf'), float('-inf')) and v > 0:
            return float(v)
        return None
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        with contextlib.suppress(ValueError):
            f = float(s)
            return f if f > 0 else None
        try:
            dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ts = dt.timestamp()
            return ts if ts > 0 else None
        except (ValueError, OverflowError):
            return None
    return None


def _day_from_ts(ts: Optional[float]) -> str:
    if ts is None:
        return UNKNOWN_DAY
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y-%m-%d')
    except (OSError, OverflowError, ValueError):
        return UNKNOWN_DAY


def _thread_row(meta: Any) -> Optional[Dict[str, Any]]:
    """Compact cached projection of one thread.json for spend attribution."""
    if not isinstance(meta, dict):
        return None
    if meta.get('deleted_at') is not None:
        return None
    prod = meta.get('product') or {}
    tok = tu.migrate(prod.get('tokens'))
    assistant = str(meta.get('assistant') or 'claude').strip().lower() or 'unknown'
    ts = _ts_to_float(meta.get('updated_at')) or _ts_to_float(meta.get('created_at'))
    return {
        'kind': 'thread',
        'id': str(meta.get('id') or '').strip(),
        'title': str(meta.get('title') or '').strip(),
        'project_id': str(meta.get('project_id') or '').strip(),
        'workdir': str(meta.get('workdir') or '').strip(),
        'assistant': assistant,
        'coverage': tu.thread_coverage(assistant),
        'timestamp': ts,
        'day': _day_from_ts(ts),
        'usage': tok if tu.classes_total(tok) else None,
    }


def _task_row(meta: Any) -> Optional[Dict[str, Any]]:
    """Compact cached projection of one task.json for spend attribution."""
    if not isinstance(meta, dict):
        return None
    u = meta.get('usage') if isinstance(meta.get('usage'), dict) else {}
    assistant = str(meta.get('assistant') or 'claude').strip().lower() or 'unknown'
    cov = u.get('coverage') or tu.assistant_coverage(assistant)
    ts = (_ts_to_float(meta.get('finished_at'))
          or _ts_to_float(meta.get('updated_at'))
          or _ts_to_float(meta.get('created_at')))
    raw_title = (meta.get('name') or meta.get('prompt') or meta.get('task_id') or '')
    title = ' '.join(str(raw_title).split())[:120]
    return {
        'kind': 'build',
        'id': str(meta.get('task_id') or '').strip(),
        'title': title,
        'project_id': str(meta.get('project_id') or '').strip(),
        'workdir': str(meta.get('workdir') or '').strip(),
        'assistant': assistant,
        'coverage': cov,
        'timestamp': ts,
        'day': _day_from_ts(ts),
        'usage': tu.migrate(u) if tu.classes_total(u) else None,
    }


_THREAD_CACHE = poll_cache.ParsedFileCache(_thread_row)
_TASK_CACHE = poll_cache.ParsedFileCache(_task_row)


def scan_threads(hypervisor_dir: str) -> List[Dict[str, Any]]:
    """Read compact attribution rows for all non-deleted Hypervisor threads."""
    if not hypervisor_dir or not os.path.isdir(hypervisor_dir):
        return []
    try:
        entries = os.listdir(hypervisor_dir)
    except OSError:
        return []
    paths: List[str] = []
    rows: List[Dict[str, Any]] = []
    for tid in entries:
        path = os.path.join(hypervisor_dir, tid, 'thread.json')
        paths.append(path)
        r = _THREAD_CACHE.get(path)
        if r is None:
            continue
        if not r['id']:
            r = {**r, 'id': tid, 'title': r['title'] or tid}
        elif not r['title']:
            r = {**r, 'title': r['id']}
        rows.append(r)
    _THREAD_CACHE.retain(paths)
    return rows


def scan_tasks(tasks_dir: str) -> List[Dict[str, Any]]:
    """Read compact attribution rows for all Builds in ``tasks_dir``."""
    if not tasks_dir or not os.path.isdir(tasks_dir):
        return []
    try:
        entries = os.listdir(tasks_dir)
    except OSError:
        return []
    paths: List[str] = []
    rows: List[Dict[str, Any]] = []
    for tid in entries:
        path = os.path.join(tasks_dir, tid, 'task.json')
        paths.append(path)
        r = _TASK_CACHE.get(path)
        if r is None:
            continue
        if not r['id']:
            r = {**r, 'id': tid, 'title': r['title'] or tid}
        rows.append(r)
    _TASK_CACHE.retain(paths)
    return rows


def _default_workdir_matches(workdir: str, project_workdirs: Sequence[str]) -> bool:
    if not workdir:
        return False
    wd = os.path.normpath(workdir)
    for pw in project_workdirs or ():
        if not pw:
            continue
        norm_pw = os.path.normpath(pw)
        if wd == norm_pw or wd.startswith(norm_pw + os.sep):
            return True
    return False


def resolve_project(
    row: Mapping[str, Any],
    projects: Sequence[Mapping[str, Any]],
    workdir_matcher: Optional[Callable[[str, Sequence[str]], bool]] = None,
) -> Tuple[str, str, bool]:
    """Return ``(project_id, project_name, is_unattributed)`` for one row.

    Precedence:
    1. Explicit ``project_id`` stamped on the thread/task.
    2. Longest matching project ``workdir`` prefix (using ``workdir_matcher``
       when supplied — e.g. ``ProjectsManager._task_matches`` so git worktrees
       attribute back to their parent project).
    3. Explicit ``UNATTRIBUTED_PROJECT_ID`` bucket (never silently dropped).
    """
    names = {
        str(p.get('id') or '').strip(): str(p.get('name') or p.get('id') or '').strip()
        for p in projects if isinstance(p, Mapping) and p.get('id')
    }
    stamped = str(row.get('project_id') or '').strip()
    if stamped:
        return (stamped, names.get(stamped) or stamped, False)

    workdir = str(row.get('workdir') or '').strip()
    if workdir and projects:
        match_fn = workdir_matcher or _default_workdir_matches
        best_id = ''
        best_len = -1
        for p in projects:
            if not isinstance(p, Mapping):
                continue
            pid = str(p.get('id') or '').strip()
            if not pid:
                continue
            for pw in p.get('workdirs') or ():
                if not pw:
                    continue
                if match_fn(workdir, [pw]):
                    plen = len(os.path.normpath(str(pw)))
                    if plen > best_len:
                        best_id = pid
                        best_len = plen
        if best_id:
            return (best_id, names.get(best_id) or best_id, False)

    return (UNATTRIBUTED_PROJECT_ID, UNATTRIBUTED_PROJECT_NAME, True)


class _Bucket:
    """Mutable accumulator for one attribution slice (project, assistant, day)."""

    __slots__ = ('usage', 'threads', 'builds', 'measured', 'not_instrumented', 'no_session_id')

    def __init__(self) -> None:
        self.usage = tu.empty_usage()
        self.threads = 0
        self.builds = 0
        self.measured = 0
        self.not_instrumented = 0
        self.no_session_id = 0

    def add(self, row: Mapping[str, Any]) -> None:
        if row.get('kind') == 'thread':
            self.threads += 1
        else:
            self.builds += 1
        cov = row.get('coverage')
        if cov == tu.COVERAGE_NOT_INSTRUMENTED:
            self.not_instrumented += 1
        elif cov == tu.COVERAGE_NO_SESSION:
            self.no_session_id += 1
        else:
            self.measured += 1
        usage = row.get('usage')
        if usage is not None:
            tu.add_usage(self.usage, usage)

    def render(self, table: tp.PriceTable, **meta: Any) -> Dict[str, Any]:
        block = tu.public_block(self.usage, sessions=self.threads, tasks=self.builds)
        cost = tp.price_usage_block(block, table)
        out: Dict[str, Any] = {
            **meta,
            'threads': self.threads,
            'builds': self.builds,
            'tokens': block,
            'cost': cost,
            'coverage': {
                'measured': self.measured,
                'not_instrumented': self.not_instrumented,
                'no_session_id': self.no_session_id,
            },
        }
        return out


def _cutoff_day(days: Optional[int], now: Optional[float] = None) -> Optional[str]:
    if days is None or days <= 0:
        return None
    ref = datetime.fromtimestamp(now, tz=timezone.utc) if now is not None else datetime.now(tz=timezone.utc)
    # days=1 means today (UTC); days=7 means today + 6 prior days.
    start = ref.date() - timedelta(days=days - 1)
    return start.isoformat()


def build_attribution(
    thread_rows: Iterable[Mapping[str, Any]],
    task_rows: Iterable[Mapping[str, Any]],
    projects: Sequence[Mapping[str, Any]] = (),
    *,
    workdir_matcher: Optional[Callable[[str, Sequence[str]], bool]] = None,
    table: Optional[tp.PriceTable] = None,
    days: Optional[int] = None,
    project_id: Optional[str] = None,
    assistant: Optional[str] = None,
    item_limit: int = DEFAULT_ITEM_LIMIT,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Aggregate spend across threads and Builds by project, assistant, day, and item."""
    tbl = table if table is not None else tp.load_price_table()
    cutoff = _cutoff_day(days, now=now)
    filter_project = (project_id or '').strip() or None
    filter_assistant = (assistant or '').strip().lower() or None
    limit = max(1, min(MAX_ITEM_LIMIT, int(item_limit)))

    totals = _Bucket()
    thread_cov = {'measured': 0, 'not_instrumented': 0, 'no_session_id': 0}
    build_cov = {'measured': 0, 'not_instrumented': 0, 'no_session_id': 0}

    by_project: Dict[str, Tuple[_Bucket, str, bool]] = {}
    by_assistant: Dict[str, _Bucket] = {}
    by_day: Dict[str, _Bucket] = {}
    items: List[Dict[str, Any]] = []

    for raw in list(thread_rows) + list(task_rows):
        if not isinstance(raw, Mapping):
            continue
        day = str(raw.get('day') or UNKNOWN_DAY)
        if cutoff is not None:
            if day == UNKNOWN_DAY or day < cutoff:
                continue

        asst = str(raw.get('assistant') or 'unknown').strip().lower() or 'unknown'
        if filter_assistant and asst != filter_assistant:
            continue

        pid, pname, is_unattr = resolve_project(raw, projects, workdir_matcher)
        if filter_project and pid != filter_project:
            continue

        totals.add(raw)
        cov_map = thread_cov if raw.get('kind') == 'thread' else build_cov
        cov = raw.get('coverage')
        if cov == tu.COVERAGE_NOT_INSTRUMENTED:
            cov_map['not_instrumented'] += 1
        elif cov == tu.COVERAGE_NO_SESSION:
            cov_map['no_session_id'] += 1
        else:
            cov_map['measured'] += 1

        proj_entry = by_project.get(pid)
        if proj_entry is None:
            proj_entry = (_Bucket(), pname, is_unattr)
            by_project[pid] = proj_entry
        proj_entry[0].add(raw)

        asst_bucket = by_assistant.get(asst)
        if asst_bucket is None:
            asst_bucket = by_assistant[asst] = _Bucket()
        asst_bucket.add(raw)

        day_bucket = by_day.get(day)
        if day_bucket is None:
            day_bucket = by_day[day] = _Bucket()
        day_bucket.add(raw)

        row_usage = raw.get('usage')
        row_block = tu.public_block(row_usage)
        row_cost = tp.price_usage_block(row_block, tbl)
        items.append({
            'kind': raw.get('kind') or 'build',
            'id': str(raw.get('id') or ''),
            'title': str(raw.get('title') or raw.get('id') or ''),
            'project_id': pid,
            'project_name': pname,
            'is_unattributed': is_unattr,
            'assistant': asst,
            'coverage': cov or tu.COVERAGE_MEASURED,
            'day': day,
            'timestamp': raw.get('timestamp'),
            'tokens': row_block,
            'cost': row_cost,
        })

    project_list = [
        bucket.render(tbl, project_id=pid, project_name=pname, is_unattributed=is_unattr)
        for pid, (bucket, pname, is_unattr) in by_project.items()
    ]
    project_list.sort(
        key=lambda e: (
            e['is_unattributed'],  # real projects first, unattributed after ties
            -e['cost']['estimated_microdollars'],
            -e['tokens']['total'],
            e['project_id'],
        ),
    )

    assistant_list = [
        bucket.render(
            tbl,
            assistant=asst,
            instrumented_builds=tu.is_instrumented(asst),
            instrumented_threads=tu.is_thread_instrumented(asst),
        )
        for asst, bucket in by_assistant.items()
    ]
    assistant_list.sort(
        key=lambda e: (-e['cost']['estimated_microdollars'], -e['tokens']['total'], e['assistant']),
    )

    day_list = [
        bucket.render(tbl, day=day)
        for day, bucket in by_day.items()
    ]
    day_list.sort(key=lambda e: (e['day'] == UNKNOWN_DAY, e['day']))

    items.sort(
        key=lambda e: (
            -e['cost']['estimated_microdollars'],
            -e['tokens']['total'],
            -(e['timestamp'] or 0.0),
            e['id'],
        ),
    )

    totals_rendered = totals.render(tbl)
    totals_rendered['coverage'] = {
        'measured_assistants': sorted(tu.INSTRUMENTED_ASSISTANTS),
        'thread_measured_assistants': sorted(tu.THREAD_INSTRUMENTED_ASSISTANTS),
        'threads': thread_cov,
        'builds': build_cov,
    }

    return {
        'is_estimate': True,
        'currency': 'USD',
        'prices_as_of': tbl.as_of,
        'pricing_source': tbl.source,
        'filters': {
            'days': days if (days is not None and days > 0) else None,
            'project_id': filter_project,
            'assistant': filter_assistant,
        },
        'totals': totals_rendered,
        'by_project': project_list,
        'by_assistant': assistant_list,
        'by_day': day_list,
        'items': items[:limit],
        'items_total': len(items),
    }


def collect_workspace_attribution(
    hypervisor_dir: str,
    tasks_dir: str,
    projects: Sequence[Mapping[str, Any]] = (),
    *,
    workdir_matcher: Optional[Callable[[str, Sequence[str]], bool]] = None,
    table: Optional[tp.PriceTable] = None,
    days: Optional[int] = None,
    project_id: Optional[str] = None,
    assistant: Optional[str] = None,
    item_limit: int = DEFAULT_ITEM_LIMIT,
) -> Dict[str, Any]:
    """Scan workspace threads & tasks (via mtime-cached rows) and attribute spend."""
    threads = scan_threads(hypervisor_dir)
    tasks = scan_tasks(tasks_dir)
    return build_attribution(
        threads,
        tasks,
        projects,
        workdir_matcher=workdir_matcher,
        table=table,
        days=days,
        project_id=project_id,
        assistant=assistant,
        item_limit=item_limit,
    )


def collect_for_server(
    srv: Any,
    *,
    days: Optional[int] = None,
    project_id: Optional[str] = None,
    assistant: Optional[str] = None,
    item_limit: int = DEFAULT_ITEM_LIMIT,
) -> Dict[str, Any]:
    """Server wiring for GET /api/spend (kept out of server.py line budget)."""
    hv_cls = getattr(srv, 'HypervisorSession', None)
    hv_dir = ''
    if hv_cls is not None:
        hv_dir = getattr(hv_cls, 'HYPERVISOR_DIR', '') or ''
        if not hv_dir:
            try:
                import hypervisor_session as _hv_mod
                hv_dir = getattr(_hv_mod, 'HYPERVISOR_DIR', '') or ''
            except Exception:
                hv_dir = ''
    ctm = getattr(srv, 'ClaudeTaskManager', None)
    tasks_dir = getattr(ctm, 'TASKS_DIR', '') or '' if ctm is not None else ''
    pm = getattr(srv, 'ProjectsManager', None)
    projects: Sequence[Mapping[str, Any]] = []
    matcher = None
    if pm is not None:
        try:
            projects = pm._load_all()
            matcher = pm._task_matches
        except Exception:
            projects = []
    return collect_workspace_attribution(
        hv_dir,
        tasks_dir,
        projects,
        workdir_matcher=matcher,
        days=days,
        project_id=project_id,
        assistant=assistant,
        item_limit=item_limit,
    )
