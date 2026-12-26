/** "This assistant isn't signed in" (#1142): the app's sign-in card, the same
 *  card and flow as the web's components/ProviderAuthCard.tsx. It names the
 *  provider and why, and opens that provider's fix in a sheet on this screen:
 *  Claude and Antigravity sign in by pasting the code their page shows, a key
 *  provider gets its key field (focused), a terminal-only one gets the exact
 *  command with Copy and Open terminal, an admin-only one says so. Once the
 *  provider is signed in (here, on the web, or seen as a status flip) every
 *  card for it becomes Retry. It never retries by itself unless ticked. */
import Ionicons from '@expo/vector-icons/Ionicons';
import * as Clipboard from 'expo-clipboard';
import React, { useEffect, useRef, useState } from 'react';
import {
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from 'react-native';
import {
  cancelAgentConnect,
  dashboardUrl,
  getSubscriptions,
  listProviderKeys,
  pollAgentConnect,
  setProviderKey,
  startAgentConnect,
  submitAgentConnectCode,
  type ProviderVar,
} from '../api/client';
import { chrome, colors, font, radius, space } from '../theme';
import { Button } from './ui';
import { openLink } from '../util/openLink';
import {
  authBadgeLabel,
  authHeadline,
  credentialState,
  isResolved,
  keyLabel,
  markSignedIn,
  loadProviderAuth,
  noteSeen,
  setProviderAuthStorage,
  refusedProviders,
  signInLabel,
  useSignedIn,
  type ProviderAuth,
} from '../util/providerAuth';
import type { HvBlock, HvTurn } from '../util/hvTranscript';
import { getItem, setItem } from '../store/storage';

// Sign-in times survive an app restart, so the phone does not re-ask for a
// sign-in already done (timestamps and provider ids only, no credential).
setProviderAuthStorage({ getItem, setItem });
void loadProviderAuth();

const POLL_MS = 5000;

/** Resolve `auth` when its provider's masked status flips to signed in. */
function useWatchSignIn(auth: ProviderAuth, active: boolean) {
  useEffect(() => {
    if (!active) return;
    noteSeen(auth);
    let baseline: string | undefined;
    let live = true;
    const tick = async () => {
      const [subs, keys] = await Promise.all([
        getSubscriptions().catch(() => null),
        auth.key_var ? listProviderKeys().catch(() => null) : Promise.resolve(null),
      ]);
      if (!live) return;
      const st = credentialState(auth, subs, keys as never);
      if (!st) return;
      if (baseline !== undefined && baseline !== st.fp && st.good) markSignedIn(auth, st.via);
      baseline = st.fp;
    };
    void tick();
    const timer = setInterval(() => void tick(), POLL_MS);
    return () => { live = false; clearInterval(timer); };
  }, [auth.provider, auth.at, active]);
}

export function ProviderAuthCard({
  auth,
  onRetry,
  retryLabel = 'Retry',
}: {
  auth: ProviderAuth;
  onRetry?: () => void | Promise<void>;
  retryLabel?: string;
}) {
  const map = useSignedIn();
  const resolved = isResolved(auth, map);
  const [sheet, setSheet] = useState<null | 'connect' | 'key'>(null);
  const [auto, setAuto] = useState(false);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const fired = useRef(false);
  useWatchSignIn(auth, !resolved);

  async function retry() {
    if (!onRetry || busy) return;
    setBusy(true);
    try {
      await onRetry();
      setDone(true);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    if (resolved && auto && onRetry && !fired.current) {
      fired.current = true;
      void retry();
    }
  }, [resolved, auto]);

  const openTerminal = () => void openLink(dashboardUrl('/terminal/'));
  const primary = () => {
    if (auth.connect) setSheet('connect');
    else if (auth.key_var) setSheet('key');
    else if (auth.fixable_in === 'terminal') openTerminal();
    else void openLink(dashboardUrl(`/settings/providers?provider=${encodeURIComponent(auth.provider)}#providers`));
  };
  // Record the credential the sheet actually supplied, so a Claude
  // subscription does not clear a card that needs the Anthropic key.
  const connected = (via: 'connect' | 'key') => {
    markSignedIn(auth, via);
    setSheet(null);
  };

  if (resolved) {
    return (
      <View style={[styles.card, styles.cardOk]} accessibilityRole="summary">
        <View style={styles.head}>
          <Ionicons name="checkmark-circle" size={16} color={colors.success} />
          <Text style={styles.title}>{auth.label} is signed in.</Text>
        </View>
        {onRetry && !done && (
          <Button title={busy ? 'Retrying…' : retryLabel} icon="play" onPress={() => void retry()} disabled={busy} />
        )}
        {done && <Text style={styles.note}>Sent. The work continues.</Text>}
      </View>
    );
  }

  return (
    <View style={styles.card} accessibilityRole="alert">
      <View style={styles.head}>
        <Ionicons name="key-outline" size={16} color={colors.warning} />
        <Text style={styles.title}>{authHeadline(auth)}</Text>
      </View>
      {auth.help ? <Text style={styles.note}>{auth.help}</Text> : null}
      {auth.command && !auth.connect ? (
        <View style={styles.cmd}>
          <Text selectable style={styles.cmdText}>{auth.command}</Text>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Copy command"
            hitSlop={8}
            onPress={() => void Clipboard.setStringAsync(auth.command!)}
          >
            <Ionicons name="copy-outline" size={18} color={colors.textMuted} />
          </Pressable>
        </View>
      ) : null}
      {auth.fixable_in === 'admin' ? (
        <Text style={styles.note}>Only the workspace administrator can fix this provider's configuration.</Text>
      ) : (
        <View style={styles.actions}>
          <Button title={signInLabel(auth)} onPress={primary} />
          {auth.connect && auth.key_var ? (
            <Button title="Use an API key instead" variant="secondary" onPress={() => setSheet('key')} />
          ) : null}
          {auth.command && auth.key_var && !auth.connect ? (
            <Button title="Open terminal" icon="terminal-outline" variant="secondary" onPress={openTerminal} />
          ) : null}
        </View>
      )}
      <View style={styles.foot}>
        {onRetry ? (
          <View style={styles.autoRow}>
            <Switch value={auto} onValueChange={setAuto} accessibilityLabel="Retry automatically after I sign in" />
            <Text style={styles.footText}>Retry automatically after I sign in</Text>
          </View>
        ) : null}
        <Pressable accessibilityRole="button" onPress={() => markSignedIn(auth)} hitSlop={6}>
          <Text style={styles.link}>I've signed in</Text>
        </Pressable>
      </View>
      {sheet && (
        <SignInSheet auth={auth} mode={sheet} onClose={() => setSheet(null)} onConnected={connected} />
      )}
    </View>
  );
}

/** The fix, in a bottom sheet on the current screen. */
function SignInSheet({
  auth,
  mode,
  onClose,
  onConnected,
}: {
  auth: ProviderAuth;
  mode: 'connect' | 'key';
  onClose: () => void;
  onConnected: (via: 'connect' | 'key') => void;
}) {
  const [value, setValue] = useState('');
  const [url, setUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const flow = auth.connect;

  async function start() {
    if (!flow) return;
    setBusy(true);
    setError(null);
    try {
      const r = await startAgentConnect(flow);
      setUrl(r.url);
      await openLink(r.url);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start sign-in');
    } finally {
      setBusy(false);
    }
  }

  async function submit() {
    const v = value.trim();
    if (!v) return;
    setBusy(true);
    setError(null);
    try {
      if (mode === 'key') {
        await setProviderKey(auth.key_var as ProviderVar, v);
        onConnected('key');
        return;
      }
      await submitAgentConnectCode(flow!, v);
      for (let i = 0; i < 30; i += 1) {
        const p = await pollAgentConnect(flow!);
        if (p.connected) { onConnected('connect'); return; }
        if (!p.in_progress) { setError(p.error || 'Sign-in did not complete. Try again.'); return; }
        await new Promise((r) => setTimeout(r, 1000));
      }
      setError('Still confirming. Try again in a moment.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed');
    } finally {
      setBusy(false);
    }
  }

  function close() {
    if (mode === 'connect' && flow && url) void cancelAgentConnect(flow).catch(() => undefined);
    onClose();
  }

  const isKey = mode === 'key';
  return (
    <Modal visible animationType="slide" transparent onRequestClose={close}>
      <View style={styles.backdrop}>
        <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
          <View style={styles.sheet}>
            <View style={styles.sheetHead}>
              <Text style={styles.sheetTitle}>{isKey ? keyLabel(auth) : `Sign in to ${auth.label}`}</Text>
              <Pressable onPress={close} hitSlop={8} accessibilityLabel="Close">
                <Ionicons name="close" size={22} color={colors.textMuted} />
              </Pressable>
            </View>
            {isKey ? (
              <Text style={styles.note}>Saved as {auth.key_var} for every agent that uses it. Never shown again.</Text>
            ) : (
              <>
                <Text style={styles.note}>1. Open the sign-in page and approve. 2. Paste the code it shows you here.</Text>
                <Button title={url ? 'Open the sign-in page again' : 'Open the sign-in page'} variant={url ? 'secondary' : 'primary'} onPress={() => void (url ? openLink(url) : start())} loading={busy && !url} />
              </>
            )}
            {(isKey || url) && (
              <TextInput
                value={value}
                onChangeText={setValue}
                placeholder={isKey ? 'Paste key…' : 'Paste the code'}
                placeholderTextColor={colors.textFaint}
                autoCapitalize="none"
                autoCorrect={false}
                autoFocus
                secureTextEntry={isKey}
                accessibilityLabel={isKey ? keyLabel(auth) : 'Authorization code'}
                style={styles.input}
                onSubmitEditing={() => void submit()}
              />
            )}
            {(isKey || url) && (
              <Button title={isKey ? 'Save key' : 'Confirm'} onPress={() => void submit()} disabled={busy || !value.trim()} loading={busy} />
            )}
            {error ? <Text style={styles.error}>{error}</Text> : null}
          </View>
        </KeyboardAvoidingView>
      </View>
    </Modal>
  );
}

/** A Build row's pill: turns green with the same one sign-in. */
export function ProviderAuthBadge({ auth }: { auth: ProviderAuth }) {
  const resolved = isResolved(auth, useSignedIn());
  return (
    <View style={[styles.badge, resolved && styles.badgeOk]} accessibilityLabel={resolved ? `${auth.label} is signed in` : authHeadline(auth)}>
      <Ionicons name={resolved ? 'checkmark' : 'key-outline'} size={11} color={resolved ? colors.success : colors.warning} />
      <Text style={[styles.badgeText, resolved && { color: colors.success }]} numberOfLines={1}>
        {resolved ? 'Signed in · retry' : authBadgeLabel(auth)}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    gap: space.sm,
    marginVertical: space.sm,
    padding: space.md,
    borderRadius: radius.lg,
    borderWidth: 1,
    borderColor: colors.warning,
    backgroundColor: colors.cardHover,
  },
  cardOk: { borderColor: colors.successBorder },
  head: { flexDirection: 'row', alignItems: 'flex-start', gap: space.sm },
  title: { flex: 1, color: colors.text, fontSize: font.size.md, fontWeight: '700', lineHeight: 21 },
  note: { color: colors.textMuted, fontSize: font.size.sm, lineHeight: 19 },
  cmd: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.sm,
    paddingHorizontal: space.md,
    paddingVertical: space.sm,
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.bg,
  },
  cmdText: { flex: 1, color: colors.text, fontFamily: Platform.select({ ios: 'Menlo', default: 'monospace' }), fontSize: font.size.sm },
  actions: { gap: space.sm },
  foot: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: space.md },
  autoRow: { flexDirection: 'row', alignItems: 'center', gap: space.xs },
  footText: { color: colors.textMuted, fontSize: font.size.xs },
  link: { color: colors.accent, fontSize: font.size.sm, textDecorationLine: 'underline' },
  backdrop: { flex: 1, backgroundColor: '#000a', justifyContent: 'flex-end' },
  sheet: {
    backgroundColor: colors.bgElevated,
    borderTopLeftRadius: radius.xl,
    borderTopRightRadius: radius.xl,
    padding: space.xl,
    paddingBottom: space.xxl,
    gap: space.md,
  },
  sheetHead: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  sheetTitle: { color: colors.text, fontSize: font.size.lg, fontWeight: '800' },
  input: {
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
  error: { color: colors.danger, fontSize: font.size.sm },
  badge: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
    alignSelf: 'flex-start',
    paddingHorizontal: space.sm,
    paddingVertical: 2,
    borderRadius: radius.pill,
    borderWidth: 1,
    borderColor: colors.warning,
  },
  badgeOk: { borderColor: colors.successBorder },
  notice: { flexDirection: 'row', alignItems: 'flex-start', marginVertical: 0 },
  badgeText: { color: colors.warning, fontSize: font.size.xs, fontWeight: '700' },
});

/** The chat turn's recovery (#1142): on the latest refused turn, the sign-in
 *  card whose Retry re-sends the prompt; elsewhere, or against an older
 *  server without a provider payload, "Use prompt again". */
export function ChatAuthTurn({
  blocks,
  previous,
  latest,
  canRetry,
  working,
  onRetry,
  onUsePrompt,
}: {
  blocks: HvBlock[];
  previous: HvTurn | undefined;
  latest: boolean;
  canRetry: boolean;
  working: boolean;
  onRetry: (text: string) => void | Promise<void>;
  onUsePrompt: (text: string) => void;
}) {
  const failed = blocks.find((b): b is Extract<HvBlock, { kind: 'activity' }> => b.kind === 'activity' && !!b.authRequired);
  if (!failed || previous?.role !== 'user') return null;
  if (failed.auth && latest) {
    return (
      <ProviderAuthCard
        auth={failed.auth}
        retryLabel="Retry message"
        onRetry={canRetry && !working ? () => onRetry(previous.text) : undefined}
      />
    );
  }
  if (!canRetry) return null;
  return (
    <Pressable accessibilityRole="button" onPress={() => onUsePrompt(previous.text)}>
      <Text style={styles.footText}>Use prompt again</Text>
    </Pressable>
  );
}

/** One notice per refused provider at the top of the Builds list (#1142),
 *  however many Builds it refused. Tapping opens the newest one, whose card
 *  signs in; that one sign-in clears the notice and every badge. */
export function AuthNotices<T extends { id: string; auth_required?: ProviderAuth }>({
  tasks,
  onOpen,
}: {
  tasks: T[] | null;
  onOpen: (task: T) => void;
}) {
  useSignedIn();
  const groups = refusedProviders(tasks ?? []);
  if (!groups.length) return null;
  return (
    <View style={{ gap: space.sm, marginBottom: space.sm }}>
      {groups.map(({ auth, tasks: affected }) => (
        <Pressable
          key={auth.provider}
          accessibilityRole="button"
          onPress={() => onOpen(affected[0])}
          style={[styles.card, styles.notice]}
        >
          <Ionicons name="key-outline" size={16} color={colors.warning} />
          <Text style={[styles.title, { fontWeight: '600' }]}>
            {authHeadline(auth)}{' '}
            {affected.length > 1 ? `${affected.length} Builds are waiting on it.` : 'Tap to sign in.'}
          </Text>
        </Pressable>
      ))}
    </View>
  );
}
