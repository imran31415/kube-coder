/**
 * Connecting (#963): a failure never leaves the app worse off, and an "Open in
 * app" link always asks first, works once, and explains itself in one line.
 *
 * Storage is a map; the API client and push are replaced, so no network and
 * no React Native.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const store = new Map<string, string>();
vi.mock('./storage', () => ({
  getItem: async (k: string) => store.get(k) ?? null,
  setItem: async (k: string, v: string) => void store.set(k, v),
  getSecret: async (k: string) => store.get(k) ?? null,
  setSecret: async (k: string, v: string) => void store.set(k, v),
  deleteSecret: async (k: string) => void store.delete(k),
}));

const api = vi.hoisted(() => ({ ping: vi.fn(), claimPairing: vi.fn() }));
vi.mock('../api/client', () => {
  class ApiError extends Error {
    constructor(message: string, public status: number, public code?: string) {
      super(message);
    }
  }
  return { ApiError, ping: api.ping, claimPairing: api.claimPairing };
});

const push = vi.hoisted(() => ({ calls: [] as string[] }));
vi.mock('../push/notifications', () => ({
  registerForPush: async () => void push.calls.push('register'),
  unregisterForPush: async () => void push.calls.push('unregister'),
}));

const CODE = 'c'.repeat(32);
const LINK = `kubecoder://connect?host=https%3A%2F%2Falice.example.com&code=${CODE}`;

/** A fresh launch: module state reset, storage kept. */
async function launch() {
  vi.resetModules();
  const config = await import('./config');
  await config.hydrate();
  const connect = await import('./connect');
  const { ApiError } = await import('../api/client');
  return { config, connect, ApiError };
}

function ui(answer = true) {
  const asked: Array<[string, string]> = [];
  const told: string[] = [];
  return {
    asked,
    told,
    confirm: async (host: string, replaces: string) => {
      asked.push([host, replaces]);
      return answer;
    },
    tell: (message: string) => void told.push(message),
  };
}

beforeEach(() => {
  store.clear();
  push.calls.length = 0;
  api.ping.mockReset().mockResolvedValue(true);
  api.claimPairing.mockReset().mockResolvedValue('tok-alice');
});

describe('connectWorkspace', () => {
  it('connects and registers push', async () => {
    const { config, connect } = await launch();
    await connect.connectWorkspace('https://alice.example.com/', 'tok');
    expect(config.getConfig()).toMatchObject({ host: 'https://alice.example.com', token: 'tok' });
    expect(push.calls).toEqual(['register']);
  });

  it('puts the previous connection back when the new one fails', async () => {
    const { config, connect } = await launch();
    await config.saveConnection('https://old.example.com', 'tok-old');
    api.ping.mockRejectedValue(new Error('Network error'));
    await expect(connect.connectWorkspace('https://alice.example.com', 'tok')).rejects.toThrow('Network error');
    expect(config.getConfig()).toMatchObject({ host: 'https://old.example.com', token: 'tok-old' });
    // Push left the old workspace before the switch, and came back to it.
    expect(push.calls).toEqual(['unregister', 'register']);
  });

  it('a first connection that fails stays on onboarding', async () => {
    const { config, connect } = await launch();
    api.ping.mockRejectedValue(new Error('401 Unauthorized'));
    await expect(connect.connectWorkspace('https://alice.example.com', 'bad')).rejects.toThrow();
    expect(config.getConfig()).toMatchObject({ host: '', token: '' });
    expect(push.calls).toEqual([]);
  });

  it('leaves the demo on success, and goes back to it on failure', async () => {
    const { config, connect } = await launch();
    await config.enterDemoMode();
    api.ping.mockRejectedValueOnce(new Error('Network error'));
    await expect(connect.connectWorkspace('https://alice.example.com', 'tok')).rejects.toThrow();
    expect(config.isDemoMode()).toBe(true);
    await connect.connectWorkspace('https://alice.example.com', 'tok');
    expect(config.isDemoMode()).toBe(false);
    expect(config.getConfig().host).toBe('https://alice.example.com');
  });

  it('refuses an insecure host before saving anything', async () => {
    const { config, connect } = await launch();
    await expect(connect.connectWorkspace('http://alice.example.com', 'tok')).rejects.toThrow(/Plain HTTP/);
    expect(config.getConfig().host).toBe('');
    expect(api.ping).not.toHaveBeenCalled();
  });
});

describe('handleConnectLink', () => {
  it('leaves every other link alone', async () => {
    const { connect } = await launch();
    const prompt = ui();
    expect(await connect.handleConnectLink('kubecoder://task/t1', prompt)).toBe(false);
    expect([prompt.asked, prompt.told]).toEqual([[], []]);
  });

  it('asks, claims and connects', async () => {
    const { config, connect } = await launch();
    const prompt = ui();
    expect(await connect.handleConnectLink(LINK, prompt)).toBe(true);
    expect(prompt.asked).toEqual([['alice.example.com', '']]);
    expect(api.claimPairing).toHaveBeenCalledWith('https://alice.example.com', CODE);
    expect(config.getConfig()).toMatchObject({ host: 'https://alice.example.com', token: 'tok-alice' });
    expect(prompt.told).toEqual([]);
  });

  it('says which workspace it would replace', async () => {
    const { config, connect } = await launch();
    await config.saveConnection('https://old.example.com', 'tok-old');
    const prompt = ui(false);
    await connect.handleConnectLink(LINK, prompt);
    expect(prompt.asked).toEqual([['alice.example.com', 'old.example.com']]);
    // Cancelled: nothing claimed, nothing changed.
    expect(api.claimPairing).not.toHaveBeenCalled();
    expect(config.getConfig().host).toBe('https://old.example.com');
  });

  it('never acts on the same link twice, even after a restart', async () => {
    const first = await launch();
    await first.connect.handleConnectLink(LINK, ui());
    const again = await launch();
    const prompt = ui();
    expect(await again.connect.handleConnectLink(LINK, prompt)).toBe(true);
    expect(prompt.asked).toEqual([]);
    expect(api.claimPairing).toHaveBeenCalledTimes(1);
  });

  it('explains a broken link in one line', async () => {
    const { connect } = await launch();
    const prompt = ui();
    await connect.handleConnectLink('kubecoder://connect?host=http%3A%2F%2Fevil.example.com&code=x', prompt);
    expect(prompt.told).toEqual(['This isn’t a valid KubeCoder link.']);
    expect(prompt.asked).toEqual([]);
  });

  it('passes on the claim’s own one-line reason', async () => {
    const { connect, ApiError } = await launch();
    api.claimPairing.mockRejectedValue(new ApiError('This link has expired. Open it again from Settings → Mobile app.', 410, 'pairing_expired'));
    const prompt = ui();
    await connect.handleConnectLink(LINK, prompt);
    expect(prompt.told).toEqual(['This link has expired. Open it again from Settings → Mobile app.']);
  });

  it('a connection check failing after the claim names the host and keeps the old connection', async () => {
    const { config, connect } = await launch();
    await config.saveConnection('https://old.example.com', 'tok-old');
    api.ping.mockRejectedValue(new Error('Request timed out'));
    const prompt = ui();
    await connect.handleConnectLink(LINK, prompt);
    expect(prompt.told).toEqual(["Couldn't reach alice.example.com. Try again."]);
    expect(config.getConfig().host).toBe('https://old.example.com');
  });
});
