import { cleanup, fireEvent, render, screen } from '@testing-library/preact';
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ProviderSpec } from '../api/gateway';
import type { ConnectionView } from '../api/scans';
import { selectedBoardId, boardItems, itemFilter } from '../store/boards';
import { connection, signInUrl } from '../store/scans';
import { serverMode } from '../store/server-mode';

// Guard against #918 (second round of #392): every visible form control
// (`input`, `textarea`, `select`) must expose a non-empty accessible name.
// A placeholder does not count as a label, and a sibling `.settings-row-label`
// div is not linked to an input unless it is a `<label for=…>` matching `id`.

const TWILIO: ProviderSpec = {
  id: 'twilio',
  display_name: 'Twilio',
  credential_fields: [
    { key: 'account_sid', label: 'Account SID', secret: false, placeholder: 'AC…', help_url: '', required: true },
    { key: 'auth_token', label: 'Auth Token', secret: true, placeholder: '', help_url: '', required: true },
  ],
  sender_field: {
    key: 'from_number',
    label: 'WhatsApp sender number',
    secret: false,
    placeholder: 'whatsapp:+1',
    help_url: '',
    required: true,
    format: 'wa_sender',
  },
  capabilities: { proactive: false, max_text_len: 4096 },
};

const META: ProviderSpec = {
  id: 'meta',
  display_name: 'Meta (WhatsApp Cloud API)',
  credential_fields: [
    { key: 'access_token', label: 'Access Token', secret: true, placeholder: '', help_url: '', required: true },
    { key: 'verify_token', label: 'Webhook Verify Token', secret: false, placeholder: '', help_url: '', required: true },
  ],
  sender_field: {
    key: 'phone_number_id',
    label: 'Phone Number ID',
    secret: false,
    placeholder: '123',
    help_url: '',
    required: true,
  },
  capabilities: { proactive: true, max_text_len: 4096 },
};

vi.mock('../api/mcpServers', async (orig) => ({
  ...(await orig<typeof import('../api/mcpServers')>()),
  listMcpServers: () => Promise.resolve({ servers: [] }),
}));

vi.mock('../api/gateway', () => ({
  getProviders: () => Promise.resolve({ providers: [TWILIO, META], available: true }),
  getCredentials: () =>
    Promise.resolve({
      credentials: {
        configured: true,
        provider_id: 'meta',
        sender_field: 'phone_number_id',
        fields: { verify_token: { set: true, value: 'vt-123' } },
      },
    }),
  putCredentials: vi.fn(),
  deleteCredentials: vi.fn(),
  testConnection: vi.fn(),
  createLink: () =>
    Promise.resolve({ code: '483920', expires_in: 600, whatsapp_number: '', workspace: 'ws' }),
  listLinks: () => Promise.resolve({ links: [], available: true }),
  deleteLink: vi.fn(),
}));

vi.mock('../api/github', async (orig) => ({
  ...(await orig<typeof import('../api/github')>()),
  getGithubFullStatus: () =>
    Promise.resolve({
      auth_mode: 'personal',
      app_available: true,
      gh_cli: { authenticated: true, username: 'dev' },
      git_config: { user_name: 'Dev', user_email: 'dev@example.com' },
    }),
}));

vi.mock('../api/mobile', async (orig) => ({
  ...(await orig<typeof import('../api/mobile')>()),
  getApiToken: () => Promise.resolve({ token: 'tok-1234' }),
}));

vi.mock('../api/providerKeys', () => ({
  listProviderKeys: () => Promise.resolve({ providers: {} }),
  setProviderKey: vi.fn(),
  deleteProviderKey: vi.fn(),
}));

vi.mock('../api/subscriptions', async (orig) => ({
  ...(await orig<typeof import('../api/subscriptions')>()),
  getSubscriptions: () => Promise.resolve({ subscriptions: {} }),
  startClaudeConnect: () =>
    Promise.resolve({ url: 'https://claude.com/cai/oauth/authorize?code=true', in_progress: true }),
  submitClaudeConnectCode: vi.fn(),
  pollClaudeConnect: () => Promise.resolve({ connected: false, in_progress: true }),
  cancelClaudeConnect: () => Promise.resolve({ ok: true as const }),
}));

vi.mock('../api/hypervisor', () => ({
  getHypervisorConfig: () => Promise.resolve({ authHelp: {} }),
}));

vi.mock('../api/defaultAssistant', () => ({
  getDefaultAssistant: () =>
    Promise.resolve({ default_assistant: '', effective: 'claude', workspace_default: 'claude' }),
  setDefaultAssistant: vi.fn(),
}));

vi.mock('../api/tasks', async (orig) => ({
  ...(await orig<typeof import('../api/tasks')>()),
  listAssistants: () => Promise.resolve([{ id: 'claude', label: 'Claude Code', ready: true, default: true }]),
}));

vi.mock('../api/scans', async (orig) => ({
  ...(await orig<typeof import('../api/scans')>()),
  getScanConnection: (): Promise<ConnectionView> =>
    Promise.resolve({
      model: 'chatgpt/gpt-5',
      api_base: '',
      has_key: false,
      uses_subscription: true,
      subscription: { signed_in: false },
      configured: false,
      install: { state: 'ready', version: '1', error: '' },
      backend: { ok: true, reason: '', detail: '' },
    }),
}));

import { McpServersSection } from '../routes/settings/McpServersSection';
import { MessagingSection } from '../routes/settings/MessagingSection';
import { GitSection } from '../routes/settings/GitSection';
import { MobileSection } from '../routes/settings/MobileSection';
import { ProviderKeysSection } from '../routes/settings/ProviderKeysSection';
import { BrowserSection } from '../routes/settings/BrowserSection';
import { DefaultAgentSection } from '../routes/settings/DefaultAgentSection';
import { ClaudeConnect } from '../components/ClaudeConnect';
import { ConnectStrix } from '../routes/security/ConnectStrix';
import { ItemList } from '../routes/board/ItemList';

/**
 * Compute a form control's accessible name per WAI-ARIA, deliberately ignoring
 * `placeholder` (a placeholder is not a label).
 */
function accessibleName(el: Element): string {
  const labelledBy = el.getAttribute('aria-labelledby');
  if (labelledBy) {
    const text = labelledBy
      .trim()
      .split(/\s+/)
      .map((id) => document.getElementById(id)?.textContent ?? '')
      .join(' ')
      .trim();
    if (text) return text;
  }

  const ariaLabel = el.getAttribute('aria-label')?.trim();
  if (ariaLabel) return ariaLabel;

  const id = el.getAttribute('id');
  if (id) {
    const labels = Array.from(document.querySelectorAll('label')).filter(
      (l) => l.getAttribute('for') === id,
    );
    const text = labels
      .map((l) => l.textContent ?? '')
      .join(' ')
      .trim();
    if (text) return text;
  }

  const wrappingLabel = el.closest('label');
  if (wrappingLabel) {
    const text = wrappingLabel.textContent?.trim() ?? '';
    if (text) return text;
  }

  return '';
}

function assertAllFieldsNamed(container: ParentNode, context: string, minCount = 1) {
  const controls = Array.from(
    container.querySelectorAll('input:not([type="hidden"]), textarea, select'),
  ).filter((el) => {
    if (el.hasAttribute('hidden')) return false;
    if ((el as HTMLElement).style?.display === 'none') return false;
    return true;
  });

  expect(controls.length, `${context}: expected at least ${minCount} form control(s)`).toBeGreaterThanOrEqual(
    minCount,
  );

  const unnamed = controls
    .filter((el) => !accessibleName(el))
    .map((el) => el.outerHTML.slice(0, 140));
  expect(unnamed, `${context}: form fields missing an accessible name`).toEqual([]);
}

describe('form field accessible names (#918)', () => {
  beforeEach(() => {
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
    connection.value = null;
    signInUrl.value = '';
    selectedBoardId.value = null;
    boardItems.value = {};
    itemFilter.value = '';
  });

  afterEach(() => {
    cleanup();
  });

  it('names every field in McpServersSection (stdio and remote HTTP modes)', async () => {
    const { container } = render(<McpServersSection />);
    await screen.findByLabelText('Server name');
    assertAllFieldsNamed(container, 'McpServersSection (stdio)', 4);

    fireEvent.click(screen.getByRole('button', { name: 'Remote HTTP' }));
    await screen.findByLabelText('Server URL');
    assertAllFieldsNamed(container, 'McpServersSection (remote HTTP)', 3);
  });

  it('names every field in MessagingSection (credentials, webhook, verify token, pairing code)', async () => {
    const { container } = render(<MessagingSection />);
    await screen.findByLabelText('Webhook URL');
    expect(screen.getByLabelText('Verify token')).toBeInTheDocument();
    expect(screen.getByLabelText('Access Token')).toBeInTheDocument();
    expect(screen.getByLabelText('Webhook Verify Token')).toBeInTheDocument();
    expect(screen.getByLabelText('Phone Number ID')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Link WhatsApp/ }));
    await screen.findByLabelText('Pairing code');
    assertAllFieldsNamed(container, 'MessagingSection (Meta + pairing code)', 6);
  });

  it('names every field in the remaining Settings sections', async () => {
    for (const [label, ui] of [
      ['GitSection', <GitSection />],
      ['MobileSection', <MobileSection />],
      ['ProviderKeysSection', <ProviderKeysSection />],
      ['BrowserSection', <BrowserSection />],
      ['DefaultAgentSection', <DefaultAgentSection />],
    ] as const) {
      const { container } = render(ui);
      // Let initial async loads flush so data-driven sections mount their controls.
      await new Promise((r) => setTimeout(r, 0));
      assertAllFieldsNamed(container, label, 1);
      cleanup();
    }
  });

  it('names the authorization code field in ClaudeConnect', async () => {
    const { container } = render(<ClaudeConnect />);
    fireEvent.click(screen.getByText('Connect Claude account'));
    await screen.findByLabelText('Paste authorization code');
    assertAllFieldsNamed(container, 'ClaudeConnect (awaiting code)', 1);
  });

  it('names every field in ConnectStrix including the subscription redirect paste box', async () => {
    signInUrl.value = 'https://auth.openai.com/authorize?code=1';
    const { container } = render(<ConnectStrix />);
    await screen.findByLabelText('Redirect URL from sign-in');
    assertAllFieldsNamed(container, 'ConnectStrix (subscription sign-in)', 3);
  });

  it('names the board filter search input in ItemList', () => {
    selectedBoardId.value = 'b1';
    boardItems.value = { b1: { items: [], complete: true, truncation_reason: '', pages_fetched: 1 } };
    const { container } = render(<ItemList />);
    expect(screen.getByLabelText('Filter board items')).toBeInTheDocument();
    assertAllFieldsNamed(container, 'ItemList', 1);
  });
});

/*
 * Static JSX guard across the entire workspace SPA (mirrors src/styles/tokens.test.ts):
 * ensures no future form introduces an unlabelled <input>, <Input>, <textarea>, or <select>.
 */
describe('static form-control label guard across src/**/*.tsx (#918)', () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const srcDir = dirname(here);

  /** Strip JS comments while preserving line count and string/template contents. */
  function stripComments(src: string): string {
    let out = '';
    let i = 0;
    let quote: string | null = null;
    while (i < src.length) {
      const ch = src[i];
      const next = src[i + 1];
      if (quote) {
        out += ch;
        if (ch === '\\' && i + 1 < src.length) {
          out += next;
          i += 2;
          continue;
        }
        if (ch === quote) quote = null;
        i++;
      } else if (ch === '"' || ch === "'" || ch === '`') {
        quote = ch;
        out += ch;
        i++;
      } else if (ch === '/' && next === '/') {
        while (i < src.length && src[i] !== '\n') i++;
      } else if (ch === '/' && next === '*') {
        i += 2;
        while (i < src.length && !(src[i] === '*' && src[i + 1] === '/')) {
          if (src[i] === '\n') out += '\n';
          i++;
        }
        i += 2;
      } else {
        out += ch;
        i++;
      }
    }
    return out;
  }

  function tsxFiles(dir: string): string[] {
    return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
      const full = join(dir, e.name);
      if (e.isDirectory()) return tsxFiles(full);
      if (!e.name.endsWith('.tsx') || e.name.endsWith('.test.tsx')) return [];
      return [full];
    });
  }

  function findFormTags(code: string): Array<{ start: number; tag: string; attrs: string }> {
    const out: Array<{ start: number; tag: string; attrs: string }> = [];
    const re = /<(Input|input|textarea|select)(?=[\s/>])/g;
    let m: RegExpExecArray | null;
    while ((m = re.exec(code)) !== null) {
      let j = m.index + m[0].length;
      let brace = 0;
      let quote: string | null = null;
      while (j < code.length) {
        const ch = code[j];
        if (quote) {
          if (ch === '\\') {
            j += 2;
            continue;
          }
          if (ch === quote) quote = null;
        } else if (ch === '"' || ch === "'" || ch === '`') {
          quote = ch;
        } else if (ch === '{') {
          brace++;
        } else if (ch === '}') {
          brace = Math.max(0, brace - 1);
        } else if (ch === '>' && brace === 0) {
          break;
        }
        j++;
      }
      out.push({ start: m.index, tag: m[1], attrs: code.slice(m.index + m[0].length, j) });
      re.lastIndex = j + 1;
    }
    return out;
  }

  it('gives every visible form control in src/**/*.tsx an accessible name', () => {
    const violations: string[] = [];
    const WRAPPER_ALLOWLIST = new Set(['components/primitives/Input.tsx']);

    for (const full of tsxFiles(srcDir)) {
      const rel = relative(srcDir, full);
      if (WRAPPER_ALLOWLIST.has(rel)) continue;

      const code = stripComments(readFileSync(full, 'utf8'));
      for (const { start, tag, attrs } of findFormTags(code)) {
        // Hidden inputs and hidden file-upload triggers are not interactive form fields.
        if (/\btype\s*=\s*["']hidden["']|\bhidden\b/.test(attrs)) continue;
        if (
          /\btype\s*=\s*["']file["']/.test(attrs) &&
          (attrs.includes("display: 'none'") || attrs.includes('mc-file-input'))
        ) {
          continue;
        }

        if (/\baria-label(?:ledby)?\s*=/.test(attrs)) continue;

        const before = code.slice(0, start);
        const lastLabelOpen = Math.max(
          before.lastIndexOf('<label '),
          before.lastIndexOf('<label>'),
          before.lastIndexOf('<label\n'),
        );
        if (lastLabelOpen > before.lastIndexOf('</label>')) continue;

        const idMatch = attrs.match(/\bid\s*=\s*(?:"([^"]+)"|'([^']+)'|\{([^}]+)\})/);
        const idVal = idMatch ? idMatch[1] ?? idMatch[2] ?? idMatch[3] : null;
        if (
          idVal &&
          (code.includes(`for="${idVal}"`) ||
            code.includes(`for='${idVal}'`) ||
            code.includes(`htmlFor="${idVal}"`) ||
            code.includes(`for={${idVal}}`))
        ) {
          continue;
        }

        const line = before.split('\n').length;
        violations.push(`${rel}:${line} <${tag}>`);
      }
    }

    expect(violations, 'Form controls without aria-label, aria-labelledby, or associated <label>').toEqual(
      [],
    );
  });
});
