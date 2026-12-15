/**
 * Demo-mode Settings state: every card has pre-populated content, its actions
 * change it, and nothing that looks like a real credential is ever kept.
 */
import { beforeEach, describe, expect, it } from 'vitest';
import {
  DEMO_ROLL_MS,
  SIMULATED,
  demoCreateGatewayLink,
  demoDeleteGatewayCredentials,
  demoDeleteGatewayLink,
  demoDeleteMcp,
  demoDeleteProviderKey,
  demoGatewayCredentials,
  demoGatewayLinks,
  demoGenerateSshKey,
  demoGithubStatus,
  demoInstallHarness,
  demoListHarnesses,
  demoListMcp,
  demoProviderKeys,
  demoPutGatewayCredentials,
  demoRolling,
  demoRunUpdate,
  demoSaveMcp,
  demoSetGitConfig,
  demoSetProviderKey,
  demoTestGateway,
  demoWorkspaceVersion,
  resetDemoSettings,
} from './demoSettings';

beforeEach(() => resetDemoSettings());

describe('demoSettings', () => {
  it('provider keys: keeps only the masked hint of a saved key', () => {
    expect(demoProviderKeys().ANTHROPIC_API_KEY.set).toBe(true);
    demoSetProviderKey('DEEPSEEK_API_KEY', 'sk-verysecretvalue-9z9z');
    const v = demoProviderKeys().DEEPSEEK_API_KEY;
    expect(v).toEqual({ set: true, hint: '…9z9z' });
    expect(JSON.stringify(demoProviderKeys())).not.toContain('verysecret');
    demoDeleteProviderKey('DEEPSEEK_API_KEY');
    expect(demoProviderKeys().DEEPSEEK_API_KEY.set).toBe(false);
  });

  it('MCP: add, edit (blank secret keeps the stored hint), toggle, remove', () => {
    expect(demoListMcp().length).toBe(3);
    const sync = demoSaveMcp({ name: 'linear', command: 'npx', args: ['linear-mcp'], env: { KEY: 'abcd1234' } });
    expect(sync.claude).toBe('ok');
    expect(demoListMcp().find((m) => m.name === 'linear')?.env.KEY).toBe('…1234');
    demoSaveMcp({ name: 'linear', command: 'npx', args: [], env: { KEY: '' }, enabled: false });
    expect(demoListMcp().find((m) => m.name === 'linear')).toMatchObject({ enabled: false, env: { KEY: '…1234' } });
    demoDeleteMcp('linear');
    expect(demoListMcp().map((m) => m.name)).not.toContain('linear');
  });

  it('WhatsApp: configured out of the box; test is labelled simulated', () => {
    expect(demoGatewayCredentials().configured).toBe(true);
    const t = demoTestGateway();
    expect(t.ok).toBe(true);
    expect(t.detail.startsWith(SIMULATED)).toBe(true);
  });

  it('WhatsApp: save masks secrets, disconnect clears, test then says why', () => {
    demoPutGatewayCredentials({
      provider_id: 'meta',
      creds: { access_token: 'EAAGsecret1234', app_secret: 'appsecret5678', verify_token: 'mine' },
      sender_number: '1234567890',
    });
    const c = demoGatewayCredentials();
    expect(c.provider_id).toBe('meta');
    expect(c.fields.access_token).toEqual({ set: true, hint: '…1234' });
    expect(c.fields.verify_token).toEqual({ set: true, value: 'mine' });
    expect(c.fields.phone_number_id?.value).toBe('1234567890');
    demoDeleteGatewayCredentials();
    expect(demoGatewayCredentials().configured).toBe(false);
    expect(demoTestGateway().ok).toBe(false);
  });

  it('WhatsApp: pairing code and unlink', () => {
    expect(demoCreateGatewayLink('workspace').code).toMatch(/^\d{6}$/);
    const [link] = demoGatewayLinks();
    demoDeleteGatewayLink(link.id);
    expect(demoGatewayLinks()).toEqual([]);
  });

  it('Git: a demo identity (no personal data); save and regenerate the key', () => {
    expect(demoGithubStatus().git_config?.user_email).toBe('demo@example.com');
    demoSetGitConfig(' Ada ', ' ada@example.com ');
    expect(demoGithubStatus().git_config).toEqual({ user_name: 'Ada', user_email: 'ada@example.com' });
    const before = demoGithubStatus().ssh?.key_fingerprint;
    const ssh = demoGenerateSshKey('ada@example.com');
    expect(ssh?.key_fingerprint).not.toBe(before);
    expect(ssh?.public_key).toMatch(/NOTAREALKEY/);
  });

  it('Updates: a roll reports down for a while, then the new version', () => {
    const at = 1_000_000;
    expect(demoWorkspaceVersion().updateAvailable).toBe(true);
    const r = demoRunUpdate(at);
    expect(r).toMatchObject({ rolled: true, toVersion: 'v1.90.0' });
    expect(demoRolling(at + 1)).toBe(true);
    expect(demoRolling(at + DEMO_ROLL_MS)).toBe(false);
    expect(demoWorkspaceVersion()).toMatchObject({ version: 'v1.90.0', updateAvailable: false });
    expect(demoRunUpdate(at)).toMatchObject({ rolled: false });
  });

  it('Harnesses: lists installed/available/outdated and installs on demand', () => {
    const before = demoListHarnesses();
    expect(before.find((h) => h.id === 'codex')?.state).toBe('available');
    expect(before.find((h) => h.id === 'dsh')?.state).toBe('outdated');
    const res = demoInstallHarness('codex');
    expect(res.state).toBe('installed');
    expect(res.installed_version).toBe(res.pinned_version);
    expect(demoListHarnesses().find((h) => h.id === 'codex')?.state).toBe('installed');
  });
});
