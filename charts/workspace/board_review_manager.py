"""BoardReviewManager: the Board Processor review queue, staging, and approval
manager, moved out of server.py.

Cut out unchanged. server.py re-exports it, so `server.BoardReviewManager` and
`handlers.server.BoardReviewManager` are this same class.
"""
from observability_logging import legacy_log
import hashlib
import os
import sys
import time

from task_manager import ClaudeTaskManager


#: What server.py hands over in bind().
_FROM_SERVER = ('BoardRunsManager', 'BoardsManager', 'EventBroker',
                'FeedManager', '_TASK_OUTCOME_AVAILABLE',
                '_TOOL_TRACE_AVAILABLE', 'boards', 'to', 'tt')

BoardRunsManager = BoardsManager = EventBroker = FeedManager = None
boards = to = tt = None
_TASK_OUTCOME_AVAILABLE = _TOOL_TRACE_AVAILABLE = False
_server = None


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    global _server
    _server = module
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


class BoardReviewManager:
    """Staged actions and dispositions (#588 Phase 5).

    A run in `propose` mode does not write to the board. Its agents stage what
    they want to write, and a human approves it. The enforcement point is
    deliberately NOT the agent: `staging_run_for` asks whether the item is
    currently leased by a propose-mode run, and the lease is server state an
    agent cannot reach. An agent that "forgets" to stage still stages.

    Approving performs the writes OUTSIDE the record lock, in three phases —
    claim, write, record. Holding a file lock across several outbound HTTP
    calls would block every other reviewer on the board for as long as the
    vendor takes to answer, and a lock held that long is a lock that gets
    dropped by a restart mid-write.
    """

    @classmethod
    def staged_dir(cls, board_id):
        return os.path.join(BoardsManager.boards_dir(), 'staged', board_id)

    @classmethod
    def _book(cls, board_id):
        def record_for(item_id):
            # Item ids come from the vendor and can contain anything — GraphQL
            # global ids carry slashes. Hash rather than sanitize: a sanitizer
            # can collide two different ids onto one file, which would let an
            # approval on one ticket fire the staged write of another.
            safe = hashlib.sha256(str(item_id).encode('utf-8')).hexdigest()[:32]
            return boards.store.JsonRecord(
                os.path.join(cls.staged_dir(board_id), f'{safe}.json'))
        return boards.review.StagedBook(record_for)

    # ── the decision ledger (#588 Phase 7) ─────────────────────────────────

    @classmethod
    def ledger(cls, board_id):
        """Append-only decision history for ONE board.

        The staged book cannot answer "what is our approval rate": `_ensure`
        replaces a decided record when the item is staged again, and the
        re-scoping round trip makes that the normal case rather than the
        exception. So every decision is also appended here, where nothing is
        rewritten, and the metrics read this instead of the queue.
        """
        return boards.store.JsonlLog(
            os.path.join(BoardsManager.boards_dir(), 'decisions',
                         f'{board_id}.jsonl'))

    @classmethod
    def _log_decision(cls, board_id, record, *, state, ok=None):
        """One ledger line. Counters only — no reason, no proposed text.

        Never raises: a ledger append happens AFTER the decision is already
        consumed and the writes already fired, so failing here could only turn
        a completed approval into an error the caller would reasonably retry.
        """
        actions = record.get('actions') or []
        try:
            cls.ledger(board_id).append({
                't': int(time.time()),
                'item_id': str(record.get('item_id') or ''),
                'disposition': record.get('disposition') or '',
                'state': state,
                'actions': len(actions),
                'edited': any(a.get('edited') for a in actions),
                'ok': ok,
                'run_id': record.get('run_id') or '',
            })
        except Exception as e:
            legacy_log('workspace', f'[board-review] ledger append failed: {e}', file=sys.stderr)

    @classmethod
    def log_factory_event(cls, board_id, item_id, *, state, run_id='', extra=None):
        boards.factory_ops.log_factory_event(
            _server, board_id, item_id, state=state, run_id=run_id, extra=extra)

    @classmethod
    def attach_verification(cls, board_id, item_id, verification, **kw):
        return boards.factory_ops.attach_verification(
            _server, board_id, item_id, verification, **kw)

    @classmethod
    def attach_pr(cls, board_id, item_id, pr_info, **kw):
        return boards.factory_ops.attach_pr(
            _server, board_id, item_id, pr_info, **kw)

    # ── who is allowed to write directly ───────────────────────────────────

    @classmethod
    def staging_run_for(cls, board_id, item_id):
        """The live propose-mode run holding this item, or None.

        This is the whole enforcement of "propose mode does not write". It
        reads the LEASE, not anything the caller sent, so naming a different
        mode in a request body changes nothing.
        """
        run = BoardRunsManager.run_holding(board_id, item_id)
        return run if run and run.get('mode') == 'propose' else None

    # ── reading ────────────────────────────────────────────────────────────

    @classmethod
    def get(cls, board_id, item_id):
        return cls._book(board_id).get(item_id)

    @classmethod
    def list_records(cls, board_id, *, open_only=False):
        out, runs = [], {}
        try:
            names = sorted(os.listdir(cls.staged_dir(board_id)))
        except OSError:
            return out
        for name in names:
            if not name.endswith('.json'):
                continue
            rec = boards.store.JsonRecord(
                os.path.join(cls.staged_dir(board_id), name)).read()
            if not rec.get('item_id'):
                continue
            if open_only and rec.get('state') not in boards.review.OPEN_STATES:
                continue
            view = boards.review.public_view(rec)
            # What the run still owes before the card can be decided (#1058).
            view['delivery'] = boards.factory_ops.delivery_stage(
                _server, rec, runs=runs)
            out.append(view)
        return out

    @classmethod
    def open_count(cls):
        """Items awaiting a human across every board — the badge number."""
        total = 0
        try:
            board_ids = os.listdir(
                os.path.join(BoardsManager.boards_dir(), 'staged'))
        except OSError:
            return 0
        for board_id in board_ids:
            total += len(cls.list_records(board_id, open_only=True))
        return total

    # Boards whose open count failed on the last read, so it is logged once.
    _unreadable_counts = set()

    @classmethod
    def open_count_for(cls, board_id):
        """Items awaiting a human on one board, or None when that cannot be read.

        None and not 0: the Factory page shows this beside the source, and
        "unknown" must never read as "nothing is waiting". One unreadable
        board does not cost the list the others are in.
        """
        try:
            count = len(cls.list_records(board_id, open_only=True))
        except Exception as e:
            # The list is read often: one line per failure, not one per read.
            if board_id not in cls._unreadable_counts:
                cls._unreadable_counts.add(board_id)
                legacy_log('workspace', f'[board-review] open count for {board_id} '
                           f'failed: {e}', file=sys.stderr)
            return None
        cls._unreadable_counts.discard(board_id)
        return count

    # ── writing ────────────────────────────────────────────────────────────

    @classmethod
    def _ensure(cls, cfg, item, *, run_id='', task_id=''):
        """The record for this item, created on first use. Returns the record.

        A record is per ITEM, not per run, so a second run working the same
        item finds the first one's proposals still sitting there. Left alone
        they ACCUMULATE, and approving fires all of them — two comments to the
        customer, one of them from an analysis that has since been superseded.
        That is precisely the failure the whole propose flow exists to prevent,
        and it is reachable without anyone doing anything odd: a run is
        interrupted after its agent staged, the item is run again, and now
        there are two.

        So a new run's first stage SUPERSEDES what an earlier run left pending.
        Superseded actions stay on the record, visibly, rather than being
        deleted — a reviewer should be able to see that an earlier proposal
        existed and was replaced. Nothing is superseded within one run: an
        agent legitimately stages a comment and a status change together.
        """
        book = cls._book(cfg['id'])
        existing = book.get(item['id'])
        if existing and existing.get('state') in boards.review.OPEN_STATES:
            prior = existing.get('run_id') or ''
            if not run_id or prior == run_id:
                if task_id and not existing.get('task_id'):
                    # Same run, first time we learn which Build it was (#701).
                    def backfill(record):
                        if record.get('task_id'):
                            return False
                        record['task_id'] = task_id
                    updated, _wrote = book.update(item['id'], backfill)
                    return updated or existing
                return existing

            def supersede(record):
                changed = False
                for staged in record.get('actions') or []:
                    if staged.get('state') == 'pending':
                        staged['state'] = 'superseded'
                        staged['superseded_by'] = run_id
                        changed = True
                record['run_id'] = run_id
                record['task_id'] = task_id
                record['updated_at'] = time.time()
                if changed:
                    legacy_log('workspace', f'[board-review] {cfg["id"]}/{item["id"]}: superseded '
                          f'proposals from run {prior} — run {run_id} is '
                          f'working this item now', file=sys.stderr)

            updated, _wrote = book.update(item['id'], supersede)
            return updated
        record = boards.review.new_record(
            cfg['id'], item, content_hash=boards.engine.content_hash(item),
            run_id=run_id, task_id=task_id)
        return book.put(record)

    @classmethod
    def stage(cls, cfg, item, action_name, params, *, run_id='', task_id='',
              preview=''):
        """Hold one write for approval. Returns `(record, error)`."""
        if action_name not in boards.schema.action_names(cfg):
            return None, (f'action {action_name!r} is not declared by this '
                          f'connector')
        # Check the parameters HERE, not at approval. `run_action` raises on a
        # missing required parameter, but by then the agent that omitted it has
        # long stopped and the error surfaces to the reviewer as a failed
        # approval of a proposal that was never executable. Staging is the last
        # moment the caller is still there to be told.
        declared = ((cfg.get('actions') or {}).get(action_name) or {})
        missing = [p for p, spec in (declared.get('params') or {}).items()
                   if spec.get('required') and p not in (params or {})]
        if missing:
            return None, (f'action {action_name!r}: missing required '
                          f'parameter{"s" if len(missing) > 1 else ""} '
                          f'{", ".join(repr(p) for p in sorted(missing))}')
        cls._ensure(cfg, item, run_id=run_id, task_id=task_id)
        writes = boards.engine.write_cost(cfg, action_name)
        failure = {}

        def mutate(record):
            if not record.get('item_id'):
                failure['err'] = 'the staged record disappeared'
                return False
            # Re-stamp the hash on a record that predates this item version, so
            # the staleness guard compares against what the agent just read.
            record['content_hash'] = boards.engine.content_hash(item)
            action_id = f'a{len(record.get("actions") or []) + 1}'
            try:
                boards.review.stage_action(
                    record, action_id=action_id, action=action_name,
                    params=params, preview=preview, writes=writes)
            except boards.review.ReviewError as e:
                failure['err'] = e.detail
                return False

        record, wrote = cls._book(cfg['id']).update(item['id'], mutate)
        if not wrote:
            return None, failure.get('err', 'could not stage this action')
        EventBroker.publish('boards.review', {
            'op': 'stage', 'board_id': cfg['id'], 'item': item['id'],
            'action': action_name})
        return record, None

    @classmethod
    def report(cls, cfg, item, disposition, *, reason='', evidence=None,
               run_id='', task_id=''):
        """Record the agent's disposition. Returns `(record, error)`."""
        cls._ensure(cfg, item, run_id=run_id, task_id=task_id)
        failure = {}

        def mutate(record):
            try:
                boards.review.set_disposition(
                    record, disposition, reason=reason, evidence=evidence)
            except boards.review.ReviewError as e:
                failure['err'] = e.detail
                return False
            # Nothing staged and nothing to approve: the item is settled the
            # moment it is reported, so it must not sit in the queue looking
            # like it needs a human.
            if not record.get('actions') and \
                    disposition not in boards.review.NEEDS_HUMAN:
                record['state'] = 'approved'
                record['result'] = {'ok': True, 'detail': 'no writes proposed'}

        record, wrote = cls._book(cfg['id']).update(item['id'], mutate)
        if not wrote:
            return None, failure.get('err', 'could not record this disposition')
        # The run row is what decides whether this item counts as worked.
        BoardRunsManager.note_disposition(run_id, item['id'], disposition,
                                          reason=reason)
        # A ledger line of its own, distinct from any later human decision.
        # Disposition distribution counts what AGENTS concluded; approval rate
        # counts what HUMANS decided. Folding both into one entry type would
        # make an auto-settled item (nothing staged, so no human ever saw it)
        # look like an approval and inflate the rate.
        cls._log_decision(cfg['id'], record, state='reported')
        if _TASK_OUTCOME_AVAILABLE and task_id:
            to.record_disposition_outcome(
                ClaudeTaskManager.TASKS_DIR, task_id, disposition,
                reason=reason, evidence=evidence,
                atomic_update_meta=ClaudeTaskManager._atomic_update_meta,
                load_trace_fn=tt.load_trace if _TOOL_TRACE_AVAILABLE else None)
        record = cls._maybe_ask_on_source(cfg, item, record,
                                          run_id=run_id, task_id=task_id)
        # A Factory item is not ready for a human until the run has checked it
        # and opened its PR; the reap notifies then (#1058).
        if not boards.factory_ops.delivery_stage(_server, record):
            cls._notify_if_waiting(cfg, record)
        EventBroker.publish('boards.review', {
            'op': 'report', 'board_id': cfg['id'], 'item': item['id'],
            'disposition': disposition})
        return record, None

    @classmethod
    def _maybe_ask_on_source(cls, cfg, item, record, *, run_id='', task_id=''):
        """Post the agent's clarifying question on the source ticket (#588
        Phase 6) — opt-in per board, `needs_rescoping` only.

        Returns the (possibly updated) record; never raises. The point is that
        the requester answers where they already work rather than in a review
        queue they cannot see.

        It goes through the ORDINARY `stage` path, which means that in propose
        mode it is held for approval like any other write. That is not
        over-caution: a question posted to a customer is still a
        customer-visible write, and 'the robot asked my customer something'
        deserves the same review as 'the robot answered my customer'.
        """
        review = (cfg.get('review') or {})
        if not review.get('ask_on_source'):
            return record
        if record.get('disposition') != 'needs_rescoping':
            return record
        action = review.get('ask_action')
        if not action or action not in boards.schema.action_names(cfg):
            return record
        reason = (record.get('reason') or '').strip()
        if not reason:
            return record

        body = (f'{reason}\n\n'
                f'— asked automatically while working this item; reply here '
                f'and it will be picked up.')
        try:
            if BoardRunsManager.run_holding(cfg['id'], record['item_id']) and \
                    cls.staging_run_for(cfg['id'], record['item_id']):
                updated, err = cls.stage(cfg, item, action, {'body': body},
                                         run_id=run_id, task_id=task_id,
                                         preview=body)
                return updated or record
            # Autonomous (or no live propose lease): write it now. The comment
            # action's own marker probe supplies idempotency, so a re-run does
            # not ask the same question twice.
            _res, err = BoardsManager.run_action(
                cfg, item, action, {'body': body},
                limiter=BoardsManager.limiter_for(cfg))
            if err:
                legacy_log('workspace', f'[board-review] ask_on_source failed: {err}',
                      file=sys.stderr)
        except Exception as e:
            legacy_log('workspace', f'[board-review] ask_on_source raised: {e}', file=sys.stderr)
        return cls.get(cfg['id'], record['item_id']) or record

    @classmethod
    def _notify_if_waiting(cls, cfg, record):
        """Put an item that needs a human in front of one.

        The Feed already owns "something is waiting on you" and already drives
        the waiting badge, so this reuses it rather than inventing a second
        notification path. `dedupe_key` per item means an agent that reports
        twice does not produce two rows.

        Two things put an item in front of a human: the agent ASKED for one
        (`needs_review` / `needs_rescoping` / `blocked`), or it left a write
        waiting for approval. The second is the ordinary propose-mode case — an
        agent that drafts a reply and reports `completed` — and it needs a
        decision just as much: until someone approves, nothing is posted. Gating
        on the disposition alone left those items open in the queue with no
        push, no WhatsApp card and no badge (#709).
        """
        if record.get('state') not in boards.review.OPEN_STATES:
            return
        pending = [a for a in (record.get('actions') or [])
                   if a.get('state') == 'pending']
        pr = record.get('pr') or {}
        has_open_pr = bool(pr.get('url') and not pr.get('merged'))
        if record.get('disposition') not in boards.review.NEEDS_HUMAN \
                and not pending and not has_open_pr:
            return
        body = (record.get('reason') or '').strip()
        if not body and has_open_pr:
            num = pr.get('number')
            label = f'PR #{num}' if num is not None else 'PR'
            body = f'{label} ready for review: {pr["url"]}'
        elif not body and pending:
            if len(pending) == 1:
                preview = (pending[0].get('preview') or '').strip()
                body = f'Proposed {pending[0].get("action") or "write"}'
                body += f': {preview}' if preview else ''
            else:
                names = ', '.join(sorted({a.get('action') or 'write'
                                          for a in pending}))
                body = f'{len(pending)} proposed writes: {names}'
        try:
            FeedManager.emit(
                kind='activity',
                title=f'{record.get("item_key") or record["item_id"]} needs '
                      f'your review',
                body_md=body[:400],
                source=f'board:{cfg["id"]}',
                waiting=True,
                dedupe_key=f'board:{cfg["id"]}:{record["item_id"]}',
                links=[{'ref': f'board:{cfg["id"]}:{record["item_id"]}',
                        'label': record.get('item_title') or 'Open item'}],
            )
        except Exception as e:      # a feed failure must not lose the report
            legacy_log('workspace', f'[board-review] feed emit failed: {e}', file=sys.stderr)

    @classmethod
    def notify_done(cls, board_id, item_id, *, row=None):
        """Post the item's result to the Feed when it is done (#709 Part 3).

        Called from both ends of an item's life — the run settling it, and a
        human deciding its review — because either can be the one that makes
        it done, and `boards.outcome.is_done` decides which. The item is NOT
        done while its review is open, so this never covers a card that still
        needs a decision.

        Non-waiting, and under the item's own `dedupe_key`: the SAME key the
        "needs your review" row uses, so that row turns into the result in
        place and the waiting badge drops. Emitted once: a repeat with the same
        result (a retried reap, a replayed approval) changes nothing, and in
        particular does not resurrect an unread dot the user already cleared.
        A NEW result is news, so it is marked unread even if the waiting row it
        replaces had been read.

        Never raises — a Feed failure must not undo the fact it reports.
        """
        try:
            item_id = str(item_id)
            if not board_id or not BoardsManager.valid_id(board_id):
                return None
            record = cls.get(board_id, item_id) or {}
            if row is None and record.get('run_id'):
                run = BoardRunsManager.get(record['run_id']) or {}
                row = (run.get('items') or {}).get(item_id)
            # A decision always announces, even over a row still `working`: a
            # send-back to a live agent leaves its build running, and the
            # waiting row must stop counting toward the badge all the same.
            if record.get('state') not in boards.outcome.DECIDED_STATES \
                    and not boards.outcome.is_done(row, record):
                return None
            key = (record.get('item_key') or (row or {}).get('key')
                   or item_id)
            line = boards.outcome.result_line(row, record, key=key)
            title = line if key in line else f'{key}: {line}'
            dedupe = boards.outcome.feed_key(board_id, item_id)
            prior = FeedManager.by_dedupe_key([dedupe]).get(dedupe)
            if prior and not prior['waiting'] and prior['title'] == title:
                return None
            item = FeedManager.emit(
                'activity', title,
                body_md=(record.get('item_title')
                         or (row or {}).get('title') or '')[:200],
                source=f'board:{board_id}',
                waiting=False,
                dedupe_key=dedupe,
                links=[{'ref': f'board:{board_id}:{item_id}',
                        'label': record.get('item_title') or 'Open item'}],
            )
            if item and prior:
                FeedManager.mark_unread(item['id'])
            return item
        except Exception as e:                  # pragma: no cover - defensive
            legacy_log('workspace', f'[board-review] done notice failed: {e}', file=sys.stderr)
            return None

    # ── approving ──────────────────────────────────────────────────────────

    @classmethod
    def approve(cls, cfg, item_id, *, content_hash, approval_id, actor='',
                proposal_digest=None, merge_pr=False, pr_head_sha=None,
                merge_method='squash'):
        return boards.factory_ops.approve_staged(
            _server, cfg, item_id,
            content_hash=content_hash, approval_id=approval_id, actor=actor,
            proposal_digest=proposal_digest, merge_pr=merge_pr,
            pr_head_sha=pr_head_sha, merge_method=merge_method)

    @classmethod
    def decide(cls, cfg, item_id, *, state, approval_id, reason='', actor='',
               proposal_digest=None):
        """`reject` / `send_back` — a decision that writes NOTHING to the board.

        No staleness check: refusing to act on a ticket stays correct however
        the ticket changed. Replay protection still applies, so a retried
        rejection does not overwrite a later approval.

        `send_back` additionally RE-DISPATCHES the item (#588 Phase 6). That
        happens after the record is consumed and outside its lock — the same
        claim / act / record shape `approve` uses, and for the same reason: a
        tmux spawn under a file lock blocks every other reviewer on this board
        for as long as it takes.
        """
        if state not in ('rejected', 'sent_back'):
            return None, boards.review.ReviewError('bad_state', 'unknown decision')
        # A send-back with no note is the failure `set_disposition` already
        # guards against for dispositions: it looks like progress and isn't.
        # The agent is about to be asked to try again and has been told nothing
        # about what was wrong. Rejection stays optional — refusing to act is
        # self-explanatory in a way "do it differently" is not.
        if state == 'sent_back' and not (reason or '').strip():
            return None, boards.review.ReviewError(
                'note_required',
                'sending an item back needs a note — the agent is about to '
                'work it again and this is the only thing telling it what to '
                'change')
        outcome = {}

        def mutate(rec):
            if not rec.get('item_id'):
                outcome['error'] = boards.review.ReviewError(
                    'not_found', f'nothing is staged against item {item_id!r}')
                return False
            if not boards.review.valid_approval_id(approval_id):
                outcome['error'] = boards.review.ReviewError(
                    'bad_approval_id', 'approval_id is required')
                return False
            if rec.get('approval_id') == approval_id:
                outcome['replay'] = rec.get('result')
                return False
            if rec.get('state') not in boards.review.OPEN_STATES:
                outcome['error'] = boards.review.ReviewError(
                    'already_decided',
                    f'this item was already {rec.get("state")}')
                return False
            # A reject from a card that showed an older proposal must not
            # discard the newer one nobody has read (#709).
            try:
                boards.factory_ops.check_decidable(_server, rec)
                boards.review.check_proposal(rec, proposal_digest)
            except boards.review.ReviewError as e:
                outcome['error'] = e
                return False
            for staged in rec.get('actions') or []:
                if staged.get('state') == 'pending':
                    staged['state'] = 'discarded'
            boards.review.consume(
                rec, approval_id, state=state, decided_by=actor,
                result={'ok': True, 'detail': reason or state})

        record, wrote = cls._book(cfg['id']).update(item_id, mutate)
        if 'error' in outcome:
            return None, outcome['error']
        if 'replay' in outcome:
            return {'replayed': True, 'result': outcome['replay']}, None
        if not wrote:
            return None, boards.review.ReviewError('conflict',
                                                   'the decision was not applied')
        cls._log_decision(cfg['id'], record, state=state, ok=True)
        cls.notify_done(cfg['id'], item_id)
        EventBroker.publish('boards.review', {
            'op': state, 'board_id': cfg['id'], 'item': str(item_id)})
        out = {'replayed': False,
               'record': boards.review.public_view(record)}
        if state == 'sent_back':
            out['resume'] = cls.resume_item(cfg, record, note=reason)
        return out, None

    #: How a sent-back item got back to an agent, for the review card. A
    #: reviewer told that context was preserved when it was not would trust the
    #: next answer more than it deserves.
    RESUME_TIERS = {
        'followup': 'the agent was still running and was asked directly — it '
                    'kept its full context',
        'session': 'a new build reopened the original Claude session, so the '
                   'agent still has its earlier reasoning',
        'fresh': 'the original session could not be reopened, so a new agent '
                 'started over with your note and its previous conclusion',
    }

    @staticmethod
    def _send_back_placement(prior_run, prior_wt):
        """The repository settings a send-back run inherits (#701).

        From the prior RUN when it still exists; otherwise from the prior
        Build's own worktree record — runs are pruned, task.json is not."""
        if prior_run.get('workdir'):
            out = {'workdir': prior_run['workdir'],
                   'isolate': bool(prior_run.get('isolate'))}
            if prior_run.get('isolate') and prior_run.get('base_ref'):
                out['base_ref'] = prior_run['base_ref']
            return out
        if prior_wt.get('slug') and prior_wt.get('source_workdir'):
            return {'workdir': prior_wt['source_workdir'], 'isolate': True}
        return {}

    @classmethod
    def resume_item(cls, cfg, record, *, note):
        """Put a sent-back item back in front of an agent.

        Returns a small dict describing what happened — never raises, and never
        an error the caller has to handle: the DECISION already succeeded and
        was logged, so a failure to re-dispatch must not read as "your
        send-back did not go through". It reads as "nothing is working on it",
        which is true and actionable.

        The item is re-dispatched as a one-item RUN rather than a bare build.
        That is not ceremony: `staging_run_for` decides whether writes are
        staged by asking which run holds the item's lease, so an agent working
        outside a run would write straight to the board — at exactly the moment
        a human said "not like that". Going through `BoardRunsManager.create`
        inherits the lease, the mode, the write budget, the concurrency clamp
        and the reaper, and the item shows up in the Runs list like any other.
        """
        item_id = str(record.get('item_id') or '')
        prior_run = BoardRunsManager.get(record.get('run_id') or '') or {}
        # A record made by a report alone predates its task id being stored;
        # the run row always has it.
        task_id = record.get('task_id') or (
            ((prior_run.get('items') or {}).get(item_id) or {}).get('task_id')
            or '')
        # A plain read of task.json: this needs the session id and where the
        # Build ran, not a tmux capture of its screen.
        meta = ClaudeTaskManager.read_meta(task_id) if task_id else None
        prior_wt = (meta or {}).get('worktree') or {}
        resume = {
            'note': note,
            'task_id': task_id,
            # A Build that was itself a resume names the conversation it
            # reopened as `resumed_session_id` (it claims no id of its own, so
            # spend is not counted twice). That is still the conversation to
            # resume — without it a second send-back of one ticket starts over.
            'claude_session_id': ((meta or {}).get('claude_session_id')
                                  or (meta or {}).get('resumed_session_id')
                                  or ''),
            'prior_reason': record.get('reason') or '',
            'from_run_id': record.get('run_id') or '',
            # Where the original Build ran (#701). Taken from its task.json,
            # not from the run, so a send-back still lands in the same place
            # after the run record has been pruned.
            'workdir': (meta or {}).get('workdir') or '',
            'worktree': ({k: prior_wt.get(k) for k in (
                'slug', 'branch', 'path', 'source_workdir', 'base_sha',
                'base_ref', 'repo_root')} if prior_wt.get('slug') else None),
        }

        # A reviewer can decide while the original build is STILL RUNNING —
        # `needs_review` is reported before the build exits, and the reaper
        # only frees the lease afterwards. That run therefore still holds this
        # item, and a new run could not claim it: the item would be silently
        # marked `skipped` and nothing would work it at all.
        #
        # But a live lease is exactly the invariant we were going to create a
        # run for. So talk to the agent that already has it, in place.
        holder = BoardRunsManager.run_holding(cfg['id'], item_id)
        if holder:
            held_task = ((holder.get('items') or {}).get(item_id) or {}) \
                .get('task_id') or task_id
            if held_task and BoardRunsManager._resume_in_place(
                    dict(resume, task_id=held_task)):
                BoardRunsManager._set_item(holder['id'], item_id,
                                           resume_tier='followup')
                return {'dispatched': True, 'run_id': holder['id'],
                        'detail': cls.RESUME_TIERS['followup']}
            return {
                'dispatched': False,
                'detail': (f'run {holder["id"]} is still working this item and '
                           f'its agent could not be reached — send it back '
                           f'again once that run has finished'),
            }
        placement = cls._send_back_placement(prior_run, prior_wt)
        factory_opts = {}
        if placement.get('workdir'):
            if 'verify' in prior_run:
                factory_opts['verify'] = bool(prior_run.get('verify'))
            if 'max_check_retries' in prior_run:
                factory_opts['max_check_retries'] = prior_run.get('max_check_retries')
            if placement.get('isolate') and prior_run.get('deliver'):
                factory_opts['deliver'] = prior_run.get('deliver')
        try:
            run, err = BoardRunsManager.create(
                cfg,
                {
                    # The mode the item was originally worked in. Silently
                    # promoting a propose item to autonomous because the
                    # default changed would be the worst possible reading of
                    # "send back".
                    'mode': prior_run.get('mode') or boards.runs.DEFAULT_MODE,
                    'concurrency': 1,
                    'select': {'item_ids': [item_id], 'limit': 1,
                               # The reviewer asked for exactly this item again;
                               # a processed marker from the earlier pass is the
                               # thing standing in the way.
                               'ignore_processed': True},
                    # Where it was worked (#701). Dropping these made the
                    # re-worked item run in the shared /home/dev with none of
                    # its earlier commits — the collision isolation exists to
                    # prevent, at the moment a human asked for a correction.
                    **placement,
                    **factory_opts,
                },
                origin='send_back', resume=resume, allow_concurrent=True)
        except Exception as e:                  # pragma: no cover - defensive
            legacy_log('workspace', f'[board-review] resume dispatch raised: {e}', file=sys.stderr)
            return {'dispatched': False,
                    'detail': f'could not re-dispatch this item: {e}'}
        if err:
            return {'dispatched': False, 'detail': err}
        if not (run or {}).get('items'):
            return {'dispatched': False,
                    'detail': 'the item was not selectable for a new run — it '
                              'may have been closed or removed from the board'}
        # Which TIER fired is deliberately not reported here. Dispatch happens
        # on the run's driver thread, so at this point the item row is still
        # `pending` and any tier named now would be a guess — and the one thing
        # this must not do is tell a reviewer their context was preserved when
        # it was not. `_start_worker` records `resume_tier` on the row once it
        # knows, and the run detail the UI already polls carries it.
        return {'dispatched': True, 'run_id': run['id'],
                'detail': 'the item is being worked again; the run shows how '
                          'much of the earlier context was recovered'}

    @classmethod
    def edit(cls, cfg, item_id, action_id, params):
        """Change a staged action's params before approving it.

        Editing does NOT decide the item — it is the escape hatch between
        "approve this as written" and "reject it", and the reviewer still has
        to approve afterwards.
        """
        outcome = {}

        def mutate(rec):
            if rec.get('state') not in boards.review.OPEN_STATES:
                outcome['error'] = boards.review.ReviewError(
                    'already_decided', f'this item was already {rec.get("state")}')
                return False
            for staged in rec.get('actions') or []:
                if staged.get('id') != action_id:
                    continue
                if staged.get('state') != 'pending':
                    outcome['error'] = boards.review.ReviewError(
                        'already_fired',
                        f'action {action_id!r} is already {staged.get("state")}')
                    return False
                staged['params'] = dict(params or {})
                staged['edited'] = True
                rec['updated_at'] = time.time()
                return True
            outcome['error'] = boards.review.ReviewError(
                'not_found', f'no staged action {action_id!r} on this item')
            return False

        record, wrote = cls._book(cfg['id']).update(item_id, mutate)
        if 'error' in outcome:
            return None, outcome['error']
        if not wrote:
            return None, boards.review.ReviewError('conflict', 'edit not applied')
        EventBroker.publish('boards.review', {
            'op': 'edit', 'board_id': cfg['id'], 'item': str(item_id)})
        return boards.review.public_view(record), None

