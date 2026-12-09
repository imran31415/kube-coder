"""Per-Build append-only intervention log (`events.jsonl`), human labels, and M-HIR metrics (#954).

Part of the harness-evidence epic (#948, arXiv:2605.13357): treats human and
automated interventions on a Build as diagnostic signals of missing harness
support. Pure and deterministic — zero LLM classifiers.

Each Build stores an append-only ``events.jsonl`` inside its task directory
(matching the chat ``events.jsonl`` shape):

    {"id": "int-...", "ts": "2026-12-07T04:00:00Z", "ts_epoch": 1796616000.0,
     "kind": "followup|approval|key|interrupt|kill|resume|send_back",
     "actor": "user|hypervisor|orchestrator|board|webhook|cron",
     "detail": {"key": "Escape"}, "answers_prompt": "Allow edit to foo.ts?"}

Optional human labels (``avoidable`` and ``harness_gap``) are appended as
``kind="label"`` records targeting an intervention ``id`` and folded onto the
event when read, keeping ``events.jsonl`` strictly append-only.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
import secrets
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import approval_auth as _approval_auth
except ImportError:  # pragma: no cover - ships beside this file
    _approval_auth = None

try:
    import task_status as _task_status
except ImportError:
    _task_status = None

# ── fixed vocabularies (low-cardinality, also used by Prometheus) ────────────

EVENTS_FILENAME = 'events.jsonl'

KINDS: Tuple[str, ...] = (
    'followup',
    'approval',
    'key',
    'interrupt',
    'kill',
    'resume',
    'send_back',
)

ACTORS: Tuple[str, ...] = (
    'user',
    'hypervisor',
    'orchestrator',
    'board',
    'webhook',
    'cron',
)

AVOIDABLE_VALUES: Tuple[str, ...] = ('yes', 'no', 'unsure')

HARNESS_GAPS: Tuple[str, ...] = (
    'missing context',
    'missing tool/permission',
    'no feedback',
    'unclear verification',
    'flaky env',
    'model error',
    'preference',
)

# Kinds where a human ('user') intervention changes the plan / answers a
# question and turns a verified Build into 'assisted_verified_success'.
SUBSTANTIVE_USER_KINDS = frozenset({'followup', 'approval', 'resume', 'send_back'})

INTERRUPT_KEYS = frozenset({'escape', 'esc', 'ctrl-c', 'ctrl+c', 'c-c'})
_APPROVAL_REPLIES = frozenset({'1', '2', '3', '4', '5', 'y', 'yes', 'n', 'no', 'a', 'always'})
_TERMINAL_STATUSES = (
    set(_task_status.TERMINAL_STATUSES)
    if _task_status is not None
    else {'completed', 'killed', 'error', 'terminated'}
)

_MAX_TEXT = 300
_MAX_EVENTS_READ = 2000


def _iso_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _clip(value: Any, limit: int = _MAX_TEXT) -> str:
    if not isinstance(value, str):
        return ''
    s = value.strip()
    return s if len(s) <= limit else s[:limit - 1] + '…'


# ── actor & kind classification ──────────────────────────────────────────────

def resolve_http_actor(headers: Any) -> str:
    """Determine the intervention actor from an authenticated HTTP request's headers.

    Precedence:
    1. Verified ``X-KC-Runner-Context`` (or Bearer + ``X-KC-Hypervisor-Thread``) -> ``hypervisor``
    2. ``X-KC-Board-Worker`` -> ``board``
    3. Bearer + ``X-KC-Actor`` in ``(orchestrator, board, webhook, cron)`` -> that actor
    4. OAuth / Basic / direct dashboard session -> ``user``
    """
    if headers is None:
        return 'user'
    get = headers.get if hasattr(headers, 'get') else (lambda k, d='': d)

    runner_ctx = (get('X-KC-Runner-Context') or '').strip()
    if runner_ctx:
        if _approval_auth is None:
            return 'hypervisor'
        try:
            verified = _approval_auth.runner_thread(headers)
        except Exception:
            verified = None
        if verified:
            return 'hypervisor'

    auth_hdr = (get('Authorization') or '').strip()
    is_bearer = auth_hdr.startswith('Bearer ')

    if is_bearer and (get('X-KC-Hypervisor-Thread') or '').strip():
        return 'hypervisor'

    if (get('X-KC-Board-Worker') or '').strip():
        return 'board'

    if is_bearer:
        explicit = (get('X-KC-Actor') or '').strip().lower()
        if explicit in ('orchestrator', 'board', 'webhook', 'cron', 'hypervisor'):
            return explicit

    return 'user'


def classify_followup(
    meta: Optional[Dict[str, Any]],
    prompt: str,
    *,
    submit: bool = True,
) -> Tuple[str, Optional[str]]:
    """Classify a follow-up message as ``approval`` vs ``followup`` and extract
    ``answers_prompt`` when answering a detected waiting prompt."""
    if not isinstance(meta, dict):
        return 'followup', None
    status = meta.get('status') or ''
    waiting_reason = meta.get('waiting_reason') or ''
    pending = meta.get('pending_prompt') if isinstance(meta.get('pending_prompt'), dict) else None
    question = _clip((pending or {}).get('question') or '')

    if status == 'waiting-for-input':
        clean = (prompt or '').strip().lower()
        if waiting_reason == 'trust_dialog':
            return 'approval', question or 'Folder-trust dialog'
        if pending is not None:
            opt_keys = {str(o.get('index', '')).strip().lower()
                        for o in (pending.get('options') or []) if isinstance(o, dict)}
            if submit and (clean in opt_keys or clean in _APPROVAL_REPLIES):
                return 'approval', question or waiting_reason or 'Permission prompt'
            if question:
                return 'followup', question
        if waiting_reason == 'question':
            if submit and clean in _APPROVAL_REPLIES:
                return 'approval', question or 'Permission / choice prompt'
            return 'followup', question or 'Question waiting'

    return 'followup', (question or None)


def classify_key(key: str) -> str:
    return 'interrupt' if (key or '').strip().lower() in INTERRUPT_KEYS else 'key'


# ── append-only events.jsonl storage ─────────────────────────────────────────

def events_path(task_dir: str) -> str:
    return os.path.join(task_dir, EVENTS_FILENAME)


def _append_line(task_dir: str, record: Dict[str, Any]) -> None:
    if not task_dir or not os.path.isdir(task_dir):
        return
    path = events_path(task_dir)
    line = json.dumps(record, ensure_ascii=True, separators=(',', ':')) + '\n'
    with open(path, 'a', encoding='utf-8') as f:
        f.write(line)


def load_events(task_dir: Optional[str]) -> List[Dict[str, Any]]:
    """Read all intervention events from ``<task_dir>/events.jsonl`` with any
    appended human labels folded onto each event."""
    if not task_dir:
        return []
    path = events_path(task_dir)
    if not os.path.isfile(path):
        return []
    events: List[Dict[str, Any]] = []
    by_id: Dict[str, Dict[str, Any]] = {}
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            for idx, raw in enumerate(f):
                if idx >= _MAX_EVENTS_READ:
                    break
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get('kind') == 'label':
                    target = by_id.get(str(rec.get('target_id') or ''))
                    if target is not None:
                        target['avoidable'] = rec.get('avoidable')
                        target['harness_gap'] = rec.get('harness_gap')
                        target['labelled_at'] = rec.get('ts')
                    continue
                if rec.get('kind') not in KINDS:
                    continue
                ev_id = str(rec.get('id') or f'int-{idx}')
                item = {
                    'id': ev_id,
                    'ts': rec.get('ts') or '',
                    'ts_epoch': rec.get('ts_epoch'),
                    'kind': rec['kind'],
                    'actor': rec.get('actor') if rec.get('actor') in ACTORS else 'user',
                    'detail': rec.get('detail') if isinstance(rec.get('detail'), dict) else {},
                    'answers_prompt': rec.get('answers_prompt'),
                    'avoidable': rec.get('avoidable'),
                    'harness_gap': rec.get('harness_gap'),
                    'labelled_at': rec.get('labelled_at'),
                }
                events.append(item)
                by_id[ev_id] = item
    except OSError:
        return []
    return events


def summarize_events(events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute a compact, task.json-friendly summary of one Build's interventions."""
    by_actor: Dict[str, int] = {}
    by_kind: Dict[str, int] = {}
    by_kind_actor: Dict[str, int] = {}
    labelled_count = 0
    avoidable_count = 0
    avoidable_by_gap: Dict[str, int] = {}
    user_substantive = False

    for ev in events:
        if not isinstance(ev, dict):
            continue
        kind = ev.get('kind') or ''
        actor = ev.get('actor') or 'user'
        if kind not in KINDS:
            continue
        by_kind[kind] = by_kind.get(kind, 0) + 1
        by_actor[actor] = by_actor.get(actor, 0) + 1
        ka = f'{kind}|{actor}'
        by_kind_actor[ka] = by_kind_actor.get(ka, 0) + 1
        if actor == 'user' and kind in SUBSTANTIVE_USER_KINDS:
            user_substantive = True
        av = ev.get('avoidable')
        if av in AVOIDABLE_VALUES:
            labelled_count += 1
            if av == 'yes':
                avoidable_count += 1
                gap = ev.get('harness_gap') if ev.get('harness_gap') in HARNESS_GAPS else 'unclassified'
                avoidable_by_gap[gap] = avoidable_by_gap.get(gap, 0) + 1

    return {
        'total': sum(by_kind.values()),
        'by_actor': by_actor,
        'by_kind': by_kind,
        'by_kind_actor': by_kind_actor,
        'user_substantive': user_substantive,
        'labelled_count': labelled_count,
        'avoidable_count': avoidable_count,
        'avoidable_by_gap': avoidable_by_gap,
    }


def _sync_summary_to_meta(task_dir: str, summary: Dict[str, Any]) -> None:
    meta_path = os.path.join(task_dir, 'task.json')
    if not os.path.isfile(meta_path):
        return
    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta = json.load(f)
        if not isinstance(meta, dict):
            return
        meta['interventions_summary'] = summary
        tmp = meta_path + '.int.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(meta, f, indent=2)
        os.replace(tmp, meta_path)
    except (OSError, ValueError):
        return


def record_event(
    task_dir: str,
    kind: str,
    actor: str = 'user',
    *,
    detail: Optional[Dict[str, Any]] = None,
    answers_prompt: Optional[str] = None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Append one intervention event to ``<task_dir>/events.jsonl`` and update
    the compact ``interventions_summary`` in ``task.json``."""
    if not task_dir or not os.path.isdir(task_dir):
        return None
    if kind not in KINDS:
        raise ValueError(f'invalid intervention kind: {kind!r}')
    norm_actor = actor if actor in ACTORS else 'user'
    ts_epoch = time.time() if now is None else float(now)
    record: Dict[str, Any] = {
        'id': 'int-' + secrets.token_hex(6),
        'ts': _iso_utc(ts_epoch),
        'ts_epoch': ts_epoch,
        'kind': kind,
        'actor': norm_actor,
        'detail': dict(detail or {}),
    }
    if answers_prompt:
        record['answers_prompt'] = _clip(answers_prompt)
    _append_line(task_dir, record)
    summary = summarize_events(load_events(task_dir))
    _sync_summary_to_meta(task_dir, summary)
    return record


def label_event(
    task_dir: str,
    event_id: str,
    *,
    avoidable: Optional[str] = None,
    harness_gap: Optional[str] = None,
    now: Optional[float] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[str], int]:
    """Append an optional human label for ``event_id``.

    Returns ``(updated_event, summary, error_message, http_status)``.
    """
    if not task_dir or not os.path.isdir(task_dir):
        return None, None, 'Task not found', 404
    events = load_events(task_dir)
    target = next((e for e in events if e['id'] == event_id), None)
    if target is None:
        return None, None, 'Intervention not found', 404

    norm_av: Optional[str] = None
    if avoidable is not None and str(avoidable).strip() != '':
        cand = str(avoidable).strip().lower()
        if cand not in AVOIDABLE_VALUES:
            return None, None, f'avoidable must be one of {", ".join(AVOIDABLE_VALUES)}', 400
        norm_av = cand

    norm_gap: Optional[str] = None
    if harness_gap is not None and str(harness_gap).strip() != '':
        cand_g = str(harness_gap).strip().lower()
        if cand_g not in HARNESS_GAPS:
            return None, None, f'harness_gap must be one of {", ".join(HARNESS_GAPS)}', 400
        norm_gap = cand_g

    ts_epoch = time.time() if now is None else float(now)
    _append_line(task_dir, {
        'kind': 'label',
        'target_id': event_id,
        'avoidable': norm_av,
        'harness_gap': norm_gap,
        'ts': _iso_utc(ts_epoch),
        'ts_epoch': ts_epoch,
    })
    updated_events = load_events(task_dir)
    updated = next((e for e in updated_events if e['id'] == event_id), None)
    summary = summarize_events(updated_events)
    _sync_summary_to_meta(task_dir, summary)
    return updated, summary, None, 200


# ── Mission Control timeline formatting ──────────────────────────────────────

def _describe_event(ev: Dict[str, Any]) -> Tuple[str, str]:
    kind = ev.get('kind') or 'followup'
    actor = ev.get('actor') or 'user'
    detail = ev.get('detail') if isinstance(ev.get('detail'), dict) else {}
    ans = ev.get('answers_prompt') or ''

    if kind == 'approval':
        text = f'Approval ({actor})'
        sub = f'Re: {ans}' if ans else str(detail.get('prompt') or '')
    elif kind == 'followup':
        paste_note = ' (paste only)' if detail.get('submit') is False else ''
        text = f'Follow-up ({actor}){paste_note}'
        sub = str(detail.get('prompt') or '')
        if ans:
            sub = f'{sub} · re: {ans}' if sub else f're: {ans}'
    elif kind == 'interrupt':
        key = detail.get('key') or 'Escape'
        text = f'Interrupt ({actor}): {key}'
        sub = ''
    elif kind == 'key':
        key = detail.get('key') or ''
        text = f'Key ({actor}): {key}'
        sub = ''
    elif kind == 'kill':
        text = f'Killed ({actor})'
        sub = str(detail.get('reason') or '')
    elif kind == 'resume' and detail.get('continued_in'):
        # #957: a restart-stopped Build was picked up by a NEW Build.
        text = f'Continued ({actor})'
        sub = 'in a new build'
    elif kind == 'resume':
        prev = detail.get('from_status') or ''
        reason = detail.get('parked_reason') or detail.get('termination_reason') or ''
        text = f'Resumed ({actor})' + (f' from {prev}' if prev else '')
        sub = reason
    else:  # send_back
        text = f'Sent back ({actor})'
        sub = str(detail.get('reason') or '')

    label_bits = []
    if ev.get('avoidable'):
        label_bits.append(f'avoidable={ev["avoidable"]}')
    if ev.get('harness_gap'):
        label_bits.append(ev['harness_gap'])
    if label_bits:
        tag = '[' + ', '.join(label_bits) + ']'
        sub = f'{sub} {tag}'.strip()
    return text, sub


def timeline_entries(task_dir: Optional[str], make_entry) -> List[Dict[str, Any]]:
    """Convert a Build's ``events.jsonl`` interventions into Mission Control timeline entries."""
    out: List[Dict[str, Any]] = []
    for ev in load_events(task_dir):
        text, detail = _describe_event(ev)
        status = 'error' if ev['kind'] in ('kill', 'interrupt') else 'ok'
        entry = make_entry(ev.get('ts_epoch'), 'intervention', text, detail=detail, status=status)
        entry['intervention_id'] = ev['id']
        entry['intervention_kind'] = ev['kind']
        entry['actor'] = ev['actor']
        if ev.get('avoidable'):
            entry['avoidable'] = ev['avoidable']
        if ev.get('harness_gap'):
            entry['harness_gap'] = ev['harness_gap']
        out.append(entry)
    return out


# ── M-HIR & Prometheus metrics aggregation ───────────────────────────────────

def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac)


def compute_metrics(
    metas: Sequence[Dict[str, Any]],
    *,
    tasks_dir: Optional[str] = None,
    now: Optional[float] = None,
    window_seconds: float = 7 * 86400,
) -> Dict[str, Any]:
    """Compute intervention counts, per-build distribution, and M-HIR over labelled finished Builds.

    M-HIR (Missing-Harness Intervention Rate) is computed STRICTLY over finished
    Builds that have at least one labelled intervention, so unlabelled Builds
    never deflate the rate.
    """
    ts_now = time.time() if now is None else float(now)
    cutoff = ts_now - window_seconds

    by_kind_actor: Dict[Tuple[str, str], int] = {
        (k, a): 0 for k in KINDS for a in ACTORS
    }
    avoidable_by_gap: Dict[str, int] = {g: 0 for g in HARNESS_GAPS}
    avoidable_by_gap['unclassified'] = 0
    per_build_counts: List[int] = []

    labelled_builds_all = 0
    avoidable_in_labelled_all = 0
    labelled_builds_win = 0
    avoidable_in_labelled_win = 0

    for meta in metas or ():
        if not isinstance(meta, dict):
            continue
        summary = meta.get('interventions_summary')
        if not isinstance(summary, dict) and tasks_dir and meta.get('task_id'):
            evs = load_events(os.path.join(tasks_dir, str(meta['task_id'])))
            summary = summarize_events(evs) if evs else None

        if isinstance(summary, dict):
            total = int(summary.get('total') or 0)
            per_build_counts.append(total)
            for ka, n in (summary.get('by_kind_actor') or {}).items():
                if '|' in ka:
                    k, a = ka.split('|', 1)
                    if (k, a) in by_kind_actor:
                        by_kind_actor[(k, a)] += int(n or 0)
            for gap, n in (summary.get('avoidable_by_gap') or {}).items():
                key = gap if gap in avoidable_by_gap else 'unclassified'
                avoidable_by_gap[key] += int(n or 0)

            status = meta.get('status') or ''
            is_finished = status in _TERMINAL_STATUSES
            labelled_n = int(summary.get('labelled_count') or 0)
            avoidable_n = int(summary.get('avoidable_count') or 0)
            if is_finished and labelled_n > 0:
                labelled_builds_all += 1
                avoidable_in_labelled_all += avoidable_n
                fin_at = meta.get('finished_at') or meta.get('killed_at') or meta.get('created_at') or 0
                if isinstance(fin_at, (int, float)) and fin_at >= cutoff:
                    labelled_builds_win += 1
                    avoidable_in_labelled_win += avoidable_n
        else:
            per_build_counts.append(0)

    per_build_sorted = sorted(float(c) for c in per_build_counts)
    mhir_all = (avoidable_in_labelled_all / labelled_builds_all) if labelled_builds_all > 0 else 0.0
    mhir_win = (avoidable_in_labelled_win / labelled_builds_win) if labelled_builds_win > 0 else 0.0

    return {
        'by_kind_actor': by_kind_actor,
        'per_build': {
            'count': len(per_build_sorted),
            'sum': sum(per_build_sorted),
            'quantiles': (
                (0.5, _quantile(per_build_sorted, 0.5)),
                (0.9, _quantile(per_build_sorted, 0.9)),
            ),
        },
        'mhir': {
            'all': {
                'rate': round(mhir_all, 6),
                'avoidable': avoidable_in_labelled_all,
                'labelled_builds': labelled_builds_all,
                'basis': 'labelled_finished_builds_only',
            },
            '7d': {
                'rate': round(mhir_win, 6),
                'avoidable': avoidable_in_labelled_win,
                'labelled_builds': labelled_builds_win,
                'basis': 'labelled_finished_builds_only',
            },
        },
        'avoidable_by_gap': avoidable_by_gap,
    }


def add_prometheus_metrics(exp: Any, metas: Sequence[Dict[str, Any]], tasks_dir: Optional[str] = None,
                           prefix: str = 'kubecoder_') -> None:
    """Emit all #954 intervention & M-HIR families onto a Prometheus Exposition."""
    m = compute_metrics(metas, tasks_dir=tasks_dir)

    ka_samples = [
        ({'kind': k, 'actor': a}, n)
        for (k, a), n in sorted(m['by_kind_actor'].items())
        if n > 0
    ]
    if not ka_samples:
        ka_samples = [({'kind': 'followup', 'actor': 'user'}, 0)]
    exp.gauge(
        prefix + 'task_interventions',
        'Build interventions recorded in per-task events.jsonl, split by kind and actor (#954). '
        'Counter-as-gauge because deleting a task removes its log.',
        ka_samples,
    )

    pb = m['per_build']
    exp.summary(
        prefix + 'task_interventions_per_build',
        'Distribution of recorded interventions per Build task on disk (#954).',
        [(None, pb['quantiles'], pb['sum'], pb['count'])],
    )

    exp.gauge(
        prefix + 'task_mhir',
        'Missing-Harness Intervention Rate: avoidable interventions divided by finished Builds '
        'that have at least one labelled intervention (computed strictly over labelled Builds, #954). '
        'Pair with kubecoder_task_mhir_labelled_builds so 0 is distinguishable from no labelled data.',
        [
            ({'window': '7d'}, m['mhir']['7d']['rate']),
            ({'window': 'all'}, m['mhir']['all']['rate']),
        ],
    )

    exp.gauge(
        prefix + 'task_mhir_labelled_builds',
        'Denominator of kubecoder_task_mhir: finished Builds with at least one labelled '
        'intervention in the window (#954).',
        [
            ({'window': '7d'}, m['mhir']['7d']['labelled_builds']),
            ({'window': 'all'}, m['mhir']['all']['labelled_builds']),
        ],
    )

    gap_samples = [
        ({'gap': gap}, n)
        for gap, n in sorted(m['avoidable_by_gap'].items())
        if n > 0
    ]
    if gap_samples:
        exp.gauge(
            prefix + 'task_interventions_avoidable',
            'Interventions labelled avoidable="yes", grouped by harness gap category (#954).',
            gap_samples,
        )
