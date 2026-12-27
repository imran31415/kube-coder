"""Linked work: everything one chat started, in one list (#1157).

A Hypervisor (CTO) chat starts work that outlives its reply: Builds it
dispatched with `create_task`, Factory runs it handed off, and the cross-turn
watchers it armed. Each of those already records which chat it belongs to:

- a Build's `task.json` has `origin_thread_id`;
- a Factory run record has `origin_thread_id`;
- the chat's own `watchers.json` lists its watchers.

`collect()` joins them into one list for `GET
/api/hypervisor/threads/{id}/linked`. It reads recorded state only. There is
no LLM, no GitHub call and no tmux capture, so a chat can poll it every few
seconds. Task metadata goes through a `poll_cache.ParsedFileCache`, so an
unchanged `task.json` costs one `stat` per poll, not one `json.load`.

Rows, newest first, with a waiting Build ahead of everything:

- `build`: a Build whose `origin_thread_id` is this chat, or one this chat
  holds a `task` watcher on. The watcher folds into the row as `watched`
  rather than showing twice.
- `factory_run`: a run whose `origin_thread_id` is this chat, or one this chat
  holds a `board_run` watcher on.
- `watcher`: every other watcher (`command` / `file` / `port`).

A row's `phase` is one of `waiting` / `running` / `done`. It is what the
collapsed summary counts ("2 running · 1 waiting · 3 done"), so web and phone
never derive it from per-kind statuses themselves.

Every id that reaches a path is checked first. A thread id or a watcher's
task target that is not `[A-Za-z0-9_-]{1,64}` is refused, and the resolved
thread directory must sit inside the Hypervisor directory, so a recorded
`origin_thread_id` cannot walk out of it.
"""

import json
import os
import re

import poll_cache
import task_status

#: The same shape `hypervisor_session._SAFE_ID_RE` and the thread routes accept.
SAFE_ID_RE = re.compile(r'[A-Za-z0-9_-]{1,64}')
#: `boards.runs.make_run_id`'s shape.
RUN_ID_RE = re.compile(r'run-[a-z0-9-]{1,80}')

#: Watcher kinds that fold into another row instead of standing alone.
FOLDED_WATCHER_KINDS = ('task', 'board_run')
#: Watcher states in which the chat is still going to report its target.
OWNING_WATCHER_STATES = ('armed', 'fired')

TITLE_MAX = 120
TARGET_MAX = 160
OUTCOME_MAX = 240
#: A long-lived chat can start a lot. The list is navigation, not an archive.
MAX_ROWS = 200
#: Items shown inside one Factory run row.
MAX_RUN_ITEMS = 10

PHASES = ('waiting', 'running', 'done')


class InvalidThreadId(ValueError):
    """The thread id is not one a thread route would accept."""


def _clip(text, limit):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _ended_at(meta, status):
    """When a Build stopped being live, or None while it is. A parked Build
    (#928) records `parked_at`, never `finished_at`: its session was closed,
    and it can be resumed, so its row says `parked` while it folds by age."""
    if status in task_status.LIVE_STATUSES:
        return None
    if status == task_status.PARKED:
        return _num(meta.get('parked_at'))
    return _num(meta.get('finished_at') or meta.get('killed_at'))


def _task_summary(meta):
    """task.json reduced to what a row needs. Cached per file version."""
    if not isinstance(meta, dict):
        return None
    wt = meta.get('worktree') if isinstance(meta.get('worktree'), dict) else {}
    status = meta.get('status') or 'unknown'
    return {
        'task_id': str(meta.get('task_id') or ''),
        'origin_thread_id': str(meta.get('origin_thread_id') or ''),
        'title': _clip(meta.get('name') or meta.get('original_prompt')
                       or meta.get('prompt') or 'Build', TITLE_MAX),
        'status': status,
        'assistant': str(meta.get('assistant') or meta.get('kind') or ''),
        'model': str(meta.get('model') or ''),
        'branch': str(wt.get('branch') or ''),
        'worktree': str(wt.get('path') or ''),
        'created_at': _num(meta.get('created_at')),
        'ended_at': _ended_at(meta, status),
        'waiting_reason': str(meta.get('waiting_reason') or ''),
    }


def _run_summary(run):
    """A Factory run record reduced to what a row needs."""
    if not isinstance(run, dict):
        return None
    items = run.get('items') if isinstance(run.get('items'), dict) else {}
    rows = []
    for row in items.values():
        if not isinstance(row, dict):
            continue
        pr = _pr_view(row.get('pr'))
        rows.append({
            'id': str(row.get('id') or ''),
            'key': str(row.get('key') or ''),
            'title': _clip(row.get('title'), TITLE_MAX),
            'state': str(row.get('state') or ''),
            'task_id': str(row.get('task_id') or ''),
            'pr': pr,
        })
    return {
        'run_id': str(run.get('id') or ''),
        'board_id': str(run.get('board_id') or ''),
        'origin_thread_id': str(run.get('origin_thread_id') or ''),
        'status': str(run.get('status') or ''),
        'created_at': _num(run.get('created_at')),
        'finished_at': _num(run.get('finished_at')),
        'items': rows,
    }


def _publish_pr(state):
    return _pr_view(state.get('pr')) if isinstance(state, dict) else None


def _pr_view(pr):
    """`{number, url, repo}` for a recorded pull request, else None."""
    if not isinstance(pr, dict):
        return None
    number = pr.get('number')
    url = str(pr.get('url') or pr.get('html_url') or '')
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        return None
    if not url.startswith('https://'):
        url = ''
    out = {'number': number, 'url': url, 'repo': str(pr.get('repo') or '')}
    if pr.get('state'):
        out['state'] = str(pr['state'])
    return out


_TASKS = poll_cache.ParsedFileCache(_task_summary)
_RUNS = poll_cache.ParsedFileCache(_run_summary)
_PUBLISH = poll_cache.ParsedFileCache(_publish_pr)


def thread_dir(hypervisor_dir, thread_id):
    """The thread's directory, or InvalidThreadId. Never outside
    `hypervisor_dir`, symlinks included."""
    if not isinstance(thread_id, str) or not SAFE_ID_RE.fullmatch(thread_id):
        raise InvalidThreadId(thread_id)
    root = os.path.realpath(hypervisor_dir)
    path = os.path.realpath(os.path.join(root, thread_id))
    if os.path.dirname(path) != root:
        raise InvalidThreadId(thread_id)
    return path


def _load_watchers(path):
    try:
        with open(os.path.join(path, 'watchers.json')) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    return [w for w in data if isinstance(w, dict)] if isinstance(data, list) else []


def _list_json(directory, suffix):
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return [n for n in names if n.endswith(suffix) and not n.startswith('.')]


# ── phases ─────────────────────────────────────────────────────────────────

def build_phase(status):
    if status == task_status.WAITING:
        return 'waiting'
    if status == task_status.RUNNING:
        return 'running'
    return 'done'


def run_phase(status):
    if status == 'running':
        return 'running'
    if status == 'interrupted':   # the Factory card's "needs attention"
        return 'waiting'
    return 'done'


def watcher_phase(state):
    return 'running' if state in OWNING_WATCHER_STATES else 'done'


# ── rows ───────────────────────────────────────────────────────────────────

def _build_row(summary, *, watcher, pr, linked_by):
    row = {k: v for k, v in summary.items() if k != 'origin_thread_id'}
    row.update({
        'kind': 'build',
        'id': f"build:{summary['task_id']}",
        'phase': build_phase(summary['status']),
        'failed': summary['status'] in task_status.FAILED_STATUSES,
        'watched': bool(watcher) and watcher.get('state') in OWNING_WATCHER_STATES,
        'pr': pr,
        'linked_by': linked_by,
    })
    return row


def _run_row(summary, *, watcher, board_name, linked_by):
    items = summary['items']
    counts = {}
    for it in items:
        counts[it['state']] = counts.get(it['state'], 0) + 1
    if len(items) == 1:
        title = items[0]['title'] or items[0]['key'] or items[0]['id']
    elif items:
        title = f'{len(items)} items'
    else:
        title = 'No matching items'
    pr = next((it['pr'] for it in items if it['pr']), None)
    status = summary['status']
    return {
        'kind': 'factory_run',
        'id': f"factory_run:{summary['run_id']}",
        'run_id': summary['run_id'],
        'board_id': summary['board_id'],
        'board_name': board_name or summary['board_id'],
        'title': _clip(title, TITLE_MAX),
        'status': status,
        'phase': run_phase(status),
        'failed': status == 'interrupted' or counts.get('failed', 0) > 0,
        'counts': counts,
        'items': items[:MAX_RUN_ITEMS],
        'pr': pr,
        'created_at': summary['created_at'],
        'ended_at': summary['finished_at'] if status != 'running' else None,
        'watched': bool(watcher) and watcher.get('state') in OWNING_WATCHER_STATES,
        'linked_by': linked_by,
    }


def watcher_timed_out(w):
    """Whether a watcher ended by timing out. `_tick_thread` keeps the
    `timeout` state only until the notice is delivered, then saves
    `delivered` with `fired_at` at or past the deadline. A real fire is only
    ever recorded while now < deadline, so that comparison tells them apart."""
    state = w.get('state')
    if state == 'timeout':
        return True
    if state != 'delivered':
        return False
    fired, deadline = _num(w.get('fired_at')), _num(w.get('deadline'))
    return fired is not None and deadline is not None and fired >= deadline


def _watcher_row(w):
    state = str(w.get('state') or '')
    timed_out = watcher_timed_out(w)
    ended = None
    if state == 'delivered':
        ended = _num(w.get('delivered_at'))
    elif state == 'timeout':
        ended = _num(w.get('fired_at'))
    elif state == 'cancelled':
        ended = _num(w.get('cancelled_at'))
    note = _clip(w.get('note'), TITLE_MAX)
    target = _clip(w.get('target'), TARGET_MAX)
    return {
        'kind': 'watcher',
        'id': f"watcher:{w.get('id') or ''}",
        'watcher_id': str(w.get('id') or ''),
        'watcher_kind': str(w.get('kind') or ''),
        'title': note or target,
        'target': target,
        'note': note,
        'state': state,
        'phase': watcher_phase(state),
        'timed_out': timed_out,
        'failed': timed_out,
        'outcome': _clip(w.get('outcome'), OUTCOME_MAX),
        'created_at': _num(w.get('created_at')),
        'expires_at': _num(w.get('deadline')),
        'fired_at': _num(w.get('fired_at')),
        'ended_at': ended,
        # Only a delivered text notification has a turn in the transcript
        # to point at; a `port` watcher delivers an embed instead.
        'delivered_turn': state == 'delivered' and w.get('kind') != 'port',
    }


def _sort_key(row):
    waiting_build = row['kind'] == 'build' and row['phase'] == 'waiting'
    return (0 if waiting_build else 1, -(row.get('created_at') or 0))


def summarize(rows):
    """`{waiting, running, done}`: what the collapsed section shows."""
    out = {p: 0 for p in PHASES}
    for row in rows:
        out[row['phase']] = out.get(row['phase'], 0) + 1
    return out


# ── the join ───────────────────────────────────────────────────────────────

def collect(thread_id, *, hypervisor_dir, tasks_dir, runs_dir=None,
            publish_root=None, board_name=None):
    """Every item linked to `thread_id`, as the endpoint returns it.

    `runs_dir` / `publish_root` are None where that store is unavailable
    (Boards off, no publisher): those rows are simply absent. `board_name`
    maps a board id to its display name. Raises InvalidThreadId for an id a
    thread route would refuse; never raises for a missing or torn store."""
    tdir = thread_dir(hypervisor_dir, thread_id)
    watchers = _load_watchers(tdir)
    by_task, by_run, loose = {}, {}, []
    for w in watchers:
        kind, target = w.get('kind'), str(w.get('target') or '')
        if kind == 'task':
            # The newest watcher on a target speaks for it.
            if target not in by_task or (w.get('created_at') or 0) >= \
                    (by_task[target].get('created_at') or 0):
                by_task[target] = w
        elif kind == 'board_run':
            by_run[target] = w
        else:
            loose.append(w)

    rows = []

    # Builds: origin_thread_id first, then any watched Build that is not
    # one of those. A watched task id that no longer exists is dropped.
    builds = {}
    names = _list_json(tasks_dir, '') if tasks_dir else []
    paths = []
    for name in names:
        if not SAFE_ID_RE.fullmatch(name):
            continue
        path = os.path.join(tasks_dir, name, 'task.json')
        paths.append(path)
        summary = _TASKS.get(path)
        if summary and summary['origin_thread_id'] == thread_id:
            builds[name] = (summary, 'origin')
    for task_id in by_task:
        if task_id in builds or not SAFE_ID_RE.fullmatch(task_id) or not tasks_dir:
            continue
        summary = _TASKS.get(os.path.join(tasks_dir, task_id, 'task.json'))
        if summary:
            builds[task_id] = (summary, 'watcher')
    if paths:
        _TASKS.retain(paths)
    for task_id, (summary, linked_by) in builds.items():
        summary = dict(summary, task_id=summary['task_id'] or task_id)
        pr = (_PUBLISH.get(os.path.join(publish_root, task_id, 'state.json'))
              if publish_root else None)
        rows.append(_build_row(summary, watcher=by_task.get(task_id), pr=pr,
                               linked_by=linked_by))

    # Factory runs, the same way round.
    if runs_dir:
        runs = {}
        run_paths = []
        for name in _list_json(runs_dir, '.json'):
            run_id = name[:-len('.json')]
            if not RUN_ID_RE.fullmatch(run_id):
                continue
            path = os.path.join(runs_dir, name)
            run_paths.append(path)
            summary = _RUNS.get(path)
            if summary and summary['origin_thread_id'] == thread_id:
                runs[run_id] = (summary, 'origin')
        for run_id in by_run:
            if run_id in runs or not RUN_ID_RE.fullmatch(run_id):
                continue
            summary = _RUNS.get(os.path.join(runs_dir, f'{run_id}.json'))
            if summary:
                runs[run_id] = (summary, 'watcher')
        if run_paths:
            _RUNS.retain(run_paths)
        for run_id, (summary, linked_by) in runs.items():
            summary = dict(summary, run_id=summary['run_id'] or run_id)
            name = None
            if board_name is not None:
                try:
                    name = board_name(summary['board_id'])
                except Exception:
                    name = None
            rows.append(_run_row(summary, watcher=by_run.get(run_id),
                                 board_name=name, linked_by=linked_by))

    rows.extend(_watcher_row(w) for w in loose)
    rows.sort(key=_sort_key)
    return rows[:MAX_ROWS]


def response(thread_id, **stores):
    """The endpoint's body: `{thread_id, items, counts}`."""
    items = collect(thread_id, **stores)
    return {'thread_id': thread_id, 'items': items, 'counts': summarize(items)}
