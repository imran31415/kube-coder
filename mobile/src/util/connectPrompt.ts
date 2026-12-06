/** The native dialogs for an "Open in app" link (#963): a confirm that names
 *  the host, and a one-line notice. Kept apart from src/store/connect.ts so
 *  that logic stays testable without React Native. */
import { Alert } from 'react-native';
import type { ConnectUi } from '../store/connect';

export const connectPrompt: ConnectUi = {
  confirm: (host, replaces) =>
    new Promise((resolve) => {
      Alert.alert(
        'Connect to this workspace?',
        replaces ? `${host}\n\nThis replaces ${replaces}.` : host,
        [
          { text: 'Cancel', style: 'cancel', onPress: () => resolve(false) },
          { text: 'Connect', onPress: () => resolve(true) },
        ],
        { cancelable: true, onDismiss: () => resolve(false) },
      );
    }),
  tell: (message) => Alert.alert(message),
};
