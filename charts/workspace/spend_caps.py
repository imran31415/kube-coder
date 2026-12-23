"""Agent Spend budget caps — soft warnings and hard caps (#573, Phase 4).

Enforces configurable workspace-level and per-project estimated USD spend caps
using **Model A (check-then-measure)**:

* At task/Build start and Hypervisor chat turn start, compares accumulated
  estimated spend over the configured rolling window (from the shared PVC
  ledger via ``spend_attribution``) against applicable soft/hard thresholds.
* Because output tokens are known only after a turn completes, a single
  in-flight turn can overshoot by at most one turn; no second turn or task can
  start once a hard cap is reached.
* **Integer money units**: caps are stored and compared in integer microdollars
  (``1_000_000`` = $1.00 USD), matching ``token_pricing.py``.
* **Unified 3-state evaluation**: ``allow`` / ``warn`` / ``deny`` evaluated in
  one function over workspace and project scopes (most severe outcome wins).
* **Fail-closed on internal fault**: when a hard cap is configured and reading
  the ledger fails unexpectedly, the gate denies rather than silently allowing.
* **Durable decision receipts**: ``warn`` and ``deny`` decisions are recorded
  in an append-only, size-bounded JSONL log on the PVC (never raising into the
  caller). Soft/hard crossings also emit a coalesced Feed notice.
"""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import os
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from observability_logging import legacy_log
import spend_attribution as sa
import token_pricing as tp

#: Env var populated by charts/workspace/templates/deployment.yaml from
#: `.Values.spendCaps | toJson`.
ENV_SPEND_CAPS_JSON = 'KC_SPEND_CAPS_JSON'

#: Optional directory override (tests set this so live PVC state is untouched).
ENV_SPEND_CAPS_DIR = 'KC_SPEND_CAPS_DIR'

DEFAULT_SPEND_CAPS_DIR = '/home/dev/.claude-spend'
DEFAULT_WINDOW_DAYS = 30
MAX_WINDOW_DAYS = 365
RECEIPTS_MAX_BYTES = 512 * 1024
RECEIPTS_KEEP_ROWS = 500
MAX_RECEIPTS_LIMIT = 200
MICRO_PER_USD = Decimal('1000000')

_SEVERITY = {'allow': 0, 'warn': 1, 'deny': 2}
_io_lock = threading.Lock()


def resolve_caps_dir(env: Optional[Mapping[str, str]] = None) -> str:
    src = os.environ if env is None else env
    return ((src.get(ENV_SPEND_CAPS_DIR) or '').strip()) or DEFAULT_SPEND_CAPS_DIR


def _caps_path(caps_dir: Optional[str] = None) -> str:
    return os.path.join(caps_dir or resolve_caps_dir(), 'caps.json')


def _receipts_path(caps_dir: Optional[str] = None) -> str:
    return os.path.join(caps_dir or resolve_caps_dir(), 'cap-receipts.jsonl')


def usd_to_micro(value: Any, *, field_name: str = 'amount') -> Optional[int]:
    """Convert a positive USD amount to integer microdollars, or None if unset."""
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise ValueError(f'{field_name} must be a positive number')
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f'{field_name} must be a valid number') from exc
    if not dec.is_finite() or dec <= 0:
        raise ValueError(f'{field_name} must be greater than 0')
    return int((dec * MICRO_PER_USD).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def micro_to_usd(micro: Optional[int]) -> Optional[float]:
    if micro is None:
        return None
    return float((Decimal(int(micro)) / MICRO_PER_USD).quantize(
        Decimal('0.000001'), rounding=ROUND_HALF_UP))


def _format_usd(micro: int) -> str:
    dec = Decimal(int(micro)) / MICRO_PER_USD
    if dec >= Decimal('1'):
        return f'${dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):.2f}'
    return f'${dec.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP):.4f}'


def validate_rule(raw: Any, *, where: str = 'workspace') -> Optional[Dict[str, Any]]:
    """Validate and normalize one cap rule; returns None when empty/disabled."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError(f'{where} cap must be an object')

    soft_raw = raw.get('soft_usd') if 'soft_usd' in raw else raw.get('softUsd')
    hard_raw = raw.get('hard_usd') if 'hard_usd' in raw else raw.get('hardUsd')
    win_raw = raw.get('window_days') if 'window_days' in raw else raw.get('windowDays')

    soft_micro = usd_to_micro(soft_raw, field_name=f'{where}.soft_usd')
    hard_micro = usd_to_micro(hard_raw, field_name=f'{where}.hard_usd')

    if soft_micro is None and hard_micro is None:
        return None

    if win_raw is None or win_raw == '':
        window_days = DEFAULT_WINDOW_DAYS
    elif isinstance(win_raw, bool):
        raise ValueError(f'{where}.window_days must be an integer between 1 and {MAX_WINDOW_DAYS}')
    else:
        try:
            window_days = int(win_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f'{where}.window_days must be an integer between 1 and {MAX_WINDOW_DAYS}'
            ) from exc
        if not (1 <= window_days <= MAX_WINDOW_DAYS):
            raise ValueError(
                f'{where}.window_days must be an integer between 1 and {MAX_WINDOW_DAYS}'
            )

    if soft_micro is not None and hard_micro is not None and soft_micro > hard_micro:
        raise ValueError(f'{where}.soft_usd must be less than or equal to {where}.hard_usd')

    return {
        'soft_micro_usd': soft_micro,
        'hard_micro_usd': hard_micro,
        'soft_usd': micro_to_usd(soft_micro),
        'hard_usd': micro_to_usd(hard_micro),
        'window_days': window_days,
    }


def validate_caps_config(raw: Any) -> Dict[str, Any]:
    """Validate a full spend-caps config dict (`workspace` + `projects`)."""
    if raw is None:
        return {'workspace': None, 'projects': {}}
    if not isinstance(raw, Mapping):
        raise ValueError('spend caps config must be an object')

    workspace_rule = validate_rule(raw.get('workspace'), where='workspace')

    projects_raw = raw.get('projects')
    projects: Dict[str, Dict[str, Any]] = {}
    if projects_raw is not None:
        if not isinstance(projects_raw, Mapping):
            raise ValueError('projects must be an object mapping project_id to cap rule')
        for pid, rule_raw in projects_raw.items():
            key = str(pid or '').strip()
            if not key or len(key) > 128:
                raise ValueError('project_id keys must be 1-128 characters')
            norm = validate_rule(rule_raw, where=f'projects.{key}')
            if norm is not None:
                projects[key] = norm

    return {'workspace': workspace_rule, 'projects': projects}


def _load_env_defaults(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    src = os.environ if env is None else env
    raw_json = (src.get(ENV_SPEND_CAPS_JSON) or '').strip()
    if not raw_json:
        return {'workspace': None, 'projects': {}}
    try:
        parsed = json.loads(raw_json)
        return validate_caps_config(parsed)
    except (ValueError, json.JSONDecodeError) as exc:
        legacy_log('workspace', f'[spend_caps] ignoring malformed {ENV_SPEND_CAPS_JSON}: {exc}',
                   file=sys.stderr)
        return {'workspace': None, 'projects': {}}


def load_caps_config(
    *,
    caps_dir: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Tuple[Dict[str, Any], str]:
    """Return `(config, source)` where `source` is `'file'`, `'values'`, or `'none'`."""
    path = _caps_path(caps_dir)
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                parsed = json.load(f)
            return validate_caps_config(parsed), 'file'
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            legacy_log('workspace', f'[spend_caps] failed reading {path}: {exc}', file=sys.stderr)
            raise RuntimeError(f'failed to read spend caps config: {exc}') from exc

    env_cfg = _load_env_defaults(env)
    has_any = env_cfg['workspace'] is not None or bool(env_cfg['projects'])
    return env_cfg, ('values' if has_any else 'none')


def save_caps_config(
    raw: Any,
    *,
    caps_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate and atomically persist spend caps config to PVC."""
    cfg = validate_caps_config(raw)
    directory = caps_dir or resolve_caps_dir()
    path = _caps_path(directory)
    payload = {
        'workspace': _public_rule(cfg['workspace']),
        'projects': {pid: _public_rule(rule) for pid, rule in cfg['projects'].items()},
        'updated_at': time.time(),
    }
    with _io_lock:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        tmp = f'{path}.{os.getpid()}.{threading.get_ident()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, indent=2, sort_keys=True)
        os.replace(tmp, path)
    return cfg


def _public_rule(rule: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if rule is None:
        return None
    return {
        'soft_usd': rule['soft_usd'],
        'hard_usd': rule['hard_usd'],
        'window_days': rule['window_days'],
    }


def public_config(cfg: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        'workspace': _public_rule(cfg.get('workspace')),
        'projects': {
            pid: _public_rule(rule)
            for pid, rule in (cfg.get('projects') or {}).items()
            if rule is not None
        },
    }


def _evaluate_single_rule(
    scope: str,
    scope_id: str,
    rule: Mapping[str, Any],
    spent_micro: int,
    coverage: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    soft_micro = rule.get('soft_micro_usd')
    hard_micro = rule.get('hard_micro_usd')
    window_days = int(rule.get('window_days') or DEFAULT_WINDOW_DAYS)
    label = 'workspace' if scope == 'workspace' else f'project "{scope_id}"'

    outcome = 'allow'
    reason = 'within_cap'
    message = ''
    ref_cap = hard_micro if hard_micro is not None else soft_micro
    pct = round((spent_micro / ref_cap) * 100.0, 1) if ref_cap else 0.0

    if hard_micro is not None and spent_micro >= hard_micro:
        outcome = 'deny'
        reason = 'hard_cap_exceeded'
        message = (
            f'Estimated spend hard cap reached for {label}: '
            f'{_format_usd(spent_micro)} / {_format_usd(hard_micro)} '
            f'over the last {window_days}d (estimate). Raise or clear the cap '
            f'via PUT /api/spend/caps to continue.'
        )
    elif soft_micro is not None and spent_micro >= soft_micro:
        outcome = 'warn'
        reason = 'soft_cap_exceeded'
        hard_part = f' (hard cap: {_format_usd(hard_micro)})' if hard_micro is not None else ''
        message = (
            f'Estimated spend soft cap reached for {label}: '
            f'{_format_usd(spent_micro)} / {_format_usd(soft_micro)} '
            f'over the last {window_days}d{hard_part} (estimate).'
        )

    return {
        'outcome': outcome,
        'reason': reason,
        'scope': scope,
        'scope_id': scope_id,
        'window_days': window_days,
        'spent_micro_usd': int(spent_micro),
        'spent_usd': micro_to_usd(spent_micro),
        'soft_usd': rule.get('soft_usd'),
        'hard_usd': rule.get('hard_usd'),
        'pct': pct,
        'is_estimate': True,
        'model': 'check_then_measure',
        'coverage': dict(coverage or {}),
        'message': message,
    }


def evaluate_caps(
    cfg: Mapping[str, Any],
    spend_reader: Callable[[int, Optional[str]], Tuple[int, Mapping[str, Any]]],
    *,
    project_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate applicable workspace + project caps (Model A: check-then-measure).

    ``spend_reader(window_days, scope_project_id)`` returns
    ``(estimated_micro_usd, coverage_dict)``.

    Fail-closed invariant: if ANY applicable rule defines a hard cap and
    ``spend_reader`` raises an unexpected exception, returns ``outcome='deny'``
    with ``reason='spend_cap_evaluation_error'`` instead of silently allowing.
    """
    applicable: List[Tuple[str, str, Dict[str, Any]]] = []
    ws_rule = cfg.get('workspace')
    if isinstance(ws_rule, dict):
        applicable.append(('workspace', 'workspace', ws_rule))
    pid = (project_id or '').strip()
    proj_rules = cfg.get('projects') or {}
    if pid and isinstance(proj_rules.get(pid), dict):
        applicable.append(('project', pid, proj_rules[pid]))

    if not applicable:
        return {
            'outcome': 'allow',
            'reason': 'no_cap_configured',
            'scope': 'workspace',
            'scope_id': 'workspace',
            'window_days': DEFAULT_WINDOW_DAYS,
            'spent_micro_usd': 0,
            'spent_usd': 0.0,
            'soft_usd': None,
            'hard_usd': None,
            'pct': 0.0,
            'is_estimate': True,
            'model': 'check_then_measure',
            'coverage': {},
            'message': '',
            'evaluated': [],
        }

    has_hard = any(r.get('hard_micro_usd') is not None for _, _, r in applicable)
    evaluated: List[Dict[str, Any]] = []
    cache: Dict[Tuple[int, Optional[str]], Tuple[int, Mapping[str, Any]]] = {}

    try:
        for scope, scope_id, rule in applicable:
            w = int(rule.get('window_days') or DEFAULT_WINDOW_DAYS)
            key = (w, None if scope == 'workspace' else scope_id)
            if key not in cache:
                cache[key] = spend_reader(w, key[1])
            spent_micro, cov = cache[key]
            evaluated.append(_evaluate_single_rule(scope, scope_id, rule, spent_micro, cov))
    except Exception as exc:
        legacy_log('workspace', f'[spend_caps] evaluation error: {exc}', file=sys.stderr)
        if has_hard:
            first_hard = next(
                (item for item in applicable if item[2].get('hard_micro_usd') is not None),
                applicable[0],
            )
            return {
                'outcome': 'deny',
                'reason': 'spend_cap_evaluation_error',
                'scope': first_hard[0],
                'scope_id': first_hard[1],
                'window_days': int(first_hard[2].get('window_days') or DEFAULT_WINDOW_DAYS),
                'spent_micro_usd': 0,
                'spent_usd': 0.0,
                'soft_usd': first_hard[2].get('soft_usd'),
                'hard_usd': first_hard[2].get('hard_usd'),
                'pct': 0.0,
                'is_estimate': True,
                'model': 'check_then_measure',
                'coverage': {},
                'message': (
                    'Spend cap check failed closed due to an internal ledger error. '
                    'Check workspace logs before retrying.'
                ),
                'evaluated': evaluated,
            }
        return {
            'outcome': 'allow',
            'reason': 'soft_cap_evaluation_error',
            'scope': applicable[0][0],
            'scope_id': applicable[0][1],
            'window_days': int(applicable[0][2].get('window_days') or DEFAULT_WINDOW_DAYS),
            'spent_micro_usd': 0,
            'spent_usd': 0.0,
            'soft_usd': applicable[0][2].get('soft_usd'),
            'hard_usd': None,
            'pct': 0.0,
            'is_estimate': True,
            'model': 'check_then_measure',
            'coverage': {},
            'message': '',
            'evaluated': evaluated,
        }

    # Most severe outcome wins; tie-break by highest percentage of cap.
    winner = max(evaluated, key=lambda d: (_SEVERITY.get(d['outcome'], 0), d.get('pct', 0.0)))
    result = dict(winner)
    result['evaluated'] = evaluated
    return result


def compute_all_statuses(
    cfg: Mapping[str, Any],
    spend_reader: Callable[[int, Optional[str]], Tuple[int, Mapping[str, Any]]],
) -> Dict[str, Any]:
    """Evaluate every configured workspace & project rule for GET /api/spend/caps."""
    ws_status = None
    if isinstance(cfg.get('workspace'), dict):
        rule = cfg['workspace']
        spent, cov = spend_reader(int(rule['window_days']), None)
        ws_status = _evaluate_single_rule('workspace', 'workspace', rule, spent, cov)

    proj_statuses: Dict[str, Dict[str, Any]] = {}
    for pid, rule in sorted((cfg.get('projects') or {}).items()):
        if not isinstance(rule, dict):
            continue
        spent, cov = spend_reader(int(rule['window_days']), pid)
        proj_statuses[pid] = _evaluate_single_rule('project', pid, rule, spent, cov)

    return {'workspace': ws_status, 'projects': proj_statuses}


# ── durable decision receipts ──────────────────────────────────────────────

def append_receipt(
    decision: Mapping[str, Any],
    *,
    action: str,
    project_id: Optional[str] = None,
    assistant: Optional[str] = None,
    caps_dir: Optional[str] = None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Append a bounded JSONL receipt for a cap decision. Never raises."""
    record = {
        'ts': time.time() if now is None else float(now),
        'outcome': decision.get('outcome', 'allow'),
        'reason': decision.get('reason', ''),
        'action': action,
        'scope': decision.get('scope', 'workspace'),
        'scope_id': decision.get('scope_id', 'workspace'),
        'window_days': decision.get('window_days', DEFAULT_WINDOW_DAYS),
        'spent_micro_usd': int(decision.get('spent_micro_usd') or 0),
        'spent_usd': decision.get('spent_usd', 0.0),
        'soft_usd': decision.get('soft_usd'),
        'hard_usd': decision.get('hard_usd'),
        'pct': decision.get('pct', 0.0),
        'project_id': project_id or '',
        'assistant': assistant or '',
        'is_estimate': True,
    }
    directory = caps_dir or resolve_caps_dir()
    path = _receipts_path(directory)
    try:
        with _io_lock:
            os.makedirs(directory, mode=0o700, exist_ok=True)
            with open(path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(record, separators=(',', ':')) + '\n')
            _maybe_rotate_receipts(path)
        return record
    except OSError as exc:
        legacy_log('workspace', f'[spend_caps] receipt write failed: {exc}', file=sys.stderr)
        return None


def _maybe_rotate_receipts(path: str) -> None:
    try:
        if os.path.getsize(path) <= RECEIPTS_MAX_BYTES:
            return
        with open(path, 'r', encoding='utf-8') as f:
            lines = f.readlines()
        kept = lines[-RECEIPTS_KEEP_ROWS:]
        tmp = f'{path}.{os.getpid()}.rot'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.writelines(kept)
        os.replace(tmp, path)
    except OSError as exc:
        legacy_log('workspace', f'[spend_caps] receipt rotation failed: {exc}', file=sys.stderr)


def list_receipts(
    *,
    limit: int = 50,
    caps_dir: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return newest-first decision receipts."""
    n = max(1, min(int(limit or 50), MAX_RECEIPTS_LIMIT))
    path = _receipts_path(caps_dir)
    if not os.path.isfile(path):
        return []
    rows: List[Dict[str, Any]] = []
    try:
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    rows.reverse()
    return rows[:n]


# ── server wiring & Feed notifications ─────────────────────────────────────

def _server_spend_reader(srv: Any) -> Callable[[int, Optional[str]], Tuple[int, Mapping[str, Any]]]:
    def _read(window_days: int, scope_project_id: Optional[str]) -> Tuple[int, Mapping[str, Any]]:
        data = sa.collect_for_server(
            srv,
            days=window_days,
            project_id=scope_project_id,
            item_limit=1,
        )
        totals = data.get('totals') or {}
        cost = totals.get('cost') or {}
        cov = totals.get('coverage') or {}
        return int(cost.get('estimated_microdollars') or 0), cov
    return _read


def _resolve_project_id_for_server(
    srv: Any,
    project_id: Optional[str],
    workdir: Optional[str],
) -> Optional[str]:
    pid = (project_id or '').strip()
    if pid:
        return pid
    if not workdir:
        return None
    pm = getattr(srv, 'ProjectsManager', None)
    if pm is None:
        return None
    try:
        projects = pm._load_all()
        matcher = pm._task_matches
    except Exception:
        return None
    resolved_id, _, is_unattr = sa.resolve_project(
        {'project_id': '', 'workdir': workdir}, projects, workdir_matcher=matcher)
    return None if is_unattr else resolved_id


def _emit_feed_notice(srv: Any, decision: Mapping[str, Any], *, now: Optional[float] = None) -> None:
    fm = getattr(srv, 'FeedManager', None)
    if fm is None or not hasattr(fm, 'emit'):
        return
    outcome = decision.get('outcome')
    if outcome not in ('warn', 'deny'):
        return
    scope = decision.get('scope', 'workspace')
    scope_id = decision.get('scope_id', 'workspace')
    day = datetime.fromtimestamp(time.time() if now is None else now, tz=timezone.utc).strftime('%Y-%m-%d')
    dedupe_key = f'spend-cap:{outcome}:{scope}:{scope_id}:{day}'
    label = 'workspace' if scope == 'workspace' else f'project {scope_id}'
    if outcome == 'deny':
        title = f'Spend hard cap reached ({label})'
    else:
        title = f'Spend soft cap warning ({label})'
    body_md = (
        f'{decision.get("message") or title}\n\n'
        f'- **Window:** last {decision.get("window_days")}d\n'
        f'- **Estimated spend:** {_format_usd(int(decision.get("spent_micro_usd") or 0))} '
        f'(estimate; see `/api/spend` and `/api/spend/caps`)'
    )
    proj_for_feed = scope_id if scope == 'project' else ''
    fm.emit(
        'activity',
        title,
        body_md=body_md,
        source='spend-cap',
        project_id=proj_for_feed,
        waiting=(outcome == 'deny'),
        dedupe_key=dedupe_key,
    )


def enforce_for_server(
    srv: Any,
    *,
    action: str,
    project_id: Optional[str] = None,
    workdir: Optional[str] = None,
    assistant: Optional[str] = None,
    caps_dir: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Evaluate caps against live workspace ledger, record receipt & Feed notice."""
    try:
        cfg, _ = load_caps_config(caps_dir=caps_dir, env=env)
    except Exception as exc:
        # Corrupt PVC caps.json: fail closed so a broken cap file cannot silently
        # disable protection.
        decision = {
            'outcome': 'deny',
            'reason': 'spend_cap_config_error',
            'scope': 'workspace',
            'scope_id': 'workspace',
            'window_days': DEFAULT_WINDOW_DAYS,
            'spent_micro_usd': 0,
            'spent_usd': 0.0,
            'soft_usd': None,
            'hard_usd': None,
            'pct': 0.0,
            'is_estimate': True,
            'model': 'check_then_measure',
            'coverage': {},
            'message': f'Spend cap config unreadable ({exc}); refusing work until fixed.',
            'evaluated': [],
        }
        append_receipt(decision, action=action, project_id=project_id,
                       assistant=assistant, caps_dir=caps_dir)
        _emit_feed_notice(srv, decision)
        return decision

    # Fast path when no caps are configured anywhere.
    if cfg.get('workspace') is None and not cfg.get('projects'):
        return evaluate_caps(cfg, _server_spend_reader(srv), project_id=project_id)

    resolved_pid = _resolve_project_id_for_server(srv, project_id, workdir)
    decision = evaluate_caps(cfg, _server_spend_reader(srv), project_id=resolved_pid)
    if decision['outcome'] in ('warn', 'deny'):
        append_receipt(decision, action=action, project_id=resolved_pid,
                       assistant=assistant, caps_dir=caps_dir)
        _emit_feed_notice(srv, decision)
    return decision


def get_caps_payload_for_server(
    srv: Any,
    *,
    caps_dir: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Build GET /api/spend/caps payload."""
    cfg, source = load_caps_config(caps_dir=caps_dir, env=env)
    status = compute_all_statuses(cfg, _server_spend_reader(srv))
    return {
        'config': public_config(cfg),
        'source': source,
        'status': status,
        'is_estimate': True,
        'model': 'check_then_measure',
        'prices_as_of': tp.load_price_table().as_of,
    }
