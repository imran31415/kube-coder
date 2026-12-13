"""Product-usage totals over Hypervisor threads (#363, #574).

Split out of hypervisor_session.py, which only keeps the one-line
`HypervisorSession.product_totals` entry point. Aggregates per-thread chat
counts, token usage and skill invocations across live (non-deleted) threads.
Reads only the small thread.json metas, never the big events.jsonl, and each
one only when it changed: the GET /metrics product section refreshes every few
seconds, and with hundreds of threads re-parsing all of them each time (while
taking the run lock once per thread) is what stacked requests up behind it.
"""

import os
from typing import Any, Dict, Iterable, Optional

import poll_cache
import token_usage as tu


def _contribution(meta: Any) -> Optional[Dict[str, Any]]:
    """What one thread.json adds to the totals. Shared through _FILES once
    built, so it is never mutated."""
    if not isinstance(meta, dict):
        return None
    prod = meta.get('product') or {}
    # Read-only migration: a pre-#574 thread.json is interpreted as v1 here
    # without being rewritten (the next turn persists v2).
    tok = tu.migrate(prod.get('tokens'))
    return {
        'deleted': meta.get('deleted_at') is not None,
        'instrumented': tu.is_thread_instrumented(meta.get('assistant')),
        'tokens': tok if tu.classes_total(tok) else None,
        'skills': tuple((name, int(count or 0))
                        for name, count in (prod.get('skills') or {}).items()),
        'updated_at': meta.get('updated_at'),
        'created_at': meta.get('created_at'),
        'deleted_at': meta.get('deleted_at'),
    }


# One _contribution per thread.json version (mtime, size, inode).
_FILES = poll_cache.ParsedFileCache(_contribution)


def activity_summary(hypervisor_dir: str) -> Dict[str, Any]:
    """Thread count and newest activity timestamp across Hypervisor threads (#1027).

    Reuses `_FILES` so the keeper's 60s idle poll costs one stat per unchanged
    thread.json rather than re-parsing every thread. A missing directory (no
    chats created yet) is a known zero; an unreadable existing directory raises
    OSError so the idle probe fails safe as unknown.
    """
    if not hypervisor_dir or not os.path.exists(hypervisor_dir):
        return {'threads': 0, 'latest_at': None}
    count = 0
    latest: Optional[float] = None
    paths = []
    for tid in os.listdir(hypervisor_dir):
        path = os.path.join(hypervisor_dir, tid, 'thread.json')
        paths.append(path)
        c = _FILES.get(path)
        if c is None:
            continue
        if not c['deleted']:
            count += 1
        for key in ('updated_at', 'created_at', 'deleted_at'):
            val = c.get(key)
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                continue
            if latest is None or val > latest:
                latest = float(val)
    _FILES.retain(paths)
    return {'threads': count, 'latest_at': latest}


def totals(hypervisor_dir: str, running: Iterable[str]) -> Dict[str, Any]:
    """Chat counts, token usage and skill invocations across live threads.

    `running` is the set of thread ids with a turn ACTUALLY running now (the
    live _RUNNING registry, read once by the caller), not meta['status'],
    which can stick at 'running' after a crash. chats.active counts those.
    tokens.per_session_avg divides by the number of threads that reported any
    usage, so adapters that report none don't dilute the average.

    Token shape (#574): `total` / `input` / `output` / `per_session_avg` keep
    their pre-#574 meanings exactly — `input` is still every input-side token
    combined — so nothing downstream shifts under its readers. The
    class-separated figures Phase 2 needs live in `tokens.threads` (the four
    priceable classes apart, plus the un-splittable v1 residue and a per-model
    breakdown), and `tokens.coverage` says how many threads are measurable at
    all, so a 0 from an uninstrumented assistant is never mistaken for a
    measured zero."""
    running = set(running)
    total = active = token_sessions = measured = not_instrumented = 0
    agg = tu.empty_usage(source=tu.SOURCE_STREAM)
    skills: Dict[str, int] = {}
    if os.path.isdir(hypervisor_dir):
        paths = []
        for tid in os.listdir(hypervisor_dir):
            path = os.path.join(hypervisor_dir, tid, 'thread.json')
            paths.append(path)
            c = _FILES.get(path)
            if c is None or c['deleted']:
                continue
            total += 1
            if tid in running:
                active += 1
            if c['instrumented']:
                measured += 1
            else:
                not_instrumented += 1
            if c['tokens'] is not None:
                tu.add_usage(agg, c['tokens'])
                token_sessions += 1
            for name, count in c['skills']:
                skills[name] = skills.get(name, 0) + count
        _FILES.retain(paths)
    threads = tu.public_block(agg, sessions=token_sessions)
    tok_total = threads['total']
    # Pre-#574 meanings, preserved: `input` is fresh + cache read + cache
    # write + the un-splittable v1 residue, i.e. all input-side tokens.
    tok_input = tok_total - threads['output']
    per_session_avg = int(round(tok_total / token_sessions)) if token_sessions else 0
    return {
        'chats': {'total': total, 'active': active},
        'tokens': {'total': tok_total, 'input': tok_input,
                   'output': threads['output'],
                   'per_session_avg': per_session_avg,
                   'schema': tu.SCHEMA_VERSION,
                   'threads': threads,
                   'coverage': tu.coverage_summary(
                       measured=measured,
                       not_instrumented=not_instrumented)},
        'skills': {'invocations_by_name': skills},
    }
