/** T3 Code: embedded multi-agent coding UI served via /api/t3-proxy/ (#1005).
 *
 *  Mounted as a top-level tab so switching to Chat or Builds keeps the WebView
 *  (and T3's live WebSocket) alive instead of tearing it down on every back tap.
 *  Checks GET /api/mode first so disabled or read-only workspaces show a clear
 *  message rather than a 404 inside the WebView. */
import Ionicons from '@expo/vector-icons/Ionicons';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { getWorkspaceMode, t3BrowserUrl, t3EmbedSource } from '../api/client';
import { AppEmbed, type AppEmbedHandle } from '../components/AppEmbed';
import { Button, EmptyState, Loading, ScreenHeader } from '../components/ui';
import { demoT3Html } from '../mock/demoApp';
import { chrome, colors, space } from '../theme';
import { openLink } from '../util/openLink';

type ProbeState =
  | { status: 'loading' }
  | { status: 'enabled' }
  | { status: 'disabled'; readOnly: boolean }
  | { status: 'error'; message: string };

export default function T3Screen() {
  const embedRef = useRef<AppEmbedHandle | null>(null);
  const [probe, setProbe] = useState<ProbeState>({ status: 'loading' });

  const checkMode = useCallback(async () => {
    setProbe({ status: 'loading' });
    try {
      const mode = await getWorkspaceMode();
      if (mode.t3Enabled) {
        setProbe({ status: 'enabled' });
      } else {
        setProbe({ status: 'disabled', readOnly: Boolean(mode.readOnly) });
      }
    } catch (e) {
      setProbe({ status: 'error', message: (e as Error).message });
    }
  }, []);

  useEffect(() => {
    void checkMode();
  }, [checkMode]);

  const headerRight = (
    <View style={styles.headerBtns}>
      <Pressable
        onPress={() => {
          if (probe.status === 'enabled') embedRef.current?.rebootstrap();
          else void checkMode();
        }}
        hitSlop={8}
        accessibilityRole="button"
        accessibilityLabel="Reload T3 Code"
        style={styles.headerBtn}
      >
        <Ionicons name="refresh" size={20} color={colors.text} />
      </Pressable>
      {probe.status === 'enabled' ? (
        <Pressable
          onPress={() => void openLink(t3BrowserUrl())}
          hitSlop={8}
          accessibilityRole="button"
          accessibilityLabel="Open T3 Code in browser"
          style={styles.headerBtn}
        >
          <Ionicons name="open-outline" size={20} color={colors.text} />
        </Pressable>
      ) : null}
    </View>
  );

  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <ScreenHeader title="T3 Code" subtitle="Multi-agent coding UI" right={headerRight} />
      {probe.status === 'loading' ? (
        <Loading label="Connecting to T3 Code…" />
      ) : probe.status === 'disabled' ? (
        <View style={styles.stateWrap}>
          <EmptyState
            icon="code-slash-outline"
            title="T3 Code is disabled"
            subtitle={
              probe.readOnly
                ? 'T3 Code is not available in read-only demo workspaces.'
                : 'Enable t3.enabled in your workspace Helm values to use T3 Code.'
            }
          />
          <Button title="Check again" icon="refresh" variant="secondary" onPress={() => void checkMode()} />
        </View>
      ) : probe.status === 'error' ? (
        <View style={styles.stateWrap}>
          <EmptyState
            icon="cloud-offline-outline"
            title="Couldn't load T3 Code"
            subtitle={probe.message}
          />
          <Button title="Try again" icon="refresh" onPress={() => void checkMode()} />
        </View>
      ) : (
        <AppEmbed
          name="T3 Code"
          embedSource={t3EmbedSource}
          demoHtml={demoT3Html}
          proxyPathPrefix="/api/t3-proxy"
          pullToRefresh={false}
          embedRef={embedRef}
        />
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  headerBtns: { flexDirection: 'row', alignItems: 'center', gap: space.sm },
  headerBtn: { minWidth: 36, minHeight: 36, alignItems: 'center', justifyContent: 'center', ...chrome.onTitleBar },
  stateWrap: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: space.xl,
    paddingBottom: space.xl,
    gap: space.md,
  },
});
