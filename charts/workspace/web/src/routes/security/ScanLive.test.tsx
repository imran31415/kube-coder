import { render, screen, within } from '@testing-library/preact';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ScanDetail } from '../../api/scans';
import { serverMode } from '../../store/server-mode';

const store = vi.hoisted(() => ({
  remove: vi.fn(),
  stop: vi.fn(),
  rerun: vi.fn(),
  openModelSettings: vi.fn(),
  dismissFinding: vi.fn(),
}));
vi.mock('../../store/scans', () => store);

import { ScanLive } from './ScanLive';

const REPORT = { text: '## Executive summary', location: '/runs/r1/report.md' };

function scan(over: Partial<ScanDetail> = {}): ScanDetail {
  return {
    id: 'scn_abc123def456',
    status: 'done',
    backend: 'local-strix',
    target: { port: 3000, name: 'juice-shop', url: 'http://172.17.0.1:3000' },
    mode: 'quick',
    model: 'prov/model',
    budget_usd: 5,
    instruction: '',
    usage: { requests: 3, input_tokens: 0, output_tokens: 0, total_tokens: 0, cost_usd: 0.2 },
    counts: { critical: 0, high: 0, medium: 0, low: 0, other: 0, total: 0 },
    started_at: 1_759_046_400,
    ended_at: 1_759_046_700,
    error: null,
    findings: [],
    dispositions: {},
    summary: 'The scan of juice-shop finished.',
    end_reason: 'completed',
    ...over,
  };
}

describe('ScanLive header', () => {
  beforeEach(() => {
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  });

  it('names the app, and keeps the port out of the subtitle (#1008)', () => {
    const { container } = render(<ScanLive scan={scan()} />);
    expect(screen.getByRole('heading', { level: 2 }).textContent).toContain('juice-shop');
    const sub = container.querySelector('.scan-sub')?.textContent ?? '';
    expect(sub).toContain('Quick scan');
    expect(sub).not.toMatch(/port/i);
    expect(sub).not.toContain('3000');
  });
});

describe('ScanLive scanner notes', () => {
  beforeEach(() => {
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  });

  it('keeps the scanner\u2019s write-up closed until asked for', () => {
    const { container } = render(<ScanLive scan={scan({ report: REPORT })} />);
    expect(screen.queryByRole('complementary', { name: 'Scanner notes' })).toBeNull();
    expect(container.querySelector('.has-report')).toBeNull();
  });

  it('opens beside the scan, and can be hidden again', async () => {
    const { container } = render(<ScanLive scan={scan({ report: REPORT })} />);
    await userEvent.click(screen.getByRole('button', { name: 'Scanner notes' }));
    expect(screen.getByRole('complementary', { name: 'Scanner notes' })).toBeTruthy();
    expect(container.querySelector('.scan-layout.has-report')).toBeTruthy();
    // Its own button is gone while it is open: one way in, one way out.
    expect(screen.queryByRole('button', { name: 'Scanner notes' })).toBeNull();

    await userEvent.click(screen.getByRole('button', { name: 'Hide scanner notes' }));
    expect(screen.queryByRole('complementary', { name: 'Scanner notes' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Scanner notes' })).toBeTruthy();
  });

  it('has no panel and no button when the scanner wrote nothing', () => {
    render(<ScanLive scan={scan()} />);
    expect(screen.queryByRole('complementary', { name: 'Scanner notes' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Scanner notes' })).toBeNull();
  });

  it('warns that deleting the scan deletes its saved report too', async () => {
    render(<ScanLive scan={scan({ download: { name: 'juice-shop-scan.zip' } })} />);
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(screen.getByText(/findings and its saved report will be removed/)).toBeTruthy();
  });
});

const SQLI = {
  id: 'vuln-0001',
  severity: 'critical',
  title: 'Login accepts injected SQL',
  endpoint: '/rest/user/login',
  method: 'post',
  cvss: 9.8,
  cwe: 'CWE-89',
  impact: 'Anyone can sign in as any user.',
  evidence: 'The login answered 200 for an injected email.',
  poc_script_code: '```bash\ncurl -s http://localhost:3000/rest/user/login\n```',
  remediation_steps: 'Use parameterised queries.',
};
const CART = {
  id: 'vuln-0002',
  severity: 'high',
  title: 'Cart accepts negative quantities',
  endpoint: 'POST /api/BasketItems',
  impact: 'An order total can go below zero.',
};
const TRACE = { id: 'vuln-0003', severity: 'low', title: 'Error pages show stack traces' };

function found(over: Partial<ScanDetail> = {}): ScanDetail {
  return scan({
    findings: [TRACE, CART, SQLI],
    counts: { critical: 1, high: 1, medium: 0, low: 1, other: 0, total: 3 },
    evidence_ids: { 'vuln-0001': 'EV-0001', 'vuln-0002': 'EV-0002', 'vuln-0003': 'EV-0003' },
    fix_first: ['vuln-0001', 'vuln-0002'],
    download: { name: 'juice-shop-scan.zip', report_location: '/scans/s1/report.md' },
    summary: 'A quick scan of juice-shop finished and found 3 problems.',
    ...over,
  });
}

// Within the list: a "fix first" line names the same finding.
const row = (title: string) =>
  within(screen.getByRole('navigation', { name: 'Findings' })).getByRole('button', {
    name: new RegExp(title),
  });
const detail = () => screen.getByRole('article', { name: 'Finding' });

describe('ScanLive as the report of a finished scan', () => {
  beforeEach(() => {
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  });

  it('says how long it took and what it cost in one quiet line', () => {
    const { container } = render(<ScanLive scan={found()} />);
    const sub = container.querySelector('.scan-sub')?.textContent ?? '';
    expect(sub).toContain('Took 5m');
    expect(sub).toContain('$0.20 spent');
    // The three big numbers belong to a scan that is still running.
    expect(screen.queryByLabelText('Progress')).toBeNull();
  });

  it('offers the download and the chat in the header', () => {
    render(<ScanLive scan={found()} />);
    expect(screen.getByRole('button', { name: 'Download report and evidence' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Open in new chat' })).toBeTruthy();
  });

  it('counts the findings by severity beside how the scan ended', () => {
    render(<ScanLive scan={found({ caveats: ['The admin pages were not reached.'] })} />);
    const counts = screen.getByRole('region', { name: 'Findings by severity' });
    expect(counts.textContent).toContain('1Critical');
    expect(counts.textContent).toContain('0Medium');
    // Said once, under the numbers it qualifies.
    expect(screen.getAllByText('The admin pages were not reached.')).toHaveLength(1);
    expect(counts.textContent).toContain('Not fully covered');
  });

  it('lists every finding worst first, each with its evidence ID', () => {
    render(<ScanLive scan={found()} />);
    const rows = screen.getByRole('navigation', { name: 'Findings' }).querySelectorAll('button');
    expect([...rows].map((r) => r.querySelector('strong')?.textContent)).toEqual([
      'Login accepts injected SQL',
      'Cart accepts negative quantities',
      'Error pages show stack traces',
    ]);
    expect(rows[0].textContent).toContain('Critical');
    expect(rows[0].textContent).toContain('POST /rest/user/login');
    expect(rows[0].textContent).toContain('EV-0001');
  });

  it('opens on the worst finding, and shows another when it is picked', async () => {
    render(<ScanLive scan={found()} />);
    expect(row('Login accepts injected SQL')).toHaveAttribute('aria-pressed', 'true');
    expect(detail().textContent).toContain('Anyone can sign in as any user.');

    await userEvent.click(row('Cart accepts negative quantities'));
    expect(row('Cart accepts negative quantities')).toHaveAttribute('aria-pressed', 'true');
    expect(row('Login accepts injected SQL')).toHaveAttribute('aria-pressed', 'false');
    expect(detail().textContent).toContain('An order total can go below zero.');
  });

  it('goes to a finding from its "fix first" line', async () => {
    render(<ScanLive scan={found()} />);
    const outcome = screen.getByRole('region', { name: 'How this scan ended' });
    expect(outcome.textContent).toContain('Fix first');
    expect(outcome.textContent).toContain('Then');
    await userEvent.click(
      [...outcome.querySelectorAll('button')].find((b) => b.textContent === 'Cart accepts negative quantities')!,
    );
    expect(detail().textContent).toContain('An order total can go below zero.');
  });

  it('keeps showing the finding being read when a worse one arrives', () => {
    const view = render(<ScanLive scan={found({ status: 'running', ended_at: null, findings: [TRACE] })} />);
    expect(detail().textContent).toContain('Error pages show stack traces');
    view.rerender(<ScanLive scan={found({ status: 'running', ended_at: null, findings: [TRACE, SQLI] })} />);
    expect(detail().textContent).toContain('Error pages show stack traces');
    expect(row('Login accepts injected SQL')).toHaveAttribute('aria-pressed', 'false');
  });

  it('sets dismissed findings apart at the end, and never hides them', () => {
    render(<ScanLive scan={found({ dispositions: { 'vuln-0001': 'dismissed' } })} />);
    const list = screen.getByRole('navigation', { name: 'Findings' });
    expect(screen.getByRole('heading', { name: 'Dismissed' })).toBeTruthy();
    const titles = [...list.querySelectorAll('strong')].map((s) => s.textContent);
    expect(titles).toEqual([
      'Cart accepts negative quantities',
      'Error pages show stack traces',
      'Login accepts injected SQL',
    ]);
    // The worst OPEN finding leads now.
    expect(row('Cart accepts negative quantities')).toHaveAttribute('aria-pressed', 'true');
  });

  it('keeps the live numbers and no download while the scan runs', () => {
    render(<ScanLive scan={found({ status: 'running', ended_at: null, download: undefined })} />);
    expect(screen.getByLabelText('Progress')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Download report and evidence' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Stop scan' })).toBeTruthy();
  });

  it('hides the download, the chat and Delete from the read-only demo', () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'none', demoShowAll: false };
    render(<ScanLive scan={found()} />);
    expect(screen.queryByRole('button', { name: 'Download report and evidence' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open in new chat' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull();
    // The findings themselves stay readable.
    expect(detail().textContent).toContain('Login accepts injected SQL');
  });
});
