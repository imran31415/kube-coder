/** Web build (demo/screenshots): react-native-webview has no web support, so
 *  render a plain iframe honoring the small prop surface the app uses. Enough
 *  for the mock build to run in a browser without crashing — the live
 *  workspace flows (session cookies, websockets) are native-app territory. */
import React, { useEffect, useRef } from 'react';
import { StyleSheet, View, ViewStyle } from 'react-native';
import { isDesktop } from '../desktop/bridge';
import { DesktopEmbed } from '../desktop/DesktopEmbed';
import { colors } from '../theme';

export interface WebViewProps {
  source?: { uri?: string; html?: string; headers?: Record<string, string> };
  style?: ViewStyle | ViewStyle[];
  onLoadEnd?: () => void;
  onError?: (e: { nativeEvent: { description: string } }) => void;
  onHttpError?: (e: { nativeEvent: { url: string; statusCode: number } }) => void;
  // Accepted-and-ignored native-only props.
  injectedJavaScript?: string;
  injectedJavaScriptBeforeContentLoaded?: string;
  onMessage?: (e: { nativeEvent: { data: string } }) => void;
  sharedCookiesEnabled?: boolean;
  thirdPartyCookiesEnabled?: boolean;
  domStorageEnabled?: boolean;
  allowsInlineMediaPlayback?: boolean;
  keyboardDisplayRequiresUserAction?: boolean;
  originWhitelist?: string[];
  allowsBackForwardNavigationGestures?: boolean;
  pullToRefreshEnabled?: boolean;
  setSupportMultipleWindows?: boolean;
  bounces?: boolean;
  overScrollMode?: string;
  startInLoadingState?: boolean;
}

export const WebView = React.forwardRef<{ reload: () => void }, WebViewProps>(
  function WebViewWeb({ source, style, onLoadEnd }, ref) {
    const frameRef = useRef<HTMLIFrameElement | null>(null);

    useEffect(() => {
      if (ref && typeof ref === 'object') {
        ref.current = {
          reload: () => {
            if (frameRef.current) frameRef.current.src = frameRef.current.src;
          },
        };
      }
    }, [ref]);

    // The desktop app (#833) never frames workspace content in the bundled UI:
    // the core opens it in a window of its own, with no IPC.
    if (isDesktop() && source?.uri) {
      return (
        <View style={[styles.wrap, style as ViewStyle]}>
          <DesktopEmbed uri={source.uri} />
        </View>
      );
    }

    return (
      <View style={[styles.wrap, style as ViewStyle]}>
        {source?.html !== undefined ? (
          // Inline HTML (the demo's app preview). Sandboxed: its scripts run
          // in an opaque origin with no access to the app around it.
          // eslint-disable-next-line react/no-unknown-property
          <iframe
            ref={frameRef}
            srcDoc={source.html}
            sandbox="allow-scripts"
            style={{ border: 0, width: '100%', height: '100%', background: colors.bg }}
            onLoad={() => onLoadEnd?.()}
          />
        ) : source?.uri ? (
          // eslint-disable-next-line react/no-unknown-property
          <iframe
            ref={frameRef}
            src={source.uri}
            style={{ border: 0, width: '100%', height: '100%', background: colors.bg }}
            onLoad={() => onLoadEnd?.()}
          />
        ) : null}
      </View>
    );
  },
);

const styles = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: colors.bg, overflow: 'hidden' },
});
