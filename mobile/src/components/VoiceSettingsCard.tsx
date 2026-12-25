/** Settings card for Walkie-Talkie voice settings (#1066 slice 2):
 *  loopback-guarded local Whisper STT + opt-in Realtime Voice.
 *  Dark-only to match kube-coder mobile's theme contract. */
import React, { useEffect, useState } from 'react';
import { Pressable, StyleSheet, Switch, Text, TextInput, View } from 'react-native';
import { getVoiceSettings, testLocalStt, updateVoiceSettings } from '../api/client';
import type { LocalSttProbeResult, VoiceSettingsView } from '../api/types';
import { chrome, colors, font, radius, space } from '../theme';
import { Button, Card, Label } from './ui';

const STT_OPTIONS: Array<{ id: 'auto' | 'local' | 'cloud'; label: string }> = [
  { id: 'auto', label: 'Auto' },
  { id: 'local', label: 'Local Whisper' },
  { id: 'cloud', label: 'Cloud' },
];

export function VoiceSettingsCard({ readOnly }: { readOnly?: boolean }) {
  const [view, setView] = useState<VoiceSettingsView | null>(null);
  const [localUrl, setLocalUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [probe, setProbe] = useState<LocalSttProbeResult | null>(null);

  useEffect(() => {
    void getVoiceSettings()
      .then((v) => {
        setView(v);
        setLocalUrl(v.local_stt_url || '');
      })
      .catch(() => {
        // Older workspace server without /api/settings/voice — keep hidden.
      });
  }, []);

  if (!view) return null;

  const ro = Boolean(readOnly || view.readOnly);

  async function save(patch: Parameters<typeof updateVoiceSettings>[0], okMsg?: string) {
    setBusy(true);
    setNote(null);
    try {
      const next = await updateVoiceSettings(patch);
      setView(next);
      setLocalUrl(next.local_stt_url || '');
      if (okMsg) setNote(okMsg);
    } catch (e) {
      setNote((e as Error).message || 'Could not update voice settings.');
    } finally {
      setBusy(false);
    }
  }

  async function onTest() {
    setBusy(true);
    setProbe(null);
    try {
      const res = await testLocalStt(localUrl.trim() || view?.stt.default_local_url);
      setProbe(res);
    } catch (e) {
      setProbe({ ok: false, reachable: false, error: (e as Error).message || 'Probe failed' });
    } finally {
      setBusy(false);
    }
  }

  const sttColor = !view.stt.available
    ? colors.textFaint
    : view.stt.effective_mode === 'local'
      ? colors.success
      : colors.accent;

  return (
    <Card style={{ gap: space.md, marginTop: space.lg }}>
      <View style={styles.head}>
        <Label>Voice &amp; Walkie-Talkie</Label>
        <Text style={[styles.badge, { color: sttColor }]}>
          {!view.stt.available
            ? 'NO STT'
            : view.stt.effective_mode === 'local'
              ? 'LOCAL WHISPER'
              : 'CLOUD STT'}
        </Text>
      </View>
      <Text style={styles.help}>
        Route Walkie-Talkie transcription to a loopback whisper.cpp server (localhost/127.0.0.1 only)
        or opt into Realtime Voice on the web dashboard.
      </Text>

      <View style={styles.segRow}>
        {STT_OPTIONS.map((opt) => {
          const active = view.stt_mode === opt.id;
          return (
            <Pressable
              key={opt.id}
              disabled={busy || ro}
              onPress={() => void save({ stt_mode: opt.id }, `STT set to ${opt.label}.`)}
              style={[styles.segBtn, active && styles.segBtnActive]}
            >
              <Text style={[styles.segText, active && styles.segTextActive]}>{opt.label}</Text>
            </Pressable>
          );
        })}
      </View>

      {view.stt_mode !== 'cloud' ? (
        <View style={{ gap: space.sm }}>
          <TextInput
            style={styles.input}
            value={localUrl}
            onChangeText={setLocalUrl}
            editable={!busy && !ro}
            autoCapitalize="none"
            autoCorrect={false}
            placeholder={view.stt.default_local_url}
            placeholderTextColor={colors.textFaint}
          />
          {!ro ? (
            <View style={styles.btnRow}>
              <Button
                title="Save URL"
                variant="secondary"
                disabled={busy}
                onPress={() => void save({ local_stt_url: localUrl.trim() }, 'Saved local Whisper URL.')}
              />
              <Button
                title="Test local"
                variant="secondary"
                disabled={busy}
                onPress={() => void onTest()}
              />
            </View>
          ) : null}
          {probe ? (
            <Text style={[styles.probe, { color: probe.reachable ? colors.success : colors.danger }]}>
              {probe.reachable ? `Reachable: ${probe.url}` : probe.error || 'Not reachable'}
            </Text>
          ) : null}
        </View>
      ) : null}

      <View style={styles.switchRow}>
        <View style={{ flex: 1, gap: 2 }}>
          <Text style={styles.rowTitle}>Realtime Voice (opt-in)</Text>
          <Text style={styles.help}>
            Sub-second barge-in voice session ({view.realtime_provider}) bridged to workspace tools.
          </Text>
        </View>
        <Switch
          value={view.realtime_enabled}
          disabled={busy || ro}
          onValueChange={(val) =>
            void save(
              { realtime_enabled: val },
              val ? 'Realtime Voice enabled.' : 'Realtime Voice disabled.',
            )
          }
          trackColor={{ true: colors.accent, false: colors.surface3 }}
          thumbColor={colors.text}
        />
      </View>

      {view.realtime_enabled ? (
        <View style={styles.segRow}>
          {(['openai', 'gemini'] as const).map((p) => {
            const active = view.realtime_provider === p;
            return (
              <Pressable
                key={p}
                disabled={busy || ro}
                onPress={() => void save({ realtime_provider: p }, `Realtime provider: ${p}.`)}
                style={[styles.segBtn, active && styles.segBtnActive]}
              >
                <Text style={[styles.segText, active && styles.segTextActive]}>
                  {p === 'openai' ? 'OpenAI Realtime' : 'Gemini Live'}
                </Text>
              </Pressable>
            );
          })}
        </View>
      ) : null}

      {note ? <Text style={styles.note}>{note}</Text> : null}
    </Card>
  );
}

const styles = StyleSheet.create({
  head: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  badge: { fontSize: font.size.xs, fontWeight: '700', letterSpacing: 0.5 },
  help: { color: colors.textMuted, fontSize: font.size.sm, lineHeight: 19 },
  segRow: { flexDirection: 'row', gap: space.xs },
  segBtn: {
    flex: 1,
    alignItems: 'center',
    paddingVertical: 8,
    paddingHorizontal: space.sm,
    borderRadius: radius.sm,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.surface2,
    ...chrome.raised,
  },
  segBtnActive: {
    borderColor: colors.accent,
    backgroundColor: colors.accent + '22',
  },
  segText: { color: colors.textMuted, fontSize: font.size.xs, fontWeight: '600' },
  segTextActive: { color: colors.text },
  input: {
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.sm,
    paddingHorizontal: space.md,
    paddingVertical: 9,
    color: colors.text,
    backgroundColor: colors.surface2,
    fontFamily: font.mono,
    fontSize: font.size.xs,
    ...chrome.well,
  },
  btnRow: { flexDirection: 'row', gap: space.sm },
  probe: { fontSize: font.size.xs },
  switchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: space.md,
    paddingTop: space.sm,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.border,
  },
  rowTitle: { color: colors.text, fontSize: font.size.md, fontWeight: '600' },
  note: { color: colors.textMuted, fontSize: font.size.sm },
});
