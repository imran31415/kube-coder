"""Model pricing & estimated cost conversion (#573, Phase 2 of Agent Spend).

Converts the class-separated token ledgers produced by ``token_usage.py``
(#574, Phase 1) into **estimated** USD cost using a cache-aware model → price
table configurable via Helm chart values (``KC_MODEL_PRICING_JSON``).

Design invariants (from #573):

1. **Integer money units, no float drift.** Rates (USD per 1M tokens) are
   parsed with ``Decimal``. Because ``1 MTok = 1,000,000 tokens``, the exact
   cost of ``N`` tokens at ``rate`` USD/MTok is ``N * rate`` microdollars
   (``10^-6`` USD). We accumulate in ``Decimal`` microdollars and quantise to
   integer microdollars once per bucket — never summing floats.
2. **Always an estimate.** Every public cost payload carries
   ``is_estimate: True`` and ``prices_as_of``. Under BYOK, the authoritative
   bill lives on the user's provider account.
3. **Never invent a price.** Tokens belonging to an unknown/empty model or to
   pre-#574 ``legacy_input_combined`` are NEVER guessed or priced at a fallback
   rate. They are reported explicitly under ``unpriced_tokens``,
   ``legacy_unpriced_tokens``, and ``unpriced_models`` so a caller can surface
   an honest caveat instead of a confidently wrong total.
4. **Tolerant config parsing.** A malformed ``KC_MODEL_PRICING_JSON`` env var
   never crashes ``/metrics``; invalid entries are skipped with a warning and
   valid entries / built-in defaults still apply.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import os
import sys
from typing import Any, Dict, List, Mapping, Optional, Tuple

import token_usage as tu

#: Env var populated by charts/workspace/templates/deployment.yaml from
#: `.Values.pricing | toJson`.
ENV_MODEL_PRICING_JSON = 'KC_MODEL_PRICING_JSON'

#: Visible freshness date for the built-in default price table. Kept in sync
#: with `charts/workspace/values.yaml` (verified by unit tests).
DEFAULT_PRICING_AS_OF = '2026-12-24'

#: Built-in provider list rates in USD per 1,000,000 tokens, kept in sync with
#: `charts/workspace/values.yaml`. Keys are matched case-insensitively by exact
#: name first, then longest boundary-delimited prefix (so dated snapshots like
#: `claude-sonnet-4-5-20250929` match `claude-sonnet-4-5`, not `claude-sonnet-4`).
DEFAULT_MODEL_PRICES: Dict[str, Dict[str, str]] = {
    # Anthropic Claude 5.x
    'claude-fable-5-2': {
        'input': '8.00', 'cache_read': '0.80', 'cache_write': '10.00', 'output': '40.00',
    },
    'claude-opus-5-6': {
        'input': '4.00', 'cache_read': '0.40', 'cache_write': '5.00', 'output': '20.00',
    },
    'claude-opus-5-5': {
        'input': '4.00', 'cache_read': '0.40', 'cache_write': '5.00', 'output': '20.00',
    },
    'claude-sonnet-5-6': {
        'input': '2.00', 'cache_read': '0.20', 'cache_write': '2.50', 'output': '10.00',
    },
    'claude-sonnet-5-5': {
        'input': '2.00', 'cache_read': '0.20', 'cache_write': '2.50', 'output': '10.00',
    },
    'claude-haiku-5-5': {
        'input': '0.10', 'cache_read': '0.01', 'cache_write': '0.125', 'output': '0.50',
    },
    # Anthropic Claude 4.x
    'claude-opus-4-6': {
        'input': '5.00', 'cache_read': '0.50', 'cache_write': '6.25', 'output': '25.00',
    },
    'claude-opus-4-5': {
        'input': '5.00', 'cache_read': '0.50', 'cache_write': '6.25', 'output': '25.00',
    },
    'claude-opus-4-1': {
        'input': '15.00', 'cache_read': '1.50', 'cache_write': '18.75', 'output': '75.00',
    },
    'claude-opus-4': {
        'input': '15.00', 'cache_read': '1.50', 'cache_write': '18.75', 'output': '75.00',
    },
    'claude-sonnet-4-6': {
        'input': '3.00', 'cache_read': '0.30', 'cache_write': '3.75', 'output': '15.00',
    },
    'claude-sonnet-4-5': {
        'input': '3.00', 'cache_read': '0.30', 'cache_write': '3.75', 'output': '15.00',
    },
    'claude-sonnet-4': {
        'input': '3.00', 'cache_read': '0.30', 'cache_write': '3.75', 'output': '15.00',
    },
    'claude-haiku-4-5': {
        'input': '1.00', 'cache_read': '0.10', 'cache_write': '1.25', 'output': '5.00',
    },
    # Anthropic Claude 3.x
    'claude-3-7-sonnet': {
        'input': '3.00', 'cache_read': '0.30', 'cache_write': '3.75', 'output': '15.00',
    },
    'claude-3-5-sonnet': {
        'input': '3.00', 'cache_read': '0.30', 'cache_write': '3.75', 'output': '15.00',
    },
    'claude-3-5-haiku': {
        'input': '0.80', 'cache_read': '0.08', 'cache_write': '1.00', 'output': '4.00',
    },
    # Google Gemini (measured on Antigravity chat threads, #958)
    'gemini-helium': {
        'input': '1.50', 'cache_read': '0.375', 'cache_write': '0', 'output': '7.50',
    },
    'gemini-4-neon': {
        'input': '3.00', 'cache_read': '0.75', 'cache_write': '0', 'output': '15.00',
    },
    'gemini-4-hydrogen': {
        'input': '1.50', 'cache_read': '0.375', 'cache_write': '0', 'output': '7.50',
    },
    'gemini-4-carbon': {
        'input': '4.00', 'cache_read': '1.00', 'cache_write': '0', 'output': '20.00',
    },
    'gemini-2.5-pro': {
        'input': '1.25', 'cache_read': '0.3125', 'cache_write': '0', 'output': '10.00',
    },
    'gemini-2.5-flash': {
        'input': '0.30', 'cache_read': '0.075', 'cache_write': '0', 'output': '2.50',
    },
    # OpenAI GPT-6 (Codex & OpenRouter)
    'gpt-6.3-astra': {
        'input': '8.00', 'cache_read': '2.00', 'cache_write': '0', 'output': '40.00',
    },
    'gpt-6.2-astra': {
        'input': '8.00', 'cache_read': '2.00', 'cache_write': '0', 'output': '40.00',
    },
    'gpt-6.2-sol': {
        'input': '2.00', 'cache_read': '0.50', 'cache_write': '0', 'output': '10.00',
    },
}

_ZERO = Decimal('0')
_ONE = Decimal('1')
_MICRO_PER_USD = 1_000_000
_BOUNDARY_CHARS = ('-', '@', ':', '.', '[', '/')

# Module-level cache keyed on the raw KC_MODEL_PRICING_JSON string so repeated
# /metrics polls don't re-parse JSON + Decimals on every request, while env var
# changes in tests take effect immediately.
_CACHED_RAW: Optional[str] = None
_CACHED_TABLE: Optional['PriceTable'] = None


@dataclass(frozen=True)
class ModelRates:
    """Per-1M-token USD rates for the four priceable token classes."""
    input: Decimal
    cache_read: Decimal
    cache_write: Decimal
    output: Decimal

    def rate_for(self, cls: str) -> Decimal:
        return getattr(self, cls)


@dataclass(frozen=True)
class PriceTable:
    """Resolved model → rate table with freshness and provenance metadata."""
    as_of: str
    models: Dict[str, ModelRates]
    source: str = 'default'  # 'values' | 'default'
    warnings: Tuple[str, ...] = field(default_factory=tuple)


def _parse_rate(value: Any) -> Optional[Decimal]:
    """Coerce a JSON rate (int, float, numeric str) to a non-negative Decimal.

    Returns None for booleans, negatives, NaN/Inf, or non-numeric values.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return None
    if not d.is_finite() or d < _ZERO:
        return None
    return d


def _parse_model_rates(entry: Any) -> Optional[ModelRates]:
    """Parse one model's four-class rate mapping. Missing classes default to 0
    only when at least one valid class rate is provided; invalid values fail
    the whole entry so a typo never silently bills $0."""
    if not isinstance(entry, Mapping):
        return None
    parsed: Dict[str, Decimal] = {}
    saw_any = False
    for cls in tu.CLASSES:
        if cls not in entry or entry[cls] is None:
            parsed[cls] = _ZERO
            continue
        saw_any = True
        rate = _parse_rate(entry[cls])
        if rate is None:
            return None
        parsed[cls] = rate
    if not saw_any:
        return None
    return ModelRates(**parsed)


def _default_rates_map() -> Dict[str, ModelRates]:
    out: Dict[str, ModelRates] = {}
    for name, raw in DEFAULT_MODEL_PRICES.items():
        rates = _parse_model_rates(raw)
        if rates is not None:
            out[name.lower()] = rates
    return out


def _apply_config_dict(cfg: Mapping[str, Any], warnings: List[str]) -> PriceTable:
    replace = bool(cfg.get('replace', False))
    models: Dict[str, ModelRates] = {} if replace else _default_rates_map()
    as_of_raw = cfg.get('asOf') if 'asOf' in cfg else cfg.get('as_of')
    as_of = (str(as_of_raw).strip() if isinstance(as_of_raw, str) and as_of_raw.strip()
             else DEFAULT_PRICING_AS_OF)

    raw_models = cfg.get('models')
    if raw_models is not None:
        if not isinstance(raw_models, Mapping):
            warnings.append('pricing_models_not_a_map')
        else:
            for raw_key, raw_entry in raw_models.items():
                key = str(raw_key).strip().lower() if isinstance(raw_key, str) else ''
                if not key:
                    warnings.append('pricing_empty_model_key')
                    continue
                if raw_entry is None:
                    # Explicit null removes a built-in entry (operator opt-out).
                    models.pop(key, None)
                    continue
                rates = _parse_model_rates(raw_entry)
                if rates is None:
                    warnings.append(f'pricing_invalid_rates:{key}')
                    continue
                models[key] = rates
    return PriceTable(
        as_of=as_of,
        models=models,
        source='values',
        warnings=tuple(warnings),
    )


def load_price_table(raw: Optional[Any] = None) -> PriceTable:
    """Load the active model → price table.

    * When ``raw`` is ``None``, reads ``os.environ.get(ENV_MODEL_PRICING_JSON)``
      (with caching keyed on the raw string).
    * ``raw`` may be a JSON string or an already-parsed mapping (for tests).
    * Malformed config never raises: falls back to ``DEFAULT_MODEL_PRICES``
      with a warning.
    """
    global _CACHED_RAW, _CACHED_TABLE

    use_env = raw is None
    if use_env:
        env_val = os.environ.get(ENV_MODEL_PRICING_JSON, '')
        if _CACHED_TABLE is not None and _CACHED_RAW == env_val:
            return _CACHED_TABLE
        raw = env_val

    warnings: List[str] = []
    if isinstance(raw, Mapping):
        table = _apply_config_dict(raw, warnings)
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            table = PriceTable(as_of=DEFAULT_PRICING_AS_OF,
                               models=_default_rates_map(),
                               source='default')
        else:
            try:
                parsed = json.loads(s)
            except (json.JSONDecodeError, ValueError):
                warnings.append('pricing_invalid_json')
                print('[token-pricing] invalid KC_MODEL_PRICING_JSON; using defaults',
                      file=sys.stderr)
                table = PriceTable(as_of=DEFAULT_PRICING_AS_OF,
                                   models=_default_rates_map(),
                                   source='default',
                                   warnings=tuple(warnings))
            else:
                if not isinstance(parsed, Mapping):
                    warnings.append('pricing_root_not_a_map')
                    table = PriceTable(as_of=DEFAULT_PRICING_AS_OF,
                                       models=_default_rates_map(),
                                       source='default',
                                       warnings=tuple(warnings))
                else:
                    table = _apply_config_dict(parsed, warnings)
    else:
        warnings.append('pricing_invalid_type')
        table = PriceTable(as_of=DEFAULT_PRICING_AS_OF,
                           models=_default_rates_map(),
                           source='default',
                           warnings=tuple(warnings))

    if use_env:
        _CACHED_RAW = os.environ.get(ENV_MODEL_PRICING_JSON, '')
        _CACHED_TABLE = table
    return table


def resolve_model_rates(model: str,
                        table: Optional[PriceTable] = None
                        ) -> Tuple[Optional[str], Optional[ModelRates]]:
    """Return ``(matched_key, ModelRates)`` for ``model``, or ``(None, None)``.

    Exact match wins; otherwise the longest key that matches on a token
    boundary (``-``, ``@``, ``:``, ``.``, ``[``, ``/``) wins — so
    ``claude-sonnet-4-5-20250929`` matches ``claude-sonnet-4-5`` rather than
    ``claude-sonnet-4``.
    """
    if not isinstance(model, str):
        return (None, None)
    norm = model.strip().lower()
    if not norm or norm == 'unattributed' or norm.startswith('<'):
        return (None, None)
    tbl = table if table is not None else load_price_table()
    if norm in tbl.models:
        return (norm, tbl.models[norm])
    best_key: Optional[str] = None
    for key in tbl.models:
        if len(norm) > len(key) and norm.startswith(key) and norm[len(key)] in _BOUNDARY_CHARS:
            if best_key is None or len(key) > len(best_key):
                best_key = key
    if best_key is not None:
        return (best_key, tbl.models[best_key])
    return (None, None)


def _to_microdollars(dec_micro: Decimal) -> int:
    return int(dec_micro.quantize(_ONE, rounding=ROUND_HALF_UP))


def _micro_to_usd(micro: int) -> float:
    return round(micro / _MICRO_PER_USD, 6)


def price_usage_block(block: Optional[Mapping[str, Any]],
                      table: Optional[PriceTable] = None) -> Dict[str, Any]:
    """Convert one ``token_usage.public_block`` (or v2 usage dict) into an
    estimated-cost summary.

    Never raises; unknown models and pre-#574 ``legacy_input_combined`` tokens
    are accounted for explicitly as unpriced rather than guessed.
    """
    tbl = table if table is not None else load_price_table()
    b = block if isinstance(block, Mapping) else {}
    by_model_in = b.get('by_model') if isinstance(b.get('by_model'), Mapping) else {}

    total_dec = _ZERO
    class_dec: Dict[str, Decimal] = {c: _ZERO for c in tu.CLASSES}
    by_model_out: Dict[str, Dict[str, Any]] = {}
    priced_tokens = 0
    unpriced_tokens = 0
    unpriced_models: List[str] = []

    for raw_model, entry in by_model_in.items():
        if not isinstance(entry, Mapping):
            continue
        model = str(raw_model)
        counts = {c: tu._int(entry.get(c)) for c in tu.CLASSES}
        model_tokens = sum(counts.values())
        if model_tokens == 0:
            continue
        matched_key, rates = resolve_model_rates(model, tbl)
        if rates is None:
            unpriced_tokens += model_tokens
            label = model.strip() or 'unknown'
            if label not in unpriced_models:
                unpriced_models.append(label)
            by_model_out[model] = {
                'estimated_usd': None,
                'estimated_microdollars': None,
                'matched_rule': None,
                'priced': False,
                'tokens': model_tokens,
            }
            continue

        model_dec = _ZERO
        model_cls_dec: Dict[str, Decimal] = {}
        for cls in tu.CLASSES:
            c_dec = Decimal(counts[cls]) * rates.rate_for(cls)
            model_cls_dec[cls] = c_dec
            class_dec[cls] += c_dec
            model_dec += c_dec
        total_dec += model_dec
        priced_tokens += model_tokens
        model_micro = _to_microdollars(model_dec)
        by_model_out[model] = {
            'estimated_usd': _micro_to_usd(model_micro),
            'estimated_microdollars': model_micro,
            'by_class_usd': {
                cls: _micro_to_usd(_to_microdollars(model_cls_dec[cls]))
                for cls in tu.CLASSES
            },
            'matched_rule': matched_key,
            'priced': True,
            'tokens': model_tokens,
        }

    # Reconcile any top-level priceable tokens that did not appear in by_model
    # (e.g. a synthetic/partial block with no by_model breakdown) as unpriced so
    # priced_tokens + unpriced_tokens never silently drops tokens.
    top_priceable = sum(tu._int(b.get(c)) for c in tu.CLASSES)
    accounted = priced_tokens + unpriced_tokens
    if top_priceable > accounted:
        unpriced_tokens += top_priceable - accounted
        if 'unknown' not in unpriced_models:
            unpriced_models.append('unknown')

    total_micro = _to_microdollars(total_dec)
    legacy_unpriced = tu._int(b.get('legacy_input_combined'))
    out: Dict[str, Any] = {
        'is_estimate': True,
        'currency': 'USD',
        'estimated_usd': _micro_to_usd(total_micro),
        'estimated_microdollars': total_micro,
        'by_class_usd': {
            cls: _micro_to_usd(_to_microdollars(class_dec[cls]))
            for cls in tu.CLASSES
        },
        'by_model': by_model_out,
        'priced_tokens': priced_tokens,
        'unpriced_tokens': unpriced_tokens,
        'legacy_unpriced_tokens': legacy_unpriced,
        'unpriced_models': sorted(unpriced_models),
        'prices_as_of': tbl.as_of,
        'source': tbl.source,
    }
    if tbl.warnings:
        out['warnings'] = list(tbl.warnings)
    return out


def price_product_tokens(threads: Optional[Mapping[str, Any]],
                         builds: Optional[Mapping[str, Any]],
                         all_block: Optional[Mapping[str, Any]],
                         table: Optional[PriceTable] = None) -> Dict[str, Any]:
    """Build the ``product.tokens.cost`` block covering threads, builds, and all.

    Top-level ``estimated_usd`` / ``estimated_microdollars`` / ``unpriced_*``
    mirror ``all`` so simple readers don't have to dig, while ``threads``,
    ``builds``, and ``all`` carry full per-class and per-model breakdowns.
    """
    tbl = table if table is not None else load_price_table()
    t_cost = price_usage_block(threads, tbl)
    b_cost = price_usage_block(builds, tbl)
    a_cost = price_usage_block(all_block, tbl)
    out: Dict[str, Any] = {
        'is_estimate': True,
        'currency': 'USD',
        'prices_as_of': tbl.as_of,
        'source': tbl.source,
        'estimated_usd': a_cost['estimated_usd'],
        'estimated_microdollars': a_cost['estimated_microdollars'],
        'by_class_usd': a_cost['by_class_usd'],
        'priced_tokens': a_cost['priced_tokens'],
        'unpriced_tokens': a_cost['unpriced_tokens'],
        'legacy_unpriced_tokens': a_cost['legacy_unpriced_tokens'],
        'unpriced_models': a_cost['unpriced_models'],
        'threads': t_cost,
        'builds': b_cost,
        'all': a_cost,
    }
    if tbl.warnings:
        out['warnings'] = list(tbl.warnings)
    return out
