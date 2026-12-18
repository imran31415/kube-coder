"""Software Factory helpers — deterministic verification gate, PR delivery,
and Factory throughput metrics (#1029, #1030, #1031, #1032).

Purity: every helper here is a pure function over plain dicts (no HTTP, no
filesystem paths, no server imports), following the same split as
`boards.runs` and `boards.review`. `BoardRunsManager` and `BoardReviewManager`
in `server.py` hold the impure wiring to `check_registry` and `build_publish`.
"""

import time

# ── constants & bounds ─────────────────────────────────────────────────────

DEFAULT_MAX_CHECK_RETRIES = 2
MAX_CHECK_RETRIES = 5

# Code delivery modes for repo-backed runs (#1031).
#   branch   — agent commits on its isolated branch only (existing behavior)
#   pr_draft — push branch & open a draft GitHub PR via build_publish
#   pr       — push branch & open a ready GitHub PR via build_publish
DELIVER_MODES = ('branch', 'pr_draft', 'pr')
PR_DELIVER_MODES = ('pr_draft', 'pr')
DEFAULT_DELIVER = 'branch'

MERGE_METHODS = ('squash', 'merge', 'rebase')
DEFAULT_MERGE_METHOD = 'squash'

MAX_CHECK_TAIL_CHARS = 2000
MAX_RETRY_PROMPT_TAIL = 1500
MAX_STORED_CHECKS = 32


# ── run config validation ──────────────────────────────────────────────────

def validate_factory_config(data, *, has_workdir=False, isolate=False):
    """`(cfg, errors)` for a run's Software Factory settings (#1030, #1031).

    Defaults are strictly backward-compatible:
    - `verify` defaults to `True` for repo-backed runs (`has_workdir=True`)
      and `False` for tracker-only runs. When no confirmed checks exist for the
      repo, the gate resolves to `state='none'` and passes without blocking.
    - `max_check_retries` defaults to `2` (0..5).
    - `deliver` defaults to `'branch'`.
    """
    data = data if isinstance(data, dict) else {}
    errors = []

    raw_verify = data.get('verify')
    if raw_verify is None:
        verify = bool(has_workdir)
    elif isinstance(raw_verify, bool):
        verify = raw_verify
    else:
        errors.append('verify must be true or false')
        verify = False

    if verify and not has_workdir:
        errors.append('verify requires a workdir: deterministic checks run '
                      'inside a repository checkout')

    raw_retries = data.get('max_check_retries')
    if raw_retries is None:
        max_check_retries = DEFAULT_MAX_CHECK_RETRIES
    elif isinstance(raw_retries, bool) or not isinstance(raw_retries, int):
        errors.append(f'max_check_retries must be an integer between 0 and '
                      f'{MAX_CHECK_RETRIES}')
        max_check_retries = DEFAULT_MAX_CHECK_RETRIES
    elif not (0 <= raw_retries <= MAX_CHECK_RETRIES):
        errors.append(f'max_check_retries must be an integer between 0 and '
                      f'{MAX_CHECK_RETRIES}')
        max_check_retries = DEFAULT_MAX_CHECK_RETRIES
    else:
        max_check_retries = raw_retries

    raw_deliver = data.get('deliver')
    if raw_deliver in (None, ''):
        deliver = DEFAULT_DELIVER
    elif not isinstance(raw_deliver, str) or raw_deliver not in DELIVER_MODES:
        errors.append(f'deliver must be one of {", ".join(DELIVER_MODES)}')
        deliver = DEFAULT_DELIVER
    else:
        deliver = raw_deliver

    if deliver in PR_DELIVER_MODES and not (has_workdir and isolate):
        errors.append(f'deliver={deliver!r} requires workdir with isolate=true '
                      f'so each ticket pushes its own branch')

    raw_close = data.get('close_on_merge')
    close_on_merge = None
    if raw_close is not None:
        if isinstance(raw_close, bool):
            close_on_merge = raw_close
        else:
            errors.append('close_on_merge must be true or false')

    out = {
        'verify': verify,
        'max_check_retries': max_check_retries,
        'deliver': deliver,
    }
    if close_on_merge is not None:
        out['close_on_merge'] = close_on_merge
    return out, errors


def resolve_close_on_merge(cfg, *, run_cfg=None, staged_actions=None):
    """Decide whether and how to close the source item after a PR merge (#1083).

    Returns `(should_run, params, skipped_reason, message)`:
    - `should_run=True`: call the connector's `set_status` action with `params`.
    - `should_run=False`: skip closing; `skipped_reason` is one of
      `'disabled'`, `'already_staged'`, `'no_set_status'`, `'unconfigured'`,
      and `message` is human-readable for the review card / API result.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    review = cfg.get('review') if isinstance(cfg.get('review'), dict) else {}

    # Run-level explicit setting overrides board-level setting; default is ON
    # whenever a PR is merged.
    enabled = True
    if isinstance(run_cfg, dict) and isinstance(run_cfg.get('close_on_merge'), bool):
        enabled = run_cfg['close_on_merge']
    elif isinstance(review.get('close_on_merge'), bool):
        enabled = review['close_on_merge']

    if not enabled:
        return (False, None, 'disabled',
                'PR merged — source issue was left open (close_on_merge is off).')

    for entry in (staged_actions or []):
        if isinstance(entry, dict) and entry.get('action') == 'set_status' and entry.get('ok'):
            return (False, None, 'already_staged',
                    'Source issue status was already updated by a staged action.')

    actions = cfg.get('actions') if isinstance(cfg.get('actions'), dict) else {}
    set_status = actions.get('set_status')
    if not isinstance(set_status, dict):
        return (False, None, 'no_set_status',
                'PR merged — source issue was not closed because this connector '
                'has no set_status action.')

    explicit = review.get('close_params')
    if isinstance(explicit, dict) and explicit:
        return True, dict(explicit), '', ''

    declared = set_status.get('params') if isinstance(set_status.get('params'), dict) else {}
    vendor = str(cfg.get('vendor') or '').lower()
    if vendor == 'github' or 'state' in declared:
        params = {'state': 'closed'}
        if not declared or 'state_reason' in declared:
            params['state_reason'] = 'completed'
        return True, params, '', ''

    if vendor == 'zendesk' and (not declared or 'status' in declared):
        return True, {'status': 'solved'}, '', ''

    return (False, None, 'unconfigured',
            'PR merged — source issue was not closed (set review.close_params '
            'with your tracker\'s done status to close automatically).')


# ── verification gate (#1030) ──────────────────────────────────────────────

def compact_verification(check_result, *, attempt=1,
                         max_retries=DEFAULT_MAX_CHECK_RETRIES, now=None):
    """Normalize a `check_registry` result into a bounded, durable record.

    `timed_out` is NEVER treated as `passed`. `first_pass` is `None` when no
    checks were configured (`state == 'none'`), so an unconfigured repo never
    inflates or depresses `first_pass_check_rate`.
    """
    now = time.time() if now is None else now
    res = check_result if isinstance(check_result, dict) else {}
    state = str(res.get('state') or 'none')
    if state not in ('passed', 'failed', 'timed_out', 'none'):
        state = 'failed'

    attempt = max(1, int(attempt or 1))
    max_retries = max(0, int(max_retries or 0))

    compact_results = []
    for entry in (res.get('results') or [])[:MAX_STORED_CHECKS]:
        if not isinstance(entry, dict):
            continue
        compact_results.append({
            'name': str(entry.get('name') or ''),
            'kind': str(entry.get('kind') or 'test'),
            'required': bool(entry.get('required', True)),
            'status': str(entry.get('status') or 'unknown'),
            'exit_code': entry.get('exit_code'),
            'timed_out': bool(entry.get('timed_out')),
            'duration_ms': int(entry.get('duration_ms') or 0),
            'tail': str(entry.get('tail') or '')[:MAX_CHECK_TAIL_CHARS],
        })

    blocking = []
    for item in (res.get('blocking_failures') or [])[:MAX_STORED_CHECKS]:
        if not isinstance(item, dict):
            continue
        blocking.append({
            'name': str(item.get('name') or ''),
            'kind': str(item.get('kind') or 'test'),
            'status': str(item.get('status') or 'failed'),
            'exit_code': item.get('exit_code'),
            'timed_out': bool(item.get('timed_out')),
            'tail': str(item.get('tail') or '')[:MAX_CHECK_TAIL_CHARS],
        })

    if state == 'none':
        first_pass = None
    elif state == 'passed':
        first_pass = (attempt == 1)
    else:
        first_pass = False

    return {
        'state': state,
        'source': str(res.get('source') or 'none'),
        'attempt': attempt,
        'max_retries': max_retries,
        'first_pass': first_pass,
        'ran_at': float(res.get('ran_at') or now),
        'results': compact_results,
        'blocking_failures': blocking,
        'error': str(res.get('error') or ''),
    }


def check_retry_decision(verification, *, retries_used,
                         max_retries=DEFAULT_MAX_CHECK_RETRIES):
    """Decide what happens after deterministic checks run.

    Returns:
      - `'pass'`      when state is `'passed'` or `'none'`
      - `'retry'`     when state is `'failed'` or `'timed_out'` and retries remain
      - `'exhausted'` when state is `'failed'` or `'timed_out'` and retries are spent
    """
    state = (verification or {}).get('state') or 'none'
    if state in ('passed', 'none'):
        return 'pass'
    if int(retries_used or 0) < int(max_retries or 0):
        return 'retry'
    return 'exhausted'


# ── what a run still owes an item before review (#1058) ───────────────────

#: Dispositions the Factory verifies and delivers. Anything else (`blocked`,
#: `needs_rescoping`, …) gets no checks and no PR, so it goes straight to a
#: human.
DELIVERY_DISPOSITIONS = ('completed', 'needs_review')

#: Run-item states in which the run still holds the item.
_HELD_STATES = ('claimed', 'working')


def will_verify(run):
    """Whether this run runs project checks on a delivered item."""
    run = run or {}
    return bool(run.get('verify') and run.get('workdir'))


def will_deliver_pr(run):
    """Whether this run pushes the item branch and opens a PR."""
    run = run or {}
    return bool(run.get('deliver') in PR_DELIVER_MODES
                and run.get('workdir') and run.get('isolate'))


def owed_delivery(run, row):
    """What the run still owes an item before a human can decide it (#1058).

    Returns `'agent'` (it has not reported yet), `'checks'` (the project checks
    have not passed yet) or `'pr'` (the PR is not open yet), or `None` once
    nothing is owed. A decision made before then is a decision about work
    nobody has checked: an approval posts a comment the checks may disprove,
    and a rejection is overtaken by the PR the run opens anyway.

    Nothing is owed by a run that has stopped (it will never deliver), for an
    item it no longer holds, or for a disposition that gets no checks or PR.
    """
    if not run or not row or run.get('status') != 'running':
        return None
    if row.get('state') not in _HELD_STATES:
        return None
    verify, pr = will_verify(run), will_deliver_pr(run)
    if not (verify or pr):
        return None
    awaiting_retry = bool(row.get('awaiting_check_retry'))
    disposition = row.get('disposition') or (
        row.get('pre_verify_disposition') if awaiting_retry else None)
    if not disposition:
        return 'agent'
    if disposition not in DELIVERY_DISPOSITIONS:
        return None
    if verify and (awaiting_retry or not row.get('verification')):
        return 'checks'
    if verify and check_retry_decision(
            row.get('verification'), retries_used=0, max_retries=0) != 'pass':
        # Checks are exhausted: the item goes back to a human without a PR.
        return None
    if pr and not row.get('pr'):
        return 'pr'
    return None


def failure_summary(verification):
    """One-line human-readable summary of blocking check failures."""
    v = verification or {}
    state = v.get('state') or 'failed'
    if v.get('error') and not v.get('blocking_failures'):
        return f'Verification {state}: {v["error"]}'
    failures = v.get('blocking_failures') or [
        r for r in (v.get('results') or [])
        if r.get('required', True) and r.get('status') in ('failed', 'timed_out')
    ]
    if not failures:
        return f'Verification {state}'
    parts = []
    for f in failures[:6]:
        name = f.get('name') or 'check'
        if f.get('timed_out') or f.get('status') == 'timed_out':
            parts.append(f'{name} (timed out)')
        elif f.get('exit_code') is not None:
            parts.append(f'{name} (exit {f["exit_code"]})')
        else:
            parts.append(f'{name} ({f.get("status") or "failed"})')
    more = f' +{len(failures) - 6} more' if len(failures) > 6 else ''
    return f'Verification {state}: ' + ', '.join(parts) + more


def format_check_retry_prompt(verification, *, attempt, max_retries):
    """Build the follow-up instruction sent back to an agent after check failure."""
    v = verification or {}
    failures = v.get('blocking_failures') or [
        r for r in (v.get('results') or [])
        if r.get('required', True) and r.get('status') in ('failed', 'timed_out')
    ]
    lines = [
        f'Automated verification failed (attempt {attempt} of {max_retries + 1}).',
        'Fix the failing checks in this worktree, commit your fix on the branch, '
        'and report your updated disposition when done.',
        '',
    ]
    if v.get('error') and not failures:
        lines.append(f'Error: {v["error"]}')
    for f in failures[:6]:
        name = f.get('name') or 'check'
        kind = f.get('kind') or 'test'
        if f.get('timed_out') or f.get('status') == 'timed_out':
            detail = 'TIMED OUT'
        elif f.get('exit_code') is not None:
            detail = f'exit code {f["exit_code"]}'
        else:
            detail = f.get('status') or 'failed'
        lines.append(f'### Check `{name}` ({kind}) — {detail}')
        tail = (f.get('tail') or '').strip()
        if tail:
            if len(tail) > MAX_RETRY_PROMPT_TAIL:
                tail = '...\n' + tail[-MAX_RETRY_PROMPT_TAIL:]
            lines.append('```')
            lines.append(tail)
            lines.append('```')
        lines.append('')
    return '\n'.join(lines).strip()


# ── PR delivery helpers (#1031, #1070) ─────────────────────────────────────

FACTORY_BODY_START = '<!-- kc-factory:start -->'
FACTORY_BODY_END = '<!-- kc-factory:end -->'

PR_DELIVERY_PREAMBLE = (
    "[System: After verification passes, the Factory automatically pushes "
    "this branch and opens or updates a GitHub Pull Request. Do NOT write "
    "that changes are 'not pushed', 'pending PR', or 'not merged' in your "
    "board_report reason/summary or in any staged ticket comment, and do not "
    "ask the reviewer whether to push or open a PR — the server appends the "
    "real PR link and merge status automatically when publishing. Focus your "
    "summary and staged comment on what changed and how it was verified.]\n\n"
)


def annotate_comment_with_pr(body, pr_info, *, merged=False):
    """Append authoritative PR / merge status to a staged issue comment (#1070)."""
    text = (body or '').rstrip()
    if not isinstance(pr_info, dict):
        return text
    number = pr_info.get('number')
    url = str(pr_info.get('url') or pr_info.get('html_url') or '').strip()
    if number is None and not url:
        return text
    ref = f'#{number}' if number is not None else url
    if url and number is not None:
        link = f'#{number} ({url})'
    else:
        link = ref
    footer = f'Merged in {link}' if merged else f'PR: {link}'
    # Avoid duplicating if the footer or exact PR link is already present.
    if footer in text:
        return text
    if not merged and url and url in text:
        return text
    if not text:
        return footer
    return f'{text}\n\n{footer}'


def merge_factory_pr_body(existing_body, new_factory_body):
    """Replace only the Factory-managed block in a PR description (#1070).

    If a human added text before or after the Factory markers, their text is
    preserved untouched. If a human edited/replaced the description and removed
    the markers, their text is kept at the top and the updated Factory block is
    appended below instead of overwriting their description.
    """
    existing = existing_body or ''
    incoming = (new_factory_body or '').strip()
    if not incoming:
        return existing
    if FACTORY_BODY_START in existing and FACTORY_BODY_END in existing:
        start = existing.index(FACTORY_BODY_START)
        end = existing.index(FACTORY_BODY_END, start)
        before = existing[:start]
        after = existing[end + len(FACTORY_BODY_END):]
        return f'{before}{incoming}{after}'
    if not existing.strip():
        return incoming
    return f'{existing.rstrip()}\n\n{incoming}'


def build_pr_copy(row, *, board_cfg=None, verification=None, commit_subject=''):
    """Default PR title and marker-bounded body for a Factory run item."""
    key = (row.get('key') or row.get('id') or '').strip()
    preferred = (row.get('pr_title') or commit_subject or row.get('title') or 'Factory change').strip()
    prefix = f'[{key}] ' if key and key not in preferred else ''
    title = (prefix + preferred)[:240]

    body_lines = [FACTORY_BODY_START]
    item_url = (row.get('url') or '').strip()
    if item_url:
        body_lines.append(f'Source item: {item_url}')
    elif key:
        body_lines.append(f'Source item: {key}')
    # Auto-link GitHub issues when the board key is numeric (#123).
    if key.isdigit() and ((board_cfg or {}).get('template_id') == 'github'
                          or 'github.com' in item_url):
        body_lines.append(f'Refs #{key}')
    reason = (row.get('reason') or '').strip()
    if reason:
        body_lines.extend(['', '## Summary', reason[:2000]])
    if verification and verification.get('state') not in (None, 'none'):
        body_lines.extend([
            '',
            '## Factory Verification',
            f'- State: `{verification.get("state")}` '
            f'(attempt {verification.get("attempt", 1)})',
        ])
        for r in (verification.get('results') or [])[:12]:
            status = r.get('status') or 'unknown'
            body_lines.append(f'- `{r.get("name", "")}` ({r.get("kind", "test")}): `{status}`')
    body_lines.append(FACTORY_BODY_END)
    return title, '\n'.join(body_lines).strip()


def normalize_pr_info(pr, *, merged=False, merge_sha='', merge_error=''):
    """Compact PR record stored on both the run item and the review card."""
    if not isinstance(pr, dict):
        return None
    out = {
        'number': pr.get('number'),
        'url': str(pr.get('url') or pr.get('html_url') or ''),
        'repo': str(pr.get('repo') or ''),
        'state': 'merged' if merged else str(pr.get('state') or 'open'),
        'draft': bool(pr.get('draft')),
        'head_sha': str(pr.get('head_sha') or ''),
        'merged': bool(merged or pr.get('merged')),
        'merge_sha': str(merge_sha or pr.get('merge_sha') or ''),
        'merge_error': str(merge_error or pr.get('merge_error') or ''),
        'ci_state': str(pr.get('ci_state') or ''),
        'mergeable_state': str(pr.get('mergeable_state') or ''),
    }
    return out


# ── Factory throughput metrics (#1032) ─────────────────────────────────────

def aggregate_factory_metrics(entries, *, runs=None):
    """Compute Software Factory throughput KPIs from the append-only ledger
    and local run records (zero outbound vendor calls).

    Rates are `None` (never `0`) when their denominator is zero, matching
    `BoardMetricsManager`'s honesty rule.
    """
    verified_total = 0
    verified_passed = 0
    verified_first_pass = 0
    prs_opened = 0
    prs_merged = 0
    shipped = 0

    for e in entries or ():
        if not isinstance(e, dict):
            continue
        state = e.get('state')
        if state == 'verified':
            v_state = e.get('verification_state') or ('passed' if e.get('ok') else 'failed')
            if v_state == 'none':
                continue
            verified_total += 1
            if e.get('ok') or v_state == 'passed':
                verified_passed += 1
            if e.get('first_pass') is True:
                verified_first_pass += 1
        elif state == 'pr_opened':
            prs_opened += 1
        elif state == 'pr_merged':
            prs_merged += 1
        elif state in ('approved', 'partial'):
            if e.get('ok', True) or state == 'approved':
                shipped += 1

    # Count live in-flight items from local run records (full or summary).
    in_flight = 0
    for run in runs or ():
        if not isinstance(run, dict) or run.get('status') != 'running':
            continue
        items = run.get('items')
        if isinstance(items, dict):
            for row in items.values():
                if row.get('state') in ('claimed', 'working'):
                    in_flight += 1
        elif isinstance(run.get('counts'), dict):
            c = run['counts']
            in_flight += int(c.get('claimed') or 0) + int(c.get('working') or 0)

    return {
        'in_flight': in_flight,
        'shipped': max(shipped, prs_merged),
        'verified_total': verified_total,
        'verified_passed': verified_passed,
        'verified_first_pass': verified_first_pass,
        'first_pass_check_rate': (
            (verified_first_pass / verified_total) if verified_total else None
        ),
        'check_pass_rate': (
            (verified_passed / verified_total) if verified_total else None
        ),
        'prs_opened': prs_opened,
        'prs_merged': prs_merged,
    }
