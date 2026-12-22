"""TriggerRunsManager, TriggerBoardRuns, WebhookManager, and their helpers
(_ReplayCache, DEFAULT_TRIGGER_RUNS_DIR, _resolve_trigger_runs_dir,
_push_triggers_to_keeper), moved out of server.py.
"""
from observability_logging import legacy_log
import collections
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time

import keeper_push
from task_manager import ClaudeTaskManager


#: What server.py hands over in bind().
_FROM_SERVER = ('BoardRunsManager', 'BoardsManager', 'CronManager',
                'FeedManager', 'PageWatchManager', '_BOARDS_AVAILABLE',
                '_JsonlLog', 'boards')

BoardRunsManager = BoardsManager = CronManager = FeedManager = None
PageWatchManager = _JsonlLog = boards = None
_BOARDS_AVAILABLE = False


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


class _ReplayCache:
    """Bounded LRU+TTL set of (webhook_id, body_sha256) keys for replay
    protection. In-memory only — fine for a single-pod workspace; if we ever
    horizontal-scale the IDE pod, this moves to Redis.

    The size cap (default 1024) protects against memory growth under a flood
    of distinct payloads; the TTL (default 5 min) is the replay window. A key
    is rejected if seen before its TTL expires."""

    def __init__(self, capacity=1024, ttl_seconds=300, clock=time.time):
        self._cap = capacity
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        # OrderedDict so we can evict oldest via popitem(last=False).
        self._seen = collections.OrderedDict()

    def check_and_record(self, key):
        """Return True if this key is fresh (record it); False if it's a replay
        within the TTL window."""
        now = self._clock()
        with self._lock:
            # Lazy TTL eviction at the head; OrderedDict is insertion-ordered.
            while self._seen:
                k, ts = next(iter(self._seen.items()))
                if now - ts > self._ttl:
                    self._seen.popitem(last=False)
                else:
                    break
            if key in self._seen:
                # Refresh position to LRU-end so an actively-replayed key stays hot
                # (and continues to be rejected) instead of aging out.
                self._seen.move_to_end(key)
                self._seen[key] = now
                return False
            self._seen[key] = now
            # Size cap — drop oldest after insert
            while len(self._seen) > self._cap:
                self._seen.popitem(last=False)
            return True


DEFAULT_TRIGGER_RUNS_DIR = '/home/dev/.claude-triggers/runs'


def _resolve_trigger_runs_dir(env=None):
    """`$KC_TRIGGER_RUNS_DIR`, or the deployment default when unset/blank (#91).

    Same blank-means-default contract as `$KC_FEED_DIR`: it exists so a test run
    can never append to the workspace's real trigger history, and so the
    Makefile's python-tests target can point the whole suite at a throwaway
    directory. Leave it unset in every deployment."""
    src = os.environ if env is None else env
    return ((src.get('KC_TRIGGER_RUNS_DIR') or '').strip()) or DEFAULT_TRIGGER_RUNS_DIR


class TriggerRunsManager:
    """Per-trigger run history: one durable entry per inbound fire (#91).

    WHY. A fire used to leave nothing behind. `EventBroker.publish` is in-memory
    and gone the moment the SSE stream drops; `FeedManager.emit_trigger` records
    only that *something* fired; and the spawned task ages out. Worse, the
    branches a user most needs to see left no trace at all, because they return
    before either of those calls: a bad HMAC, a replayed body, a cron firing
    with the wrong token, a fire refused because the pod was at its task cap.
    "Did my webhook arrive, and what happened to it?" was unanswerable.

    STORAGE is `boards.store.JsonlLog`, one log per trigger under
    `<runs dir>/<kind>/<id>.jsonl`, rather than a new ledger implementation or a
    SQLite table. That class already has the three properties this needs: it is
    append-only (history is never rewritten), it is byte-capped with one
    generation of rotation (an uncapped log on a PVC is a slow-motion disk-full
    incident), and its `append` is written so it cannot raise into the caller —
    a ledger write must never be able to fail a fire that already happened.

    WHAT IS AND IS NOT RECORDED. An entry is metadata about the call: when, from
    where, whether the signature checked out, what the pod decided, and the id
    of the task it spawned. Never the payload, never the rendered prompt, never
    secret material. The ledger is read in a browser by whoever owns the
    workspace; a webhook body is someone else's data and often carries their
    credentials, so it stays out. The task the fire spawned is the place to look
    for what the payload actually said.

    Entries are only ever written for a trigger that EXISTS. A POST to a
    made-up id gets its 404 and nothing else: recording it would let an
    anonymous caller create an arbitrary file per guessed id, which turns an
    audit log into a disk-fill primitive.

    `signature_verified` reads as "this fire proved it was allowed to fire",
    which is a different mechanism per kind: an HMAC over the body for a
    webhook, the per-trigger bearer fire_token for a cron or page-watch. It is
    absent, rather than False, wherever no such check applies — the dashboard's
    own Test / Check-now buttons authenticate as the workspace owner, and a
    cross in that column would suggest something was wrong with them.
    """

    RUNS_DIR = _resolve_trigger_runs_dir()
    #: The three trigger kinds the dashboard's Triggers tab lists. Doubles as
    #: the directory-name allowlist, so a typo cannot write outside RUNS_DIR.
    KINDS = ('webhook', 'cron', 'page-watch')
    #: Ledger outcomes. `spawned` is the happy path; `skipped` is a fire that
    #: arrived and correctly chose to do nothing (a page-watch whose page had
    #: not changed); `rejected` is refused by us (bad signature, replay, paused,
    #: at capacity); `error` is something that went wrong on our side.
    OUTCOMES = ('spawned', 'skipped', 'rejected', 'error')
    #: 256 KiB per generation, two generations kept — roughly 4k entries per
    #: trigger. Deliberately a tenth of the boards default: there is one of
    #: these per trigger, and a five-minute page-watch writes ~288 a day.
    MAX_BYTES = 256 * 1024
    DEFAULT_LIMIT = 50
    MAX_LIMIT = 200
    #: Long vendor errors are the norm; the ledger keeps a gist, not a log line.
    MAX_ERROR_CHARS = 300
    _ID_RE = re.compile(r'^[a-zA-Z0-9_-]{1,64}$')

    @classmethod
    def _log(cls, kind, trigger_id):
        """The ledger for one trigger, or None if it cannot be addressed.

        The id is re-checked here even though every caller reaches this through
        a route regex: this is the function that turns an id into a filesystem
        path, so it is the function that must refuse `../`. A missing
        `boards.store` lands here too, which is what degrades the ledger to a
        no-op rather than breaking the fire path."""
        if _JsonlLog is None:
            return None
        if kind not in cls.KINDS:
            return None
        if not trigger_id or not cls._ID_RE.match(trigger_id):
            return None
        return _JsonlLog(os.path.join(cls.RUNS_DIR, kind, trigger_id + '.jsonl'),
                         max_bytes=cls.MAX_BYTES)

    @classmethod
    def record(cls, kind, trigger_id, outcome, *, task_id=None, reason=None,
               error=None, source_ip=None, forwarded_for=None,
               signature_verified=None, provider=None, manual=False, ts=None,
               run_id=None, board_id=None):
        """Append one entry. Returns whether it was written.

        Never raises. Every call site is a fire that has already been decided,
        and no audit write is worth turning a delivered webhook into a 500 —
        so a full disk or a read-only mount costs the entry, not the request.
        """
        log = cls._log(kind, trigger_id)
        if log is None:
            return False
        entry = {
            'ts': int(time.time() if ts is None else ts),
            'type': kind,
            'trigger_id': trigger_id,
            'outcome': outcome if outcome in cls.OUTCOMES else 'error',
        }
        # Optional keys are omitted rather than set to null: these lines are
        # counted in bytes against MAX_BYTES, and `"provider": null` on every
        # cron fire is pure rotation pressure.
        if reason:
            entry['reason'] = str(reason)[:64]
        if task_id:
            entry['task_id'] = str(task_id)[:128]
        # A Board-run trigger (#709 part 2) starts a run, not a task.
        if run_id:
            entry['run_id'] = str(run_id)[:128]
        if board_id:
            entry['board_id'] = str(board_id)[:64]
        if error:
            # `error` is for a message this code did not author — what the task
            # manager or the fetch said — plus the two branches carrying a
            # detail the slug cannot (the replay window; a pause that landed
            # mid-check). Where the slug IS the explanation, there is no error:
            # "bad_signature / signature verification failed" is one fact
            # printed twice, and the ledger pays for it twice in bytes.
            entry['error'] = str(error)[:cls.MAX_ERROR_CHARS]
        if source_ip:
            entry['source_ip'] = str(source_ip)[:64]
        if forwarded_for:
            entry['forwarded_for'] = str(forwarded_for)[:64]
        if signature_verified is not None:
            entry['signature_verified'] = bool(signature_verified)
        if provider:
            entry['provider'] = str(provider)[:32]
        if manual:
            entry['manual'] = True
        try:
            return bool(log.append(entry))
        except OSError:
            return False

    @classmethod
    def list_runs(cls, kind, trigger_id, limit=None, offset=0):
        """A newest-first page of one trigger's history.

        `total` is the number of entries still on disk, which is what the UI
        needs to paginate — not the number of times the trigger has ever fired.
        Those differ once the log has rotated, and the cap makes that normal.
        """
        try:
            limit = cls.DEFAULT_LIMIT if limit is None else int(limit)
        except (TypeError, ValueError):
            limit = cls.DEFAULT_LIMIT
        limit = max(1, min(cls.MAX_LIMIT, limit))
        try:
            offset = max(0, int(offset))
        except (TypeError, ValueError):
            offset = 0
        log = cls._log(kind, trigger_id)
        entries = []
        if log is not None:
            try:
                entries = log.read()
            except OSError:
                entries = []
        entries.reverse()   # JsonlLog reads oldest-first; a ledger reads newest-first.
        return {
            'runs': entries[offset:offset + limit],
            'total': len(entries),
            'limit': limit,
            'offset': offset,
        }

    @classmethod
    def delete(cls, kind, trigger_id):
        """Drop a trigger's history when the trigger itself is deleted.

        The alternative — keeping it — makes the ledger unreachable (every read
        path 404s on a missing trigger) while it still occupies the PVC forever,
        and a recreated id would then inherit a stranger's history. So delete
        follows delete."""
        log = cls._log(kind, trigger_id)
        if log is None:
            return False
        try:
            return bool(log.delete())
        except OSError:
            return False


class TriggerBoardRuns:
    """A cron or webhook whose `action` is `board_run` (#709 part 2).

    A trigger has a *when* (a schedule, an inbound POST) and a *what*. The
    original *what* is "start a Build with this prompt", and a config with no
    `action` field still means exactly that. `board_run` is the second one:
    start a run on a saved board, with the board's own selection rules.

    Three rules this class exists to keep in one place, so the cron and the
    webhook path cannot drift apart:

    - **Always propose mode.** Nobody is watching when a schedule or a public
      URL starts work, so every write a trigger-started run makes is staged
      for a human. A saved `mode` other than propose is refused at save time,
      and `start` forces propose regardless, so a hand-edited config cannot
      opt out either.
    - **The origin is ours, not the config's.** `origin` is the trigger KIND,
      passed to `BoardRunsManager.create` as a server-side argument — the same
      contract send-back uses. Nothing in a saved trigger names it.
    - **A run that does not start is never silent.** The caller gets an error,
      and the Feed gets a *waiting* item, because a nightly cron that has been
      failing for a week is otherwise only visible to someone who goes looking.
    """

    ACTIONS = ('build', 'board_run')
    _BOARD_RUN_KEYS = ('board_id', 'select', 'concurrency', 'mode')
    _MATCH_KEYS = ('event', 'payload')
    # A dot-path into a webhook payload: `issue.id`, `label.name`. Segments are
    # dict keys only — no list indexes, no expressions (#709: "keep it simple").
    _DOT_PATH_RE = re.compile(
        r'^[A-Za-z0-9_-]{1,64}(?:\.[A-Za-z0-9_-]{1,64}){0,15}$')
    _EVENT_RE = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
    MAX_MATCH_PATHS = 16
    MAX_MATCH_VALUE = 256

    @staticmethod
    def action_of(cfg):
        """`board_run` only when the config says so exactly. Everything else —
        no field, which is every trigger written before this existed — is a
        Build."""
        return 'board_run' if (cfg or {}).get('action') == 'board_run' else 'build'

    @staticmethod
    def validate_action(data):
        """`(action, error)`."""
        action = data.get('action') or 'build'
        if action not in TriggerBoardRuns.ACTIONS:
            return None, f'action must be one of {", ".join(TriggerBoardRuns.ACTIONS)}'
        return action, None

    @staticmethod
    def validate_board_run(raw):
        """`(board_run, error)` for a trigger's `board_run` block.

        Validated when the trigger is SAVED: a typo'd select key is an error on
        the form, not a nightly run that quietly works the whole board.
        """
        if not isinstance(raw, dict):
            return None, 'board_run must be an object with a board_id'
        unknown = sorted(k for k in raw if k not in TriggerBoardRuns._BOARD_RUN_KEYS)
        if unknown:
            return None, (f'board_run: unknown field(s) {", ".join(unknown)} '
                          f'(allowed: board_id, select, concurrency)')
        mode = raw.get('mode')
        if mode not in (None, '', 'propose'):
            return None, ('board_run.mode: a run a trigger starts is always '
                          'propose mode — every write waits for your approval')
        if not _BOARDS_AVAILABLE:
            return None, 'Boards are not available on this workspace'
        board_id = raw.get('board_id')
        if not isinstance(board_id, str) or not board_id:
            return None, 'board_run.board_id is required'
        if not BoardsManager.valid_id(board_id) or BoardsManager.get(board_id) is None:
            return None, f'board_run.board_id: no board named {board_id!r}'
        select, errors = boards.runs.validate_select(raw.get('select'))
        if errors:
            return None, '; '.join(errors[:8])
        if select.get('ignore_processed'):
            # The processed log is what stops a nightly run re-commenting on
            # every ticket it already answered. Only send-back may bypass it.
            return None, 'select.ignore_processed is not allowed on a trigger'
        concurrency = raw.get('concurrency', 1)
        board_max = boards.runs.BOARD_MAX_CONCURRENCY
        if (isinstance(concurrency, bool) or not isinstance(concurrency, int)
                or not 1 <= concurrency <= board_max):
            return None, f'board_run.concurrency must be an integer from 1 to {board_max}'
        return {'board_id': board_id, 'select': select,
                'concurrency': concurrency}, None

    @staticmethod
    def validate_match(raw):
        """`(match, error)` for a webhook's optional `match` filter. `match` is
        None when absent or empty."""
        if raw in (None, {}):
            return None, None
        if not isinstance(raw, dict):
            return None, 'match must be an object'
        unknown = sorted(k for k in raw if k not in TriggerBoardRuns._MATCH_KEYS)
        if unknown:
            return None, f'match: unknown field(s) {", ".join(unknown)} (allowed: event, payload)'
        out = {}
        event = raw.get('event')
        if event not in (None, ''):
            if not isinstance(event, str) or not TriggerBoardRuns._EVENT_RE.match(event):
                return None, 'match.event must be an event name such as "issues"'
            out['event'] = event
        payload = raw.get('payload')
        if payload not in (None, {}):
            if not isinstance(payload, dict):
                return None, 'match.payload must be an object of "dot.path": "value"'
            if len(payload) > TriggerBoardRuns.MAX_MATCH_PATHS:
                return None, f'match.payload: at most {TriggerBoardRuns.MAX_MATCH_PATHS} paths'
            for path, want in payload.items():
                if not TriggerBoardRuns._DOT_PATH_RE.match(path):
                    return None, f'match.payload: {path!r} is not a dot-path like "label.name"'
                # Exact STRING match, on purpose: no numbers-vs-strings
                # coercion rules to learn, and no expressions.
                if not isinstance(want, str) or len(want) > TriggerBoardRuns.MAX_MATCH_VALUE:
                    return None, f'match.payload[{path!r}] must be a string'
            out['payload'] = dict(payload)
        return (out or None), None

    @staticmethod
    def validate_item_id_from(raw):
        """`(path, error)` for a webhook's optional `item_id_from`."""
        if raw in (None, ''):
            return None, None
        if not isinstance(raw, str) or not TriggerBoardRuns._DOT_PATH_RE.match(raw):
            return None, 'item_id_from must be a dot-path like "issue.id"'
        return raw, None

    @staticmethod
    def resolve(payload, path):
        """The scalar at `path` as a string, or None when any segment is
        missing or the leaf is not a scalar. Unlike `WebhookManager._lookup`,
        missing is None rather than '' — "the delivery has no issue" must not
        look like an issue whose id is the empty string."""
        cur = payload
        for part in path.split('.'):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return None
        if isinstance(cur, bool):
            return 'true' if cur else 'false'
        if isinstance(cur, (str, int, float)):
            return str(cur)
        return None

    @staticmethod
    def skip_reason(cfg, payload, event):
        """'' when this delivery should fire, else the ledger slug for why not.

        GitHub's `ping` (sent once when a webhook is created) is skipped for any
        webhook that filters or starts a Board run. A plain Build webhook with
        no `match` keeps firing on it, exactly as before.
        """
        match = cfg.get('match') or {}
        board_run = TriggerBoardRuns.action_of(cfg) == 'board_run'
        if (match or board_run) and event == 'ping':
            return 'ping'
        if match.get('event') and event != match['event']:
            return 'event_mismatch'
        payload = payload if isinstance(payload, dict) else {}
        for path, want in (match.get('payload') or {}).items():
            if TriggerBoardRuns.resolve(payload, path) != want:
                return 'payload_mismatch'
        if board_run and cfg.get('item_id_from'):
            if not TriggerBoardRuns.resolve(payload, cfg['item_id_from']):
                return 'no_item_id'
        return ''

    @staticmethod
    def http_status(error):
        """The status a refused start answers with. A run already in flight
        conflicts with the board's state; a full pod is a retry-later; anything
        else (a missing board, an expired credential) is upstream of the
        caller, and must not read as their bad request."""
        if error.startswith('a run is already in flight'):
            return 409
        if error.startswith('cannot start: the workspace is at its task limit'):
            return 429
        return 502

    @staticmethod
    def start(kind, trigger_cfg, *, item_id=None):
        """Start the trigger's run. Returns `(run, error)`, and on error posts a
        waiting Feed item before returning it."""
        trigger_id = trigger_cfg.get('id') or ''
        spec = trigger_cfg.get('board_run')
        spec = spec if isinstance(spec, dict) else {}
        board_id = spec.get('board_id') or ''
        run, err = None, None
        board = (BoardsManager.get(board_id)
                 if _BOARDS_AVAILABLE and isinstance(board_id, str) else None)
        if not _BOARDS_AVAILABLE:
            err = 'Boards are not available on this workspace'
        elif board is None:
            err = f'board {board_id!r} no longer exists'
        else:
            select = dict(spec.get('select') or {})
            # A hand-edited config is not save-validated, so this is enforced
            # again here rather than trusted.
            select.pop('ignore_processed', None)
            if item_id is not None:
                select['item_ids'] = [str(item_id)]
            data = {'select': select,
                    'concurrency': spec.get('concurrency', 1),
                    # Forced, whatever the config says (see the class docstring).
                    'mode': 'propose'}
            try:
                run, err = BoardRunsManager.create(
                    board, data, origin=kind, trigger={'id': trigger_id})
            except Exception as e:      # a trigger must answer, not 500
                run, err = None, f'internal error: {e}'
        if err:
            FeedManager.emit_trigger_failed(kind, trigger_id, err)
        return run, err


def _push_triggers_to_keeper():
    """Tell the keeper which trigger ids exist now (#728 step 4).

    Called after every create and delete across the three trigger kinds. The
    keeper replaces its whole set from each push, so this is idempotent: a
    rapid sequence of edits sending several pushes is harmless, and a push lost
    to a keeper restart self-heals at the workspace's next boot.

    It matters most on delete. The keeper's "is this id real?" answer is what
    stops a stranger's request waking the pod, so an id that stays behind after
    its trigger is gone is a webhook that still costs money. Hence: push the
    whole set, and push it from the delete path, not only the create path.

    Never raises — a keeper that is down must not turn into a failed save.
    """
    try:
        keeper_push.KeeperPush.push_triggers(
            WebhookManager.WEBHOOKS_DIR,
            CronManager.CRONS_DIR,
            PageWatchManager.PAGE_WATCHES_DIR)
    except Exception as e:
        legacy_log('workspace', f'[keeper-push] could not start a trigger push: {e}', file=sys.stderr)


class WebhookManager:
    """Inbound HTTP webhooks that spawn Claude tasks.

    A webhook config is a JSON file at /home/dev/.claude-triggers/webhooks/<id>.json:

        {
          "id":               "github-pr-review",
          "prompt_template":  "Review the PR titled '{{ payload.pull_request.title }}'",
          "workdir":          "/home/dev/myproject",
          "interpolate_mode": "attach",     // "attach" (default, safe) or "interpolate"
          "hmac_secret":      "<random>",   // optional but recommended
          "signature_header": "X-Hub-Signature-256",  // header name to verify
          "signature_algo":   "sha256",     // sha256 (default) or sha1
          "response_url":     "https://...", // optional — POST task result back here
          "response_secret":  "...",         // optional HMAC for the response POST
          "created_at":       <epoch>
        }

    The receiver endpoint POST /api/webhooks/<id> is unauthenticated by bearer
    token on purpose — it's meant to be called by external services (GitHub,
    Stripe, Slack, etc.). Auth is via HMAC of the raw body against hmac_secret.
    If hmac_secret is omitted, the webhook is open — only do that for testing.
    """

    WEBHOOKS_DIR = '/home/dev/.claude-triggers/webhooks'
    _ID_RE = re.compile(r'^[a-zA-Z0-9_-]{1,64}$')
    _INTERP_RE = re.compile(r'\{\{\s*payload((?:\.[\w]+)*)\s*\}\}')
    PROVIDERS = ('generic', 'github', 'slack', 'stripe')
    # Module-level so the cache survives across requests (each request gets a
    # fresh handler instance). 5-minute window matches Slack/Stripe convention.
    REPLAY_CACHE = _ReplayCache(capacity=1024, ttl_seconds=300)
    # Tolerated clock skew for providers that sign a timestamp (Slack, Stripe).
    # Matches Slack's documented 5-minute drift allowance.
    TIMESTAMP_TOLERANCE = 300

    @staticmethod
    def ensure_dir():
        os.makedirs(WebhookManager.WEBHOOKS_DIR, mode=0o700, exist_ok=True)

    @staticmethod
    def _config_path(webhook_id):
        return os.path.join(WebhookManager.WEBHOOKS_DIR, f'{webhook_id}.json')

    @staticmethod
    def valid_id(webhook_id):
        return bool(webhook_id) and bool(WebhookManager._ID_RE.match(webhook_id))

    @staticmethod
    def list_webhooks():
        WebhookManager.ensure_dir()
        out = []
        try:
            entries = sorted(os.listdir(WebhookManager.WEBHOOKS_DIR))
        except OSError:
            return out
        for name in entries:
            if not name.endswith('.json'):
                continue
            path = os.path.join(WebhookManager.WEBHOOKS_DIR, name)
            try:
                with open(path) as f:
                    cfg = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue
            out.append(WebhookManager._public_view(cfg))
        return out

    @staticmethod
    def get_webhook(webhook_id, include_secrets=False):
        if not WebhookManager.valid_id(webhook_id):
            return None
        try:
            with open(WebhookManager._config_path(webhook_id)) as f:
                cfg = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None
        return cfg if include_secrets else WebhookManager._public_view(cfg)

    @staticmethod
    def _public_view(cfg):
        """Return a copy of the config safe to expose over the dashboard API:
        secret material is replaced with a boolean indicator so the UI can
        show 'configured' without revealing the value."""
        view = dict(cfg)
        for k in ('hmac_secret', 'response_secret'):
            if view.get(k):
                view[k + '_set'] = True
                view.pop(k)
        # Flag a secret-less webhook so the UI can warn: it's unauthenticated
        # and will reject POSTs (fail-closed) unless KC_ALLOW_UNSIGNED_WEBHOOKS
        # is set. See verify_signature / issue #99.
        view['unsigned'] = not cfg.get('hmac_secret')
        return view

    @staticmethod
    def create_or_update(data, existing_id=None):
        """Validate and persist a webhook config. Returns (cfg, error_str)."""
        WebhookManager.ensure_dir()
        webhook_id = existing_id or data.get('id', '')
        if not WebhookManager.valid_id(webhook_id):
            return None, 'invalid id (1-64 chars, [a-zA-Z0-9_-])'
        # What a delivery does (#709 part 2): start a Build (the default, and
        # every config written before this) or start a Board run.
        action, err = TriggerBoardRuns.validate_action(data)
        if err:
            return None, err
        board_run = None
        if action == 'board_run':
            board_run, err = TriggerBoardRuns.validate_board_run(data.get('board_run'))
            if err:
                return None, err
        prompt_template = (data.get('prompt_template') or '').strip()
        if action == 'build' and not prompt_template:
            return None, 'prompt_template is required'
        match, err = TriggerBoardRuns.validate_match(data.get('match'))
        if err:
            return None, err
        item_id_from, err = TriggerBoardRuns.validate_item_id_from(data.get('item_id_from'))
        if err:
            return None, err
        if item_id_from and action != 'board_run':
            return None, 'item_id_from only applies to a Board run webhook'

        mode = data.get('interpolate_mode', 'attach')
        if mode not in ('attach', 'interpolate'):
            return None, "interpolate_mode must be 'attach' or 'interpolate'"

        algo = data.get('signature_algo', 'sha256')
        if algo not in ('sha256', 'sha1'):
            return None, "signature_algo must be 'sha256' or 'sha1'"

        provider = data.get('provider', 'generic')
        if provider not in WebhookManager.PROVIDERS:
            return None, f'provider must be one of {WebhookManager.PROVIDERS}'

        response_url = data.get('response_url')
        if response_url and not ClaudeTaskManager._is_safe_response_url(response_url):
            return None, 'response_url must be http(s)'

        # Default signature_header by provider. Users can override, but the
        # defaults match what each platform documents so most setups are
        # zero-config.
        default_header = {
            'github': 'X-Hub-Signature-256',
            'slack': 'X-Slack-Signature',
            'stripe': 'Stripe-Signature',
            'generic': 'X-Hub-Signature-256',
        }[provider]
        cfg = {
            'id': webhook_id,
            'action': action,
            'prompt_template': prompt_template,
            'workdir': data.get('workdir') or '/home/dev',
            'interpolate_mode': mode,
            'provider': provider,
            'signature_header': data.get('signature_header') or default_header,
            'signature_algo': algo,
            'created_at': time.time(),
        }
        if board_run:
            cfg['board_run'] = board_run
        if match:
            cfg['match'] = match
        if item_id_from:
            cfg['item_id_from'] = item_id_from
        # Optional secret-bearing fields. Auto-mint hmac_secret on create if
        # caller didn't provide one — never want to silently land an open webhook.
        if data.get('hmac_secret'):
            cfg['hmac_secret'] = data['hmac_secret']
        elif not existing_id:
            cfg['hmac_secret'] = secrets.token_urlsafe(32)
        if data.get('response_url'):
            cfg['response_url'] = data['response_url']
        if data.get('response_secret'):
            cfg['response_secret'] = data['response_secret']

        # Preserve created_at on update
        if existing_id:
            prior = WebhookManager.get_webhook(existing_id, include_secrets=True) or {}
            if prior.get('created_at'):
                cfg['created_at'] = prior['created_at']
            # If caller didn't pass hmac_secret on update, keep the prior one.
            if 'hmac_secret' not in cfg and prior.get('hmac_secret'):
                cfg['hmac_secret'] = prior['hmac_secret']

        # A Board-run webhook is never open (#709 part 2). verify_signature
        # already refuses it unsigned even under KC_ALLOW_UNSIGNED_WEBHOOKS;
        # refusing the save as well means the form says so, instead of every
        # delivery 404ing for a reason nobody can see.
        if action == 'board_run' and not cfg.get('hmac_secret'):
            return None, ('a Board run webhook needs an HMAC secret — every '
                          'delivery must be signed')

        path = WebhookManager._config_path(webhook_id)
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(cfg, f, indent=2)
        os.chmod(tmp, 0o600)
        os.rename(tmp, path)
        _push_triggers_to_keeper()
        return cfg, None

    @staticmethod
    def delete(webhook_id):
        if not WebhookManager.valid_id(webhook_id):
            return False
        path = WebhookManager._config_path(webhook_id)
        # The run history goes with the webhook (#91): every read path 404s on a
        # missing config, so keeping it would occupy the PVC forever while being
        # unreachable — and a recreated id would inherit a stranger's entries.
        TriggerRunsManager.delete('webhook', webhook_id)
        try:
            os.remove(path)
            _push_triggers_to_keeper()
            return True
        except FileNotFoundError:
            return False

    @staticmethod
    def _allow_unsigned():
        """Opt-in escape hatch for secret-less ('open') webhooks. Off by
        default so production fails closed; intended only for local/testing."""
        return os.environ.get('KC_ALLOW_UNSIGNED_WEBHOOKS', '').strip().lower() in (
            '1', 'true', 'yes', 'on',
        )

    @staticmethod
    def verify_signature(cfg, raw_body, headers):
        """Provider-aware signature verification.

        ``headers`` accepts either:
          * a dict-like with case-insensitive ``.get(name, default)`` — typically
            ``BaseHTTPRequestHandler.headers``. Required for Slack/Stripe which
            read multiple headers.
          * a plain string, treated as the value of ``cfg['signature_header']``.
            Kept as a backwards-compat path for the original generic-HMAC tests
            and for callers that already extracted the one header they need.

        If the webhook has no ``hmac_secret`` configured it is unauthenticated,
        so this **fails closed** (returns False) — a secret-less webhook would
        let anonymous POSTs spawn an AI assistant with tool access. create()
        auto-mints a secret, so this only bites hand-written / migrated configs
        or a cleared secret. Set KC_ALLOW_UNSIGNED_WEBHOOKS=1 to opt back into
        open mode for local/testing (issue #99).
        """
        secret = cfg.get('hmac_secret')
        if not secret:
            # A webhook that starts a Board run is never open, escape hatch or
            # not (#709 part 2): a public URL that dispatches agents against a
            # customer's tracker must prove who is calling.
            if (WebhookManager._allow_unsigned()
                    and TriggerBoardRuns.action_of(cfg) != 'board_run'):
                return True
            hint = ('a Board run webhook is never open'
                    if TriggerBoardRuns.action_of(cfg) == 'board_run'
                    else 'set one, or KC_ALLOW_UNSIGNED_WEBHOOKS=1 to allow')
            legacy_log('workspace',
                f"[webhook] rejecting unsigned POST to webhook "
                f"'{cfg.get('id', '?')}' — no hmac_secret configured "
                f"({hint})",
                file=sys.stderr,
            )
            return False

        provider = cfg.get('provider', 'generic')

        # Normalize headers into a uniform `get(name, default)`. For the str
        # form (or None for "no header sent"), only the configured
        # signature_header resolves; everything else returns ''.
        if headers is None or isinstance(headers, str):
            target = (cfg.get('signature_header') or '').lower()
            value = headers or ''

            def _get(name, default=''):
                return value if name.lower() == target else default
        else:
            def _get(name, default=''):
                v = headers.get(name, default)
                return v if v is not None else default

        if provider == 'slack':
            return WebhookManager._verify_slack(secret, raw_body, _get)
        if provider == 'stripe':
            return WebhookManager._verify_stripe(secret, raw_body, _get)
        # 'generic' and 'github' use the same shape: hex HMAC, optional
        # algo-prefix, configured header name.
        return WebhookManager._verify_generic(cfg, secret, raw_body, _get)

    @staticmethod
    def _verify_generic(cfg, secret, raw_body, get_header):
        """HMAC of body in the configured header, prefixed 'sha256=' or 'sha1='
        (GitHub style) or bare hex. Constant-time compare."""
        header_name = cfg.get('signature_header', 'X-Hub-Signature-256')
        provided = get_header(header_name, '')
        if not provided:
            return False
        algo = cfg.get('signature_algo', 'sha256')
        hasher = hashlib.sha256 if algo == 'sha256' else hashlib.sha1
        expected = hmac.new(secret.encode('utf-8'), raw_body, hasher).hexdigest()
        provided = provided.strip()
        if '=' in provided:
            _, _, provided = provided.partition('=')
        try:
            return hmac.compare_digest(expected, provided.strip())
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _verify_slack(secret, raw_body, get_header):
        """Slack signs ``v0:<ts>:<body>`` with HMAC-SHA256, hex result in
        ``X-Slack-Signature`` as ``v0=<hex>``. Timestamp is in
        ``X-Slack-Request-Timestamp`` and must be within ±5 minutes to thwart
        offline replay of captured requests."""
        sig = (get_header('X-Slack-Signature', '') or '').strip()
        ts = (get_header('X-Slack-Request-Timestamp', '') or '').strip()
        if not sig.startswith('v0=') or not ts:
            return False
        try:
            ts_int = int(ts)
        except ValueError:
            return False
        if abs(time.time() - ts_int) > WebhookManager.TIMESTAMP_TOLERANCE:
            return False
        base = f'v0:{ts}:'.encode('utf-8') + raw_body
        expected = 'v0=' + hmac.new(secret.encode('utf-8'), base, hashlib.sha256).hexdigest()
        try:
            return hmac.compare_digest(expected, sig)
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _verify_stripe(secret, raw_body, get_header):
        """Stripe signs ``<ts>.<body>`` with HMAC-SHA256. The header
        ``Stripe-Signature`` is a comma-separated list of ``k=v`` pairs:
        ``t=<unix>,v1=<hex>,v0=<hex>``. We accept any v1 that matches; if a
        request has multiple v1 entries (during a secret rotation window),
        Stripe sends both and the receiver should accept either."""
        header = get_header('Stripe-Signature', '') or ''
        if not header:
            return False
        pairs = {}
        v1s = []
        for part in header.split(','):
            if '=' not in part:
                continue
            k, _, v = part.partition('=')
            k, v = k.strip(), v.strip()
            if k == 'v1':
                v1s.append(v)
            else:
                pairs[k] = v
        ts = pairs.get('t')
        if not ts or not v1s:
            return False
        try:
            ts_int = int(ts)
        except ValueError:
            return False
        if abs(time.time() - ts_int) > WebhookManager.TIMESTAMP_TOLERANCE:
            return False
        base = f'{ts}.'.encode('utf-8') + raw_body
        expected = hmac.new(secret.encode('utf-8'), base, hashlib.sha256).hexdigest()
        return any(
            hmac.compare_digest(expected, v) for v in v1s
        )

    @staticmethod
    def render_prompt(cfg, payload):
        """Apply the prompt template to the inbound payload.

        Two modes, chosen by the config:
          * 'attach' (default): prompt = template + fenced JSON of payload.
            No interpolation, so payload contents can't rewrite the template's
            instruction line — they appear as data in a code fence. It is
            still text the model reads, though: a fence is a convention, not a
            boundary, and words inside a payload (a PR title, an issue body)
            can still steer the agent. A signed webhook's task launches with
            skip-permissions (#769), and the HMAC proves who sent the call,
            not that what it carries is safe.
          * 'interpolate': substitute {{ payload.x.y }} references with the
            matching JSON value. Caller-controlled values land verbatim in the
            instruction line — only use when the payload source is trusted.
        """
        template = cfg.get('prompt_template', '')
        mode = cfg.get('interpolate_mode', 'attach')
        if mode == 'interpolate':
            return WebhookManager._INTERP_RE.sub(
                lambda m: WebhookManager._lookup(payload, m.group(1)),
                template,
            )
        # attach mode
        try:
            pretty = json.dumps(payload, indent=2, default=str)
        except (TypeError, ValueError):
            pretty = repr(payload)
        return f'{template}\n\nWebhook payload:\n```json\n{pretty}\n```'

    @staticmethod
    def _lookup(payload, dotted):
        """Resolve a '.a.b.c' path against payload (dict-only). Returns '' if
        any segment is missing or the payload isn't traversable. Stringifies
        non-string leaves so the substitution always produces a string."""
        cur = payload
        # dotted is e.g. ".pull_request.title" — leading dot, may be empty
        parts = [p for p in dotted.split('.') if p]
        for p in parts:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                return ''
        if cur is None:
            return ''
        if isinstance(cur, (str, int, float, bool)):
            return str(cur)
        try:
            return json.dumps(cur, default=str)
        except (TypeError, ValueError):
            return ''

