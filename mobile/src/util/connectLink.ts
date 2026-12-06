/**
 * `kubecoder://connect?host=…&code=…` (#963): the dashboard's "Open in app"
 * link. The code is single-use and short-lived; the app trades it for the
 * workspace's API token (claimPairing), after the person confirms the host.
 *
 * Parsed by hand: React Native's URL support is incomplete. Strict on
 * purpose, because any web page can open this link: the host must be a bare
 * origin that passes the same transport policy as typing it in, the code
 * must have the server's exact shape, and a repeated parameter is refused
 * rather than guessed at.
 *
 * Pure, for the node-side vitest.
 */
import { validateHost } from './urlPolicy';

export interface ConnectLink {
  /** Normalized workspace origin, e.g. https://alice.example.com */
  host: string;
  code: string;
}

const MAX_LEN = 2048;
const CODE_RE = /^[A-Za-z0-9_-]{32}$/;
const ORIGIN_RE = /^https?:\/\/[^/?#@\s\\]+$/i;
const LINK_RE = /^kubecoder:\/\/connect\/?(?:\?([^#]*))?(?:#.*)?$/i;

/** True for any `kubecoder://connect` link, valid or not. */
export function isConnectLink(raw: string): boolean {
  return /^kubecoder:\/\/connect(?:[/?#]|$)/i.test((raw ?? '').trim());
}

/** The host and code in a connect link, or null when it isn't a valid one. */
export function parseConnectLink(raw: string, opts: { allowCleartext?: boolean } = {}): ConnectLink | null {
  const s = (raw ?? '').trim();
  if (!s || s.length > MAX_LEN) return null;
  const m = LINK_RE.exec(s);
  if (!m || !m[1]) return null;
  const params = new Map<string, string>();
  for (const part of m[1].split('&')) {
    const eq = part.indexOf('=');
    if (eq < 1) continue;
    const key = part.slice(0, eq);
    const value = decode(part.slice(eq + 1));
    if (value === null || params.has(key)) return null;
    params.set(key, value);
  }
  const host = params.get('host') ?? '';
  const code = params.get('code') ?? '';
  if (!CODE_RE.test(code) || !ORIGIN_RE.test(host)) return null;
  const policy = validateHost(host, 'workspace', opts);
  if (!policy.ok) return null;
  return { host: policy.url ?? host, code };
}

/** The host as a person reads it: no scheme. */
export function hostLabel(host: string): string {
  return host.replace(/^https?:\/\//i, '');
}

function decode(value: string): string | null {
  try {
    return decodeURIComponent(value.replace(/\+/g, ' '));
  } catch {
    return null;
  }
}
