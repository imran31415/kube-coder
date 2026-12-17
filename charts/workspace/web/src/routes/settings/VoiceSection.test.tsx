import { fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { VoiceSettingsView } from '../../api/voiceSettings';

const getVoiceSettingsMock = vi.fn<() => Promise<VoiceSettingsView>>();
const updateVoiceSettingsMock = vi.fn();
const testLocalSttMock = vi.fn();

vi.mock('../../api/voiceSettings', () => ({
  getVoiceSettings: () => getVoiceSettingsMock(),
  updateVoiceSettings: (...args: unknown[]) => updateVoiceSettingsMock(...args),
  testLocalStt: (...args: unknown[]) => testLocalSttMock(...args),
}));

import { VoiceSection } from './VoiceSection';

function mkView(overrides: Partial<VoiceSettingsView> = {}): VoiceSettingsView {
  return {
    stt_mode: 'auto',
    local_stt_url: '',
    local_stt_model: 'whisper-1',
    realtime_enabled: false,
    realtime_provider: 'openai',
    realtime_voice: 'alloy',
    realtime_model: '',
    stt: {
      effective_mode: 'cloud',
      available: false,
      url: 'https://api.openai.com/v1/audio/transcriptions',
      model: 'whisper-1',
      loopback_guarded: false,
      error: null,
      default_local_url: 'http://127.0.0.1:8178/v1/audio/transcriptions',
    },
    realtime: {
      enabled: false,
      available: false,
      provider: 'openai',
      voice: 'alloy',
      model: 'gpt-4o-realtime-preview',
      providers: {
        openai: {
          ready: true,
          needs: 'OPENAI_API_KEY',
          default_model: 'gpt-4o-realtime-preview',
          voices: ['alloy', 'verse'],
        },
        gemini: {
          ready: false,
          needs: 'GEMINI_API_KEY',
          default_model: 'models/gemini-2.5-flash-native-audio-preview-12-2025',
          voices: ['Aoede', 'Kore'],
        },
      },
    },
    ...overrides,
  };
}

describe('VoiceSection (#1066 slice 2)', () => {
  beforeEach(() => {
    getVoiceSettingsMock.mockReset();
    updateVoiceSettingsMock.mockReset();
    testLocalSttMock.mockReset();
  });

  it('saves local Whisper URL and probes loopback connectivity', async () => {
    getVoiceSettingsMock.mockResolvedValue(mkView());
    updateVoiceSettingsMock.mockResolvedValue({
      ok: true,
      ...mkView({
        stt_mode: 'local',
        local_stt_url: 'http://127.0.0.1:8178/v1/audio/transcriptions',
        stt: {
          effective_mode: 'local',
          available: true,
          url: 'http://127.0.0.1:8178/v1/audio/transcriptions',
          model: 'whisper-1',
          loopback_guarded: true,
          error: null,
          default_local_url: 'http://127.0.0.1:8178/v1/audio/transcriptions',
        },
      }),
    });
    testLocalSttMock.mockResolvedValue({
      ok: true,
      reachable: true,
      url: 'http://127.0.0.1:8178/v1/audio/transcriptions',
    });

    render(<VoiceSection />);
    const urlInput = await screen.findByLabelText('Local Whisper URL');
    fireEvent.input(urlInput, { target: { value: 'http://127.0.0.1:8178' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() =>
      expect(updateVoiceSettingsMock).toHaveBeenCalledWith({
        local_stt_url: 'http://127.0.0.1:8178',
        local_stt_model: 'whisper-1',
      }),
    );

    fireEvent.click(screen.getByRole('button', { name: 'Test local Whisper' }));
    expect(
      await screen.findByText('Reachable: http://127.0.0.1:8178/v1/audio/transcriptions'),
    ).toBeInTheDocument();
  });

  it('toggles opt-in Realtime Voice and lets the user pick a provider', async () => {
    getVoiceSettingsMock.mockResolvedValue(mkView());
    updateVoiceSettingsMock.mockResolvedValue({
      ok: true,
      ...mkView({
        realtime_enabled: true,
        realtime: {
          ...mkView().realtime,
          enabled: true,
          available: true,
        },
      }),
    });

    render(<VoiceSection />);
    const toggle = await screen.findByLabelText('Enable Realtime Voice');
    fireEvent.click(toggle);

    await waitFor(() =>
      expect(updateVoiceSettingsMock).toHaveBeenCalledWith({ realtime_enabled: true }),
    );
    expect(await screen.findByLabelText('Realtime voice provider')).toBeInTheDocument();
  });
});
