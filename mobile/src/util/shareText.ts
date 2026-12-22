/**
 * Hand a piece of text to the system share sheet.
 *
 * A phone has one; a desktop browser usually does not, and there the text is
 * copied instead so the button still does something useful. Returns which of
 * the two happened, so the caller can say so. Closing the share sheet without
 * picking anything is not a failure.
 */
import { Platform, Share } from 'react-native';
import * as Clipboard from 'expo-clipboard';

export async function shareText(title: string, text: string): Promise<'shared' | 'copied'> {
  const noSheet =
    Platform.OS === 'web' && (typeof navigator === 'undefined' || typeof navigator.share !== 'function');
  if (noSheet) {
    await Clipboard.setStringAsync(text);
    return 'copied';
  }
  try {
    await Share.share({ title, message: text });
  } catch (e) {
    if ((e as Error)?.name !== 'AbortError') throw e;
  }
  return 'shared';
}
