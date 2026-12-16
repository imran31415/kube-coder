import { fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PreviewState } from '../../api/gatewayPreview';
import type { HypervisorConfig } from '../../api/hypervisor';

let hvConfig: HypervisorConfig;
const createRealtimeSessionMock = vi.fn();

vi.mock('../../api/gatewayPreview', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/gatewayPreview')>()),
  fetchPreview: vi.fn(() =>
    Promise.resolve<PreviewState>({
      available: true,
      provider: 'loopback',
      linked: true,
      identity: 'internal',
      busy: false,
      thread_id: 'th-1',
      cursor: 0,
      simulate_out_of_window: false,
      messages: [],
    }),
  ),
  sendPreview: vi.fn(() => Promise.resolve({ ok: true, action: 'sent', cursor: 1 })),
  previewControl: vi.fn(() => Promise.resolve({ ok: true, linked: true })),
}));

vi.mock('../../api/events', () => ({
  subscribeEvents: vi.fn(() => () => {}),
}));

vi.mock('../../api/hypervisor', () => ({
  getHypervisorConfig: vi.fn(() => Promise.resolve(hvConfig)),
}));

vi.mock('../../api/voiceSettings', () => ({
  createRealtimeSession: (...args: unknown[]) => createRealtimeSessionMock(...args),
  runRealtimeTool: vi.fn(() => Promise.resolve({ ok: true })),
  transcribeAudioBlob: vi.fn(() => Promise.resolve({ text: 'status' })),
}));

import { WalkieTalkie } from './WalkieTalkie';

describe('WalkieTalkie Slice 2 voice modes (#1066)', () => {
  beforeEach(() => {
    createRealtimeSessionMock.mockReset();
    hvConfig = {
      enabled: true,
      defaultAssistant: 'claude',
      workdir: '/home/dev',
      readOnly: false,
      assistants: [],
      stt: true,
      sttMode: 'local',
      realtimeVoice: {
        enabled: true,
        available: true,
        provider: 'openai',
        voice: 'alloy',
        model: 'gpt-4o-realtime-preview',
      },
    };
  });

  it('shows LOCAL WHISPER chip and opt-in Realtime Voice toggle when configured', async () => {
    render(<WalkieTalkie />);
    expect(await screen.findByText('LOCAL WHISPER')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Realtime Voice' })).toBeInTheDocument();
  });

  it('hides Realtime Voice toggle when not opted in', async () => {
    hvConfig.realtimeVoice = {
      enabled: false,
      available: false,
      provider: 'openai',
      voice: 'alloy',
      model: 'gpt-4o-realtime-preview',
    };
    render(<WalkieTalkie />);
    expect(await screen.findByText('LOCAL WHISPER')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Realtime Voice' })).not.toBeInTheDocument();
  });

  it('falls back cleanly to standard Walkie-Talkie when Realtime session mint fails', async () => {
    createRealtimeSessionMock.mockRejectedValue(new Error('OpenAI Realtime unavailable'));
    render(<WalkieTalkie />);
    const btn = await screen.findByRole('button', { name: 'Realtime Voice' });
    fireEvent.click(btn);
    await waitFor(() =>
      expect(
        screen.getByText(/OpenAI Realtime unavailable — fell back to standard Walkie-Talkie/i),
      ).toBeInTheDocument(),
    );
  });
});
