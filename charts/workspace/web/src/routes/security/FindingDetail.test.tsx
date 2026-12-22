import { render, screen, within } from '@testing-library/preact';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Finding } from '../../api/scans';
import { serverMode } from '../../store/server-mode';
import { toasts } from '../../store/ui';

const store = vi.hoisted(() => ({ dismissFinding: vi.fn() }));
vi.mock('../../store/scans', () => store);

import { FindingDetail } from './FindingDetail';

const SCRIPT = "curl -s http://localhost:3000/rest/user/login -d '{\"email\":\"x\"}'";

const FINDING: Finding = {
  id: 'vuln-0001',
  severity: 'critical',
  title: 'Login accepts injected SQL',
  endpoint: '/rest/user/login',
  method: 'post',
  cvss: 9.8,
  cwe: 'CWE-89',
  confidence: 'high',
  description: 'The login query is built from the email field.',
  impact: 'Anyone can sign in as **any user**.',
  evidence: 'The login answered `200` for an injected email.',
  poc_description: 'Send the request below.',
  poc_script_code: `\`\`\`bash\n${SCRIPT}\n\`\`\``,
  remediation_steps: 'Use parameterised queries.',
  technical_analysis: 'String concatenation in the query.',
  brand_new_field: 'something a newer scanner added',
};

function show(over: Partial<Parameters<typeof FindingDetail>[0]> = {}) {
  return render(
    <FindingDetail
      scanId="scn_abc123def456"
      finding={FINDING}
      dismissed={false}
      evidenceId="EV-0001"
      inDownload
      {...over}
    />,
  );
}

describe('FindingDetail', () => {
  beforeEach(() => {
    toasts.value = [];
    store.dismissFinding.mockReset();
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  });
  afterEach(() => vi.unstubAllGlobals());

  it('leads with how bad, what, and where', () => {
    show();
    const pane = screen.getByRole('article', { name: 'Finding' });
    expect(pane.querySelector('.sev-critical')?.textContent).toBe('Critical');
    expect(screen.getByRole('heading', { name: 'Login accepts injected SQL' })).toBeTruthy();
    const facts = pane.querySelector('.finding-facts')?.textContent ?? '';
    expect(facts).toContain('Endpoint POST /rest/user/login');
    expect(facts).toContain('CVSS 9.8');
    // "CWE-89" already says CWE.
    expect(facts).toContain('CWE-89');
    expect(facts).not.toContain('CWE CWE');
  });

  it('shows why it matters, the evidence with its ID, and the fix', () => {
    show();
    expect(screen.getByRole('heading', { name: 'Why it matters' })).toBeTruthy();
    expect(screen.getByText(/Anyone can sign in as/)).toBeTruthy();
    const evidence = screen.getByRole('region', { name: 'Evidence' });
    expect(evidence.textContent).toContain('EV-0001');
    expect(evidence.textContent).toContain('Included in the scan download');
    expect(screen.getByRole('heading', { name: 'How to fix it' })).toBeTruthy();
    expect(screen.getByText('Use parameterised queries.')).toBeTruthy();
  });

  it('lays the scanner\u2019s Markdown out instead of showing its marks', () => {
    show();
    const pane = screen.getByRole('article', { name: 'Finding' });
    expect(pane.querySelector('strong')?.textContent).toBe('any user');
    expect(pane.textContent).not.toContain('**');
  });

  it('opens on what happened, and switches to how to reproduce it', async () => {
    show();
    const evidence = screen.getByRole('region', { name: 'Evidence' });
    expect(screen.getByRole('tab', { name: 'What happened' })).toHaveAttribute('aria-selected', 'true');
    expect(evidence.textContent).toContain('The login answered');
    expect(evidence.textContent).not.toContain('curl -s');

    await userEvent.click(screen.getByRole('tab', { name: 'Reproduce' }));
    expect(screen.getByRole('tab', { name: 'Reproduce' })).toHaveAttribute('aria-selected', 'true');
    expect(evidence.textContent).toContain('Send the request below.');
    // The script, without the code fence a model wraps it in.
    expect(evidence.querySelector('.evidence-script pre')?.textContent).toBe(SCRIPT);
  });

  it('copies the script, ready to paste', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    show();
    await userEvent.click(screen.getByRole('tab', { name: 'Reproduce' }));
    await userEvent.click(screen.getByRole('button', { name: 'Copy script' }));
    expect(writeText).toHaveBeenCalledWith(SCRIPT);
    expect(toasts.value.map((t) => t.message)).toEqual(['Script copied']);
  });

  it('offers no tabs when there is only one thing to show', () => {
    show({ finding: { ...FINDING, poc_description: '', poc_script_code: '' } });
    expect(screen.queryByRole('tab')).toBeNull();
    expect(screen.getByRole('region', { name: 'Evidence' }).textContent).toContain('The login answered');
  });

  it('says so when the scanner recorded no evidence', () => {
    show({ finding: { id: 'v9', severity: 'low', title: 'Odd header' }, evidenceId: undefined });
    expect(screen.getByText('The scanner recorded no evidence for this finding.')).toBeTruthy();
    expect(screen.queryByText('More detail')).toBeNull();
  });

  it('keeps everything else the scanner said under "More detail", closed', () => {
    show();
    const more = screen.getByText('More detail').closest('details')!;
    expect(more.open).toBe(false);
    const inside = within(more);
    expect(inside.getByRole('heading', { name: 'What it is' })).toBeTruthy();
    expect(inside.getByRole('heading', { name: 'Technical detail' })).toBeTruthy();
    expect(more.textContent).toContain('Confidence high');
    // A field this page has no name for is still shown, never dropped.
    expect(more.textContent).toContain('brand_new_field');
    expect(more.textContent).toContain('something a newer scanner added');
  });

  it('shows text exactly as written when Markdown would hide part of it', () => {
    const body = 'HTTP/1.1 200 OK\n\n<html><script>steal()</script></html>';
    const { container } = show({ finding: { ...FINDING, evidence: body } });
    expect(container.querySelector('.evidence .scanner-text.is-exact')?.textContent).toBe(body);
    expect(container.querySelector('script')).toBeNull();
  });

  it('dismisses and restores', async () => {
    const view = show();
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(store.dismissFinding).toHaveBeenCalledWith('scn_abc123def456', 'vuln-0001', 'dismissed');

    view.unmount();
    show({ dismissed: true });
    expect(screen.getByText('Dismissed')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Restore' }));
    expect(store.dismissFinding).toHaveBeenLastCalledWith('scn_abc123def456', 'vuln-0001', 'open');
  });

  it('offers no Dismiss in the read-only demo', () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'none', demoShowAll: false };
    show();
    expect(screen.queryByRole('button', { name: 'Dismiss' })).toBeNull();
    expect(screen.getByRole('heading', { name: 'Why it matters' })).toBeTruthy();
  });
});
