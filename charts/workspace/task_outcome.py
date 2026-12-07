"""Build outcome records, deterministic trace cross-checking, and failure
classification (#951).

Part of the harness-evidence epic (#948, arXiv:2605.13357 P3: completion bound
to evidence, P4: attribution before recovery).

Separates **evidence quality** from **process exit status**:

* A tmux session exiting 0 (`status == 'completed'`) does NOT make a Build
  verified. Without an explicit ``report_outcome`` whose claimed checks match
  the ``tool_trace.jsonl`` (#950) after the last edit, it is labelled
  ``unverified_success``, never verified.
* Every failure carries a deterministic ``failure_class`` (agent-reported on
  non-done claims, or server-classified for launch failures, undelivered
  prompts, pod restarts, non-zero exits, and user kills).
* Pure and deterministic: zero LLM classifiers. Shared by ``server.py``,
  ``mcp_agent_orchestrator.py``, ``build_publish.py``, and ``handlers/tasks.py``.
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ── vocabularies (fixed, low-cardinality — also used by Prometheus) ──────────

#: Outcome quality labels (P3). Fixed vocabulary exported as
#: ``kubecoder_task_outcomes{label=...}``.
OUTCOME_LABELS: Tuple[str, ...] = (
    'autonomous_verified_success',
    'assisted_verified_success',
    'unverified_success',
    'failed',
    'unsafe_invalid',
)

VERIFIED_LABELS = frozenset({
    'autonomous_verified_success',
    'assisted_verified_success',
})

#: Agent-reportable claims in ``report_outcome``.
CLAIMS: Tuple[str, ...] = ('done', 'partial', 'blocked', 'failed')

#: Requirement statuses in ``report_outcome.requirements[]``.
REQ_STATUSES: Tuple[str, ...] = ('met', 'unmet', 'unverified')

#: Failure classes reported by agents (P4).
AGENT_FAILURE_CLASSES: Tuple[str, ...] = (
    'context', 'tool', 'feedback', 'verify',
    'recovery', 'entropy', 'model', 'unknown',
)

#: Server-side failure classes for non-agent failures.
SERVER_FAILURE_CLASSES: Tuple[str, ...] = ('harness', 'infra', 'intervention')

#: Complete fixed failure-class vocabulary exported as
#: ``kubecoder_task_failures{class=...}``.
FAILURE_CLASSES: Tuple[str, ...] = AGENT_FAILURE_CLASSES + SERVER_FAILURE_CLASSES

# Bounds so untrusted agent reports cannot bloat task.json.
MAX_REQUIREMENTS = 50
MAX_CHECKS = 50
MAX_LIMITATIONS = 30
MAX_EVIDENCE_PER_REQ = 12
MAX_TEXT_LEN = 500
MAX_CMD_LEN = 300
MAX_ATTRIBUTION_LEN = 1000

_WS_RE = re.compile(r'\s+')
_CMD_SPLIT_RE = re.compile(r'(?:\r?\n|&&|\|\||;)')


class OutcomeError(ValueError):
    """Raised when a ``report_outcome`` payload fails deterministic validation."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _clip(v: Any, limit: int = MAX_TEXT_LEN) -> str:
    if not isinstance(v, str):
        return ''
    s = v.strip()
    return s if len(s) <= limit else s[:limit - 1] + '…'


def _norm_cmd(cmd: str) -> str:
    return _WS_RE.sub(' ', (cmd or '').strip())


# ── validation & normalization ───────────────────────────────────────────────

def validate_report(payload: Any, *, now: Optional[float] = None) -> Dict[str, Any]:
    """Validate and normalize a ``report_outcome`` payload.

    Enforces:
    * ``claim`` in ``('done', 'partial', 'blocked', 'failed')``.
    * When ``claim != 'done'``, both ``failure_class`` (in ``FAILURE_CLASSES``)
      and non-empty ``attribution`` are required.
    * Bounded lists and string lengths.
    """
    if not isinstance(payload, dict):
        raise OutcomeError('invalid_payload', 'outcome payload must be a JSON object')

    claim = str(payload.get('claim') or '').strip().lower()
    if claim not in CLAIMS:
        raise OutcomeError(
            'bad_claim',
            f'claim must be one of {", ".join(CLAIMS)}')

    raw_fc = payload.get('failure_class')
    failure_class = str(raw_fc).strip().lower() if isinstance(raw_fc, str) and raw_fc.strip() else None
    attribution = _clip(payload.get('attribution') or '', MAX_ATTRIBUTION_LEN)

    if failure_class is not None and failure_class not in FAILURE_CLASSES:
        raise OutcomeError(
            'bad_failure_class',
            f'failure_class must be one of {", ".join(FAILURE_CLASSES)}')

    if claim != 'done':
        if not failure_class:
            raise OutcomeError(
                'missing_failure_class',
                f'failure_class is required when claim={claim!r} '
                f'({", ".join(AGENT_FAILURE_CLASSES)})')
        if not attribution:
            raise OutcomeError(
                'missing_attribution',
                f'attribution is required when claim={claim!r} '
                '(observed X, expected Y, because Z)')

    # requirements[]
    raw_reqs = payload.get('requirements')
    if raw_reqs is not None and not isinstance(raw_reqs, list):
        raise OutcomeError('bad_requirements', 'requirements must be a list')
    requirements: List[Dict[str, Any]] = []
    for item in (raw_reqs or [])[:MAX_REQUIREMENTS]:
        if not isinstance(item, dict):
            raise OutcomeError('bad_requirements', 'each requirement must be an object')
        text = _clip(item.get('text') or '', MAX_TEXT_LEN)
        if not text:
            raise OutcomeError('bad_requirements', 'each requirement needs non-empty text')
        status = str(item.get('status') or 'unverified').strip().lower()
        if status not in REQ_STATUSES:
            raise OutcomeError(
                'bad_requirements',
                f'requirement status must be one of {", ".join(REQ_STATUSES)}')
        raw_ev = item.get('evidence')
        ev_list: List[str] = []
        if isinstance(raw_ev, list):
            ev_list = [_clip(str(e), MAX_CMD_LEN) for e in raw_ev[:MAX_EVIDENCE_PER_REQ]
                       if str(e).strip()]
        elif isinstance(raw_ev, str) and raw_ev.strip():
            ev_list = [_clip(raw_ev, MAX_CMD_LEN)]
        requirements.append({'text': text, 'evidence': ev_list, 'status': status})

    # checks[]
    raw_checks = payload.get('checks')
    if raw_checks is not None and not isinstance(raw_checks, list):
        raise OutcomeError('bad_checks', 'checks must be a list')
    checks: List[Dict[str, Any]] = []
    for item in (raw_checks or [])[:MAX_CHECKS]:
        if not isinstance(item, dict):
            raise OutcomeError('bad_checks', 'each check must be an object')
        cmd = _clip(item.get('cmd') or '', MAX_CMD_LEN)
        if not cmd:
            raise OutcomeError('bad_checks', 'each check needs a non-empty cmd')
        raw_ec = item.get('exit_code')
        if raw_ec is None:
            exit_code: Optional[int] = None
        elif isinstance(raw_ec, bool) or not isinstance(raw_ec, int):
            raise OutcomeError('bad_checks', 'check exit_code must be an integer or null')
        else:
            exit_code = raw_ec
        checks.append({
            'cmd': cmd,
            'exit_code': exit_code,
            'timed_out': bool(item.get('timed_out')),
        })

    # limitations[]
    raw_lims = payload.get('limitations')
    if raw_lims is not None and not isinstance(raw_lims, list):
        raise OutcomeError('bad_limitations', 'limitations must be a list')
    limitations = [
        _clip(str(x), MAX_TEXT_LEN) for x in (raw_lims or [])[:MAX_LIMITATIONS]
        if isinstance(x, str) and x.strip()
    ]

    ts = time.time() if now is None else float(now)
    return {
        'claim': claim,
        'requirements': requirements,
        'checks': checks,
        'limitations': limitations,
        'failure_class': failure_class,
        'attribution': attribution,
        'reported_at': ts,
    }


def report_from_disposition(
    disposition: str,
    *,
    reason: str = '',
    evidence: Optional[Dict[str, Any]] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Thin adapter mapping a Board ``report_disposition`` call onto the unified
    Build outcome report schema (#951 acceptance #4)."""
    disp = (disposition or '').strip().lower()
    ev = evidence if isinstance(evidence, dict) else {}
    ev_items: List[str] = []
    for k, v in list(ev.items())[:MAX_EVIDENCE_PER_REQ]:
        if v is not None and str(v).strip():
            ev_items.append(_clip(f'{k}: {v}', MAX_CMD_LEN))

    if disp == 'completed':
        claim = 'done'
        failure_class = None
        attribution = ''
    elif disp == 'blocked':
        claim = 'blocked'
        failure_class = 'feedback'
        attribution = _clip(reason or 'board item blocked', MAX_ATTRIBUTION_LEN)
    elif disp in ('failed', 'rejected'):
        claim = 'failed'
        failure_class = 'unknown'
        attribution = _clip(reason or f'board disposition: {disp}', MAX_ATTRIBUTION_LEN)
    else:  # needs_review / needs_rescoping
        claim = 'partial'
        failure_class = 'feedback'
        attribution = _clip(reason or f'board disposition: {disp}', MAX_ATTRIBUTION_LEN)

    payload: Dict[str, Any] = {
        'claim': claim,
        'requirements': [{
            'text': f'Board item disposition: {disp}',
            'evidence': ev_items,
            'status': 'met' if disp == 'completed' else 'unmet',
        }] if disp else [],
        'checks': [],
        'limitations': [],
        'failure_class': failure_class,
        'attribution': attribution,
    }
    report = validate_report(payload, now=now)
    report['source'] = 'board_disposition'
    report['disposition'] = disp
    return report


# ── server-side failure classification ───────────────────────────────────────

def classify_server_failure(meta: Dict[str, Any]) -> str:
    """Deterministic failure class for non-agent failures (P4 / #951 #3):
    * launch failure     -> 'tool'
    * undelivered prompt -> 'harness'
    * pod_restart        -> 'infra'
    * non-zero exit      -> 'tool'
    * killed by user     -> 'intervention'
    * fallback           -> 'unknown'
    """
    if not isinstance(meta, dict):
        return 'unknown'
    explicit = meta.get('failure_class')
    if isinstance(explicit, str) and explicit in FAILURE_CLASSES:
        return explicit
    status = meta.get('status') or ''
    if status == 'killed':
        return 'intervention'
    if status == 'terminated' or meta.get('termination_reason') == 'pod_restart':
        return 'infra'
    if meta.get('prompt_delivered') is False:
        return 'harness'
    exit_code = meta.get('exit_code')
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
        return 'tool'
    err = str(meta.get('error') or '').lower()
    if any(tok in err for tok in ('tmux', 'launch', 'spawn', 'exited with code')):
        return 'tool'
    if 'prompt' in err and ('deliver' in err or 'undeliver' in err):
        return 'harness'
    return 'unknown'


# ── trace cross-check ────────────────────────────────────────────────────────

def _cmd_matches_trace(claimed_cmd: str, trace_summary: str) -> bool:
    """True when ``claimed_cmd`` appears as a command in ``trace_summary``.

    Matches exact command, prefix with args, or one segment in a chained shell
    command (e.g. ``cd app && npm test`` matches ``npm test``) on token
    boundaries so short substrings cannot match inside unrelated words.
    """
    want = _norm_cmd(claimed_cmd)
    got = _norm_cmd(trace_summary)
    if not want or not got:
        return False
    if want == got:
        return True
    for seg in _CMD_SPLIT_RE.split(got):
        s = seg.strip()
        if not s:
            continue
        if s == want:
            return True
        if s.startswith(want + ' ') or s.endswith(' ' + want):
            return True
        if (' ' + want + ' ') in s:
            return True
    return False


def _trace_row_matches_check(
    row: Dict[str, Any],
    check: Dict[str, Any],
    last_edit_at: Optional[float],
) -> Tuple[bool, str]:
    """Check whether one ``tool_trace.jsonl`` row satisfies ``check``."""
    if row.get('action') != 'run' and row.get('tool') != 'Bash':
        return False, 'not_run'
    if not _cmd_matches_trace(check.get('cmd') or '', row.get('summary') or ''):
        return False, 'cmd_mismatch'

    # Must have run AT OR AFTER the last edit (edits invalidate prior runs).
    row_ts = row.get('ts_epoch')
    if last_edit_at is not None:
        if row_ts is None or float(row_ts) < float(last_edit_at):
            return False, 'before_last_edit'

    # A timeout or interruption is NEVER counted as a pass.
    if row.get('timed_out'):
        return False, 'timed_out'
    if row.get('interrupted'):
        return False, 'interrupted'

    want_ec = check.get('exit_code')
    row_is_err = bool(row.get('is_error')) or row.get('status') == 'error'
    row_ec = row.get('exit_code')

    if want_ec == 0:
        # Real Claude transcripts omit exit_code on success (exit_code is None
        # with is_error=False, status='ok'). Only an explicit non-zero or error
        # contradicts exit_code == 0.
        if row_is_err or row.get('status') == 'pending':
            return False, 'trace_errored'
        if row_ec is not None and row_ec != 0:
            return False, 'exit_code_mismatch'
        return True, 'matched'

    if want_ec is None:
        if row_is_err or row.get('status') == 'pending':
            return False, 'trace_errored'
        return True, 'matched'

    # Claimed non-zero exit code: match if trace recorded that exit code,
    # though a non-zero check never qualifies as a verified pass.
    if row_ec == want_ec:
        return False, 'nonzero_exit'
    return False, 'exit_code_mismatch'


def _has_human_intervention(meta: Dict[str, Any]) -> bool:
    """True when a human (`user`-actor) intervened substantively during the Build
    (follow-up, approval, resume, or send_back — #954). Automated interventions
    from `hypervisor`, `orchestrator`, etc. do not turn verified into assisted."""
    summary = meta.get('interventions_summary')
    if isinstance(summary, dict) and 'user_substantive' in summary:
        return bool(summary.get('user_substantive'))
    interventions = meta.get('interventions')
    if isinstance(interventions, list):
        for entry in interventions:
            if isinstance(entry, dict) and entry.get('actor') in ('human', 'user', None):
                return True
        return False
    followups = meta.get('followups')
    if isinstance(followups, list) and len(followups) > 0:
        for fu in followups:
            if isinstance(fu, dict) and fu.get('actor') not in (None, 'user', 'human'):
                continue
            return True
    return False


def _is_unsafe_entropy(meta: Dict[str, Any]) -> bool:
    """True when the entropy audit (#953) flagged unacknowledged test weakening."""
    audit = meta.get('entropy_audit')
    if not isinstance(audit, dict):
        return False
    if audit.get('acknowledged'):
        return False
    return bool(audit.get('test_weakening') or audit.get('unsafe'))


def _last_edit_epoch(meta: Dict[str, Any], trace_rows: Sequence[Dict[str, Any]]) -> Optional[float]:
    trace = meta.get('trace') if isinstance(meta.get('trace'), dict) else {}
    best = trace.get('last_edit_at')
    best_f = float(best) if isinstance(best, (int, float)) and not isinstance(best, bool) else None
    for row in trace_rows:
        if not isinstance(row, dict):
            continue
        if row.get('action') == 'edit':
            ts = row.get('ts_epoch')
            if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                if best_f is None or float(ts) > best_f:
                    best_f = float(ts)
    return best_f


def _detail_for(label: str, failure_class: Optional[str], meta: Dict[str, Any]) -> str:
    if label == 'autonomous_verified_success':
        return 'verified'
    if label == 'assisted_verified_success':
        return 'verified (assisted)'
    if label == 'unverified_success':
        return 'unverified'
    if label == 'unsafe_invalid':
        return 'unsafe · entropy'
    # failed
    status = meta.get('status') or ''
    if status == 'killed':
        return 'killed · intervention'
    if status == 'terminated':
        return 'terminated · infra'
    exit_code = meta.get('exit_code')
    parts = ['failed']
    if failure_class:
        parts.append(failure_class)
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
        parts.append(f'exit {exit_code}')
    return ' · '.join(parts)


def evaluate_outcome(
    meta: Dict[str, Any],
    trace_rows: Optional[Sequence[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Deterministically evaluate a Build's outcome record from ``meta`` and
    ``tool_trace.jsonl`` rows.

    Returns ``None`` for non-terminal/parked Builds that have not reported an
    outcome yet. For terminal Builds (and any Build with an ``outcome_report``),
    returns the structured outcome dict:
    ``{ok, label, detail, failure_class, attribution, reasons, verified_checks,
    override}``.
    """
    if not isinstance(meta, dict):
        return None
    status = meta.get('status') or ''
    report = meta.get('outcome_report') if isinstance(meta.get('outcome_report'), dict) else None
    override = meta.get('outcome_override') if isinstance(meta.get('outcome_override'), dict) else None

    if status == 'parked' and report is None:
        return None
    if status not in ('completed', 'error', 'killed', 'terminated') and report is None:
        return None

    rows = list(trace_rows or ())
    reasons: List[str] = []
    verified_checks: List[Dict[str, Any]] = []

    # 1. Entropy audit unsafe flag overrides success.
    if _is_unsafe_entropy(meta):
        label = 'unsafe_invalid'
        failure_class: Optional[str] = 'entropy'
        attribution = 'entropy audit flagged unacknowledged test weakening'
        reasons.append(attribution)
        return {
            'ok': False,
            'label': label,
            'detail': _detail_for(label, failure_class, meta),
            'failure_class': failure_class,
            'attribution': attribution,
            'reasons': reasons,
            'verified_checks': verified_checks,
            'override': override,
        }

    # 2. Process failure (error / killed / terminated) or agent claimed failed.
    if status in ('error', 'killed', 'terminated') or (report and report.get('claim') == 'failed'):
        label = 'failed'
        rep_fc = report.get('failure_class') if report else None
        failure_class = rep_fc if rep_fc in FAILURE_CLASSES else classify_server_failure(meta)
        attribution = (
            (report.get('attribution') if report else '')
            or str(meta.get('error') or '')
            or (f'termination: {meta["termination_reason"]}' if meta.get('termination_reason') else '')
            or (f'status: {status}' if status else 'agent reported failed')
        )
        reasons.append(attribution)
        return {
            'ok': False,
            'label': label,
            'detail': _detail_for(label, failure_class, meta),
            'failure_class': failure_class,
            'attribution': _clip(attribution, MAX_ATTRIBUTION_LEN),
            'reasons': reasons,
            'verified_checks': verified_checks,
            'override': override,
        }

    # 3. Completed (or live with report), no report -> unverified_success.
    if report is None:
        label = 'unverified_success'
        reasons.append('no outcome report submitted')
        return {
            'ok': False,
            'label': label,
            'detail': _detail_for(label, None, meta),
            'failure_class': None,
            'attribution': '',
            'reasons': reasons,
            'verified_checks': verified_checks,
            'override': override,
        }

    # 4. Agent claimed partial / blocked -> unverified_success with reported failure_class.
    claim = report.get('claim') or ''
    if claim != 'done':
        label = 'unverified_success'
        fc = report.get('failure_class') if report.get('failure_class') in FAILURE_CLASSES else 'unknown'
        attr = _clip(report.get('attribution') or '', MAX_ATTRIBUTION_LEN)
        reasons.append(f'agent claimed {claim}')
        return {
            'ok': False,
            'label': label,
            'detail': f'unverified · {claim}',
            'failure_class': fc,
            'attribution': attr,
            'reasons': reasons,
            'verified_checks': verified_checks,
            'override': override,
        }

    # 5. Agent claimed done -> cross-check requirements and checks against trace!
    all_verified = True
    for req in (report.get('requirements') or []):
        if isinstance(req, dict) and req.get('status') != 'met':
            all_verified = False
            reasons.append(f"requirement {req.get('status')}: {_clip(req.get('text') or '', 80)}")

    checks = [c for c in (report.get('checks') or []) if isinstance(c, dict)]
    limitations = [str(x).lower() for x in (report.get('limitations') or [])]
    last_edit_at = _last_edit_epoch(meta, rows)

    if not checks:
        all_verified = False
        reasons.append('no checks reported')
    else:
        check_runs = [r for r in (meta.get('check_runs') or []) if isinstance(r, dict)]
        trace_meta = meta.get('trace') if isinstance(meta.get('trace'), dict) else {}
        if trace_meta.get('coverage') == 'none' and not check_runs:
            all_verified = False
            reasons.append('tool trace unavailable for this assistant')

        for chk in checks:
            cmd = chk.get('cmd') or ''
            if chk.get('timed_out'):
                all_verified = False
                listed = any(cmd.lower() in lim or 'timeout' in lim or 'timed out' in lim for lim in limitations)
                reason = 'timed_out' if listed else 'timed_out_unlisted'
                reasons.append(f'check timed out: {_clip(cmd, 80)}')
                verified_checks.append({'cmd': cmd, 'exit_code': chk.get('exit_code'), 'verified': False, 'reason': reason})
                continue
            if chk.get('exit_code') not in (0, None):
                all_verified = False
                reasons.append(f"check failed (exit {chk.get('exit_code')}): {_clip(cmd, 80)}")
                verified_checks.append({'cmd': cmd, 'exit_code': chk.get('exit_code'), 'verified': False, 'reason': 'nonzero_exit'})
                continue

            matched = False
            best_reason = 'no_trace_match'
            # First-class check_runs evidence from the check registry (#952).
            for crun in check_runs:
                ran_at = crun.get('ran_at')
                for cr in (crun.get('results') or []):
                    if not isinstance(cr, dict):
                        continue
                    if cr.get('name') != cmd and not _cmd_matches_trace(cmd, cr.get('run') or ''):
                        continue
                    if last_edit_at is not None and (not isinstance(ran_at, (int, float)) or float(ran_at) < float(last_edit_at)):
                        best_reason = 'before_last_edit'
                        continue
                    if cr.get('timed_out') or cr.get('status') == 'timed_out':
                        best_reason = 'timed_out'
                        continue
                    if cr.get('status') == 'passed' and cr.get('exit_code') == 0:
                        matched = True
                        best_reason = 'check_registry'
                        break
                    best_reason = 'trace_errored'
                if matched:
                    break

            if not matched:
                for row in rows:
                    ok_row, r_reason = _trace_row_matches_check(row, chk, last_edit_at)
                    if ok_row:
                        matched = True
                        best_reason = 'matched'
                        break
                    if r_reason in ('before_last_edit', 'timed_out', 'interrupted', 'trace_errored', 'exit_code_mismatch'):
                        best_reason = r_reason
            if not matched:
                all_verified = False
                reasons.append(f'{best_reason}: {_clip(cmd, 80)}')
            verified_checks.append({
                'cmd': cmd,
                'exit_code': chk.get('exit_code'),
                'verified': matched,
                'reason': best_reason,
            })

    if all_verified:
        label = 'assisted_verified_success' if _has_human_intervention(meta) else 'autonomous_verified_success'
        return {
            'ok': True,
            'label': label,
            'detail': _detail_for(label, None, meta),
            'failure_class': None,
            'attribution': _clip(report.get('attribution') or '', MAX_ATTRIBUTION_LEN),
            'reasons': [],
            'verified_checks': verified_checks,
            'override': override,
        }

    label = 'unverified_success'
    return {
        'ok': False,
        'label': label,
        'detail': _detail_for(label, None, meta),
        'failure_class': None,
        'attribution': _clip(report.get('attribution') or '', MAX_ATTRIBUTION_LEN),
        'reasons': reasons,
        'verified_checks': verified_checks,
        'override': override,
    }


def is_reviewable_outcome(card: Dict[str, Any]) -> bool:
    """True when a finished card has a PR chip and either a verified outcome
    (with no red log chips) or an explicit human review override (#951 #4)."""
    has_pr = any(
        chip.get('link') and str(chip.get('label', '')).startswith('PR #')
        for chip in (card.get('evidence') or ())
    )
    if not has_pr:
        return False
    outcome = card.get('outcome')
    if not isinstance(outcome, dict):
        return False
    if isinstance(outcome.get('override'), dict) and outcome['override'].get('at'):
        return True
    label = outcome.get('label')
    if label is not None:
        if label not in VERIFIED_LABELS:
            return False
    elif not outcome.get('ok'):
        return False
    # Red test/tsc chips block automatic Review promotion unless overridden.
    if any(chip.get('ok') is False for chip in (card.get('evidence') or ())):
        return False
    return True


# ── PR body ## Testing rendering ─────────────────────────────────────────────

def render_testing_section(
    meta: Dict[str, Any],
    checks_summary: Optional[Dict[str, Any]] = None,
    trace_rows: Optional[Sequence[Dict[str, Any]]] = None,
) -> str:
    """Render the PR body's ``## Testing`` section (#951 #4).

    When the Build submitted an ``outcome_report``, fills Requirements →
    evidence, Checks (with trace-verification status), and Limitations instead
    of the fixed unverified disclaimer. Falls back to the original disclaimer
    when no report exists.
    """
    report = meta.get('outcome_report') if isinstance(meta, dict) and isinstance(meta.get('outcome_report'), dict) else None
    if not report:
        out = '\n\n## Testing\n\nCheck results for this exact revision have not been verified. Review the Build log.'
        details = (checks_summary or {}).get('details') if isinstance(checks_summary, dict) else None
        if details:
            out += '\n\nBuild log reports (may refer to an earlier revision):\n' + '\n'.join('- ' + s for s in details)
        return out

    evaluated = (
        meta.get('outcome') if isinstance(meta.get('outcome'), dict) and trace_rows is None
        else evaluate_outcome(meta, trace_rows)
    ) or {}
    label = evaluated.get('label') or 'unverified_success'
    lines = ['\n\n## Testing', '', f'Outcome: `{label}`']

    reqs = report.get('requirements') or []
    if reqs:
        lines.append('')
        lines.append('### Requirements')
        for r in reqs:
            mark = 'x' if r.get('status') == 'met' else ' '
            ev = ', '.join(f'`{e}`' for e in (r.get('evidence') or []))
            suffix = f' — {ev}' if ev else f" ({r.get('status', 'unverified')})"
            lines.append(f"- [{mark}] {r.get('text', '')}{suffix}")

    vchecks = evaluated.get('verified_checks') or []
    if vchecks:
        lines.append('')
        lines.append('### Checks')
        for vc in vchecks:
            status_str = 'verified in trace' if vc.get('verified') else f"unverified ({vc.get('reason', 'unknown')})"
            ec = vc.get('exit_code')
            ec_str = f'exit {ec}' if ec is not None else 'exit unknown'
            lines.append(f"- `{vc.get('cmd', '')}` ({ec_str}) — {status_str}")
    elif report.get('checks'):
        lines.append('')
        lines.append('### Checks')
        for c in report['checks']:
            ec = c.get('exit_code')
            ec_str = f'exit {ec}' if ec is not None else 'exit unknown'
            to_str = ' · timed out' if c.get('timed_out') else ''
            lines.append(f"- `{c.get('cmd', '')}` ({ec_str}{to_str})")

    lims = report.get('limitations') or []
    if lims:
        lines.append('')
        lines.append('### Limitations')
        for lim in lims:
            lines.append(f'- {lim}')

    return '\n'.join(lines)


# ── Prometheus metrics aggregation ───────────────────────────────────────────

def outcome_metrics(metas: Iterable[Dict[str, Any]]) -> Tuple[Dict[str, int], Dict[str, int]]:
    """Return ``(outcomes_by_label, failures_by_class)`` across all task metas.

    Read-only: uses stored ``outcome`` (or evaluates cheaply from ``meta`` when
    absent) without touching transcripts or tmux, so ``/metrics/prometheus``
    stays fast and fixed-cardinality.
    """
    outcomes = {lbl: 0 for lbl in OUTCOME_LABELS}
    failures = {fc: 0 for fc in FAILURE_CLASSES}
    for m in metas or ():
        if not isinstance(m, dict):
            continue
        out = m.get('outcome') if isinstance(m.get('outcome'), dict) else evaluate_outcome(m)
        if not isinstance(out, dict):
            continue
        lbl = out.get('label')
        if lbl in outcomes:
            outcomes[lbl] += 1
        fc = out.get('failure_class')
        if fc in failures:
            failures[fc] += 1
        elif lbl == 'failed':
            failures['unknown'] += 1
    return outcomes, failures


# ── persistence helpers (called by server.py & handlers/tasks.py) ────────────

def record_outcome_on_disk(
    tasks_dir: str,
    task_id: str,
    payload: Any,
    *,
    atomic_update_meta,
    ingest_fn=None,
    load_trace_fn=None,
    now: Optional[float] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Validate and persist a Build's ``report_outcome`` payload, cross-checking
    against ``tool_trace.jsonl`` after forcing a fresh transcript ingest."""
    import os
    task_dir = os.path.join(tasks_dir, task_id)
    meta_path = os.path.join(task_dir, 'task.json')
    if not os.path.isfile(meta_path):
        return None, 'Task not found', 404
    try:
        report = validate_report(payload, now=now)
    except OutcomeError as e:
        return None, e.detail, 400

    # Refresh trace from the transcript before cross-checking so the check the
    # agent just ran is already in tool_trace.jsonl.
    if ingest_fn is not None:
        try:
            import json
            with open(meta_path, 'r', encoding='utf-8') as f:
                snap = json.load(f)
            ingest_fn(snap, task_dir, force=True)
        except Exception as e:
            import sys
            print(f'[task-outcome] pre-report ingest skipped for {task_id}: {e}',
                  file=sys.stderr)

    rows = load_trace_fn(task_dir) if load_trace_fn is not None else []
    evaluated: Dict[str, Any] = {}

    def mutate(m: Dict[str, Any]) -> None:
        m['outcome_report'] = report
        if report.get('failure_class'):
            m['failure_class'] = report['failure_class']
        out = evaluate_outcome(m, rows)
        if out is not None:
            m['outcome'] = out
            evaluated.update(out)

    updated = atomic_update_meta(task_dir, mutate)
    if updated is None:
        return None, 'Task not found', 404
    return {
        'task_id': task_id,
        'outcome': updated.get('outcome') or evaluated,
        'outcome_report': report,
    }, None, 200


def override_outcome_on_disk(
    tasks_dir: str,
    task_id: str,
    *,
    actor: str = 'human',
    reason: str = '',
    atomic_update_meta,
    load_trace_fn=None,
    now: Optional[float] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """Record a human review override on a Build's outcome so an unverified
    Build can be explicitly promoted to Review."""
    import os
    task_dir = os.path.join(tasks_dir, task_id)
    meta_path = os.path.join(task_dir, 'task.json')
    if not os.path.isfile(meta_path):
        return None, 'Task not found', 404

    override = {
        'by': _clip(actor or 'human', 120),
        'at': time.time() if now is None else float(now),
        'reason': _clip(reason or '', MAX_TEXT_LEN),
    }
    rows = load_trace_fn(task_dir) if load_trace_fn is not None else []

    def mutate(m: Dict[str, Any]) -> None:
        m['outcome_override'] = override
        out = evaluate_outcome(m, rows)
        if out is not None:
            m['outcome'] = out

    updated = atomic_update_meta(task_dir, mutate)
    if updated is None:
        return None, 'Task not found', 404
    return {
        'task_id': task_id,
        'outcome': updated.get('outcome'),
        'outcome_override': override,
    }, None, 200


def record_disposition_outcome(
    tasks_dir: str,
    task_id: str,
    disposition: str,
    *,
    reason: str = '',
    evidence: Optional[Dict[str, Any]] = None,
    atomic_update_meta,
    load_trace_fn=None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Mirror a Board ``report_disposition`` onto the owning Build's outcome
    record when ``task_id`` exists on disk. Never raises."""
    import os
    if not task_id:
        return None
    task_dir = os.path.join(tasks_dir, task_id)
    if not os.path.isfile(os.path.join(task_dir, 'task.json')):
        return None
    try:
        report = report_from_disposition(
            disposition, reason=reason, evidence=evidence, now=now)
        rows = load_trace_fn(task_dir) if load_trace_fn is not None else []

        def mutate(m: Dict[str, Any]) -> None:
            # Never clobber an explicit report_outcome with a coarser disposition.
            existing = m.get('outcome_report')
            if isinstance(existing, dict) and existing.get('source') != 'board_disposition':
                return
            m['outcome_report'] = report
            if report.get('failure_class'):
                m['failure_class'] = report['failure_class']
            out = evaluate_outcome(m, rows)
            if out is not None:
                m['outcome'] = out

        return atomic_update_meta(task_dir, mutate)
    except Exception as e:
        import sys
        print(f'[task-outcome] disposition mirror failed for {task_id}: {e}',
              file=sys.stderr)
        return None
