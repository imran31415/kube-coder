import { act, fireEvent, render, screen, waitFor, cleanup } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import type { VncBackend, VncSession, VncSessionEvents } from './backend';
import { TOOLBAR_STATE_KEY } from './toolbarState';
import { diffText, vncWebSocketUrl, VncTouchViewer } from './VncTouchViewer';

interface Fake {
  backend: VncBackend;
  pointer: { x: number; y: number; mask: number }[];
  keys: string[];
  pasted: string[];
  events: () => VncSessionEvents;
  url: () => string;
}

function fakeBackend(): Fake {
  const pointer: Fake['pointer'] = [];
  const keys: string[] = [];
  const pasted: string[] = [];
  let ev: VncSessionEvents | null = null;
  let url = '';
  const backend: VncBackend = {
    async connect(target, wsUrl, events) {
      ev = events;
      url = wsUrl;
      const canvas = document.createElement('canvas');
      // happy-dom does no layout: give the frame a fixed box.
      canvas.getBoundingClientRect = () =>
        ({ left: 0, top: 0, width: 400, height: 300, right: 400, bottom: 300, x: 0, y: 0, toJSON() {} }) as DOMRect;
      target.appendChild(canvas);
      const s: VncSession = {
        pointer: (x, y, mask) => pointer.push({ x, y, mask }),
        key: (keysym, _code, down) => keys.push(`${down ? '+' : '-'}${keysym.toString(16)}`),
        pasteClipboard: (t) => pasted.push(t),
        frame: () => canvas,
        disconnect: () => {},
      };
      queueMicrotask(() => events.onConnect());
      return s;
    },
  };
  return { backend, pointer, keys, pasted, events: () => ev!, url: () => url };
}

async function mount() {
  const f = fakeBackend();
  const utils = render(<VncTouchViewer wsUrl="wss://host/oauth/websockify" backend={f.backend} />);
  await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
  return { f, ...utils };
}

const touch = (type: string, id: number, x: number, y: number) =>
  fireEvent(
    screen.getByTestId('vt-touch'),
    Object.assign(new Event(type, { bubbles: true, cancelable: true }), {
      pointerId: id,
      pointerType: 'touch',
      clientX: x,
      clientY: y,
      button: 0,
    }),
  );

beforeEach(() => localStorage.clear());
afterEach(() => cleanup());

describe('VncTouchViewer', () => {
  it('connects to the websockify URL it is given and hides the status overlay', async () => {
    const { f } = await mount();
    expect(f.url()).toBe('wss://host/oauth/websockify');
    expect(screen.getByRole('toolbar', { name: 'Remote desktop controls' })).toBeInTheDocument();
  });

  it('shows Reconnect after a drop', async () => {
    const { f } = await mount();
    act(() => f.events().onDisconnect(false));
    expect(await screen.findByRole('button', { name: 'Reconnect' })).toBeInTheDocument();
  });

  it('a tap on the touch layer clicks at the local cursor (trackpad mode)', async () => {
    const { f } = await mount();
    touch('pointerdown', 1, 50, 50);
    touch('pointerup', 1, 50, 50);
    expect(f.pointer.map((p) => p.mask)).toEqual([1, 0]);
    // The cursor starts mid-screen, not under the finger.
    expect(f.pointer[0]).toMatchObject({ x: 200, y: 150 });
  });

  it('a one-shot Ctrl from the bar wraps the next bar key (Ctrl+Esc chord)', async () => {
    const { f } = await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Ctrl' }));
    expect(await screen.findByRole('button', { name: 'Ctrl (next key)' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'Escape' }));
    expect(f.keys).toEqual(['+ffe3', '+ff1b', '-ff1b', '-ffe3']);
    // Spent: the button is off again.
    await waitFor(() => expect(screen.getByRole('button', { name: 'Ctrl' })).toHaveAttribute('aria-pressed', 'false'));
  });

  it('remembers the collapsed bar across visits', async () => {
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Hide controls' }));
    expect(JSON.parse(localStorage.getItem(TOOLBAR_STATE_KEY)!)).toMatchObject({ collapsed: true });
    cleanup();
    await mount();
    expect(screen.getByRole('button', { name: 'Show controls' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Escape' })).toBeNull();
  });

  it('remembers the touch mode', async () => {
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Direct' }));
    expect(JSON.parse(localStorage.getItem(TOOLBAR_STATE_KEY)!)).toMatchObject({ mode: 'direct' });
  });

  it('the keyboard button focuses the hidden input (which raises the soft keyboard)', async () => {
    await mount();
    const kbd = screen.getByLabelText('Keyboard input for the remote desktop');
    fireEvent.click(screen.getByRole('button', { name: /Keyboard/ }));
    expect(document.activeElement).toBe(kbd);
    fireEvent.click(screen.getByRole('button', { name: /Keyboard/ }));
    expect(document.activeElement).not.toBe(kbd);
  });

  it('soft-keyboard input (keyCode 229, value-only) becomes keystrokes, Backspace included', async () => {
    const { f } = await mount();
    const kbd = screen.getByLabelText('Keyboard input for the remote desktop') as HTMLTextAreaElement;
    fireEvent.click(screen.getByRole('button', { name: /Keyboard/ }));
    kbd.value += 'hi';
    fireEvent.input(kbd);
    kbd.value = kbd.value.slice(0, -1);
    fireEvent.input(kbd);
    expect(f.keys).toEqual(['+68', '-68', '+69', '-69', '+ff08', '-ff08']);
  });

  it('hardware keys on the input are sent once and not echoed through input', async () => {
    const { f } = await mount();
    const kbd = screen.getByLabelText('Keyboard input for the remote desktop');
    fireEvent.keyDown(kbd, { key: 'Enter' });
    fireEvent.keyDown(kbd, { key: 'a', ctrlKey: true });
    fireEvent.keyDown(kbd, { key: 'Unidentified', keyCode: 229 });
    expect(f.keys).toEqual(['+ff0d', '-ff0d', '+ffe3', '+61', '-61', '-ffe3']);
  });

  it('Paste falls back to a text sheet and sends it to the remote clipboard', async () => {
    const { f } = await mount();
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { readText: () => Promise.reject(new Error('denied')) },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Paste' }));
    const sheet = await screen.findByRole('dialog', { name: 'Send text to the remote desktop' });
    const ta = sheet.querySelector('textarea')!;
    fireEvent.input(ta, { target: { value: 'secret text' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send to clipboard' }));
    expect(f.pasted).toEqual(['secret text']);
  });

  it('Paste sends the local clipboard directly when the browser allows it', async () => {
    const { f } = await mount();
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { readText: () => Promise.resolve('from phone') },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Paste' }));
    await waitFor(() => expect(f.pasted).toEqual(['from phone']));
  });
});

describe('helpers', () => {
  it('builds the websockify URL on the page host, wss under https', () => {
    expect(vncWebSocketUrl({ protocol: 'https:', host: 'ws.example' }, 'oauth/websockify')).toBe('wss://ws.example/oauth/websockify');
    expect(vncWebSocketUrl({ protocol: 'http:', host: 'localhost:5173' }, 'websockify')).toBe('ws://localhost:5173/websockify');
  });

  it('diffText reports deletions and insertions after the common prefix', () => {
    expect(diffText('    ', '    ab')).toEqual({ deleted: 0, inserted: 'ab' });
    expect(diffText('    ab', '    a')).toEqual({ deleted: 1, inserted: '' });
    // An autocorrect replacing a word: delete it, type the new one.
    expect(diffText('    teh', '    the ')).toEqual({ deleted: 2, inserted: 'he ' });
  });
});

const mouse = (type: string, x: number, y: number, buttons: number, extra: Record<string, unknown> = {}) =>
  fireEvent(
    screen.getByTestId('vt-touch'),
    Object.assign(new Event(type, { bubbles: true, cancelable: true }), {
      pointerId: 99, pointerType: 'mouse', clientX: x, clientY: y, button: 0, buttons,
      shiftKey: false, ctrlKey: false, altKey: false, metaKey: false, ...extra,
    }),
  );

describe('VncTouchViewer — review fixes (#1133)', () => {
  it('a mouse release that happened off the screen does not leave the button held', async () => {
    const { f } = await mount();
    mouse('pointerdown', 50, 50, 1);
    // The release landed on the floating bar; the next move reports no buttons.
    mouse('pointermove', 60, 50, 0);
    mouse('pointermove', 70, 50, 0);
    expect(f.pointer.map((p) => p.mask)).toEqual([1, 0, 0]);
  });

  it('a held mouse button is dropped on disconnect and does not survive Reconnect', async () => {
    const { f } = await mount();
    mouse('pointerdown', 50, 50, 1);
    act(() => f.events().onDisconnect(false));
    fireEvent.click(await screen.findByRole('button', { name: 'Reconnect' }));
    await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
    f.pointer.length = 0;
    // Trackpad hover after reconnecting: no button bits.
    touch('pointerdown', 1, 100, 100);
    touch('pointermove', 1, 160, 100);
    touch('pointerup', 1, 160, 100);
    expect(f.pointer.length).toBeGreaterThan(0);
    expect(f.pointer.every((p) => p.mask === 0)).toBe(true);
  });

  it('Shift-click with a physical keyboard holds Shift around the click', async () => {
    const { f } = await mount();
    mouse('pointerdown', 50, 50, 1, { shiftKey: true });
    mouse('pointerup', 50, 50, 0, { shiftKey: true });
    expect(f.keys).toEqual(['+ffe1', '-ffe1']);
    expect(f.pointer.map((p) => p.mask)).toEqual([1, 0]);
  });

  it('AltGr / Option characters are typed alone, without Ctrl/Alt', async () => {
    const { f } = await mount();
    const kbd = screen.getByLabelText('Keyboard input for the remote desktop');
    fireEvent.keyDown(kbd, { key: '€', code: 'KeyE', ctrlKey: true, altKey: true }); // AltGr+E
    fireEvent.keyDown(kbd, { key: '@', code: 'KeyL', altKey: true }); // Mac Option+L
    fireEvent.keyDown(kbd, { key: 'c', code: 'KeyC', ctrlKey: true }); // real Ctrl+C
    expect(f.keys).toEqual(['+10020ac', '-10020ac', '+40', '-40', '+ffe3', '+63', '-63', '-ffe3']);
  });

  it('Paste with characters the remote clipboard cannot carry warns and offers Type it instead of mangling them', async () => {
    const { f } = await mount();
    const text = 'don’t “quote” — €5';
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { readText: () => Promise.resolve(text) },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Paste' }));
    const sheet = await screen.findByRole('dialog', { name: 'Send text to the remote desktop' });
    expect(f.pasted).toEqual([]);
    expect(sheet.textContent).toMatch(/can.t carry/i);
    expect(screen.queryByRole('button', { name: 'Send to clipboard' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Type it' }));
    // ’ “ ” — € go as Unicode keysyms, never '?' (0x3f).
    for (const ks of ['+1002019', '+100201c', '+100201d', '+1002014', '+10020ac']) expect(f.keys).toContain(ks);
    expect(f.keys).not.toContain('+3f');
    expect(f.pasted).toEqual([]);
  });

  it('Latin-1 text still goes straight to the remote clipboard', async () => {
    const { f } = await mount();
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { readText: () => Promise.resolve('café façade') },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Paste' }));
    await waitFor(() => expect(f.pasted).toEqual(['café façade']));
  });
});
