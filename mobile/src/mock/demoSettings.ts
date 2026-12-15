/**
 * Demo-mode state for the Settings cards: provider keys, MCP servers, the
 * WhatsApp gateway, Git identity + SSH, and self-serve updates.
 *
 * These cards used to be hidden (or read-only) in demo mode because the mock
 * backend answered with empty views and "demo mode" refusals. Each now has
 * plausible pre-populated state that its actions really change. Anything that
 * would need a real third party (a provider test, a WhatsApp pairing, an SSH
 * key GitHub accepts) answers with a clearly labelled simulated result.
 *
 * No real credential appears here. Every value is an obvious placeholder, and
 * a key typed into a card is kept only as its last four characters, the same
 * masked hint the real server returns.
 *
 * Pure (no react-native imports) so the node-side vitest covers it.
 */
import type {
  GatewayCredentialsView,
  GatewayLink,
  GatewayPairingCode,
  GatewayProviderSpec,
} from '../api/types';
import type { ProviderVar } from '../api/client';

const NOW = () => Math.floor(Date.now() / 1000);

/** Prefix for every simulated outcome, so a reviewer never reads one as real. */
export const SIMULATED = 'Simulated in demo mode';

// ---- Provider keys -----------------------------------------------------------

// Derived from the real ProviderVar so a provider added to the client can't be
// missing here: the Record below then fails to typecheck until it is seeded.
export type DemoProviderVar = ProviderVar;

function seedKeys(): Record<DemoProviderVar, { set: boolean; hint: string }> {
  return {
    OPENCODE_API_KEY: { set: false, hint: '' },
    OPENROUTER_API_KEY: { set: true, hint: '…d3m0' },
    DEEPSEEK_API_KEY: { set: false, hint: '' },
    ANTHROPIC_API_KEY: { set: true, hint: '…a1b2' },
    OPENAI_API_KEY: { set: false, hint: '' },
    GEMINI_API_KEY: { set: false, hint: '' },
  };
}
let keys = seedKeys();

export function demoProviderKeys() {
  return JSON.parse(JSON.stringify(keys)) as typeof keys;
}

export function demoSetProviderKey(provider: DemoProviderVar, key: string): void {
  // Keep only the masked hint, as the real server does: the key itself is
  // never stored, even in memory.
  keys[provider] = { set: true, hint: `…${key.trim().slice(-4)}` };
}

export function demoDeleteProviderKey(provider: DemoProviderVar): void {
  keys[provider] = { set: false, hint: '' };
}

// ---- MCP servers ---------------------------------------------------------------

export interface DemoMcpEntry {
  name: string;
  type?: 'stdio' | 'http' | 'sse';
  command: string;
  args: string[];
  env: Record<string, string>;
  url?: string;
  headers?: Record<string, string>;
  enabled: boolean;
}

function seedMcp(): DemoMcpEntry[] {
  return [
    {
      name: 'github', type: 'stdio', command: 'npx', args: ['-y', '@modelcontextprotocol/server-github'],
      env: { GITHUB_TOKEN: '…demo' }, enabled: true,
    },
    {
      name: 'docs-search', type: 'http', command: '', args: [], env: {},
      url: 'https://mcp.example.com/mcp', headers: { Authorization: '…demo' }, enabled: true,
    },
    {
      name: 'postgres', type: 'stdio', command: 'uvx', args: ['mcp-server-postgres'],
      env: { DATABASE_URL: '…demo' }, enabled: false,
    },
  ];
}
let mcp = seedMcp();

/** What the real fan-out reports per assistant after a save. */
const MCP_SYNC = {
  claude: 'ok',
  codex: 'ok',
  opencode: 'ok',
  ante: `skipped: ${SIMULATED.toLowerCase()}`,
};

export function demoListMcp(): DemoMcpEntry[] {
  return JSON.parse(JSON.stringify(mcp));
}

export function demoSaveMcp(entry: {
  name: string;
  type?: 'stdio' | 'http' | 'sse';
  command: string;
  args: string[];
  env: Record<string, string>;
  url?: string;
  headers?: Record<string, string>;
  enabled?: boolean;
}): Record<string, string> {
  const prev = mcp.find((m) => m.name === entry.name);
  // Secrets come back as last-4 hints; a blank value keeps the stored one.
  const redact = (vals: Record<string, string> = {}, old: Record<string, string> = {}) =>
    Object.fromEntries(
      Object.entries(vals).map(([k, v]) => [k, v ? `…${v.slice(-4)}` : old[k] ?? '']),
    );
  const next: DemoMcpEntry = {
    name: entry.name,
    type: entry.type ?? prev?.type ?? 'stdio',
    command: entry.command,
    args: entry.args,
    env: redact(entry.env, prev?.env),
    url: entry.url,
    headers: redact(entry.headers, prev?.headers),
    enabled: entry.enabled ?? prev?.enabled ?? true,
  };
  mcp = prev ? mcp.map((m) => (m.name === entry.name ? next : m)) : [...mcp, next];
  return { ...MCP_SYNC };
}

export function demoDeleteMcp(name: string): Record<string, string> {
  mcp = mcp.filter((m) => m.name !== name);
  return { ...MCP_SYNC };
}

// ---- Messaging gateway (WhatsApp) ----------------------------------------------
// The two providers the server registers (charts/workspace/adapters/whatsapp.py).

export const DEMO_GATEWAY_PROVIDERS: GatewayProviderSpec[] = [
  {
    id: 'twilio',
    display_name: 'Twilio',
    credential_fields: [
      { key: 'account_sid', label: 'Account SID', secret: false, placeholder: 'ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx', help_url: 'https://www.twilio.com/console', required: true },
      { key: 'auth_token', label: 'Auth Token', secret: true, placeholder: '', help_url: 'https://www.twilio.com/console', required: true },
    ],
    sender_field: { key: 'from_number', label: 'WhatsApp sender number', secret: false, placeholder: 'whatsapp:+14155238886', help_url: 'https://www.twilio.com/docs/whatsapp', required: true },
    capabilities: { proactive: true, max_text_len: 1600 },
  },
  {
    id: 'meta',
    display_name: 'Meta (WhatsApp Cloud API)',
    credential_fields: [
      { key: 'access_token', label: 'Access Token', secret: true, placeholder: '', help_url: 'https://developers.facebook.com/docs/whatsapp/cloud-api/get-started', required: true },
      { key: 'app_secret', label: 'App Secret', secret: true, placeholder: '', help_url: 'https://developers.facebook.com/docs/graph-api/webhooks/getting-started', required: true },
      { key: 'verify_token', label: 'Webhook Verify Token', secret: false, placeholder: 'a token you choose', help_url: 'https://developers.facebook.com/docs/graph-api/webhooks/getting-started', required: true },
    ],
    sender_field: { key: 'phone_number_id', label: 'Phone Number ID', secret: false, placeholder: '1234567890', help_url: 'https://developers.facebook.com/docs/whatsapp/cloud-api/get-started', required: true },
    capabilities: { proactive: true, max_text_len: 4096 },
  },
];

function seedCredentials(): GatewayCredentialsView {
  return {
    configured: true,
    provider_id: 'twilio',
    sender_field: 'from_number',
    fields: {
      account_sid: { set: true, value: 'AC00000000000000000000000000demo' },
      auth_token: { set: true, hint: '…demo' },
      // 555-01xx is reserved for fiction.
      from_number: { set: true, value: 'whatsapp:+15555550100' },
    },
  };
}
let credentials = seedCredentials();

function seedLinks(): GatewayLink[] {
  return [
    {
      id: 'lnk-demo-1',
      channel: 'whatsapp:+1555555•••23',
      created_at: NOW() - 86400 * 4,
      updated_at: NOW() - 3600,
      bindings: [
        {
          workspace: 'workspace', workspace_host: 'demo workspace', is_default: true,
          has_thread: true, token_set: true, bound_at: NOW() - 86400 * 4,
        },
      ],
    },
  ];
}
let links = seedLinks();

export function demoGatewayCredentials(): GatewayCredentialsView {
  return JSON.parse(JSON.stringify(credentials));
}

export function demoPutGatewayCredentials(body: {
  provider_id: string;
  creds: Record<string, string>;
  sender_number?: string;
}): GatewayCredentialsView {
  const spec = DEMO_GATEWAY_PROVIDERS.find((p) => p.id === body.provider_id) ?? DEMO_GATEWAY_PROVIDERS[0];
  const prev = credentials.provider_id === spec.id ? credentials.fields : {};
  const fields: GatewayCredentialsView['fields'] = {};
  for (const f of [...spec.credential_fields, spec.sender_field]) {
    const v = (f.key === spec.sender_field.key ? body.sender_number ?? body.creds[f.key] : body.creds[f.key]) ?? '';
    if (!v) {
      if (prev[f.key]) fields[f.key] = prev[f.key];
      continue;
    }
    fields[f.key] = f.secret ? { set: true, hint: `…${v.slice(-4)}` } : { set: true, value: v };
  }
  credentials = { configured: true, provider_id: spec.id, sender_field: spec.sender_field.key, fields };
  return demoGatewayCredentials();
}

export function demoDeleteGatewayCredentials(): void {
  credentials = { configured: false, provider_id: null, fields: {} };
}

export function demoTestGateway(): { ok: boolean; detail: string } {
  if (!credentials.configured) return { ok: false, detail: 'No provider credentials saved yet.' };
  return {
    ok: true,
    detail: `${SIMULATED}: the credentials have the right shape. No request was made to the provider.`,
  };
}

export function demoGatewayLinks(): GatewayLink[] {
  return JSON.parse(JSON.stringify(links));
}

export function demoCreateGatewayLink(workspace: string): GatewayPairingCode {
  return { code: '482913', expires_in: 600, whatsapp_number: '+1 555 555 0100', workspace };
}

export function demoDeleteGatewayLink(id: string): void {
  links = links.filter((l) => l.id !== id);
}

// ---- Git identity + SSH --------------------------------------------------------

export interface DemoGithubStatus {
  ssh?: { configured?: boolean; key_type?: string; key_fingerprint?: string; public_key?: string };
  gh_cli?: { installed?: boolean; authenticated?: boolean; username?: string | null };
  git_config?: { user_name?: string; user_email?: string };
}

function seedGithub(): DemoGithubStatus {
  return {
    ssh: {
      configured: true,
      key_type: 'ed25519',
      key_fingerprint: 'SHA256:demo0000demo0000demo0000demo0000demo0000abc',
      public_key: 'ssh-ed25519 AAAAC3NzaC1lZDI1demoKEYdemoKEYdemoKEYdemoKEY demo@kube-coder',
    },
    gh_cli: { installed: true, authenticated: true, username: 'demo-developer' },
    git_config: { user_name: 'Demo Developer', user_email: 'demo@example.com' },
  };
}
let github = seedGithub();
let keySeq = 0;

export function demoGithubStatus(): DemoGithubStatus {
  return JSON.parse(JSON.stringify(github));
}

export function demoSetGitConfig(name: string, email: string): void {
  github = { ...github, git_config: { user_name: name.trim(), user_email: email.trim() } };
}

/** A new (fake, unusable) key pair, so "Generate" visibly changes the key. */
export function demoGenerateSshKey(email: string): DemoGithubStatus['ssh'] {
  keySeq += 1;
  const tag = `demo${String(keySeq).padStart(4, '0')}`;
  github = {
    ...github,
    ssh: {
      configured: true,
      key_type: 'ed25519',
      key_fingerprint: `SHA256:${tag}${'0'.repeat(39 - tag.length)}new`,
      public_key: `ssh-ed25519 AAAAC3NzaC1lZDI1${tag}NOTAREALKEY${tag} ${email || 'demo@example.com'}`,
    },
  };
  return { ...github.ssh };
}

// ---- Self-serve updates ----------------------------------------------------------

/** The simulated restart: health reads "down" until this time. */
export const demoUpdate = { version: 'v1.89.0', latest: 'v1.90.0', rollingUntil: 0 };
export const DEMO_ROLL_MS = 8000;

export function demoWorkspaceVersion() {
  return {
    available: true,
    version: demoUpdate.version,
    latestVersion: demoUpdate.latest,
    updateAvailable: demoUpdate.version !== demoUpdate.latest,
  };
}

/** "Restart & update": the pod is reported down for a few seconds, then back
 *  on the new version — the same sequence the card watches for in real life. */
export function demoRunUpdate(at = Date.now()) {
  const from = demoUpdate.version;
  if (from === demoUpdate.latest) return { ok: true, rolled: false, toVersion: from };
  demoUpdate.version = demoUpdate.latest;
  demoUpdate.rollingUntil = at + DEMO_ROLL_MS;
  return { ok: true, rolled: true, fromVersion: from, toVersion: demoUpdate.latest };
}

export function demoRolling(at = Date.now()): boolean {
  return at < demoUpdate.rollingUntil;
}

// ---- On-demand agent harnesses (#1039) -------------------------------------------

export interface DemoHarnessStatus {
  id: string;
  title: string;
  assistants: string[];
  bins: string[];
  pinned_version: string;
  installed_version: string | null;
  image_provided: boolean;
  state: 'installed' | 'outdated' | 'image' | 'available' | 'installing';
  installing?: boolean;
  log?: string;
  error?: string | null;
}

function seedHarnesses(): DemoHarnessStatus[] {
  return [
    {
      id: 'claude',
      title: 'Claude Code',
      assistants: ['claude'],
      bins: ['claude'],
      pinned_version: '2.1.347',
      installed_version: '2.1.347',
      image_provided: true,
      state: 'installed',
      installing: false,
      log: '',
      error: null,
    },
    {
      id: 'codex',
      title: 'Codex',
      assistants: ['codex'],
      bins: ['codex'],
      pinned_version: '0.177.4',
      installed_version: null,
      image_provided: false,
      state: 'available',
      installing: false,
      log: '',
      error: null,
    },
    {
      id: 'dsh',
      title: 'DeepSeek Harness',
      assistants: ['deepseek-harness'],
      bins: ['dsh'],
      pinned_version: '0.3.0-rc.2',
      installed_version: '0.2.1-rc.5',
      image_provided: false,
      state: 'outdated',
      installing: false,
      log: '',
      error: null,
    },
  ];
}
let harnesses = seedHarnesses();

export function demoListHarnesses(): DemoHarnessStatus[] {
  return JSON.parse(JSON.stringify(harnesses)) as DemoHarnessStatus[];
}

export function demoInstallHarness(id: string): DemoHarnessStatus {
  const row = harnesses.find((h) => h.id === id);
  if (!row) throw new Error(`unknown harness '${id}'`);
  row.installed_version = row.pinned_version;
  row.state = 'installed';
  row.installing = false;
  row.error = null;
  row.log = `${SIMULATED}: installed ${row.title} ${row.pinned_version}`;
  return JSON.parse(JSON.stringify(row)) as DemoHarnessStatus;
}

/** Back to the seeded state (tests, and a fresh demo session). */
export function resetDemoSettings(): void {
  keys = seedKeys();
  mcp = seedMcp();
  credentials = seedCredentials();
  links = seedLinks();
  github = seedGithub();
  harnesses = seedHarnesses();
  keySeq = 0;
  demoUpdate.version = 'v1.89.0';
  demoUpdate.rollingUntil = 0;
}
