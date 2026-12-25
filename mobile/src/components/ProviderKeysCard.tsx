/** Settings card for user-settable model-provider API keys. Each provider shows
 *  its masked status (set · …cc18 / not set) and opens a small modal to paste a
 *  new key or clear it. Keys are stored on the workspace disk and used the next
 *  time an assistant runs — no redeploy. Mirrors ControllerConnectModal. */
import Ionicons from '@expo/vector-icons/Ionicons';
import React, { useEffect, useState } from 'react';
import {
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import {
  listProviderKeys,
  getHypervisorConfig,
  dashboardUrl,
  setProviderKey,
  deleteProviderKey,
  getSubscriptions,
  getDefaultAssistant,
  setDefaultAssistant,
  listAssistants,
  type Assistant,
  type DefaultAssistantView,
  type ProviderVar,
  type ProviderKeysView,
  type SubscriptionStatus,
} from '../api/client';
import { chrome, colors, font, radius, space } from '../theme';
import { Button, Card, Label } from './ui';
import { SearchPicker } from './SearchPicker';
import { isAssistantReady } from '../util/assistantReady';
import type { HypervisorConfig } from '../api/types';
import { openLink } from '../util/openLink';

const PROVIDERS: { var: ProviderVar; label: string; hint: string }[] = [
  { var: 'OPENCODE_API_KEY', label: 'OpenCode Zen', hint: 'OpenCode Zen gateway' },
  { var: 'OPENROUTER_API_KEY', label: 'OpenRouter', hint: 'OpenCode + OpenRouter-backed models' },
  { var: 'DEEPSEEK_API_KEY', label: 'DeepSeek', hint: 'DeepSeek API' },
  { var: 'ANTHROPIC_API_KEY', label: 'Anthropic', hint: 'Overrides the Claude oauth default' },
  { var: 'OPENAI_API_KEY', label: 'OpenAI', hint: 'Whisper transcription for the voice mic' },
  { var: 'GEMINI_API_KEY', label: 'Gemini (Antigravity)', hint: 'Antigravity uses the Gemini API with this key instead of Google sign-in' },
];

export function ProviderKeysCard({ readOnly }: { readOnly?: boolean }) {
  const [authHelp, setAuthHelp] = useState<HypervisorConfig['authHelp']>();
  const [helpAgent, setHelpAgent] = useState<string | null>(null);
  const [linkError, setLinkError] = useState<string | null>(null);
  const [view, setView] = useState<ProviderKeysView | null>(null);
  const [editing, setEditing] = useState<ProviderVar | null>(null);
  const [agy, setAgy] = useState<SubscriptionStatus | null>(null);

  async function refresh() {
    try {
      setView(await listProviderKeys());
    } catch {
      // server unavailable — leave null
    }
    try {
      setAgy((await getSubscriptions()).subscriptions.antigravity ?? null);
    } catch {
      // older server / unavailable — no Antigravity block
    }
  }
  useEffect(() => { void refresh(); }, []);
  useEffect(() => {
    let live = true;
    void getHypervisorConfig().then((cfg) => { if (live) setAuthHelp(cfg.authHelp); }).catch(() => {});
    return () => { live = false; };
  }, []);

  const active = PROVIDERS.find((p) => p.var === editing) ?? null;

  return (
    <Card style={{ gap: space.md, marginTop: space.lg }}>
      <Label>Provider API keys</Label>
      <Button title="Workspace sign-in options" onPress={() => {
        setLinkError(null);
        void openLink(dashboardUrl('/settings/providers#providers'))
          .catch(() => setLinkError('Could not open the browser. Open your workspace dashboard and go to Settings → Providers.'));
      }} />
      {linkError && <Text accessibilityRole="alert" style={styles.help}>{linkError}</Text>}
      {Object.entries(authHelp ?? {}).map(([id, help]) => (
        <View key={id}>
          <Pressable accessibilityRole="button" accessibilityState={{ expanded: helpAgent === id }}
            onPress={() => setHelpAgent(helpAgent === id ? null : id)}>
            <Text style={styles.provName}>{help.label} authentication</Text>
          </Pressable>
          {helpAgent === id && <Text style={styles.help}>{help.instructions.replaceAll('below', 'in Provider settings')}</Text>}
        </View>
      ))}
      <DefaultAgentPicker readOnly={readOnly} />
      {agy && agy.available !== false ? <AntigravityStatus st={agy} /> : null}
      <Text style={styles.help}>
        Set your own model-provider keys for this workspace. Used the next time an assistant runs — no
        redeploy. Leave unset to use the workspace default.
      </Text>
      {PROVIDERS.map((p) => {
        const st = view?.[p.var];
        return (
          <View key={p.var} style={styles.row}>
            <View style={{ flex: 1 }}>
              <Text style={styles.provName}>{p.label}</Text>
              <Text style={[styles.provState, { color: st?.set ? colors.success : colors.textFaint }]}>
                {st?.set ? `set · ${st.hint}` : 'not set'}
              </Text>
            </View>
            {!readOnly ? (
              <Pressable onPress={() => setEditing(p.var)} hitSlop={8} accessibilityLabel={`Edit ${p.label} key`}>
                <Ionicons name="create-outline" size={20} color={colors.textMuted} />
              </Pressable>
            ) : null}
          </View>
        );
      })}

      <ProviderKeyModal
        provider={active}
        isSet={active ? !!view?.[active.var]?.set : false}
        onClose={() => setEditing(null)}
        onDone={async () => { setEditing(null); await refresh(); }}
      />
    </Card>
  );
}

/** Antigravity's sign-in state (#958). `agy` has no headless sign-out, so a
 *  signed-in row explains the terminal step instead of offering a button. */
function AntigravityStatus({ st }: { st: SubscriptionStatus }) {
  const state = st.logged_in ? 'Google · signed in' : st.unknown ? 'status unknown' : 'not signed in';
  return (
    <View style={{ gap: space.xs }}>
      <View style={styles.row}>
        <View style={{ flex: 1 }}>
          <Text style={styles.provName}>Antigravity</Text>
          <Text style={[styles.provState, { color: st.logged_in || st.api_key ? colors.success : colors.textFaint }]}>
            {state}{st.api_key ? ' · API key in use' : ''}
          </Text>
        </View>
      </View>
      <Text style={styles.help}>
        {st.logged_in
          ? 'To sign out of Google, open the workspace terminal, run agy, then type /logout.'
          : st.api_key
            ? 'Antigravity uses the saved Gemini key. Clear it below to use Google sign-in.'
            : 'Sign in with Google from Workspace sign-in options, or save a Gemini key below.'}
      </Text>
    </View>
  );
}

/** The agent new chats and Builds start on (#958). Only ready agents are
 *  offered: a default that can't run would fail every new chat. */
function DefaultAgentPicker({ readOnly }: { readOnly?: boolean }) {
  const [view, setView] = useState<DefaultAssistantView | null>(null);
  const [assistants, setAssistants] = useState<Assistant[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void Promise.all([getDefaultAssistant(), listAssistants()])
      .then(([v, list]) => {
        if (!live) return;
        setView(v);
        setAssistants(list);
      })
      .catch(() => {});
    return () => { live = false; };
  }, []);

  if (!view) return null;
  const labelOf = (id: string) => assistants.find((a) => a.id === id)?.label || id;
  const options = assistants
    .filter((a) => isAssistantReady(a) || a.id === view.default_assistant)
    .map((a) => ({ value: a.id, label: a.label || a.id }));

  async function choose(next: string) {
    if (!view || next === view.default_assistant) return;
    setBusy(true);
    setError(null);
    try {
      setView(await setDefaultAssistant(next));
    } catch (e) {
      setError(`Couldn't change it: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <View style={{ gap: space.xs }}>
      <SearchPicker
        label="Default agent"
        icon="sparkles-outline"
        value={view.default_assistant}
        options={options}
        emptyLabel={`Workspace default (${labelOf(view.workspace_default)})`}
        onChange={(v) => void choose(v)}
        disabled={readOnly || busy}
      />
      <Text style={styles.help}>New chats and Builds start on {labelOf(view.effective)}.</Text>
      {error ? <Text style={styles.error}>{error}</Text> : null}
    </View>
  );
}

function ProviderKeyModal({
  provider,
  isSet,
  onClose,
  onDone,
}: {
  provider: { var: ProviderVar; label: string; hint: string } | null;
  isSet: boolean;
  onClose: () => void;
  onDone: () => void;
}) {
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Reset the draft whenever the target provider changes.
  useEffect(() => { setKey(''); setError(null); }, [provider?.var]);

  async function save() {
    if (!provider) return;
    if (!key.trim()) {
      setError('Paste a key');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await setProviderKey(provider.var, key.trim());
      onDone();
    } catch (e) {
      setError(`Couldn't save: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function clear() {
    if (!provider) return;
    setBusy(true);
    setError(null);
    try {
      await deleteProviderKey(provider.var);
      onDone();
    } catch (e) {
      setError(`Couldn't clear: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal visible={!!provider} animationType="slide" transparent onRequestClose={onClose}>
      <View style={styles.backdrop}>
        <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
          <View style={styles.sheet}>
            <View style={styles.head}>
              <Text style={styles.title}>{provider?.label} key</Text>
              <Pressable onPress={onClose} hitSlop={8} accessibilityLabel="Close">
                <Ionicons name="close" size={22} color={colors.textMuted} />
              </Pressable>
            </View>
            <Text style={styles.help}>{provider?.hint}</Text>

            <Label style={{ marginTop: space.md }}>API key</Label>
            <TextInput
              value={key}
              onChangeText={setKey}
              placeholder={isSet ? 'Replace current key…' : 'Paste key…'}
              placeholderTextColor={colors.textFaint}
              autoCapitalize="none"
              autoCorrect={false}
              secureTextEntry
              style={styles.input}
            />

            {error ? <Text style={styles.error}>{error}</Text> : null}

            <Button title="Save key" onPress={save} loading={busy} style={{ marginTop: space.lg }} />
            {isSet ? (
              <Button
                title="Clear key"
                variant="secondary"
                icon="trash-outline"
                onPress={clear}
                disabled={busy}
                style={{ marginTop: space.sm }}
              />
            ) : null}
          </View>
        </KeyboardAvoidingView>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  help: { color: colors.textMuted, fontSize: font.size.sm, lineHeight: 19 },
  row: { flexDirection: 'row', alignItems: 'center', gap: space.md },
  provName: { color: colors.text, fontSize: font.size.md },
  provState: { fontSize: font.size.xs, fontWeight: '700', marginTop: 2, letterSpacing: 0.3 },
  backdrop: { flex: 1, backgroundColor: '#000a', justifyContent: 'flex-end' },
  sheet: {
    backgroundColor: colors.bgElevated,
    borderTopLeftRadius: radius.xl,
    borderTopRightRadius: radius.xl,
    padding: space.xl,
    paddingBottom: space.xxl,
    gap: 2,
  },
  head: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  title: { color: colors.text, fontSize: font.size.lg, fontWeight: '800' },
  input: {
    marginTop: space.xs,
    backgroundColor: colors.card,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    paddingHorizontal: space.md,
    paddingVertical: space.md,
    color: colors.text,
    fontSize: font.size.md,
    ...chrome.well,
  },
  error: { color: colors.danger, fontSize: font.size.sm, marginTop: space.md },
});
