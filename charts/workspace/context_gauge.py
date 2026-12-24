"""Context-window + prompt-cache gauge for Hypervisor chats and Builds (#946).

The health view of the token data #574 already records — no new collection, no
prices. Both clients (the web dashboard and the mobile app) render what this
module returns verbatim, so the numbers, the warning levels and the "cold cache"
explanation are decided here, once.

Inputs are *turn records* — small dicts persisted next to the existing usage
ledgers:

    {'model': 'claude-opus-5-5',
     'input': n, 'cache_read': n, 'cache_write': n, 'output': n,   # the turn
     'context': n,          # input tokens of the turn's LAST API call
     'at': unix_seconds,    # when the turn/call finished
     'notes': ['lost_watchers', ...]}   # one-off system-prompt notes (threads)

A Hypervisor turn is one `claude -p` run: its four classes are the result
event's per-turn totals, and `context` is the last main-thread assistant
event's input size — a turn that made ten tool calls re-sends the prompt ten
times, so summing the turn would overstate how full the window is by ~10x. A
Build has no turns in that sense, so each transcript API call is one record.

Two numbers come out:

* **Context** — `context / window(model)`. The window comes from
  `CONTEXT_WINDOWS`; an unknown model gets the token count with NO percentage
  rather than a confidently wrong one.
* **Cache** — `cache_read / (input + cache_read + cache_write)` for the turn.
  It is flagged *cold* when it is low and fell sharply from the previous turn,
  with the likely cause when one is known (first turn, model switch, a one-off
  system-prompt note, or an idle gap longer than the cache TTL).
"""

import re
from typing import Any, Dict, List, Optional, Tuple

# ── the model table ──────────────────────────────────────────────────────────
#: Context window (input tokens) per model family, longest prefix wins. This is
#: the table Agent Spend Phase 2 (#573) will extend with prices. Source: the
#: Anthropic model overview as of 2026-11 — every 4.6+ model serves 1M by
#: default; Haiku 4.5 and the pre-4.6 generation serve 200K unless the id
#: carries Claude Code's `[1m]` long-context suffix (handled in
#: `context_window`). A model missing here is *unknown*: the gauge shows its
#: tokens but no percentage.
CONTEXT_WINDOWS: Tuple[Tuple[str, int], ...] = (
    ('claude-fable-5', 1_000_000),
    ('claude-mythos-5', 1_000_000),
    ('claude-opus-5', 1_000_000),
    ('claude-sonnet-5', 1_000_000),
    ('claude-haiku-5', 1_000_000),
    ('claude-opus-4-8', 1_000_000),
    ('claude-opus-4-7', 1_000_000),
    ('claude-opus-4-6', 1_000_000),
    ('claude-sonnet-4-6', 1_000_000),
    ('claude-haiku-4-5', 200_000),
    ('claude-opus-4-5', 200_000),
    ('claude-sonnet-4-5', 200_000),
    ('claude-opus-4-1', 200_000),
    ('claude-opus-4', 200_000),
    ('claude-sonnet-4', 200_000),
    ('claude-3', 200_000),
    # Google Gemini (Antigravity & OpenRouter)
    ('gemini-helium', 1_048_576),
    ('gemini-4-', 1_048_576),
    ('gemini-3', 1_048_576),
    ('gemini-2.5', 1_048_576),
    # OpenAI GPT-6 (Codex & OpenRouter)
    ('gpt-6', 1_050_000),
    # DeepSeek V4 (DeepSeek Harness & OpenRouter)
    ('deepseek-v4', 1_048_576),
)

#: The `[1m]` suffix Claude Code uses to request the 1M-token window.
LONG_CONTEXT_WINDOW = 1_000_000

#: Context fill at which the gauge turns amber, and at which it warns that
#: Claude Code's auto-compaction is close (it compacts a little below 100%).
CONTEXT_HIGH_PCT = 75.0
CONTEXT_CRITICAL_PCT = 90.0

#: A cache share below this is "low"…
CACHE_COLD_PCT = 50.0
#: …and is reported *cold* only when it also fell at least this many points
#: from the previous turn (or there is no previous turn). A steadily low share
#: is visible from the number itself; the flag is for the sudden drop.
CACHE_DROP_PTS = 20.0

#: Anthropic's default prompt-cache TTL. An idle gap longer than this between
#: two turns is the most common reason a resumed chat's cache goes cold.
CACHE_TTL_SECONDS = 300

#: Human text for each one-off system-prompt note the Hypervisor can append
#: (`--append-system-prompt` changes the cached prefix for that turn).
NOTE_LABELS = {
    'preamble': 'role preamble',
    'lost_watchers': 'lost-watcher notice',
    'fg_waits': 'blocking-wait notice',
    'lost_workflows': 'lost-workflow notice',
}

_CLASSES = ('input', 'cache_read', 'cache_write', 'output')


def _int(v: Any) -> int:
    if isinstance(v, bool) or v is None:
        return 0
    if isinstance(v, int):
        return max(0, v)
    if isinstance(v, float) and v == v and v not in (float('inf'), float('-inf')):
        return max(0, int(v))
    return 0


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if v == v else None


def context_window(model: Any) -> Optional[int]:
    """Context window for a model id, or None when the model is unknown.

    Tolerates the decorations ids carry in the wild: case, a `[1m]` suffix,
    a date suffix (`claude-sonnet-4-5-20250929`), a provider prefix
    (`anthropic.`, `us.anthropic.`) or a Vertex `@version`.
    """
    if not isinstance(model, str) or not model.strip():
        return None
    m = model.strip().lower()
    long_ctx = '[1m]' in m
    m = m.replace('[1m]', '')
    m = m.split('@', 1)[0]
    m = re.sub(r'^(?:[a-z]{2,4}\.)?anthropic\.', '', m)
    best: Optional[Tuple[str, int]] = None
    for prefix, window in CONTEXT_WINDOWS:
        if m == prefix or m.startswith(prefix + '-') or m.startswith(prefix + '.'):
            if best is None or len(prefix) > len(best[0]):
                best = (prefix, window)
    if best is None:
        return LONG_CONTEXT_WINDOW if (long_ctx and m.startswith('claude-')) else None
    return max(best[1], LONG_CONTEXT_WINDOW) if long_ctx else best[1]


# ── turn records ─────────────────────────────────────────────────────────────

def make_record(turn: Optional[Dict[str, Any]], last_call: Optional[Dict[str, Any]] = None,
                model: str = '', at: Any = None,
                notes: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Build a persisted turn record from a turn's class totals and its last
    main-thread API call (both `{input, cache_read, cache_write, output}`).

    `last_call` may be absent (an older Claude Code that omits per-message
    usage); the context figure then falls back to the turn total, which is
    exact for a single-call turn and an overestimate otherwise. Returns None
    when there is nothing to record."""
    turn = turn if isinstance(turn, dict) else {}
    lc = last_call if isinstance(last_call, dict) else {}
    rec: Dict[str, Any] = {c: _int(turn.get(c)) for c in _CLASSES}
    lc_ctx = _int(lc.get('input')) + _int(lc.get('cache_read')) + _int(lc.get('cache_write'))
    turn_ctx = rec['input'] + rec['cache_read'] + rec['cache_write']
    if not lc_ctx and not turn_ctx:
        return None
    rec['context'] = lc_ctx or turn_ctx
    rec['model'] = (str(lc.get('model') or '') or str(model or '')).strip()
    t = _num(at)
    rec['at'] = int(t) if t is not None else None
    rec['notes'] = [n for n in (notes or []) if isinstance(n, str) and n][:8]
    return rec


def shift(prod: Dict[str, Any], rec: Optional[Dict[str, Any]]) -> None:
    """Store `rec` as the latest turn on `prod` (a thread's `product` block),
    moving the previous latest to `prev_turn`. Two records are all the gauge
    needs — it compares the last turn with the one before it."""
    if not isinstance(prod, dict) or not isinstance(rec, dict):
        return
    if isinstance(prod.get('last_turn'), dict):
        prod['prev_turn'] = prod['last_turn']
    prod['last_turn'] = rec


# ── the gauge ────────────────────────────────────────────────────────────────

def _cache_pct(rec: Dict[str, Any]) -> Optional[float]:
    denom = _int(rec.get('input')) + _int(rec.get('cache_read')) + _int(rec.get('cache_write'))
    if denom <= 0:
        return None
    return round(100.0 * _int(rec.get('cache_read')) / denom, 1)


def _fmt_minutes(seconds: float) -> str:
    mins = int(seconds // 60)
    if mins >= 120:
        return f'{mins // 60}h'
    return f'{mins} min'


def _cold_cause(last: Dict[str, Any], prev: Optional[Dict[str, Any]],
                unit: str) -> Tuple[str, str]:
    """(code, text) for why the cache went cold — '' when nothing explains it."""
    if prev is None:
        return 'first_turn', f'First {unit} — nothing was cached yet'
    lm, pm = str(last.get('model') or ''), str(prev.get('model') or '')
    if lm and pm and lm != pm:
        return 'model_switch', f'Model switched ({pm} → {lm}) — caches are per model'
    notes = [n for n in (last.get('notes') or []) if isinstance(n, str)]
    if notes:
        labels = ', '.join(NOTE_LABELS.get(n, n.replace('_', ' ')) for n in notes)
        return ('system_prompt_note',
                f'One-off system-prompt note ({labels}) changed the cached prefix')
    la, pa = _num(last.get('at')), _num(prev.get('at'))
    if la is not None and pa is not None and la - pa > CACHE_TTL_SECONDS:
        return ('idle', f'Idle {_fmt_minutes(la - pa)} since the previous {unit} — '
                        'the prompt cache likely expired')
    return '', ''


def gauge(last: Any, prev: Any = None, unit: str = 'turn') -> Optional[Dict[str, Any]]:
    """The render-ready gauge for the latest turn, or None when there is none.

    `unit` names what a record is in user-facing text ('turn' for a chat,
    'call' for a Build's per-API-call records).
    """
    if not isinstance(last, dict):
        return None
    prev = prev if isinstance(prev, dict) else None
    model = str(last.get('model') or '')
    window = context_window(model)
    used = _int(last.get('context'))
    if not used:
        used = _int(last.get('input')) + _int(last.get('cache_read')) + _int(last.get('cache_write'))
    pct: Optional[float] = None
    level = ''
    if window:
        pct = round(100.0 * used / window, 1)
        level = ('critical' if pct >= CONTEXT_CRITICAL_PCT
                 else 'high' if pct >= CONTEXT_HIGH_PCT else 'ok')
    cache = _cache_pct(last)
    prev_cache = _cache_pct(prev) if prev else None
    cold = False
    cause, cause_text = '', ''
    if cache is not None and cache < CACHE_COLD_PCT:
        if prev_cache is None or prev_cache - cache >= CACHE_DROP_PTS:
            cold = True
            cause, cause_text = _cold_cause(last, prev if prev_cache is not None else None,
                                            unit)
    return {
        'model': model,
        'unit': unit,
        'at': last.get('at'),
        'context': {
            'tokens': used,
            'window': window,
            'pct': pct,
            'level': level,
            'warning': ('Near auto-compaction' if level == 'critical'
                        else 'Context filling up' if level == 'high' else ''),
        },
        'cache': {
            'pct': cache,
            'prev_pct': prev_cache,
            'cold': cold,
            'cause': cause,
            'cause_text': cause_text,
        },
        'split': {c: _int(last.get(c)) for c in _CLASSES},
    }
