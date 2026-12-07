/** Embeddable WebView for a workspace app or built-in proxy (e.g. T3 Code) —
 *  used full-screen by AppViewScreen/T3Screen and as the lower pane of the
 *  task-detail split view. Owns the session bootstrap, loading pill, bounded
 *  401/403 re-bootstrap, and a retryable error state. */
import Ionicons from '@expo/vector-icons/Ionicons';
import React, { useMemo, useRef, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import { WebView } from './PlatformWebView';
import { appEmbedSource } from '../api/client';
import { demoAppHtml } from '../mock/demoApp';
import { getConfig } from '../store/config';
import { colors, font, radius, space } from '../theme';
import { Button } from './ui';

export interface AppEmbedHandle {
  reload: () => void;
  /** Remount the WebView so /api/claude/apps/session mints a fresh cookie. */
  rebootstrap: () => void;
}

export function AppEmbed({
  port,
  name,
  embedSource,
  demoHtml,
  proxyPathPrefix,
  pullToRefresh,
  compact,
  embedRef,
}: {
  port?: number;
  name: string;
  /** Override the default /api/app-proxy/<port>/ session bootstrap (e.g. T3). */
  embedSource?: () => { uri: string; headers: Record<string, string> };
  /** Offline HTML shown in demo mode when `port` is not used. */
  demoHtml?: () => string;
  /** URL prefix matched by onHttpError (defaults to `/api/app-proxy/${port}`). */
  proxyPathPrefix?: string;
  /** Override pull-to-refresh (default: enabled unless compact). */
  pullToRefresh?: boolean;
  /** Tighter error/loading chrome for the split pane. */
  compact?: boolean;
  /** Imperative reload/rebootstrap hook for a parent-owned toolbar button. */
  embedRef?: React.MutableRefObject<AppEmbedHandle | null>;
}) {
  const webRef = useRef<React.ComponentRef<typeof WebView>>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Bump to remount the WebView — a clean retry that re-runs the whole
  // session bootstrap, not just a reload of a possibly-401'd page.
  const [attempt, setAttempt] = useState(0);
  // Allow one automatic re-bootstrap per load cycle when the 12h app-session
  // cookie expires (HTTP 401/403) before falling back to the retry UI.
  const authRetriesRef = useRef(0);

  const rebootstrap = () => {
    authRetriesRef.current = 0;
    setError(null);
    setLoading(true);
    setAttempt((a) => a + 1);
  };

  if (embedRef) {
    embedRef.current = {
      reload: () => webRef.current?.reload(),
      rebootstrap,
    };
  }

  const matchPrefix = proxyPathPrefix ?? (port !== undefined ? `/api/app-proxy/${port}` : '/api/');

  // The session bootstrap: Bearer on the first request only (all a WebView
  // can do); the server 302s into the proxy and sets a scoped cookie the
  // embedded app's sub-resources authenticate with. Demo mode has no
  // workspace to proxy, so it renders a self-contained stand-in page.
  const source = useMemo(() => {
    if (getConfig().mock) {
      return { html: demoHtml ? demoHtml() : demoAppHtml(port ?? 0, name) };
    }
    return embedSource ? embedSource() : appEmbedSource(port ?? 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempt, port, name]);

  if (error) {
    return (
      <View style={[styles.errWrap, compact && styles.errWrapCompact]}>
        {!compact ? (
          <View style={styles.errIcon}>
            <Ionicons name="cloud-offline-outline" size={28} color={colors.danger} />
          </View>
        ) : null}
        <Text style={compact ? styles.errTitleCompact : styles.errTitle}>
          Couldn't load {name}
        </Text>
        <Text style={styles.errMsg} numberOfLines={compact ? 2 : undefined}>
          {error}
        </Text>
        <Button
          title="Try again"
          icon="refresh"
          onPress={rebootstrap}
          style={compact ? { marginTop: space.sm } : { marginTop: space.lg, alignSelf: 'stretch' }}
        />
      </View>
    );
  }

  return (
    <View style={styles.wrap}>
      <WebView
        key={attempt}
        ref={webRef}
        source={source}
        style={styles.web}
        // Share the native cookie jar so the app-session (and T3 session) cookies
        // set by the bootstrap redirect ride on every sub-resource and WebSocket.
        sharedCookiesEnabled
        thirdPartyCookiesEnabled
        domStorageEnabled
        allowsInlineMediaPlayback
        keyboardDisplayRequiresUserAction={false}
        // Dev servers and T3 talk websockets and fetch from the same origin.
        originWhitelist={['*']}
        allowsBackForwardNavigationGestures
        pullToRefreshEnabled={pullToRefresh ?? !compact}
        setSupportMultipleWindows={false}
        onLoadEnd={() => {
          setLoading(false);
          authRetriesRef.current = 0;
        }}
        onError={(e) => {
          setLoading(false);
          setError(e.nativeEvent.description || 'The app did not respond.');
        }}
        onHttpError={(e) => {
          const { url, statusCode } = e.nativeEvent;
          if (!url.includes(matchPrefix)) return;
          if (statusCode === 401 || statusCode === 403) {
            if (authRetriesRef.current < 1) {
              authRetriesRef.current += 1;
              setLoading(true);
              setAttempt((a) => a + 1);
              return;
            }
            setLoading(false);
            setError(`Session expired (HTTP ${statusCode}). Tap Try again to reconnect.`);
            return;
          }
          // Only the top-level / proxied server failing is fatal; a 404 favicon isn't.
          if (statusCode >= 500) {
            setLoading(false);
            setError(`The app returned HTTP ${statusCode}.`);
          }
        }}
        startInLoadingState={false}
      />
      {loading ? (
        <View style={styles.loadingBar} pointerEvents="none">
          <Text style={styles.loadingText}>Connecting to {name}…</Text>
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: colors.bg },
  web: { flex: 1, backgroundColor: colors.bg },
  loadingBar: {
    position: 'absolute',
    top: space.md,
    alignSelf: 'center',
    backgroundColor: colors.bgElevated,
    borderColor: colors.border,
    borderWidth: 1,
    borderRadius: radius.pill,
    paddingHorizontal: space.lg,
    paddingVertical: space.sm,
  },
  loadingText: { color: colors.textMuted, fontSize: font.size.sm, fontWeight: '600' },
  errWrap: {
    flex: 1,
    backgroundColor: colors.bg,
    alignItems: 'center',
    justifyContent: 'center',
    padding: space.xl,
  },
  errWrapCompact: { padding: space.md },
  errIcon: {
    width: 60,
    height: 60,
    borderRadius: radius.xl,
    backgroundColor: colors.danger + '1a',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: space.md,
  },
  errTitle: { color: colors.text, fontSize: font.size.lg, fontWeight: '700' },
  errTitleCompact: { color: colors.text, fontSize: font.size.md, fontWeight: '700' },
  errMsg: {
    color: colors.textMuted,
    fontSize: font.size.sm,
    textAlign: 'center',
    marginTop: space.sm,
    maxWidth: 300,
    lineHeight: 20,
  },
});
