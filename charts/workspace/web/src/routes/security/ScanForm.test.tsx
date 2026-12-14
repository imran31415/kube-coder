import { act, render, screen, within } from '@testing-library/preact';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../api/scans';
import type { ConnectionView, ScanTarget } from '../../api/scans';
import { ApiError } from '../../api/client';
import { currentPath } from '../../store/router';
import {
  connection,
  connectionResult,
  modelSettingsOpen,
  requestedPort,
  targets,
  targetsLoaded,
} from '../../store/scans';
import { serverMode } from '../../store/server-mode';
import { ScanForm, TARGET_POLL_MS } from './ScanForm';

function view(state: ConnectionView['install']['state'], error = ''): ConnectionView {
  return {
    model: 'prov/model',
    api_base: '',
    has_key: true,
    uses_subscription: false,
    subscription: { signed_in: false },
    configured: true,
    install: { state, version: '1', error },
    backend: { ok: true, reason: '', detail: '' },
  };
}

const APP: ScanTarget = {
  port: 3000,
  name: 'shop',
  label: 'shop',
  kind: 'web',
  addr: '127.0.0.1',
  reachable: true,
  reason: '',
};

const API_APP: ScanTarget = {
  port: 8080,
  name: '',
  label: 'Node app',
  kind: 'http',
  addr: '0.0.0.0',
  reachable: true,
  reason: '',
};

function setup(rows: ScanTarget[] = [APP]) {
  vi.spyOn(api, 'listScanTargets').mockResolvedValue({ targets: rows });
  targets.value = rows;
  targetsLoaded.value = true;
}

/** The 5-second re-check, run by hand. Every other interval (the test
 *  library's own waits) still runs for real. */
function capturePoll(): () => Promise<void> {
  let poll: (() => void) | null = null;
  const real = window.setInterval.bind(window);
  vi.spyOn(window, 'setInterval').mockImplementation(((
    fn: TimerHandler,
    ms?: number,
    ...rest: unknown[]
  ) => {
    if (ms === TARGET_POLL_MS) {
      poll = fn as () => void;
      return 0;
    }
    return real(fn, ms, ...rest);
  }) as typeof window.setInterval);
  return async () => {
    await act(async () => {
      poll?.();
    });
  };
}

beforeEach(() => {
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  connection.value = view('ready');
  connectionResult.value = null;
  modelSettingsOpen.value = false;
  requestedPort.value = null;
  targets.value = [];
  targetsLoaded.value = false;
  vi.spyOn(api, 'listScans').mockResolvedValue({ scans: [] });
});
afterEach(() => vi.restoreAllMocks());

/** On a first connect, Save swaps the connect form for this one — so this
 *  is where the install and the connection check have to be said (#886). */
describe('ScanForm model status', () => {
  beforeEach(() => setup());

  it('says the scanner is being set up, and holds Start until it is', async () => {
    connection.value = view('installing');
    render(<ScanForm />);
    expect(await screen.findByText(/Setting up the scanner/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Start scan' })).toHaveProperty('disabled', true);
  });

  it('shows a failed connection check beside Start, with the way to fix it', async () => {
    connectionResult.value = { ok: false, detail: 'The scanner does not recognise this model name.' };
    render(<ScanForm />);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('did not pass its connection check');
    expect(alert.textContent).toContain('does not recognise this model name');
    // Not blocked: a provider that was busy a minute ago may not be now.
    expect(screen.getByRole('button', { name: 'Start scan' })).toHaveProperty('disabled', false);
    await userEvent.click(screen.getByRole('button', { name: 'Model settings' }));
    expect(modelSettingsOpen.value).toBe(true);
  });

  it('says why the scanner could not be installed', async () => {
    connection.value = view('failed', 'pip exited 1');
    render(<ScanForm />);
    expect((await screen.findByRole('alert')).textContent).toContain('could not be set up: pip exited 1');
  });

  it('says nothing when the model is ready and passed', async () => {
    connectionResult.value = { ok: true, detail: 'The model answered.' };
    render(<ScanForm />);
    await screen.findByRole('button', { name: 'Start scan' });
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByText(/Setting up the scanner/)).toBeNull();
  });

  it('asks for a model before Start works', async () => {
    connection.value = { ...view('ready'), configured: false };
    render(<ScanForm />);
    expect(await screen.findByText('Connect a model first.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Start scan' })).toHaveProperty('disabled', true);
  });
});

/** The workspace picks the app; the user only presses Start (#1008). */
describe('ScanForm picks the app', () => {
  it('shows the app by name, and never a port or an address', async () => {
    setup([APP, API_APP]);
    const { container } = render(<ScanForm />);
    expect(await screen.findByText('shop')).toBeTruthy();
    expect(screen.getByText(/Website · ready to scan/)).toBeTruthy();
    const text = container.textContent ?? '';
    expect(text).not.toMatch(/\bport\b/i);
    expect(text).not.toContain('3000');
    expect(text).not.toContain('8080');
    expect(text).not.toContain('0.0.0.0');
    expect(text).not.toContain('127.0.0.1');
  });

  it('offers no Change when there is only one app', async () => {
    setup([APP]);
    render(<ScanForm />);
    await screen.findByText('shop');
    expect(screen.queryByRole('button', { name: 'Change' })).toBeNull();
  });

  it('lets the user pick another app, and scans that one', async () => {
    setup([APP, API_APP]);
    const create = vi.spyOn(api, 'createScan').mockResolvedValue({ scan_id: 'abc' } as never);
    render(<ScanForm />);
    const change = await screen.findByRole('button', { name: 'Change' });
    expect(change.getAttribute('aria-expanded')).toBe('false');
    await userEvent.click(change);
    expect(screen.getByRole('button', { name: 'Done' }).getAttribute('aria-expanded')).toBe('true');
    await userEvent.click(screen.getByRole('radio', { name: /Node app/ }));
    // Picking closes the list and shows the new choice.
    expect(screen.queryByRole('radio', { name: /Node app/ })).toBeNull();
    expect(screen.getByText('Node app')).toBeTruthy();
    expect(screen.getByText(/API · ready to scan/)).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Start scan' }));
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ port: 8080 }));
  });

  it('starts on the app a Scan button elsewhere asked for, then forgets the ask', async () => {
    setup([APP, API_APP]);
    requestedPort.value = 8080;
    render(<ScanForm />);
    expect(await screen.findByText('Node app')).toBeTruthy();
    expect(requestedPort.value).toBeNull();
    // Still that app after the ask is forgotten.
    expect(screen.getByText('Node app')).toBeTruthy();
  });

  it('says why an app cannot be scanned, and holds Start', async () => {
    const reason = "The scanner can't reach this app, because it only accepts connections from inside the workspace.";
    setup([{ ...APP, reachable: false, reason }]);
    render(<ScanForm />);
    expect(await screen.findByText(reason)).toBeTruthy();
    expect(screen.getByText(/can’t be reached/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Start scan' })).toHaveProperty('disabled', true);
  });
});

describe('ScanForm waits for an app', () => {
  it('looks, then waits, then shows the app as soon as it starts', async () => {
    const runPoll = capturePoll();
    let answer: (v: { targets: ScanTarget[] }) => void = () => {};
    const list = vi
      .spyOn(api, 'listScanTargets')
      .mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
      .mockResolvedValue({ targets: [APP] });
    render(<ScanForm />);
    expect(screen.getByText('Looking for your app…')).toBeTruthy();

    await act(async () => answer({ targets: [] }));
    expect(await screen.findByText('Waiting for your app')).toBeTruthy();
    expect(screen.getByText('Start your app and it shows up here by itself.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Start scan' })).toBeNull();

    await runPoll();
    expect(await screen.findByText('shop')).toBeTruthy();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it('keeps the app on screen when one re-check fails', async () => {
    const runPoll = capturePoll();
    vi.spyOn(api, 'listScanTargets')
      .mockResolvedValueOnce({ targets: [APP] })
      .mockRejectedValueOnce(new Error('network blip'));
    render(<ScanForm />);
    await screen.findByText('shop');
    await runPoll();
    expect(screen.getByText('shop')).toBeTruthy();
    expect(screen.queryByText('Waiting for your app')).toBeNull();
  });

  it('does not re-check while the tab is hidden', async () => {
    const runPoll = capturePoll();
    const list = vi.spyOn(api, 'listScanTargets').mockResolvedValue({ targets: [] });
    render(<ScanForm />);
    await screen.findByText('Waiting for your app');
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    await runPoll();
    expect(list).toHaveBeenCalledTimes(1);
    hidden.mockRestore();
    await runPoll();
    expect(list).toHaveBeenCalledTimes(2);
  });
});

describe('ScanForm options and cost', () => {
  beforeEach(() => setup());

  it('keeps More options closed, and still says what the scan will cost', async () => {
    const { container } = render(<ScanForm />);
    await screen.findByText('shop');
    expect(container.querySelector('details.scan-options')?.hasAttribute('open')).toBe(false);
    expect(screen.getByText('Quick check · about 5 min · stops at $5')).toBeTruthy();
  });

  it('follows the choices in the line under Start, and sends them', async () => {
    const create = vi.spyOn(api, 'createScan').mockResolvedValue({ scan_id: 'abc' } as never);
    render(<ScanForm />);
    await userEvent.click(await screen.findByText('More options'));
    await userEvent.click(screen.getByRole('radio', { name: 'Deep' }));
    await userEvent.click(screen.getByRole('radio', { name: '$20' }));
    await userEvent.type(screen.getByPlaceholderText(/login and checkout/), '  the admin page ');
    expect(screen.getByText('Deep scan · 1 to 4 hours · stops at $20')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Start scan' }));
    expect(create).toHaveBeenCalledWith({
      port: 3000,
      mode: 'deep',
      budget_usd: 20,
      instruction: 'the admin page',
    });
  });

  it('says plainly when there is no spending limit, and holds Start on a bad amount', async () => {
    render(<ScanForm />);
    await userEvent.click(await screen.findByText('More options'));
    await userEvent.click(screen.getByRole('radio', { name: 'Custom' }));
    const amount = screen.getByLabelText('Spending limit in US dollars');
    await userEvent.clear(amount);
    expect(screen.getByText('Quick check · about 5 min · no spending limit')).toBeTruthy();
    expect(screen.getByText(/With no limit the scan runs until it finishes/)).toBeTruthy();

    await userEvent.type(amount, 'lots');
    expect(screen.getByText('Check the spending limit under More options.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Start scan' })).toHaveProperty('disabled', true);
  });
});

describe('ScanForm start', () => {
  beforeEach(() => setup());

  it('opens the new scan', async () => {
    vi.spyOn(api, 'createScan').mockResolvedValue({ scan_id: 'abc' } as never);
    render(<ScanForm />);
    await userEvent.click(await screen.findByRole('button', { name: 'Start scan' }));
    expect(currentPath.value).toBe('/security/abc');
  });

  it('says a refusal beside the button, which then offers to try again', async () => {
    const message =
      'Your app stopped answering, so the scan was not started. Check that it is still running, then try again.';
    vi.spyOn(api, 'createScan').mockRejectedValue(
      new ApiError(message, 400, { error: message, code: 'target_unreachable' }),
    );
    render(<ScanForm />);
    await userEvent.click(await screen.findByRole('button', { name: 'Start scan' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(message);
    expect(within(alert).queryByRole('button', { name: 'Model settings' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Try again' })).toHaveProperty('disabled', false);
  });

  it('offers Model settings when the model name is the problem', async () => {
    vi.spyOn(api, 'createScan').mockRejectedValue(
      new ApiError('The scanner does not recognise this model name.', 400, {
        error: 'The scanner does not recognise this model name.',
        code: 'model_invalid',
      }),
    );
    render(<ScanForm />);
    await userEvent.click(await screen.findByRole('button', { name: 'Start scan' }));
    const alert = await screen.findByRole('alert');
    await userEvent.click(within(alert).getByRole('button', { name: 'Model settings' }));
    expect(modelSettingsOpen.value).toBe(true);
  });

  describe('an app that turns the scanner away (#1019)', () => {
    const fix = "ALLOWED_HOSTS = ['localhost', '127.0.0.1', '172.17.0.1']";
    const summary =
      "Your app is turning the scanner away, so the scan was not started: Django only answers visits addressed to localhost unless it is told otherwise. Add this line at the end of your project's settings.py, then start the scan again:";
    const refusal = () =>
      new ApiError(`${summary} ${fix}`, 409, {
        error: `${summary} ${fix}`,
        code: 'host_refused',
        summary,
        fix,
        framework: 'django',
        settings_file: '',
      });

    it('shows the sentence and the exact line, once, with Copy', async () => {
      vi.spyOn(api, 'createScan').mockRejectedValue(refusal());
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, 'clipboard', {
        value: { writeText },
        configurable: true,
      });
      render(<ScanForm />);
      await userEvent.click(await screen.findByRole('button', { name: 'Start scan' }));
      const alert = await screen.findByRole('alert');
      expect(alert.textContent).toContain(summary);
      expect(within(alert).getByText(fix).tagName).toBe('CODE');
      expect(alert.textContent?.split(fix).length).toBe(2);
      await userEvent.click(within(alert).getByRole('button', { name: 'Copy the line' }));
      expect(writeText).toHaveBeenCalledWith(fix);
      expect(within(alert).getByText('Copied')).toBeTruthy();
    });

    it('Scan anyway starts the scan with the check skipped', async () => {
      const create = vi
        .spyOn(api, 'createScan')
        .mockRejectedValueOnce(refusal())
        .mockResolvedValueOnce({ scan_id: 'anyway' } as never);
      render(<ScanForm />);
      await userEvent.click(await screen.findByRole('button', { name: 'Start scan' }));
      const alert = await screen.findByRole('alert');
      await userEvent.click(within(alert).getByRole('button', { name: 'Scan anyway' }));
      expect(create).toHaveBeenCalledTimes(2);
      expect(create.mock.calls[0][0]).not.toHaveProperty('scan_anyway');
      expect(create.mock.calls[1][0]).toMatchObject({ scan_anyway: true });
      expect(currentPath.value).toBe('/security/anyway');
    });

    it('Try again, after the line is added, asks with the check on', async () => {
      const create = vi
        .spyOn(api, 'createScan')
        .mockRejectedValueOnce(refusal())
        .mockResolvedValueOnce({ scan_id: 'fixed' } as never);
      render(<ScanForm />);
      await userEvent.click(await screen.findByRole('button', { name: 'Start scan' }));
      await screen.findByRole('alert');
      await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
      expect(create.mock.calls[1][0]).not.toHaveProperty('scan_anyway');
      expect(currentPath.value).toBe('/security/fixed');
    });
  });

  it('hides Start on a read-only deploy', async () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'basic', demoShowAll: false };
    render(<ScanForm />);
    await screen.findByText('shop');
    expect(screen.queryByRole('button', { name: /Start scan/ })).toBeNull();
  });
});
