import { apiGet, apiPost, withOauthPrefix } from './client';

export type SttMode = 'auto' | 'local' | 'cloud';
export type RealtimeProvider = 'openai' | 'gemini';

export interface VoiceProviderStatus {
  ready: boolean;
  needs: string;
  default_model: string;
  voices: string[];
}

export interface VoiceSettingsView {
  stt_mode: SttMode;
  local_stt_url: string;
  local_stt_model: string;
  realtime_enabled: boolean;
  realtime_provider: RealtimeProvider;
  realtime_voice: string;
  realtime_model: string;
  stt: {
    effective_mode: 'local' | 'cloud';
    available: boolean;
    url: string;
    model: string;
    loopback_guarded: boolean;
    error: string | null;
    default_local_url: string;
  };
  realtime: {
    enabled: boolean;
    available: boolean;
    provider: RealtimeProvider;
    voice: string;
    model: string;
    providers: Record<RealtimeProvider, VoiceProviderStatus>;
  };
  readOnly?: boolean;
}

export interface VoiceSettingsPatch {
  stt_mode?: SttMode;
  local_stt_url?: string;
  local_stt_model?: string;
  realtime_enabled?: boolean;
  realtime_provider?: RealtimeProvider;
  realtime_voice?: string;
  realtime_model?: string;
}

export interface LocalSttProbeResult {
  ok: boolean;
  reachable: boolean;
  url?: string;
  error?: string;
}

export interface RealtimeSessionResponse {
  provider: RealtimeProvider;
  transport: 'webrtc' | 'websocket';
  model: string;
  voice: string;
  expires_at?: string | number | null;
  // OpenAI WebRTC fields
  client_secret?: string;
  sdp_url?: string;
  tools?: unknown[];
  // Gemini Live WebSocket fields
  ephemeral_token?: string;
  ws_url?: string;
  setup?: Record<string, unknown>;
}

export const getVoiceSettings = () =>
  apiGet<VoiceSettingsView>('/api/settings/voice');

export const updateVoiceSettings = (patch: VoiceSettingsPatch) =>
  apiPost<VoiceSettingsView & { ok: true }>('/api/settings/voice', patch);

export const testLocalStt = (url?: string) =>
  apiPost<LocalSttProbeResult>('/api/settings/voice/stt/test', url ? { url } : {});

export const createRealtimeSession = (provider?: RealtimeProvider) =>
  apiPost<RealtimeSessionResponse>(
    '/api/voice/realtime/session',
    provider ? { provider } : {},
  );

export const runRealtimeTool = (name: string, args: unknown) =>
  apiPost<Record<string, unknown>>('/api/voice/realtime/tool', {
    name,
    arguments: args,
  });

/** Upload recorded audio directly to POST /api/hypervisor/transcribe
 *  (loopback local Whisper or cloud OpenAI depending on workspace settings). */
export async function transcribeAudioBlob(
  blob: Blob,
  filename?: string,
): Promise<{ text: string }> {
  let token: string | null = null;
  try {
    token = typeof localStorage !== 'undefined' ? localStorage.getItem('kc.devToken') : null;
  } catch {
    token = null;
  }
  const headers: Record<string, string> = {
    'Content-Type': blob.type || 'audio/webm',
  };
  if (filename) headers['X-Filename'] = encodeURIComponent(filename);
  if (token) headers.Authorization = `Bearer ${token}`;

  const res = await fetch(withOauthPrefix('/api/hypervisor/transcribe'), {
    method: 'POST',
    headers,
    body: blob,
    credentials: 'same-origin',
  });
  let payload: Record<string, unknown> = {};
  try {
    payload = (await res.json()) as Record<string, unknown>;
  } catch {
    /* non-JSON error */
  }
  if (!res.ok) {
    throw new Error(
      typeof payload.error === 'string' && payload.error
        ? payload.error
        : `Transcription failed (HTTP ${res.status})`,
    );
  }
  return { text: typeof payload.text === 'string' ? payload.text : '' };
}
