/**
 * Open a link outside the app. Outside demo mode this IS Linking.openURL (its
 * promise and rejection are passed straight through). In demo mode a link into
 * the placeholder workspace explains itself instead of opening a dead host,
 * and any other link says it comes from sample data before leaving the app.
 */
import { Alert, Linking, Platform } from 'react-native';
import { getConfig } from '../store/config';
import { demoLinkKind } from './demoLinks';

function notice(title: string, message: string): void {
  if (Platform.OS === 'web') {
    if (typeof window !== 'undefined') window.alert(`${title}\n\n${message}`);
    return;
  }
  Alert.alert(title, message);
}

export function openLink(url: string): Promise<void> {
  const kind = demoLinkKind(url, getConfig().mock);
  if (kind === 'open') return Linking.openURL(url);
  if (kind === 'workspace') {
    notice(
      'Demo mode',
      "With a connected workspace this opens it in your browser (its web dashboard, an app or a file). The demo's sample workspace has no server behind it, so there is nothing to open.",
    );
    return Promise.resolve();
  }
  const go = () => void Linking.openURL(url).catch(() => {});
  if (Platform.OS === 'web') {
    if (typeof window !== 'undefined' && window.confirm(`Demo mode: this link is part of the sample data and may not exist.\n\n${url}\n\nOpen it anyway?`)) go();
    return Promise.resolve();
  }
  Alert.alert('Demo mode', `This link is part of the sample data and may not exist.\n\n${url}`, [
    { text: 'Cancel', style: 'cancel' },
    { text: 'Open anyway', onPress: go },
  ]);
  return Promise.resolve();
}
