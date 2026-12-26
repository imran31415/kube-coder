/**
 * Sticky / one-shot modifier keys for the touch bar (#1113).
 *
 * A phone keyboard has no Ctrl/Alt/Super, so the bar provides them. Each
 * modifier cycles on tap:
 *   off → once   (applies to the next key or click, then releases itself)
 *   once → locked (held for every key and click until tapped again)
 *   locked → off
 */
import { XK } from './keysyms';

export type Modifier = 'ctrl' | 'alt' | 'super' | 'shift';
export type ModifierState = 'off' | 'once' | 'locked';

export const MODIFIERS: readonly Modifier[] = ['ctrl', 'alt', 'super', 'shift'];

export const MODIFIER_KEYS: Record<Modifier, { keysym: number; code: string }> = {
  ctrl: { keysym: XK.Control_L, code: 'ControlLeft' },
  alt: { keysym: XK.Alt_L, code: 'AltLeft' },
  super: { keysym: XK.Super_L, code: 'MetaLeft' },
  shift: { keysym: XK.Shift_L, code: 'ShiftLeft' },
};

export type ModifierMap = Record<Modifier, ModifierState>;

const NEXT: Record<ModifierState, ModifierState> = { off: 'once', once: 'locked', locked: 'off' };

export class ModifierLatch {
  private states: ModifierMap = { ctrl: 'off', alt: 'off', super: 'off', shift: 'off' };

  snapshot(): ModifierMap {
    return { ...this.states };
  }

  get(mod: Modifier): ModifierState {
    return this.states[mod];
  }

  tap(mod: Modifier): ModifierState {
    this.states[mod] = NEXT[this.states[mod]];
    return this.states[mod];
  }

  /** Modifiers that apply to the next key or click, in press order. */
  active(): Modifier[] {
    return MODIFIERS.filter((m) => this.states[m] !== 'off');
  }

  /**
   * The modifiers for the key or click being sent now. One-shot modifiers
   * are spent by it; locked ones stay.
   */
  consume(): Modifier[] {
    const mods = this.active();
    for (const m of mods) if (this.states[m] === 'once') this.states[m] = 'off';
    return mods;
  }

  clear(): void {
    for (const m of MODIFIERS) this.states[m] = 'off';
  }
}
