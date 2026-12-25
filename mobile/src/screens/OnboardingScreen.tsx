/** First-run screen: try the on-device demo, or enter a workspace host + API
 *  token, validate, persist.
 *
 *  "Try the demo" leads because it is the one path that needs nothing: no
 *  workspace, no account, no network. It is also how App Review (guideline
 *  2.1(a)) reaches every feature. It replaced "Explore the public demo", which
 *  connected to a live READ-ONLY workspace: every write there (new Build, chat,
 *  memory, settings) was refused, so a reviewer following it hit dead ends.
 *  Settings still recognises an existing public-demo connection (isDemoHost)
 *  and offers a clear way out of it. */
import React, { useState } from 'react';
import {
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { LinearGradient } from 'expo-linear-gradient';
import { Button, Label } from '../components/ui';
import { validateHost } from '../util/urlPolicy';
import { openLink } from '../util/openLink';
import { enterDemoMode } from '../store/config';
import { connectWorkspace } from '../store/connect';
import { chrome, colors, font, gradients, radius, space } from '../theme';

// Where a newcomer gets a workspace (the public signup page, #963). Unset
// hides the link, so a store build can leave it out.
const RAW_SIGNUP_URL = (process.env.EXPO_PUBLIC_SIGNUP_URL ?? '').trim();
const SIGNUP_URL = /^https:\/\/\S+$/i.test(RAW_SIGNUP_URL) ? RAW_SIGNUP_URL : '';

export default function OnboardingScreen() {
  const [host, setHost] = useState('');
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function connect() {
    setError(null);
    // Enforce the transport policy BEFORE persisting or sending the token:
    // workspace hosts must be https:// (http:// only for localhost, dev builds).
    const policy = validateHost(host, 'workspace');
    if (!policy.ok) {
      setError(policy.reason ?? 'Insecure host');
      return;
    }
    if (!token.trim()) {
      setError('Paste your API token');
      return;
    }
    setBusy(true);
    try {
      // On success App re-renders into the tabs via the config subscription;
      // on failure the app stays here with the fields as typed.
      await connectWorkspace(policy.url ?? host, token);
    } catch (e) {
      setError(`Could not connect: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function startDemo() {
    setError(null);
    // No ping: demo mode never touches the network, so it cannot fail here.
    // App re-renders into the tab navigator via the config subscription.
    await enterDemoMode();
  }

  return (
    <SafeAreaView style={styles.safe} edges={['top', 'bottom']}>
      <KeyboardAvoidingView
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        style={{ flex: 1 }}
      >
        <ScrollView contentContainerStyle={styles.scroll} keyboardShouldPersistTaps="handled">
          <View style={styles.logoWrap}>
            <LinearGradient
              colors={gradients.brand}
              start={{ x: 0, y: 0 }}
              end={{ x: 1, y: 1 }}
              style={styles.logo}
            >
              <Text style={styles.logoText}>{'</>'}</Text>
            </LinearGradient>
            <Text style={styles.title}>kube-coder</Text>
            <Text style={styles.subtitle}>Drive your coding workspace from your phone</Text>
          </View>

          <View style={styles.demoCard}>
            <Button
              title="Try the demo — no account needed"
              icon="play-circle-outline"
              onPress={() => void startDemo()}
              disabled={busy}
            />
            <Text style={styles.demoNote}>
              Every feature, with sample data. Runs entirely on this device, so nothing you do
              is sent anywhere. Leave the demo any time from Settings.
            </Text>
          </View>

          <View style={styles.divider}>
            <View style={styles.dividerLine} />
            <Text style={styles.dividerText}>or connect your workspace</Text>
            <View style={styles.dividerLine} />
          </View>

          <View style={styles.form}>
            <Label>Workspace host</Label>
            <TextInput
              value={host}
              onChangeText={setHost}
              placeholder="https://you.kube-coder.example.com"
              placeholderTextColor={colors.textFaint}
              autoCapitalize="none"
              autoCorrect={false}
              keyboardType="url"
              style={styles.input}
            />

            <Label style={{ marginTop: space.lg }}>API token</Label>
            <TextInput
              value={token}
              onChangeText={setToken}
              placeholder="Paste your Bearer token"
              placeholderTextColor={colors.textFaint}
              autoCapitalize="none"
              autoCorrect={false}
              secureTextEntry
              style={styles.input}
            />

            {error ? <Text style={styles.error}>{error}</Text> : null}

            <Button title="Connect" onPress={connect} loading={busy} style={{ marginTop: space.xl }} />

            <Text style={styles.hint}>
              Point this at any kube-coder workspace: a cloud host
              (https://you.example.com) or a local one (http://localhost:6080 via
              kubectl port-forward). On this phone, open your dashboard → Settings →
              Mobile app → Open in app, or copy the host + token from there. Your
              token is stored securely on this device.
            </Text>

            {SIGNUP_URL ? (
              <Pressable
                accessibilityRole="link"
                hitSlop={8}
                onPress={() => openLink(SIGNUP_URL).catch(() => setError("Couldn't open the signup page."))}
                style={styles.signup}
              >
                <Text style={styles.signupText}>
                  New here? <Text style={styles.signupStrong}>Get a workspace</Text>
                </Text>
              </Pressable>
            ) : null}
          </View>
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  scroll: { flexGrow: 1, justifyContent: 'center', padding: space.xl },
  logoWrap: { alignItems: 'center', marginBottom: space.xl },
  demoCard: {
    backgroundColor: colors.bgElevated,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.lg,
    padding: space.lg,
    gap: space.sm,
    ...chrome.raised,
  },
  logo: {
    width: 76,
    height: 76,
    borderRadius: radius.xl,
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: space.lg,
  },
  logoText: { color: colors.accentText, fontSize: 28, fontWeight: '900' },
  title: { color: colors.text, fontSize: font.size.xxl, fontWeight: '800' },
  subtitle: { color: colors.textMuted, fontSize: font.size.md, marginTop: space.xs },
  form: { gap: space.xs },
  input: {
    backgroundColor: colors.bgElevated,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    color: colors.text,
    fontSize: font.size.md,
    paddingHorizontal: space.lg,
    height: 50,
    ...chrome.well,
  },
  error: { color: colors.danger, fontSize: font.size.sm, marginTop: space.md },
  divider: { flexDirection: 'row', alignItems: 'center', gap: space.md, marginVertical: space.lg },
  dividerLine: { flex: 1, height: 1, backgroundColor: colors.border },
  dividerText: { color: colors.textFaint, fontSize: font.size.sm },
  demoNote: { color: colors.textMuted, fontSize: font.size.sm, textAlign: 'center', lineHeight: 19 },
  hint: { color: colors.textFaint, fontSize: font.size.sm, marginTop: space.xl, lineHeight: 19 },
  signup: { alignSelf: 'center', marginTop: space.xl, paddingVertical: space.sm },
  signupText: { color: colors.textMuted, fontSize: font.size.md },
  signupStrong: { color: colors.accent, fontWeight: '700' },
});
