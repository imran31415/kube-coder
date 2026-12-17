import { useEffect, useState } from 'preact/hooks';
import {
  getVoiceSettings,
  updateVoiceSettings,
  testLocalStt,
  type LocalSttProbeResult,
  type RealtimeProvider,
  type SttMode,
  type VoiceSettingsView,
} from '../../api/voiceSettings';
import { Button } from '../../components/primitives/Button';
import { Pill } from '../../components/primitives/Pill';
import { pushToast } from '../../store/ui';

/**
 * Settings → Providers → Voice & Walkie-Talkie (#1066, slice 2).
 *
 * Configures:
 * 1. Speech-to-text routing: Auto, Local Whisper (loopback-guarded SSRF-safe
 *    whisper.cpp server so voice audio never leaves the host/pod), or Cloud.
 * 2. Opt-in Realtime Voice mode (OpenAI Realtime WebRTC or Gemini Live
 *    WebSocket), off by default with automatic fallback to standard STT.
 */
export function VoiceSection() {
  const [view, setView] = useState<VoiceSettingsView | null>(null);
  const [localUrl, setLocalUrl] = useState('');
  const [localModel, setLocalModel] = useState('whisper-1');
  const [rtModel, setRtModel] = useState('');
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [probe, setProbe] = useState<LocalSttProbeResult | null>(null);

  async function load() {
    try {
      const v = await getVoiceSettings();
      setView(v);
      setLocalUrl(v.local_stt_url || '');
      setLocalModel(v.local_stt_model || 'whisper-1');
      setRtModel(v.realtime_model || '');
    } catch {
      // Older workspace server without /api/settings/voice — stay hidden.
    }
  }

  useEffect(() => {
    void load();
  }, []);

  if (!view) return null;

  const ro = Boolean(view.readOnly);
  const activeProvider = view.realtime.providers[view.realtime_provider];
  const sttTone = !view.stt.available
    ? 'neutral'
    : view.stt.effective_mode === 'local'
      ? 'success'
      : 'accent';
  const sttBadge = !view.stt.available
    ? 'Not configured'
    : view.stt.effective_mode === 'local'
      ? 'Local loopback'
      : 'OpenAI Cloud';

  async function save(patch: Parameters<typeof updateVoiceSettings>[0], toastText?: string) {
    setBusy(true);
    try {
      const next = await updateVoiceSettings(patch);
      setView(next);
      setLocalUrl(next.local_stt_url || '');
      setLocalModel(next.local_stt_model || 'whisper-1');
      setRtModel(next.realtime_model || '');
      if (toastText) pushToast(toastText, { kind: 'success' });
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Could not update voice settings', {
        kind: 'danger',
      });
    } finally {
      setBusy(false);
    }
  }

  async function onSaveLocal(e: Event) {
    e.preventDefault();
    setProbe(null);
    await save(
      {
        local_stt_url: localUrl.trim(),
        local_stt_model: localModel.trim() || 'whisper-1',
      },
      'Saved local Whisper STT settings.',
    );
  }

  async function onProbe() {
    setTesting(true);
    setProbe(null);
    try {
      const target = localUrl.trim() || view?.stt.default_local_url || '';
      const res = await testLocalStt(target);
      setProbe(res);
    } catch (err) {
      setProbe({
        ok: false,
        reachable: false,
        error: err instanceof Error ? err.message : 'Probe failed',
      });
    } finally {
      setTesting(false);
    }
  }

  return (
    <section class="settings-section" aria-label="Voice & Walkie-Talkie">
      <h2 class="settings-section-title">Voice &amp; Walkie-Talkie</h2>
      <p class="settings-row-hint muted">
        Keep voice audio private with a local loopback whisper.cpp server, or opt into
        sub-second Realtime Voice (OpenAI Realtime / Gemini Live) with automatic fallback.
      </p>

      {/* ── Speech-to-Text (STT) routing ── */}
      <div class="settings-row">
        <div class="settings-row-label">
          Speech-to-text
          {' '}
          <Pill tone={sttTone} mono>{sttBadge}</Pill>
          <div class="settings-radio-hint muted">
            Local Whisper enforces a loopback-only SSRF guard (localhost, 127.0.0.1, ::1) so
            voice recordings never leave the host/pod and no OpenAI key is required.
          </div>
        </div>
        <div class="settings-row-control">
          <select
            class="ap-select"
            aria-label="Speech-to-text mode"
            value={view.stt_mode}
            disabled={busy || ro}
            onChange={(e) => {
              const mode = (e.target as HTMLSelectElement).value as SttMode;
              void save({ stt_mode: mode }, `Speech-to-text mode set to ${mode}.`);
            }}
          >
            <option value="auto">Auto (local if set, else cloud)</option>
            <option value="local">Local Whisper (loopback only)</option>
            <option value="cloud">Cloud (OpenAI Whisper)</option>
          </select>
        </div>
      </div>

      {view.stt_mode !== 'cloud' && (
        <div class="settings-row">
          <div class="settings-row-label">
            Local Whisper URL
            <div class="settings-radio-hint muted">
              OpenAI-compatible loopback endpoint (e.g. whisper.cpp server on
              {' '}
              <span class="mono">{view.stt.default_local_url}</span>).
            </div>
          </div>
          <div class="settings-row-control settings-row-control-stack">
            <form onSubmit={(e) => void onSaveLocal(e)} style={{ display: 'flex', flexDirection: 'column', gap: '8px', width: '100%' }}>
              <input
                type="text"
                class="ap-select mono"
                aria-label="Local Whisper URL"
                placeholder={view.stt.default_local_url}
                value={localUrl}
                disabled={busy || ro}
                onInput={(e) => setLocalUrl((e.target as HTMLInputElement).value)}
              />
              <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                <input
                  type="text"
                  class="ap-select mono"
                  aria-label="Local Whisper model"
                  placeholder="whisper-1"
                  value={localModel}
                  disabled={busy || ro}
                  style={{ maxWidth: '180px' }}
                  onInput={(e) => setLocalModel((e.target as HTMLInputElement).value)}
                />
                <Button type="submit" disabled={busy || ro}>
                  Save
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  disabled={testing}
                  onClick={() => void onProbe()}
                >
                  {testing ? 'Testing…' : 'Test local Whisper'}
                </Button>
              </div>
            </form>
            {probe && (
              <div
                class="settings-radio-hint"
                role="status"
                style={{ color: probe.reachable ? 'var(--ok, #4ade80)' : 'var(--danger, #f87171)' }}
              >
                {probe.reachable
                  ? `Reachable: ${probe.url}`
                  : probe.error || 'Local Whisper server not reachable.'}
              </div>
            )}
          </div>
        </div>
      )}

      {/* ── Opt-in Realtime Voice ── */}
      <div class="settings-row">
        <div class="settings-row-label">
          Realtime Voice (opt-in)
          {' '}
          <Pill tone={view.realtime.available ? 'success' : 'neutral'} mono>
            {view.realtime.enabled
              ? view.realtime.available
                ? `${view.realtime_provider} ready`
                : `Needs ${activeProvider.needs}`
              : 'Off'}
          </Pill>
          <div class="settings-radio-hint muted">
            Sub-second barge-in voice session bridged to kube-coder workspace &amp; memory tools.
            Long-lived API keys stay on the server; falls back cleanly to standard Walkie-Talkie.
          </div>
        </div>
        <div class="settings-row-control">
          <label class="settings-radio">
            <input
              type="checkbox"
              aria-label="Enable Realtime Voice"
              checked={view.realtime_enabled}
              disabled={busy || ro}
              onChange={(e) => {
                const checked = (e.target as HTMLInputElement).checked;
                void save(
                  { realtime_enabled: checked },
                  checked ? 'Realtime Voice enabled for Walkie-Talkie.' : 'Realtime Voice disabled.',
                );
              }}
            />
            <span class="settings-radio-label">
              {view.realtime_enabled ? 'Enabled' : 'Disabled'}
            </span>
          </label>
        </div>
      </div>

      {view.realtime_enabled && (
        <>
          <div class="settings-row">
            <div class="settings-row-label">
              Realtime provider
              <div class="settings-radio-hint muted">
                OpenAI uses WebRTC; Gemini Live uses a constrained ephemeral WebSocket token.
              </div>
            </div>
            <div class="settings-row-control">
              <select
                class="ap-select"
                aria-label="Realtime voice provider"
                value={view.realtime_provider}
                disabled={busy || ro}
                onChange={(e) => {
                  const provider = (e.target as HTMLSelectElement).value as RealtimeProvider;
                  void save({ realtime_provider: provider }, `Realtime provider set to ${provider}.`);
                }}
              >
                <option value="openai">
                  OpenAI Realtime ({view.realtime.providers.openai.ready ? 'key set' : 'needs OPENAI_API_KEY'})
                </option>
                <option value="gemini">
                  Gemini Live ({view.realtime.providers.gemini.ready ? 'key set' : 'needs GEMINI_API_KEY'})
                </option>
              </select>
            </div>
          </div>

          <div class="settings-row">
            <div class="settings-row-label">Realtime voice &amp; model</div>
            <div class="settings-row-control settings-row-control-stack">
              <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                <select
                  class="ap-select"
                  aria-label="Realtime voice"
                  value={view.realtime_voice}
                  disabled={busy || ro}
                  onChange={(e) => {
                    const voice = (e.target as HTMLSelectElement).value;
                    void save({ realtime_voice: voice });
                  }}
                >
                  {activeProvider.voices.map((v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ))}
                </select>
                <input
                  type="text"
                  class="ap-select mono"
                  aria-label="Realtime model override"
                  placeholder={activeProvider.default_model}
                  value={rtModel}
                  disabled={busy || ro}
                  onInput={(e) => setRtModel((e.target as HTMLInputElement).value)}
                />
                <Button
                  type="button"
                  variant="secondary"
                  disabled={busy || ro}
                  onClick={() => void save({ realtime_model: rtModel.trim() }, 'Saved Realtime model.')}
                >
                  Save model
                </Button>
              </div>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
