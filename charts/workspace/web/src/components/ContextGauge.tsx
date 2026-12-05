import { useEffect, useRef, useState } from 'preact/hooks';
import { fmtPct, fmtTokens, type ContextGauge as Gauge } from '../api/contextGauge';
import './ContextGauge.css';

/**
 * Context-window + prompt-cache gauge (#946) for the Hypervisor chat header and
 * Build detail. Shows how full the latest turn's context is (bar + %) and how
 * much of its input was served from the prompt cache; flags a cache that just
 * went cold, with the likely cause. Hover (title) or tap (popover) shows that
 * turn's token split.
 *
 * Every number comes from the server (context_gauge.py): an unknown model has
 * no window, so it shows the token count without a percentage rather than a
 * wrong one.
 */
export function ContextGauge({ gauge, compact = false }: { gauge: Gauge | null | undefined; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  // Fixed-position popover anchored under the button: both hosts (the chat
  // topbar and the Build bar) clip or scroll horizontally, which would cut an
  // absolutely-positioned one off.
  const [pos, setPos] = useState<{ top: number; right: number } | null>(null);
  const rootRef = useRef<HTMLSpanElement>(null);
  const btnRef = useRef<HTMLButtonElement>(null);

  function toggle() {
    const r = btnRef.current?.getBoundingClientRect();
    if (r) setPos({ top: r.bottom + 6, right: Math.max(8, window.innerWidth - r.right) });
    setOpen((v) => !v);
  }

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  if (!gauge) return null;
  const { context, cache, split } = gauge;
  const known = context.pct !== null && context.window !== null;
  const level = context.level || 'unknown';
  const ctxLabel = known ? fmtPct(context.pct) : fmtTokens(context.tokens);
  const cacheLabel = cache.pct === null ? '' : cache.cold ? 'cold' : fmtPct(cache.pct);
  const unit = gauge.unit === 'call' ? 'call' : 'turn';
  const summary = [
    known
      ? `Context ${fmtTokens(context.tokens)} / ${fmtTokens(context.window)} (${fmtPct(context.pct)})`
      : `Context ${fmtTokens(context.tokens)} tokens (unknown window for ${gauge.model || 'this model'})`,
    context.warning,
    cache.pct !== null ? `Cache ${fmtPct(cache.pct)}${cache.cold ? ' — cold' : ''}` : '',
    cache.cause_text,
  ].filter(Boolean).join(' · ');

  return (
    <span ref={rootRef} class={`ctx-gauge ctx-gauge--${level}${compact ? ' ctx-gauge--compact' : ''}`}>
      <button
        type="button"
        class="ctx-gauge-btn"
        ref={btnRef}
        onClick={toggle}
        aria-expanded={open}
        aria-label={summary}
        title={summary}
        data-testid="context-gauge"
      >
        {!compact && <span class="ctx-gauge-label">ctx</span>}
        {known ? (
          <span
            class="ctx-gauge-bar"
            role="meter"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.min(100, context.pct ?? 0)}
            aria-label="Context window used"
          >
            <span class="ctx-gauge-fill" style={{ width: `${Math.min(100, Math.max(2, context.pct ?? 0))}%` }} />
          </span>
        ) : null}
        <span class="ctx-gauge-val mono">{ctxLabel}</span>
        {/* Compact (phone header): the cache share moves into the popover
            unless it just went cold — the one cache state worth the width. */}
        {cacheLabel && (!compact || cache.cold) && (
          <>
            <span class="ctx-gauge-sep" aria-hidden="true">·</span>
            {!compact && <span class="ctx-gauge-label">cache</span>}
            <span class={`ctx-gauge-val mono ${cache.cold ? 'ctx-gauge-cold' : ''}`}>{cacheLabel}</span>
          </>
        )}
      </button>
      {open && (
        <span
          class="ctx-gauge-pop"
          style={pos ? { top: `${pos.top}px`, right: `${pos.right}px` } : undefined}
          role="dialog" aria-label={`Last ${unit} token split`}>
          <span class="ctx-gauge-pop-title">Last {unit}{gauge.model ? ` · ${gauge.model}` : ''}</span>
          <span class="ctx-gauge-row">
            <span>Context</span>
            <span class="mono">
              {known ? `${fmtTokens(context.tokens)} / ${fmtTokens(context.window)} · ${fmtPct(context.pct)}` : `${fmtTokens(context.tokens)} · window unknown`}
            </span>
          </span>
          {context.warning && <span class="ctx-gauge-warn">{context.warning}</span>}
          <span class="ctx-gauge-row"><span>Fresh input</span><span class="mono">{fmtTokens(split.input)}</span></span>
          <span class="ctx-gauge-row"><span>Cache read</span><span class="mono">{fmtTokens(split.cache_read)}</span></span>
          <span class="ctx-gauge-row"><span>Cache write</span><span class="mono">{fmtTokens(split.cache_write)}</span></span>
          <span class="ctx-gauge-row"><span>Output</span><span class="mono">{fmtTokens(split.output)}</span></span>
          {cache.pct !== null && (
            <span class="ctx-gauge-row">
              <span>Cache share</span>
              <span class="mono">
                {fmtPct(cache.pct)}
                {cache.prev_pct !== null ? ` (prev ${fmtPct(cache.prev_pct)})` : ''}
              </span>
            </span>
          )}
          {cache.cold && (
            <span class="ctx-gauge-warn">Cache cold{cache.cause_text ? ` — ${cache.cause_text}` : ''}</span>
          )}
        </span>
      )}
    </span>
  );
}
