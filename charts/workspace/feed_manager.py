"""FeedManager, DEFAULT_FEED_DIR, and _resolve_feed_dir: the Activity Feed
store, moved out of server.py.
"""
from observability_logging import legacy_log
import json
import os
import secrets
import sys
import threading
import time

import push_notify


#: What server.py hands over in bind().
_FROM_SERVER = ('BoardReviewManager', 'BoardsManager', 'EventBroker',
                'ProjectsManager', '_BOARDS_AVAILABLE',
                '_gateway_review_notify', 'boards')

BoardReviewManager = BoardsManager = EventBroker = ProjectsManager = None
_gateway_review_notify = boards = None
_BOARDS_AVAILABLE = False
_server = None


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    global _server
    _server = module
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


DEFAULT_FEED_DIR = '/home/dev/.claude-feed'


def _resolve_feed_dir(env=None):
    """`$KC_FEED_DIR`, or the deployment default when unset/blank (#685).

    Exists so a test run can never write the live feed: the Makefile's
    python-tests target points it at a throwaway directory. Same
    blank-means-default contract as `$KC_MEMORY_DB`; leave it unset in every
    deployment, or that workspace starts with an empty Feed."""
    src = os.environ if env is None else env
    return ((src.get('KC_FEED_DIR') or '').strip()) or DEFAULT_FEED_DIR


class FeedManager:
    """The Feed (#469): one reverse-chronological stream of what changed and
    what matters — workspace activity, decisions, and agent-authored briefings.

    Deterministic backbone: `emit_*` helpers are called from the points where
    the server already knows a fact (a task went terminal / waiting, a decision
    was recorded, a trigger fired). No classification or ranking in the server —
    the *sifting* intelligence is agent-authored, posted via the `post_update`
    MCP tool → POST /api/feed.

    Storage: append-only JSONL at /home/dev/.claude-feed/items.jsonl (PVC),
    rotated at a size cap. Read/dismiss state lives as sparse overlays in
    state.json so the log stays append-only. Coalescing is by `dedupe_key`: an
    emit whose key already has a live item re-appends under the SAME id, and
    list() collapses by id keeping the last write — "update in place" over an
    append-only log.
    """

    FEED_DIR = _resolve_feed_dir()
    ITEMS_PATH = FEED_DIR + '/items.jsonl'
    STATE_PATH = FEED_DIR + '/state.json'
    KINDS = ('briefing', 'news', 'activity', 'decision')
    # Rotate when the log exceeds this, keeping the newest KEEP_ON_ROTATE items.
    MAX_BYTES = 2 * 1024 * 1024
    KEEP_ON_ROTATE = 500
    _lock = threading.Lock()

    @staticmethod
    def ensure_dir():
        os.makedirs(FeedManager.FEED_DIR, mode=0o700, exist_ok=True)

    # ── storage ──────────────────────────────────────────────────────────

    @staticmethod
    def _read_raw():
        """All appended records in file order (may contain multiple versions of
        one id). Malformed lines are skipped."""
        out = []
        try:
            with open(FeedManager.ITEMS_PATH) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            return []
        return out

    @staticmethod
    def _collapse(records):
        """Collapse append-only records to the latest version per id, newest
        first by ts."""
        by_id = {}
        for r in records:
            rid = r.get('id')
            if rid:
                by_id[rid] = r  # later record wins
        items = list(by_id.values())
        items.sort(key=lambda i: (i.get('ts') or 0, i.get('id') or ''), reverse=True)
        return items

    @staticmethod
    def _load_state():
        try:
            with open(FeedManager.STATE_PATH) as f:
                s = json.load(f)
        except (OSError, json.JSONDecodeError):
            s = {}
        return {
            'read': set(s.get('read') or []),
            'dismissed': set(s.get('dismissed') or []),
        }

    @staticmethod
    def _save_state(state):
        FeedManager.ensure_dir()
        tmp = FeedManager.STATE_PATH + '.tmp'
        with open(tmp, 'w') as f:
            json.dump({
                'read': sorted(state['read']),
                'dismissed': sorted(state['dismissed']),
            }, f)
        os.chmod(tmp, 0o600)
        os.rename(tmp, FeedManager.STATE_PATH)

    @staticmethod
    def _append(item):
        FeedManager.ensure_dir()
        with open(FeedManager.ITEMS_PATH, 'a') as f:
            f.write(json.dumps(item) + '\n')
        os.chmod(FeedManager.ITEMS_PATH, 0o600)
        FeedManager._maybe_rotate()

    @staticmethod
    def _maybe_rotate():
        """Compact the log when it grows past MAX_BYTES: collapse to the newest
        KEEP_ON_ROTATE items and rewrite, then prune overlays for dropped ids so
        state.json can't grow unbounded either."""
        try:
            if os.path.getsize(FeedManager.ITEMS_PATH) <= FeedManager.MAX_BYTES:
                return
        except OSError:
            return
        items = FeedManager._collapse(FeedManager._read_raw())[:FeedManager.KEEP_ON_ROTATE]
        kept_ids = {i.get('id') for i in items}
        tmp = FeedManager.ITEMS_PATH + '.tmp'
        with open(tmp, 'w') as f:
            for it in reversed(items):  # oldest-first on disk
                f.write(json.dumps(it) + '\n')
        os.chmod(tmp, 0o600)
        os.rename(tmp, FeedManager.ITEMS_PATH)
        state = FeedManager._load_state()
        state['read'] &= kept_ids
        state['dismissed'] &= kept_ids
        FeedManager._save_state(state)

    # ── emit ─────────────────────────────────────────────────────────────

    @staticmethod
    def _new_id():
        return f'fd_{int(time.time() * 1000)}_{secrets.token_hex(3)}'

    @staticmethod
    def emit(kind, title, *, body_md='', source='', project_id='',
             links=None, waiting=False, dedupe_key=None):
        """Create (or coalesce) a feed item and broadcast it. Returns the item,
        or None when the kind is invalid. Never raises — a feed failure must not
        break the fact it records."""
        if kind not in FeedManager.KINDS:
            return None
        try:
            with FeedManager._lock:
                item_id = None
                seen = False
                if dedupe_key:
                    # Reuse a live (non-dismissed) item's id so it updates in
                    # place rather than stacking duplicates.
                    state = FeedManager._load_state()
                    for it in FeedManager._collapse(FeedManager._read_raw()):
                        if it.get('dedupe_key') == dedupe_key \
                                and (it.get('id') not in state['dismissed'] or source == 'build-publish'):
                            item_id = it['id']
                            # Had the user read this row before it came back?
                            # That is what lets its alert push again (#685).
                            seen = item_id in state['read'] and source != 'build-publish'
                            break
                item = {
                    'id': item_id or FeedManager._new_id(),
                    'ts': time.time(),
                    'kind': kind,
                    'title': (title or '')[:200],
                    'body_md': body_md or '',
                    'source': source or '',
                    'project_id': project_id or '',
                    'links': links or [],
                    'waiting': bool(waiting),
                    'dedupe_key': dedupe_key or '',
                }
                FeedManager._append(item)
        except Exception as e:  # pragma: no cover - defensive
            legacy_log('workspace', f'[feed] emit failed: {e}', file=sys.stderr)
            return None
        try:
            EventBroker.publish('feed.item', {'id': item['id'], 'kind': kind,
                                              'project_id': item['project_id']})
        except Exception:
            pass
        # Mobile push (#push): same signal as the in-app feed, delivered to the
        # phone. Fire-and-forget and self-gating — only high-signal items
        # (waiting / decision) with a registered device actually send, and a
        # coalesced repeat only once the user has read the row (#685).
        try:
            sent = push_notify.dispatch(item, seen=seen)
        except Exception:
            sent = False
        # WhatsApp (#709 Part 4): a Board review also goes to the paired
        # number, with Approve / Reject when the write is short enough to read
        # in full. Push stays the main channel; this is self-gating, off-thread
        # and never raises, so it cannot break the emit or the push above.
        _gateway_review_notify(item)
        if sent and seen:
            # The phone was just told again, so the row is news again: mark it
            # unread. Otherwise it would stay read forever and every later
            # repeat would look acknowledged, which is the spam #685 removes.
            try:
                FeedManager._clear_flag(item['id'], 'read')
            except Exception:
                pass
        return item

    # ── deterministic system emitters (called from known-fact sites) ─────

    @staticmethod
    def _board_review_link(meta):
        """The approval this build left behind, if there is one (#712).

        A board worker's build ends and the feed row for it linked at the
        build — so tapping the notification landed on a transcript, when what
        the build actually produced was a decision waiting to be made. When
        the item has an OPEN staged record, that approval is the thing the
        reader wants; the build stays as the second chip for when they want
        the reasoning. Nothing staged (autonomous mode, a clean completion) and
        this returns None, which is the "unless that's all that's available"
        half of the ask.
        """
        board_id = (meta or {}).get('board_id') or ''
        item_id = str((meta or {}).get('board_item_id') or '')
        if not board_id or not item_id or not _BOARDS_AVAILABLE:
            return None
        # Re-checked here even though every writer of this meta validates it:
        # the board id becomes a DIRECTORY name on the way to the staged book.
        if not BoardsManager.valid_id(board_id):
            return None
        try:
            record = BoardReviewManager.get(board_id, item_id)
        except Exception:                       # pragma: no cover - defensive
            return None
        if not record or record.get('state') not in boards.review.OPEN_STATES:
            return None
        key = record.get('item_key') or item_id
        return {'label': f'Review {key}', 'ref': f'board:{board_id}:{item_id}'}

    @staticmethod
    def emit_task_terminal(meta, status, thread_id=''):
        """A task reached a terminal state. One coalesced item per task.

        `thread_id` names the chat that owns the Build (#929). Its link goes
        first, so tapping the row opens the chat that reports the result."""
        tid = meta.get('task_id')
        if not tid:
            return None
        pub = getattr(_server, '_PUBLISHER', None)
        if meta.get('worktree') and pub is not None:
            try:
                pub.queue_probe(tid)
            except Exception:
                pass
        prompt = (meta.get('prompt') or '').strip().splitlines()[0] if meta.get('prompt') else ''
        verb = {'completed': 'finished', 'error': 'failed',
                'killed': 'was stopped',
                # #792: the pod restarted under it. Named for what the user
                # has to do about it, which is not 'read the result'.
                'terminated': 'was wiped by a restart'}.get(status, status)
        # FIRST, when there is one: `push_notify` sends the first ref as the
        # notification's target, and both clients resolve a `board:` ref to the
        # item's approval card.
        review = FeedManager._board_review_link(meta)
        links = [{'label': 'Open task', 'ref': f'task:{tid}'}]
        if review:
            links.insert(0, review)
        if thread_id:
            links.insert(0, {'label': 'Open chat', 'ref': f'thread:{thread_id}'})
        return FeedManager.emit(
            'activity',
            f'Task {verb}: {prompt[:80] or tid}',
            source='system:task',
            project_id=FeedManager._project_for_meta(meta),
            links=links,
            dedupe_key=f'task:{tid}:terminal',
        )

    @staticmethod
    def emit_task_waiting(meta):
        """A task flipped to waiting-for-input — flagged 'waiting on you'."""
        tid = meta.get('task_id')
        if not tid:
            return None
        prompt = (meta.get('prompt') or '').strip().splitlines()[0] if meta.get('prompt') else ''
        # Deliberately NOT carrying the board approval link that
        # `emit_task_terminal` carries: this row is `waiting=True`, and the
        # dashboard's waiting badge counts every waiting row with a `board:`
        # link as an item needing a decision. A build paused mid-work has not
        # staged anything yet, and counting it would double-count the one the
        # agent reports when it does.
        return FeedManager.emit(
            'activity',
            f'Task waiting on you: {prompt[:80] or tid}',
            source='system:task',
            project_id=FeedManager._project_for_meta(meta),
            links=[{'label': 'Open task', 'ref': f'task:{tid}'}],
            waiting=True,
            dedupe_key=f'task:{tid}:waiting',
        )

    @staticmethod
    def emit_task_parked(meta, thread_id=''):
        """The idle-session reaper closed a waiting Build's session (#928).
        Still `waiting` when it was parked on a question: the question is
        unanswered whether or not its session is open.

        Unless a chat owns the Build (#929, `thread_id`): then the chat
        reports the question, so this is a history row that opens the chat,
        like `emit_task_terminal`'s, and never an alert of its own."""
        tid = meta.get('task_id')
        if not tid:
            return None
        prompt = (meta.get('prompt') or '').strip().splitlines()[0] if meta.get('prompt') else ''
        question = meta.get('parked_reason') == 'question'
        idle_min = max(1, round((meta.get('parked_idle_s') or 0) / 60))
        links = [{'label': 'Open task', 'ref': f'task:{tid}'}]
        if thread_id:
            links.insert(0, {'label': 'Open chat', 'ref': f'thread:{thread_id}'})
        return FeedManager.emit(
            'activity',
            f'Idle session closed: {prompt[:80] or tid}',
            body_md=(f'No activity for {idle_min} min'
                     f'{" while waiting on your answer" if question else ""}, '
                     'so its session was closed to free memory. The transcript '
                     'is kept: send the Build a message to resume it.'),
            source='system:task',
            project_id=FeedManager._project_for_meta(meta),
            links=links,
            waiting=question and not thread_id,
            dedupe_key=f'task:{tid}:parked:{int(meta.get("parked_at") or 0)}',
        )

    @staticmethod
    def watch_reply_key(thread_id):
        return f'thread:{thread_id}:watch-reply'

    @staticmethod
    def emit_watch_reply(thread_id, thread_meta, task_id, task_meta, reply):
        """A chat reported on a Build its `task` watcher owned (#929).

        Waiting: the chat has answered and it is the user's turn. One row per
        thread, so Builds that finish close together coalesce into one alert
        under the #685 repeat rules. The thread link is first because push and
        the desktop app open the first ref."""
        thread_meta, task_meta = thread_meta or {}, task_meta or {}
        title = (thread_meta.get('title') or '').strip() or 'Chat'
        prompt = (task_meta.get('prompt') or '').strip()
        prompt = prompt.splitlines()[0] if prompt else ''
        return FeedManager.emit(
            'activity',
            f'{title[:80]}: {prompt[:80] or task_id}',
            body_md=(reply or '').strip(),
            source='system:hypervisor',
            project_id=((thread_meta.get('project_id') or '').strip()
                        or FeedManager._project_for_meta(task_meta)),
            links=[{'label': 'Open chat', 'ref': f'thread:{thread_id}'},
                   {'label': 'Open task', 'ref': f'task:{task_id}'}],
            waiting=True,
            dedupe_key=FeedManager.watch_reply_key(thread_id),
        )

    @staticmethod
    def emit_decision(namespace, key, value):
        """A decision memory was recorded → a decision item."""
        return FeedManager.emit(
            'decision',
            (value or key)[:120],
            body_md=value or '',
            source='system:memory',
            project_id=FeedManager._project_for_namespace(namespace),
            links=[{'label': 'View decision', 'ref': f'memory:{namespace}/{key}'}],
            dedupe_key=f'decision:{namespace}/{key}',
        )

    @staticmethod
    def emit_trigger(trigger_kind, trigger_id, workdir=''):
        """A webhook/cron trigger fired → an activity item."""
        return FeedManager.emit(
            'activity',
            f'{trigger_kind.capitalize()} trigger fired: {trigger_id}',
            source='system:trigger',
            project_id=FeedManager._project_for_workdir(workdir),
            dedupe_key=None,  # each firing is its own event
        )

    @staticmethod
    def emit_trigger_failed(trigger_kind, trigger_id, reason):
        """A trigger's Board run did not start (#709 part 2) → a WAITING item.

        Waiting because nobody was watching when it fired: a schedule that has
        failed every night for a week is otherwise visible only to someone who
        opens its ledger. Coalesced per trigger, so a burst of refused
        deliveries is one row that updates rather than a stack. No `board:`
        link — the waiting badge counts those as approvals to decide.
        """
        reason = (reason or 'unknown error').strip()
        return FeedManager.emit(
            'activity',
            f"{trigger_id} Board run didn't start: {reason}",
            body_md=(f'The {trigger_kind} trigger `{trigger_id}` fired, but its '
                     f'Board run did not start:\n\n> {reason}'),
            source='system:trigger',
            waiting=True,
            dedupe_key=f'trigger:{trigger_kind}:{trigger_id}:board_run_failed',
        )

    @staticmethod
    def _project_for_workdir(workdir):
        """Best-effort project id owning this workdir (reuses the registry's
        resolver, so worktrees attribute to their main repo). '' when
        unattributed."""
        if not workdir:
            return ''
        try:
            return ProjectsManager.project_for_workdir(workdir)
        except Exception:
            return ''

    @staticmethod
    def _project_for_meta(meta):
        """Project id for a task meta — the id stamped at creation (#533) wins,
        else fall back to resolving its workdir."""
        pid = (meta.get('project_id') or '').strip()
        if pid:
            return pid
        return FeedManager._project_for_workdir(meta.get('workdir'))

    @staticmethod
    def _project_for_namespace(namespace):
        ns = namespace or ''
        try:
            for p in ProjectsManager._load_all():
                pns = p.get('memory_namespace') or ''
                if pns and (ns == pns or ns.startswith(pns + '.')):
                    return p['id']
        except Exception:
            pass
        return ''

    # ── read API ─────────────────────────────────────────────────────────

    @staticmethod
    def list(since=None, project=None, kinds=None, unread_only=False, limit=50):
        state = FeedManager._load_state()
        items = FeedManager._collapse(FeedManager._read_raw())
        kinds = set(kinds) if kinds else None
        out = []
        for it in items:
            if it.get('id') in state['dismissed']:
                continue
            if project and (it.get('project_id') or '') != project:
                continue
            if kinds and it.get('kind') not in kinds:
                continue
            is_read = it.get('id') in state['read']
            if unread_only and is_read:
                continue
            if since is not None and (it.get('ts') or 0) <= since:
                continue
            view = dict(it)
            view.pop('dedupe_key', None)
            view['read'] = is_read
            out.append(view)
        return out[:max(1, min(int(limit), 500))]

    @staticmethod
    def unread_count():
        state = FeedManager._load_state()
        n = 0
        for it in FeedManager._collapse(FeedManager._read_raw()):
            iid = it.get('id')
            if iid in state['dismissed'] or iid in state['read']:
                continue
            n += 1
        return n

    @staticmethod
    def _set_flag(item_id, flag):
        with FeedManager._lock:
            # Only flag ids that actually exist, so state.json can't accumulate
            # entries for never-seen ids.
            ids = {it.get('id') for it in FeedManager._collapse(FeedManager._read_raw())}
            if item_id not in ids:
                return False
            state = FeedManager._load_state()
            state[flag].add(item_id)
            FeedManager._save_state(state)
            return True

    @staticmethod
    def _clear_flag(item_id, flag):
        """Drop `item_id` from an overlay. Returns whether it was set."""
        with FeedManager._lock:
            state = FeedManager._load_state()
            if item_id not in state[flag]:
                return False
            state[flag].discard(item_id)
            FeedManager._save_state(state)
            return True

    @staticmethod
    def mark_read(item_id):
        return FeedManager._set_flag(item_id, 'read')

    @staticmethod
    def mark_unread(item_id):
        return FeedManager._clear_flag(item_id, 'read')

    @staticmethod
    def mark_read_by_dedupe_key(key):
        """Mark the live row carrying `key` read. False when there is none
        or it was read already. Never raises."""
        try:
            hit = FeedManager.by_dedupe_key([key]).get(key)
            if not hit or hit['read']:
                return False
            return FeedManager.mark_read(hit['id'])
        except Exception:
            return False

    @staticmethod
    def by_dedupe_key(keys):
        """`{dedupe_key: {id, title, waiting, read}}` for the live
        (undismissed) items carrying one of `keys` — one pass over the log, for
        a caller that has to join many rows to their Feed items (#709)."""
        wanted = set(keys or ())
        if not wanted:
            return {}
        state = FeedManager._load_state()
        out = {}
        for it in FeedManager._collapse(FeedManager._read_raw()):
            key = it.get('dedupe_key')
            if key not in wanted or key in out \
                    or it.get('id') in state['dismissed']:
                continue
            out[key] = {'id': it['id'], 'title': it.get('title') or '',
                        'waiting': bool(it.get('waiting')),
                        'read': it['id'] in state['read']}
        return out

    @staticmethod
    def dismiss(item_id):
        return FeedManager._set_flag(item_id, 'dismissed')

