import { fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PreviewMessage, PreviewState } from '../../api/gatewayPreview';

let stateNow: PreviewState;
const sendPreviewMock = vi.fn(() => Promise.resolve({ ok: true, action: 'instant', cursor: 2 }));

vi.mock('../../api/gatewayPreview', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/gatewayPreview')>()),
  fetchPreview: vi.fn(() => Promise.resolve(stateNow)),
  sendPreview: (...args: unknown[]) => sendPreviewMock(...(args as [])),
  previewControl: vi.fn(() => Promise.resolve({ ok: true, linked: true })),
}));
vi.mock('../../api/events', () => ({
  subscribeEvents: vi.fn(() => () => {}),
}));

import { WalkieTalkie } from './WalkieTalkie';

function mkState(messages: PreviewMessage[]): PreviewState {
  return {
    available: true,
    linked: true,
    simulate_out_of_window: false,
    provider: 'meta',
    identity: 'internal:local',
    busy: false,
    thread_id: 'th-1',
    cursor: messages.length,
    messages,
  };
}

describe('WalkieTalkie — instant commands & confirmation gate (#1066)', () => {
  beforeEach(() => {
    sendPreviewMock.mockClear();
  });

  it('renders INSTANT · 0 tokens tag for zero-LLM instant replies', async () => {
    stateNow = mkState([
      {
        seq: 1,
        ts: 1,
        direction: 'in',
        kind: 'message',
        text: "What's running?",
        quick_replies: [],
        wire: null,
        meta: {},
      },
      {
        seq: 2,
        ts: 2,
        direction: 'out',
        kind: 'message',
        text: 'Builds: 1 running (auth-fix).',
        quick_replies: ['Kill build'],
        wire: null,
        meta: { instant: true, command: 'status', confirm_pending: false, thread_id: '' },
      },
    ]);

    render(<WalkieTalkie />);
    expect(await screen.findByText('INSTANT · 0 tokens')).toBeInTheDocument();
    expect(screen.getByText('Builds: 1 running (auth-fix).')).toBeInTheDocument();
  });

  it('renders CONFIRM REQUIRED badge and clickable Confirm/Cancel buttons for destructive commands', async () => {
    stateNow = mkState([
      {
        seq: 1,
        ts: 1,
        direction: 'in',
        kind: 'message',
        text: 'Kill build auth-fix',
        quick_replies: [],
        wire: null,
        meta: {},
      },
      {
        seq: 2,
        ts: 2,
        direction: 'out',
        kind: 'message',
        text: 'Confirm killing build auth-fix? Say confirm or tap Confirm within 30 seconds.',
        quick_replies: ['Confirm', 'Cancel'],
        wire: null,
        meta: { instant: true, command: 'kill_build', confirm_pending: true, thread_id: '' },
      },
    ]);

    render(<WalkieTalkie />);
    expect(await screen.findByText('CONFIRM REQUIRED · 0 tokens')).toBeInTheDocument();
    const confirmBtn = screen.getByRole('button', { name: 'Confirm' });
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();

    fireEvent.click(confirmBtn);
    await waitFor(() => expect(sendPreviewMock).toHaveBeenCalledWith('', 'Confirm'));
  });
});
