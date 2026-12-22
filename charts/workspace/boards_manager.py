"""BoardCredentialsManager, BoardsManager, BoardStrategiesManager, and
BoardMetricsManager: the Board Processor registry, credentials, strategies, and
metrics managers, moved out of server.py.

Cut out unchanged. server.py re-exports them, so `server.BoardsManager` (etc.)
and `handlers.server.BoardsManager` are these same classes.
"""
import base64
import json
import os
import re
import time

import safe_http


#: What server.py hands over in bind().
_FROM_SERVER = ('ALLOW_INTERNAL_HOOKS', 'BoardReviewManager',
                'BoardRunsManager', 'GitHubManager', 'ProviderKeysManager',
                'boards')

ALLOW_INTERNAL_HOOKS = False
BoardReviewManager = BoardRunsManager = GitHubManager = None
ProviderKeysManager = boards = None


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


class BoardCredentialsManager:
    """Board credentials — a store that is deliberately NOT the provider-keys
    store (#588 Phase 4).

    `ProviderKeysManager` exists to inject its keys into **every CLI
    subprocess's env at spawn** (`hypervisor_session._provider_key_overlay`).
    That is exactly right for a model API key the agent must be able to use, and
    exactly wrong for a board credential: the Board Processor's whole discipline
    is that an agent NAMES a credential and never sees its value. Widening
    `ProviderKeysManager.ALLOWED` to admit `JIRA_API_TOKEN` would hand a Jira
    token to every agent process on the workspace — SECURITY.md makes the same
    argument for the GitHub App key.

    So: a separate file, read by exactly one caller
    (`BoardsManager._credential_for`), and part of no env overlay anywhere.

    Two storage formats, because Jira Cloud needs the second:

      token   the secret is the credential (bearer, or a header template)
      basic   HTTP Basic — the caller stores `username` + the RAW secret and
              this class composes base64(username:secret) at read time. Asking
              a user to paste a pre-encoded blob is a known footgun: it is
              unverifiable by eye, and a stray newline from a terminal
              `base64` invocation produces a credential that fails only at
              request time.

    Model: GatewayCredentialsManager (one JSON on the PVC, atomic 0600 write,
    `get_raw` as the only secret-returning getter, last-4 hint in the public
    view).
    """

    HOME_ROOT = '/home/dev'          # test seam, as BoardsManager.HOME_ROOT
    NAME_RE = re.compile(r'^[A-Z][A-Z0-9_]{2,63}$')
    FORMATS = ('token', 'basic')

    @classmethod
    def creds_file(cls):
        # Lives beside the other credential stores, NOT in .claude-boards/ —
        # BoardsManager.list_boards() treats every *.json in that directory as
        # a connector, so a credentials file there would surface in the UI as a
        # board named "credentials".
        return os.path.join(cls.HOME_ROOT, '.claude-tasks',
                            'board-credentials.json')

    @classmethod
    def _read(cls):
        try:
            with open(cls.creds_file()) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    @classmethod
    def _write(cls, data):
        path = cls.creds_file()
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    @classmethod
    def valid_name(cls, name):
        return bool(name) and bool(cls.NAME_RE.match(name))

    @classmethod
    def set(cls, name, secret, *, fmt='token', username=''):
        """Persist one credential. Returns `(ok, error)`.

        A blank `secret` on an EXISTING entry keeps the stored one, so the UI
        can correct a username without the user re-typing a token it never
        showed them (GatewayCredentialsManager.set does the same).
        """
        name = (name or '').strip()
        if not cls.valid_name(name):
            return False, ('name must be 3-64 chars of A-Z, 0-9 or _ and start '
                           'with a letter (e.g. JIRA_API_TOKEN)')
        fmt = (fmt or 'token').strip().lower()
        if fmt not in cls.FORMATS:
            return False, f'format must be one of {", ".join(cls.FORMATS)}'
        secret = (secret or '').strip() if isinstance(secret, str) else ''
        username = (username or '').strip() if isinstance(username, str) else ''

        data = cls._read()
        prev = data.get(name) if isinstance(data.get(name), dict) else {}
        if not secret:
            secret = prev.get('secret') or ''
            if not secret:
                return False, 'secret is required'
        if fmt == 'basic' and not username:
            # Composing base64(":token") would authenticate as nobody and fail
            # with a 401 that reads like a bad token. Refuse at save time.
            return False, 'username is required for format="basic" (Jira: your account email)'

        now = time.time()
        data[name] = {
            'format': fmt,
            'username': username,
            'secret': secret,
            'created_at': prev.get('created_at', now),
            'updated_at': now,
        }
        cls._write(data)
        return True, None

    @classmethod
    def get_raw(cls, name):
        """The credential VALUE, ready for the engine's auth header. Returns
        `(value, error)`.

        The ONLY getter that returns a secret. Called by
        `BoardsManager._credential_for` and by nothing else — in particular it
        is not reachable from any env overlay, any route that renders, or any
        MCP tool.
        """
        entry = cls._read().get(name)
        if not isinstance(entry, dict) or not entry.get('secret'):
            return '', (f'no stored board credential named {name} — add it '
                        f'under Boards → Credentials before using this board')
        secret = entry['secret']
        if entry.get('format') == 'basic':
            pair = f'{entry.get("username", "")}:{secret}'.encode()
            return base64.b64encode(pair).decode('ascii'), None
        return secret, None

    @classmethod
    def delete(cls, name):
        data = cls._read()
        if name not in data:
            return False
        del data[name]
        cls._write(data)
        return True

    @classmethod
    def public_view(cls):
        """Every stored credential WITHOUT its value. `hint` is the last 4
        characters, which is enough to tell two tokens apart and not enough to
        use one."""
        out = []
        for name, entry in sorted(cls._read().items()):
            if not isinstance(entry, dict):
                continue
            secret = entry.get('secret') or ''
            out.append({
                'name': name,
                'format': entry.get('format', 'token'),
                'username': entry.get('username', ''),
                'hint': (f'…{secret[-4:]}' if len(secret) >= 4 else ''),
                'created_at': entry.get('created_at', 0),
                'updated_at': entry.get('updated_at', 0),
            })
        return out


class BoardsManager:
    """External-board connectors — the impure half of the Board Processor.

    Storage is one JSON file per connector at
    /home/dev/.claude-boards/<id>.json, matching the trigger pattern
    (WebhookManager.WEBHOOKS_DIR). The `boards` package owns everything pure:
    schema validation, and the deterministic fetch/map/paginate/act engine.
    This class owns everything that touches the pod — the PVC, the credential
    stores, the SSRF policy and the event bus.

    Two rules this class exists to enforce:

    1. **A connector never contains a secret.** It names one
       (`credential_ref`), and `_credential_for` resolves the name at request
       time. The value is passed to the engine and returned to no one. This is
       the same discipline as mcp_dashboard reading its own API token off disk
       so the agent only ever names a tool (#558's sidecar reasoning applied to
       board credentials).
    2. **Every outbound URL goes through the SSRF guard.** `http_for` returns a
       callable bound to safe_http.fetch, and the engine routes the list
       request, every pagination `next` and every action step through that one
       callable — so there is no path that reaches the network unguarded.
    """

    HOME_ROOT = '/home/dev'          # test seam, per ProjectsManager.HOME_ROOT
    _ID_RE = re.compile(r'^[a-zA-Z0-9_-]{1,64}$')
    # A single run should not be able to hammer a vendor while we are still
    # only reading; the connector's own limits govern writes.
    TEST_FETCH_MAX_PAGES = 3

    @classmethod
    def boards_dir(cls):
        return os.path.join(cls.HOME_ROOT, '.claude-boards')

    @classmethod
    def ensure_dir(cls):
        os.makedirs(cls.boards_dir(), mode=0o700, exist_ok=True)

    @classmethod
    def valid_id(cls, board_id):
        return bool(board_id) and bool(cls._ID_RE.match(board_id))

    @classmethod
    def _path(cls, board_id):
        return os.path.join(cls.boards_dir(), f'{board_id}.json')

    @classmethod
    def _write(cls, cfg):
        cls.ensure_dir()
        path = cls._path(cfg['id'])
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(cfg, f, indent=2)
        os.chmod(tmp, 0o600)
        # os.replace is atomic on POSIX and Windows alike (os.rename raises on
        # Windows when the target exists), so re-saving a board never fails.
        os.replace(tmp, path)

    @classmethod
    def get(cls, board_id):
        """The stored connector, or None. Contains no secret by construction."""
        if not cls.valid_id(board_id):
            return None
        try:
            with open(cls._path(board_id)) as f:
                cfg = json.load(f)
            return cfg if isinstance(cfg, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    @classmethod
    def list_boards(cls):
        out = []
        try:
            names = sorted(os.listdir(cls.boards_dir()))
        except OSError:
            return out
        for name in names:
            if not name.endswith('.json'):
                continue
            cfg = cls.get(name[:-len('.json')])
            if cfg:
                out.append(boards.schema.public_view(cfg))
        return out

    @classmethod
    def standing(cls, board_id):
        """What this board is doing right now — see `boards.state` (#712).

        LOCAL reads only (run records and staged records on the PVC), so the
        phone may poll it as often as it polls anything else. The dashboard
        folds in its own item count on top; that one costs a vendor fetch and
        stays client-side.
        """
        cfg = cls.get(board_id)
        if cfg is None:
            return None
        runs = BoardRunsManager.list_runs(board_id)
        open_records = BoardReviewManager.list_records(board_id, open_only=True)
        breakdown = {}
        for rec in open_records:
            key = rec.get('disposition') or 'unreported'
            breakdown[key] = breakdown.get(key, 0) + 1
        out = boards.state.standing(
            board=boards.schema.public_view(cfg),
            runs=runs,
            awaiting=len(open_records),
            awaiting_breakdown=breakdown,
        )
        out['board_id'] = board_id
        out['display_name'] = cfg.get('display_name') or board_id
        return out

    @classmethod
    def create_or_update(cls, data, existing_id=None):
        """Validate and persist. Returns `(cfg, error)` — never raises — in the
        same shape as WebhookManager.create_or_update, so route handlers map it
        to a status code the same way."""
        if not isinstance(data, dict):
            return None, 'body must be a JSON object'
        board_id = (existing_id or data.get('id') or '').strip()
        if not cls.valid_id(board_id):
            return None, 'id must be 1-64 chars of letters, digits, _ or -'
        if board_id in boards.schema.RESERVED_BOARD_IDS:
            return None, (f'{board_id!r} is reserved — /api/boards/{board_id} '
                          f'is a route, so a board with that id would be '
                          f'unreachable')

        cleaned, errors = boards.schema.validate_connector(data)
        if errors:
            return None, '; '.join(errors[:8])

        # A connector's base_url is checked at SAVE time so an unusable board is
        # rejected before it is stored. This is a pre-check only: DNS can change
        # between save and use, so the authoritative check still happens on
        # every request inside safe_http.open_pinned.
        allow_internal = cleaned.get('allow_internal') or ALLOW_INTERNAL_HOOKS
        if not safe_http.is_safe_url(cleaned['base_url'],
                                     allow_internal=allow_internal):
            return None, (
                f'base_url {cleaned["base_url"]!r} is unreachable or resolves to '
                f'a non-public address. Set allow_internal on this board to '
                f'target a self-hosted instance on a private network.')

        ref = cleaned.get('credential_ref') or ''
        if ref:
            _value, cred_err = cls._credential_for(ref)
            if cred_err:
                return None, cred_err

        existing = cls.get(board_id)
        now = time.time()
        cleaned['id'] = board_id
        cleaned['created_at'] = (existing or {}).get('created_at', now)
        cleaned['updated_at'] = now
        cls._write(cleaned)
        return cleaned, None

    @classmethod
    def delete(cls, board_id):
        if not cls.valid_id(board_id):
            return False
        try:
            os.remove(cls._path(board_id))
            return True
        except OSError:
            return False

    # ── credentials ────────────────────────────────────────────────────────

    @classmethod
    def _credential_for(cls, ref):
        """Resolve a credential REFERENCE to its value. Returns
        `(value, error)`.

        The ONLY place a board secret is read. Callers pass the value straight
        to the engine, which puts it in an outbound Authorization header and
        nowhere else — it is never logged, never stored on the connector, and
        never returned to a client.
        """
        ref = (ref or '').strip()
        if not ref:
            return '', None
        if ref == boards.schema.CRED_WORKSPACE_GITHUB:
            # Shared mode-aware lookup (#1069): follows the workspace's active
            # GitHub login mode (managed App token OR personal `gh auth token`)
            # so GitHub Issues boards and PR publishing always use the same account.
            from publish_github import resolve_workspace_github_auth
            _mode, token, err = resolve_workspace_github_auth(
                mode_file=GitHubManager.AUTH_MODE_FILE,
                token_file=GitHubManager.TOKEN_FILE,
                home=os.path.expanduser('~'),
            )
            return (token, None) if not err else ('', err)
        m = re.match(r'^@board-creds/([A-Z][A-Z0-9_]{2,63})$', ref)
        if m:
            # The preferred form. BoardCredentialsManager is read here and
            # nowhere else, and is part of no env overlay — so the value never
            # reaches an agent process.
            return BoardCredentialsManager.get_raw(m.group(1))
        m = re.match(r'^@provider-keys/([A-Z][A-Z0-9_]{2,63})$', ref)
        if m:
            # LEGACY. Kept working for connectors authored before the board
            # credential store existed, but note what it means: provider keys
            # are injected into every CLI subprocess's env at spawn, so a board
            # credential stored here IS visible to every agent. Prefer
            # @board-creds/NAME. Also note ProviderKeysManager.ALLOWED is a
            # closed list of MODEL provider keys, so in practice only those
            # names ever resolve through this branch.
            name = m.group(1)
            value = ProviderKeysManager.env_overlay().get(name, '')
            if not value:
                return '', (f'no stored credential named {name} — add it as '
                            f'@board-creds/{name} under Boards → Credentials '
                            f'(provider keys only hold model API keys)')
            return value, None
        return '', f'unknown credential reference {ref!r}'

    @classmethod
    def credential_status(cls, cfg):
        """Whether this board's credential currently resolves, WITHOUT
        revealing it. Drives the UI's "needs a key" state."""
        ref = (cfg or {}).get('credential_ref') or ''
        if not ref:
            return {'ref': '', 'set': True, 'detail': 'no credential required'}
        _value, err = cls._credential_for(ref)
        return {'ref': ref, 'set': not err, 'detail': err or 'resolved'}

    # ── outbound ───────────────────────────────────────────────────────────

    @classmethod
    def http_for(cls, cfg):
        """The guarded HTTP callable the engine will use for EVERY request.

        Binding it here rather than letting the engine import safe_http keeps
        the engine pure and, more importantly, makes it impossible for a future
        code path in the engine to reach the network by another route: it has
        no network access except the callable it is handed.
        """
        allow_internal = bool(cfg.get('allow_internal')) or ALLOW_INTERNAL_HOOKS

        def _http(url, *, method='GET', headers=None, body=None, timeout=30):
            return safe_http.fetch(url, method=method, headers=headers,
                                   body=body, timeout=timeout,
                                   allow_internal=allow_internal)
        return _http

    @classmethod
    def fetch(cls, cfg, *, max_pages=None):
        """Run the connector's list request. Returns `(result, error)`."""
        credential, err = cls._credential_for(cfg.get('credential_ref'))
        if err:
            return None, err
        try:
            result = boards.engine.fetch_items(
                cfg, cls.http_for(cfg), credential=credential,
                max_pages=max_pages)
        except safe_http.SSRFError as e:
            return None, f'refused for safety: {e}'
        except boards.engine.BoardError as e:
            return None, str(e)
        return result, None

    @classmethod
    def run_action(cls, cfg, item, action_name, params, limiter=None):
        """Execute one allow-listed action against one item.

        Returns `(result, error)`. The limiter is threaded in so a run can
        share one budget across every item it touches — the per-item write cap
        is meaningless if each item gets a fresh counter.
        """
        credential, err = cls._credential_for(cfg.get('credential_ref'))
        if err:
            return None, err
        if action_name not in boards.schema.action_names(cfg):
            return None, (
                f'action {action_name!r} is not declared by this connector '
                f'(allowed: {", ".join(boards.schema.action_names(cfg)) or "none"})')
        if limiter is not None:
            try:
                limiter.check(cfg['id'], item.get('id'), action_name,
                              boards.engine.write_cost(cfg, action_name))
            except boards.limits.LimitExceeded as e:
                return None, f'rate limited ({e.tier}): {e.detail}'
        try:
            result = boards.engine.run_action(
                cfg, item, action_name, params, cls.http_for(cfg),
                credential=credential, board_id=cfg['id'])
        except safe_http.SSRFError as e:
            return None, f'refused for safety: {e}'
        except boards.engine.BoardError as e:
            return None, str(e)
        return result, None

    # ── durable write budgets ──────────────────────────────────────────────

    @classmethod
    def _writes_record(cls, board_id):
        return boards.store.JsonRecord(
            os.path.join(cls.boards_dir(), 'writes', f'{board_id}.json'))

    @classmethod
    def limiter_for(cls, cfg):
        """A limiter whose per-item write budget SURVIVES a restart.

        Without this the budget is per-process, and the failure is quiet: a pod
        restart mid-run resets every ticket's counter to zero, so a board whose
        connector declares "at most 3 writes per ticket" can spend six. The
        window keeps the log from growing without bound — entries outside it
        are pruned on every read.
        """
        board_id = cfg.get('id') or ''
        limits = cfg.get('limits') or {}
        if not board_id or limits.get('per_item_writes') is None:
            # Nothing to persist: the per-item budget is the only tier whose
            # exhaustion is not transient, and the sliding-window tiers are
            # meaningless to replay across a restart anyway.
            return boards.limits.BoardLimiter(limits)

        record = cls._writes_record(board_id)
        window = float(limits.get('per_item_writes_window_seconds')
                       or boards.limits.DEFAULT_PER_ITEM_WINDOW)

        def _on_write(key, stamp, cost):
            cutoff = time.time() - window

            def mutate(data):
                entries = [e for e in (data.get(key) or [])
                           if isinstance(e, list) and len(e) == 2
                           and float(e[0]) > cutoff]
                entries.append([stamp, cost])
                data[key] = entries
                # Prune other items too — a board with many one-off items would
                # otherwise accumulate a key per item forever.
                for other in list(data):
                    if other == key:
                        continue
                    kept = [e for e in (data.get(other) or [])
                            if isinstance(e, list) and len(e) == 2
                            and float(e[0]) > cutoff]
                    if kept:
                        data[other] = kept
                    else:
                        del data[other]
                return True

            try:
                record.update(mutate)
            except OSError:
                # A budget we could not persist is still enforced in-process for
                # the rest of this run; losing durability must not lose the write
                # that was already sent.
                pass

        return boards.limits.BoardLimiter(
            limits, write_log=record.read(), on_write=_on_write)


class BoardStrategiesManager:
    """Named selections, per board (#588 Phase 7).

    The engine already does the work: `boards.runs.validate_select` accepts
    status / priority / tags / unassigned / updated_since / query and orders by
    updated_at, priority or key. What was missing is that none of it was
    reachable — the run form sent `{limit, order}` and nothing else — and that
    there was no way to keep a selection you had got right.

    A strategy is therefore just a NAMED, validated `select`. It is stored
    already-cleaned, so a strategy can never be a selection the run route would
    reject, and `preview` runs the same `select_items` a real run runs rather
    than a second implementation that could disagree with it.
    """

    MAX_PER_BOARD = 24
    _NAME_RE = re.compile(r'^[a-z0-9][a-z0-9 _-]{0,47}$', re.I)

    #: Seeded on first read. These are the three the issue names — oldest
    #: first, by priority, by tag — expressed in the vocabulary the validator
    #: already speaks. They are ordinary strategies: editable and deletable.
    BUILTINS = {
        'Oldest first': {'order': 'updated_at asc', 'limit': 20},
        'Urgent only': {'priority': ['URGENT', 'HIGH'], 'order': 'priority',
                        'limit': 20},
        'Unassigned': {'unassigned': True, 'order': 'updated_at asc',
                       'limit': 20},
    }

    @classmethod
    def _record(cls, board_id):
        return boards.store.JsonRecord(
            os.path.join(BoardsManager.boards_dir(), 'strategies',
                         f'{board_id}.json'))

    @classmethod
    def list_for(cls, board_id):
        """`{name: select}`. Seeds the built-ins the first time a board is
        asked, so an empty Strategies tab never greets a new board."""
        stored = cls._record(board_id).read()
        if not isinstance(stored, dict) or not stored:
            return {name: dict(sel) for name, sel in cls.BUILTINS.items()}
        return stored

    @classmethod
    def save(cls, board_id, name, select):
        """`(strategies, error)`. The select is validated and STORED CLEANED."""
        name = (name or '').strip()
        if not cls._NAME_RE.match(name):
            return None, ('a strategy name must be 1-48 characters of letters, '
                          'numbers, spaces, dashes or underscores')
        cleaned, errors = boards.runs.validate_select(select)
        if errors:
            return None, '; '.join(errors[:8])
        # `ignore_processed` belongs to the send-back round trip alone. A saved
        # strategy carrying it would re-work every item the board has ever
        # finished, every time it ran — the exact failure processed markers
        # exist to prevent.
        cleaned.pop('ignore_processed', None)

        outcome = {}

        def mutate(stored):
            if not isinstance(stored, dict):
                stored.clear()
            if name not in stored and len(stored) >= cls.MAX_PER_BOARD:
                outcome['error'] = (f'a board may keep at most '
                                    f'{cls.MAX_PER_BOARD} strategies')
                return False
            stored[name] = cleaned

        current = cls.list_for(board_id)
        if not cls._record(board_id).exists():
            cls._record(board_id).write(current)
        stored, wrote = cls._record(board_id).update(mutate)
        if 'error' in outcome:
            return None, outcome['error']
        if not wrote:
            return None, 'the strategy was not saved'
        return stored, None

    @classmethod
    def delete(cls, board_id, name):
        removed = {}

        def mutate(stored):
            if name not in (stored or {}):
                return False
            removed['gone'] = stored.pop(name)

        if not cls._record(board_id).exists():
            cls._record(board_id).write(cls.list_for(board_id))
        stored, wrote = cls._record(board_id).update(mutate)
        return (stored if wrote else None), bool(wrote)

    @classmethod
    def preview(cls, cfg, select):
        """What a run with this selection WOULD work. `(preview, error)`.

        Worth its own endpoint because the alternative is finding out by
        spending twenty agents. It deliberately reuses `select_items` and the
        real processed log, so "would select 7, skipping 12 already processed"
        is the same arithmetic the run itself performs — a second
        implementation here could disagree with the run and would eventually
        be believed over it.
        """
        cleaned, errors = boards.runs.validate_select(select)
        if errors:
            return None, '; '.join(errors[:8])
        result, err = BoardsManager.fetch(cfg)
        if err:
            return None, err
        if result.get('error'):
            return None, (f'the board could not be listed: {result["error"]}')

        processed = BoardRunsManager._processed(cfg['id'])
        leases = BoardRunsManager._leases(cfg['id'])

        def seen(item):
            return processed.seen(
                item.get('id'), boards.engine.content_hash(item)) is not None

        # Counted over the WHOLE matched set, not the limited one. A real run
        # stops scanning the moment it has `limit` items, so its own counts are
        # truncated — reusing them here would report "skipping 3 already
        # processed" for a board with 300, which is worse than not saying it.
        unlimited = dict(cleaned, limit=boards.runs.MAX_SELECT_LIMIT)
        matched, skipped = boards.runs.select_items(
            result['items'], unlimited, is_processed=seen)
        chosen = matched[:cleaned.get('limit', 20)]
        # An item another run already holds cannot be claimed, so counting it
        # as selectable would overstate what this run would actually do.
        held = sum(1 for i in chosen if leases.owner(str(i.get('id'))))
        return {
            'select': cleaned,
            'matched': len(matched) + len(skipped),
            'would_work': len(chosen),
            'skipped_already_processed': len(skipped),
            'held_by_another_run': held,
            'listing_complete': result['complete'],
            'truncation_reason': result['truncation_reason'],
            'sample': [{'id': str(i.get('id')), 'key': i.get('key'),
                        'title': (i.get('title') or '')[:120],
                        'status': (i.get('status') or {}).get('normalized'),
                        'priority': (i.get('priority') or {}).get('normalized')}
                       for i in chosen[:10]],
        }, None


class BoardMetricsManager:
    """Approval rate and disposition distribution, per board (#588 Phase 7).

    Read from the decision LEDGER, not the review queue, because the queue
    overwrites: `BoardReviewManager._ensure` replaces a decided record when the
    item is staged again, which the re-scoping round trip makes routine.

    The number the issue actually asks for is approval rate — *"100% suggests a
    candidate for autonomous mode, 40% suggests a prompt problem"* — plus the
    disposition distribution, watched for **inflation**: an agent drifting
    toward `needs_rescoping` because it is the easy answer.
    """

    #: Human decisions. `reported` entries are excluded — an item that settled
    #: with nothing staged had no human involved, and counting it as an
    #: approval would inflate the rate with work nobody reviewed.
    DECISION_STATES = ('approved', 'partial', 'rejected', 'sent_back')
    APPROVING_STATES = ('approved', 'partial')

    @classmethod
    def for_board(cls, board_id):
        entries = BoardReviewManager.ledger(board_id).read()
        dispositions, decisions = {}, {}
        edited = 0
        for e in entries:
            state = e.get('state')
            if state == 'reported':
                key = e.get('disposition') or 'unreported'
                dispositions[key] = dispositions.get(key, 0) + 1
                continue
            if state in cls.DECISION_STATES:
                decisions[state] = decisions.get(state, 0) + 1
                if e.get('edited'):
                    edited += 1

        decided = sum(decisions.values())
        approved = sum(decisions.get(s, 0) for s in cls.APPROVING_STATES)
        factory = boards.factory.aggregate_factory_metrics(
            entries, runs=BoardRunsManager.list_runs(board_id))
        return {
            'board_id': board_id,
            'dispositions': dispositions,
            'decisions': decisions,
            'decided': decided,
            'approved': approved,
            # None, not 0. A board nobody has reviewed and a board where
            # everything was rejected are different facts, and a zero here
            # would render them identically — as a red 0%.
            'approval_rate': (approved / decided) if decided else None,
            'edited_before_approval': edited,
            'open': len(BoardReviewManager.list_records(board_id,
                                                        open_only=True)),
            **factory,
        }

    @classmethod
    def board_ids(cls):
        """Boards that have a ledger OR a connector. A board with decisions but
        a since-deleted connector still has a history worth counting."""
        ids = set()
        try:
            ids.update(b['id'] for b in BoardsManager.list_boards())
        except Exception:
            pass
        try:
            for name in os.listdir(os.path.join(BoardsManager.boards_dir(),
                                                'decisions')):
                if name.endswith('.jsonl'):
                    ids.add(name[:-len('.jsonl')])
        except OSError:
            pass
        return sorted(ids)

