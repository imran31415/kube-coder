"""Server-side orchestration for Software Factory v1 (#1030, #1031).

Extracted out of `charts/workspace/server.py` so the god-file ratchet stays
strictly within budget while keeping `BoardRunsManager` and
`BoardReviewManager` APIs unchanged. Every function takes the `server` module
(or manager classes) explicitly so tests patching attributes on `server.*`
keep working seamlessly.
"""

import re
import subprocess
import sys
import time

from . import engine as b_engine
from . import factory as b_factory
from . import review as b_review


def reap_quiescent(srv, run_id, run, row, leases, processed, status):
    """Handle one quiescent (non-failed) run item: verify checks, optionally
    retry, optionally open a PR, then settle."""
    RM = srv.BoardRunsManager
    CTM = srv.ClaudeTaskManager

    effective_disp = row.get('disposition') or (
        row.get('pre_verify_disposition')
        if row.get('awaiting_check_retry') else None)
    if not effective_disp:
        meta = CTM.read_meta(row['task_id']) or {}
        if meta.get('prompt_delivered') is False:
            RM._settle(run_id, row, leases, processed, 'failed',
                       'the prompt never reached the agent — it was '
                       'left unsent in the build\'s input box, so '
                       'nothing was worked on this item')
            return
        RM._settle(run_id, row, leases, processed, 'failed',
                   f'the build ended as {status} without reporting a '
                   f'disposition — nothing was recorded for this item')
        return

    if effective_disp != row.get('disposition'):
        row['disposition'] = effective_disp
        RM._set_item(run_id, row['id'], disposition=effective_disp,
                     awaiting_check_retry=False)

    delivers = effective_disp in b_factory.DELIVERY_DISPOSITIONS
    if delivers and declined_by_reviewer(srv, run_id, run, row):
        # A reviewer already turned this work down (#1058): checking it and
        # opening a PR for it would overrule them.
        RM._settle(run_id, row, leases, processed, 'done', '')
        return

    if b_factory.will_verify(run) and delivers:
        verdict, verification = verify_item(srv, run_id, run, row)
        if verdict == 'retry':
            return
        if verdict == 'exhausted':
            summary_msg = b_factory.failure_summary(verification)
            if run.get('mode') == 'autonomous':
                RM._settle(run_id, row, leases, processed, 'failed', summary_msg)
            else:
                row['disposition'] = 'needs_review'
                row['reason'] = summary_msg
                RM._settle(run_id, row, leases, processed, 'done', '')
            return
        if verification is not None:
            row['verification'] = verification

    pr_notified = False
    if b_factory.will_deliver_pr(run) and delivers:
        pr_ok, pr_err = deliver_pr(srv, run_id, run, row)
        # A propose-mode PR reopens the card, and `attach_pr` notifies then.
        pr_notified = pr_ok and run.get('mode') == 'propose'
        if not pr_ok:
            if run.get('mode') == 'autonomous':
                RM._settle(run_id, row, leases, processed, 'failed', pr_err)
            else:
                row['disposition'] = 'needs_review'
                row['reason'] = pr_err
                RM._settle(run_id, row, leases, processed, 'done', '')
            return

    RM._settle(run_id, row, leases, processed, 'done', '')
    if delivers and not pr_notified and (b_factory.will_verify(run)
                                         or b_factory.will_deliver_pr(run)):
        # The report did not notify, because the card could not be decided
        # yet (#1058). Now it can.
        notify_ready(srv, run.get('board_id') or '', row['id'])


def delivery_stage(srv, record, *, runs=None):
    """What the run still owes this review record's item (#1058): `'agent'`,
    `'checks'`, `'pr'`, or `None` when it can be decided. `runs` caches run
    records by id across a listing."""
    run_id = (record or {}).get('run_id') or ''
    if not run_id or record.get('state') not in b_review.OPEN_STATES:
        return None
    if runs is not None and run_id in runs:
        run = runs[run_id]
    else:
        run = srv.BoardRunsManager.get(run_id)
        if runs is not None:
            runs[run_id] = run
    row = ((run or {}).get('items') or {}).get(str(record.get('item_id')))
    return b_factory.owed_delivery(run, row)


#: What the review card and a refused decision say for each stage.
DELIVERY_LABELS = {
    'agent': 'the agent is still working on it',
    'checks': 'the project checks have not finished',
    'pr': 'the pull request is still being opened',
}


def check_decidable(srv, record):
    """Raise `ReviewError('still_checking')` while the run owes this item
    checks or a PR (#1058). Approve, reject and send-back all go through it,
    so the web app, the phone and WhatsApp replies are covered by one guard."""
    stage = delivery_stage(srv, record)
    if stage:
        raise b_review.ReviewError(
            'still_checking',
            f'this item cannot be decided yet: {DELIVERY_LABELS[stage]}. '
            f'It will be ready for review when the run has checked it and '
            f'opened its PR')


def declined_by_reviewer(srv, run_id, run, row):
    """True when this run's own review record was already rejected or sent
    back. A record left by an earlier run does not count."""
    try:
        rec = srv.BoardReviewManager.get(run.get('board_id') or '', row['id'])
    except Exception:
        return False
    return bool(rec and rec.get('run_id') == run_id
                and rec.get('state') in ('rejected', 'sent_back'))


def notify_ready(srv, board_id, item_id):
    """Put a record that is now decidable in front of a human."""
    if not board_id:
        return
    rec = srv.BoardReviewManager.get(board_id, item_id)
    if not rec or rec.get('state') not in b_review.OPEN_STATES:
        return
    cfg = srv.BoardsManager.get(board_id) or {'id': board_id}
    srv.BoardReviewManager._notify_if_waiting(cfg, rec)
    # The open card swaps its "Running checks" line for the buttons.
    srv.EventBroker.publish('boards.review', {
        'op': 'ready', 'board_id': board_id, 'item': str(item_id)})


def verify_item(srv, run_id, run, row):
    """Run deterministic project checks in the item's worktree (#1030).

    Returns `(verdict, verification)` where `verdict` is `'pass'`, `'retry'`,
    or `'exhausted'`. Keeps the item lease on `'retry'`.
    """
    RM = srv.BoardRunsManager
    BRM = srv.BoardReviewManager
    CTM = srv.ClaudeTaskManager

    board_id = run.get('board_id') or ''
    item_id = row['id']
    retries_used = int(row.get('check_retries') or 0)
    max_retries = int(run.get('max_check_retries',
                              b_factory.DEFAULT_MAX_CHECK_RETRIES))
    attempt = retries_used + 1

    res, err, status = CTM.run_checks(row['task_id'])
    if err:
        if status == 503:
            return 'pass', None
        res = {
            'state': 'failed',
            'source': 'registry_error',
            'results': [],
            'blocking_failures': [{
                'name': 'check_registry', 'kind': 'test',
                'status': 'failed', 'tail': str(err),
            }],
            'error': str(err),
        }

    verification = b_factory.compact_verification(
        res, attempt=attempt, max_retries=max_retries)
    RM._set_item(run_id, item_id, verification=verification,
                 awaiting_check_retry=False)

    decision = b_factory.check_retry_decision(
        verification, retries_used=retries_used, max_retries=max_retries)

    if decision == 'pass':
        BRM.attach_verification(
            board_id, item_id, verification, row=row, run_id=run_id)
        if verification.get('state') != 'none':
            BRM.log_factory_event(
                board_id, item_id, state='verified', run_id=run_id,
                extra={
                    'ok': True,
                    'first_pass': verification.get('first_pass'),
                    'verification_state': verification.get('state'),
                    'attempt': attempt,
                })
        return 'pass', verification

    if decision == 'retry':
        prompt = b_factory.format_check_retry_prompt(
            verification, attempt=attempt, max_retries=max_retries)
        try:
            updated, send_err = CTM.send_followup(row['task_id'], prompt)
        except Exception as e:
            updated, send_err = None, str(e)
        if updated and not send_err:
            rec = RM._run_record(run_id)
            prior_disp = row.get('disposition') or row.get('pre_verify_disposition')

            def _mark_retry(r):
                it = (r.get('items') or {}).get(item_id)
                if it is None:
                    return False
                it['check_retries'] = retries_used + 1
                it['awaiting_check_retry'] = True
                it['pre_verify_disposition'] = prior_disp
                it['disposition'] = None
                it['verification'] = verification
                it['updated_at'] = time.time()
                r['updated_at'] = it['updated_at']

            rec.update(_mark_retry)
            BRM.attach_verification(
                board_id, item_id, verification, row=row, run_id=run_id)
            srv.EventBroker.publish('boards.run', {
                'op': 'verify_retry', 'id': run_id, 'board_id': board_id,
                'item': item_id, 'attempt': attempt,
            })
            return 'retry', verification

    summary_msg = b_factory.failure_summary(verification)
    BRM.log_factory_event(
        board_id, item_id, state='verified', run_id=run_id,
        extra={
            'ok': False,
            'first_pass': False,
            'verification_state': verification.get('state'),
            'attempt': attempt,
        })
    reopen_as = None if run.get('mode') == 'autonomous' else 'needs_review'
    BRM.attach_verification(
        board_id, item_id, verification, row=row, run_id=run_id,
        reopen_as=reopen_as, reason=summary_msg)
    return 'exhausted', verification


def resolve_default_base_ref(srv, workdir):
    """Resolve an isolated run's omitted `base_ref` to the repo's default branch.

    Branching off `HEAD` when `base_ref` is empty causes Board / Software
    Factory runs to inherit whatever feature branch the shared checkout happens
    to have checked out. Prefer `origin/HEAD` (refreshed best-effort) ->
    `origin/main` / `origin/master` -> local `main` / `master`, falling back to
    `''` (HEAD) when none exist or git is unavailable.
    """
    if not workdir or not srv.WorktreeManager.available():
        return ''
    try:
        repo = srv.worktrees.resolve_repo(
            workdir, home_root=srv.WorktreeManager.HOME_ROOT,
            wt_root=srv.WorktreeManager.root())
        return srv.worktrees.default_base_ref(repo, fetch=True)
    except srv.worktrees.WorktreeError as e:
        if e.code != 'outside_home':
            srv.legacy_log(
                'workspace',
                f'[board-run] default base_ref lookup failed for {workdir}: {e}',
                file=sys.stderr,
            )
        return ''
    except Exception as e:
        srv.legacy_log(
            'workspace',
            f'[board-run] default base_ref lookup failed for {workdir}: {e}',
            file=sys.stderr,
        )
        return ''


def _latest_commit_subject(row):
    """Best-effort subject line of the worktree's newest commit for send-back PR titles."""
    wt_path = ((row.get('worktree') or {}).get('path') or '').strip()
    if not wt_path:
        return ''
    try:
        r = subprocess.run(
            ['git', '-C', wt_path, 'log', '-1', '--pretty=%s'],
            capture_output=True, text=True, timeout=5,
        )
        return r.stdout.strip() if r.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        return ''


def deliver_pr(srv, run_id, run, row):
    """Push the isolated item branch and open/update a GitHub PR (#1031, #1070)."""
    RM = srv.BoardRunsManager
    BRM = srv.BoardReviewManager
    board_id = run.get('board_id') or ''
    item_id = row['id']
    cfg = srv.BoardsManager.get(board_id) or {'id': board_id}
    draft = (run.get('deliver') == 'pr_draft')
    commit_subject = (
        _latest_commit_subject(row)
        if run.get('origin') == 'send_back' or row.get('pr')
        else ''
    )
    title, body = b_factory.build_pr_copy(
        row, board_cfg=cfg, verification=row.get('verification'),
        commit_subject=commit_subject)
    # End the quiescent worker's interactive tmux session before publishing:
    # `_publish_idle()` refuses to snapshot/push while a Build session is still
    # open in the worktree (a running Build is never touched).
    complete_fn = getattr(srv.ClaudeTaskManager, 'complete_for_publish', None)
    if callable(complete_fn) and row.get('task_id'):
        complete_fn(row['task_id'])
    try:
        raw_pr = srv.build_publisher().publish_factory_pr(
            row['task_id'], title=title, body=body, draft=draft,
            idempotency_key=f'factory-{run_id}-{item_id}')
    except Exception as e:
        err_msg = f'PR delivery failed: {e}'
        if run.get('mode') != 'autonomous':
            BRM.attach_pr(
                board_id, item_id, None, row=row, run_id=run_id,
                reopen_open=True, reopen_disposition='needs_review',
                reason=err_msg)
        return False, err_msg

    pr_info = b_factory.normalize_pr_info(raw_pr)
    RM._set_item(run_id, item_id, pr=pr_info)
    BRM.attach_pr(
        board_id, item_id, pr_info, row=row, run_id=run_id,
        reopen_open=(run.get('mode') == 'propose'))
    BRM.log_factory_event(
        board_id, item_id, state='pr_opened', run_id=run_id,
        extra={'ok': True, 'pr_number': pr_info.get('number')})
    srv.EventBroker.publish('boards.run', {
        'op': 'pr_opened', 'id': run_id, 'board_id': board_id,
        'item': item_id, 'pr_number': pr_info.get('number'),
        'pr_url': pr_info.get('url'),
    })
    return True, ''


def log_factory_event(srv, board_id, item_id, *, state, run_id='', extra=None):
    """Append a Factory lifecycle event (`verified`, `pr_opened`, `pr_merged`)."""
    if not board_id:
        return
    entry = {
        't': int(time.time()),
        'item_id': str(item_id or ''),
        'state': state,
        'run_id': run_id or '',
    }
    if isinstance(extra, dict):
        entry.update(extra)
    try:
        srv.BoardReviewManager.ledger(board_id).append(entry)
    except Exception as e:
        srv.legacy_log('workspace', f'[board-review] factory ledger append failed: {e}',
                       file=sys.stderr)


def attach_verification(srv, board_id, item_id, verification, *,
                        row=None, run_id='', reopen_as=None, reason=''):
    """Attach server-verified check results to an item's review record (#1030)."""
    BRM = srv.BoardReviewManager
    if not board_id or not item_id:
        return None
    book = BRM._book(board_id)
    existing = book.get(item_id)
    if existing is None and reopen_as is None:
        return None
    if existing is None:
        row = row or {}
        rec = b_review.new_record(
            board_id,
            {'id': str(item_id), 'key': row.get('key', ''),
             'title': row.get('title', ''), 'url': row.get('url', '')},
            content_hash=row.get('content_hash', ''),
            run_id=run_id, task_id=row.get('task_id', ''))
        book.put(rec)

    def mutate(rec):
        b_review.attach_verification(rec, verification)
        if reopen_as:
            rec['state'] = 'pending'
            rec['disposition'] = reopen_as
            if reason:
                rec['reason'] = reason[:b_review.MAX_REASON]
            rec['result'] = None

    updated, _ = book.update(item_id, mutate)
    if reopen_as and updated:
        cfg = srv.BoardsManager.get(board_id) or {'id': board_id}
        BRM._notify_if_waiting(cfg, updated)
        srv.EventBroker.publish('boards.review', {
            'op': 'verify_failed', 'board_id': board_id,
            'item': str(item_id),
        })
    return updated


def attach_pr(srv, board_id, item_id, pr_info, *, row=None, run_id='',
              reopen_open=False, reopen_disposition=None, reason=''):
    """Attach linked Pull Request metadata to a review record (#1031)."""
    BRM = srv.BoardReviewManager
    if not board_id or not item_id:
        return None
    book = BRM._book(board_id)
    existing = book.get(item_id)
    if existing is None:
        row = row or {}
        rec = b_review.new_record(
            board_id,
            {'id': str(item_id), 'key': row.get('key', ''),
             'title': row.get('title', ''), 'url': row.get('url', '')},
            content_hash=row.get('content_hash', ''),
            run_id=run_id, task_id=row.get('task_id', ''))
        if row.get('disposition'):
            rec['disposition'] = row['disposition']
        if row.get('reason'):
            rec['reason'] = str(row['reason'])[:b_review.MAX_REASON]
        if row.get('verification'):
            b_review.attach_verification(rec, row['verification'])
        book.put(rec)
    outcome = {}

    def mutate(rec):
        if pr_info is not None:
            b_review.attach_pr(rec, pr_info)
        if reopen_open and rec.get('state') in ('rejected', 'sent_back'):
            # A reviewer turned this down (#1058). A PR opened afterwards
            # must not undo that and put the card back in the queue.
            outcome['declined'] = True
        elif reopen_open:
            rec['state'] = 'pending'
            rec['result'] = None
            if reopen_disposition:
                rec['disposition'] = reopen_disposition
            elif not rec.get('disposition'):
                rec['disposition'] = 'needs_review'
            if reason:
                rec['reason'] = reason[:b_review.MAX_REASON]

    updated, _ = book.update(item_id, mutate)
    if reopen_open and updated and not outcome.get('declined'):
        cfg = srv.BoardsManager.get(board_id) or {'id': board_id}
        BRM._notify_if_waiting(cfg, updated)
        srv.EventBroker.publish('boards.review', {
            'op': 'pr_ready', 'board_id': board_id,
            'item': str(item_id),
        })
    return updated


_PULL_URL = re.compile(r'^https://github\.com/([^/]+/[^/]+)/pull/(\d+)(?:[/?#]|$)')


def _merged_on_github(srv, pr_rec):
    """`pr_rec` completed and marked merged when GitHub says the PR was merged
    there, else None. Only for a record that cannot be merged through the
    head-SHA guard: one saved before `repo` (or `head_sha`) was stored beside
    the PR. Its repo and number come from the PR URL, as the clients do."""
    m = _PULL_URL.match(str(pr_rec.get('url') or ''))
    repo = pr_rec.get('repo') or (m.group(1) if m else '')
    number = pr_rec.get('number')
    number = number if number is not None else (int(m.group(2)) if m else None)
    if not repo or number is None:
        return None
    try:
        status = srv.build_publisher().github.pr_status(repo, number)
    except Exception as e:  # GitHub down: refuse as before, nothing written
        print(f'[factory] PR state check for {repo}#{number} failed: {e}',
              file=sys.stderr)
        return None
    if not status.get('merged'):
        return None
    return {**pr_rec, 'repo': repo, 'number': number, 'merged': True,
            'state': 'merged'}


def approve_staged(srv, cfg, item_id, *, content_hash, approval_id, actor='',
                   proposal_digest=None, merge_pr=False, pr_head_sha=None,
                   merge_method='squash'):
    """Three-phase claim / write / record approval with optional PR merge (#1031)."""
    BM = srv.BoardsManager
    BRM = srv.BoardReviewManager
    book = BRM._book(cfg['id'])
    record = book.get(item_id)
    if not record or not record.get('item_id'):
        return None, b_review.ReviewError(
            'not_found', f'nothing is staged against item {item_id!r}')
    if merge_pr and merge_method not in b_factory.MERGE_METHODS:
        return None, b_review.ReviewError(
            'bad_merge_method',
            f'merge_method must be one of {", ".join(b_factory.MERGE_METHODS)}')

    # Replay short-circuit BEFORE re-fetching the board: closing the source
    # issue on merge removes it from an open-issues listing (e.g. GitHub
    # `state=open`), so a retry of the same approval_id must still replay
    # cleanly instead of failing with `item_gone` (#1083).
    if (b_review.valid_approval_id(approval_id)
            and record.get('approval_id')
            and record['approval_id'] == approval_id):
        return {'replayed': True, 'result': record.get('result')}, None

    listing, err = BM.fetch(cfg)
    if err:
        return None, b_review.ReviewError('fetch_failed', err)
    item = next((i for i in listing['items']
                 if str(i['id']) == str(item_id)), None)
    if item is None:
        detail = f'item {item_id!r} is no longer on this board'
        if not listing['complete']:
            detail += (f' (the listing was INCOMPLETE — '
                       f'{listing["truncation_reason"]} — so it may exist '
                       f'beyond what we could read)')
        return None, b_review.ReviewError('item_gone', detail)
    fresh_hash = b_engine.content_hash(item)

    # A PR merged on GitHub directly is approved with merge_pr so that
    # close-on-merge runs. A record without a repo or head SHA cannot pass the
    # merge guards below, so GitHub is asked first: if it says merged, there
    # is nothing left to guard, and the approval proceeds as already merged.
    stored_pr = record.get('pr') if isinstance(record.get('pr'), dict) else {}
    merged_pr = (_merged_on_github(srv, stored_pr)
                 if merge_pr and stored_pr.get('url') and not stored_pr.get('merged')
                 and not (stored_pr.get('repo') and stored_pr.get('head_sha'))
                 else None)

    outcome = {}

    def claim(rec):
        expected_sha = (str(pr_head_sha or '')
                        if merge_pr and merged_pr is None else None)
        if merge_pr and merged_pr is None:
            pr_rec = rec.get('pr') or {}
            if not pr_rec.get('repo') or pr_rec.get('number') is None:
                outcome['error'] = b_review.ReviewError(
                    'no_pr', 'this review item has no linked Pull Request to merge')
                return False
        try:
            verdict, stored = b_review.check_approvable(
                rec, echoed_hash=content_hash, fresh_hash=fresh_hash,
                approval_id=approval_id, expected_pr_head_sha=expected_sha)
        except b_review.ReviewError as e:
            outcome['error'] = e
            return False
        if verdict == 'replay':
            outcome['replay'] = stored
            return False
        try:
            check_decidable(srv, rec)
            b_review.check_proposal(rec, proposal_digest)
        except b_review.ReviewError as e:
            outcome['error'] = e
            return False
        b_review.consume(
            rec, approval_id, state='approved', decided_by=actor,
            result={'ok': None, 'status': 'in_flight'})
        outcome['pending'] = [a for a in rec['actions']
                              if a.get('state') == 'pending']
        if merge_pr:
            pr_rec = rec.get('pr') or {}
            if merged_pr is not None:
                outcome['pr_already_merged'] = dict(merged_pr)
            elif not pr_rec.get('merged'):
                outcome['pr'] = dict(pr_rec)
            else:
                outcome['pr_already_merged'] = dict(pr_rec)

    _rec, wrote = book.update(item_id, claim)
    if 'error' in outcome:
        return None, outcome['error']
    if 'replay' in outcome:
        return {'replayed': True, 'result': outcome['replay']}, None
    if not wrote:
        return None, b_review.ReviewError(
            'conflict', 'this item was decided by another approval')

    ok = True
    pr_merge_result = None
    if merge_pr and outcome.get('pr'):
        pr_target = outcome['pr']
        try:
            mres = srv.build_publisher().github.merge_pr(
                pr_target['repo'], pr_target['number'],
                head_sha=pr_target['head_sha'], method=merge_method)
            merged_ok = bool(mres.get('merged'))
            pr_merge_result = {
                'ok': merged_ok,
                'merged': merged_ok,
                'sha': mres.get('sha') or '',
                'number': pr_target['number'],
                'url': pr_target.get('url') or '',
                'error': '' if merged_ok else (mres.get('message') or 'merge did not complete'),
            }
            if merged_ok:
                BRM.log_factory_event(
                    cfg['id'], item_id, state='pr_merged',
                    run_id=record.get('run_id') or '',
                    extra={'ok': True, 'pr_number': pr_target['number']})
            else:
                ok = False
        except Exception as e:
            ok = False
            pr_merge_result = {
                'ok': False, 'merged': False, 'sha': '',
                'number': pr_target['number'],
                'url': pr_target.get('url') or '',
                'error': str(e),
            }
    elif merge_pr and outcome.get('pr_already_merged'):
        pr_prev = outcome['pr_already_merged']
        pr_merge_result = {
            'ok': True, 'merged': True,
            'sha': pr_prev.get('merge_sha') or pr_prev.get('head_sha') or '',
            'number': pr_prev.get('number'),
            'url': pr_prev.get('url') or '',
            'already_merged': True, 'error': '',
        }

    limiter = BM.limiter_for(cfg)
    results = []
    linked_pr = (
        pr_merge_result
        or outcome.get('pr')
        or outcome.get('pr_already_merged')
        or (record.get('pr') if isinstance(record.get('pr'), dict) else None)
    )
    pr_was_merged = bool(
        (pr_merge_result and pr_merge_result.get('merged'))
        or (linked_pr and linked_pr.get('merged'))
    )
    if ok:
        for staged in outcome.get('pending', []):
            params = dict(staged['params'] or {})
            if (staged.get('action') == 'comment'
                    and linked_pr
                    and isinstance(params.get('body'), str)):
                params['body'] = b_factory.annotate_comment_with_pr(
                    params['body'], linked_pr, merged=pr_was_merged)
            res, err = BM.run_action(
                cfg, item, staged['action'], params, limiter=limiter)
            entry = {'id': staged['id'], 'action': staged['action'],
                     'ok': bool(res and res.get('ok')), 'error': err or '',
                     'result': res}
            results.append(entry)
            if not entry['ok']:
                ok = False
                break

    item_close_result = None
    if ok and merge_pr and pr_merge_result and pr_merge_result.get('merged'):
        run_cfg = (srv.BoardRunsManager.get(record['run_id'])
                   if record.get('run_id') else None)
        should_close, close_params, skip_reason, skip_msg = (
            b_factory.resolve_close_on_merge(
                cfg, run_cfg=run_cfg, staged_actions=results))
        if should_close:
            cres, cerr = BM.run_action(
                cfg, item, 'set_status', close_params, limiter=limiter)
            close_ok = bool(cres and cres.get('ok'))
            err_text = '' if close_ok else (cerr or 'set_status failed')
            item_close_result = {
                'attempted': True,
                'closed': close_ok,
                'action': 'set_status',
                'params': close_params,
                'error': err_text,
                'message': (
                    'Source issue closed.' if close_ok
                    else f'PR merged, but closing the source issue failed: {err_text}'
                ),
                'result': cres,
            }
            if not close_ok:
                ok = False
        else:
            item_close_result = {
                'attempted': False,
                'closed': False,
                'skipped_reason': skip_reason,
                'error': '',
                'message': skip_msg,
            }

    final = {'ok': ok, 'actions': results, 'status': 'done' if ok else 'partial'}
    if pr_merge_result is not None:
        final['pr_merge'] = pr_merge_result
    if item_close_result is not None:
        final['item_close'] = item_close_result

    def store(rec):
        rec['result'] = final
        if pr_merge_result is not None and isinstance(rec.get('pr'), dict):
            rec['pr'] = b_factory.normalize_pr_info(
                rec['pr'],
                merged=bool(pr_merge_result.get('merged')),
                merge_sha=pr_merge_result.get('sha') or '',
                merge_error=pr_merge_result.get('error') or '')
        by_id = {r['id']: r for r in results}
        for staged in rec.get('actions') or []:
            res = by_id.get(staged['id'])
            if res is None:
                continue
            staged['state'] = 'done' if res['ok'] else 'failed'
            staged['result'] = res
        if not ok:
            rec['state'] = 'partial'
        rec['updated_at'] = time.time()

    stored_rec, _ = book.update(item_id, store)
    BRM._log_decision(cfg['id'], stored_rec,
                      state='approved' if ok else 'partial', ok=ok)
    BRM.notify_done(cfg['id'], item_id)
    srv.EventBroker.publish('boards.review', {
        'op': 'approve', 'board_id': cfg['id'], 'item': str(item_id), 'ok': ok})
    return {'replayed': False, 'result': final}, None
