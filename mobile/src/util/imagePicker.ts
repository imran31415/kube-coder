import { Platform } from 'react-native';
import * as ImagePicker from 'expo-image-picker';

export type PickImagesResult =
  | { ok: true; canceled: true; assets: [] }
  | { ok: true; canceled: false; assets: ImagePicker.ImagePickerAsset[] }
  | { ok: false; error: string };

/**
 * Shared iOS-safe options for picking photos from the library (#1110).
 *
 * - `preferredAssetRepresentationMode: Compatible` asks iOS PHPicker to deliver
 *   standard JPEG/PNG instead of raw HEIC/Live Photo representations (matching
 *   what mobile Safari does for `<input type="file">`).
 * - `shouldDownloadFromNetwork: true` allows iOS to fetch iCloud-optimized
 *   photos instead of failing when the full asset isn't cached locally.
 */
export function libraryPickerOptions(): ImagePicker.ImagePickerOptions {
  return {
    mediaTypes: ['images'],
    allowsMultipleSelection: true,
    quality: 0.9,
    preferredAssetRepresentationMode:
      ImagePicker.UIImagePickerPreferredAssetRepresentationMode.Compatible,
    shouldDownloadFromNetwork: true,
  };
}

export function cameraPickerOptions(): ImagePicker.ImagePickerOptions {
  return {
    mediaTypes: ['images'],
    quality: 0.9,
    preferredAssetRepresentationMode:
      ImagePicker.UIImagePickerPreferredAssetRepresentationMode.Compatible,
  };
}

async function runPicker(
  launch: () => Promise<ImagePicker.ImagePickerResult>,
  fallbackError: string,
): Promise<PickImagesResult> {
  try {
    const result = await launch();
    if (result.canceled || !result.assets?.length) {
      return { ok: true, canceled: true, assets: [] };
    }
    return { ok: true, canceled: false, assets: result.assets };
  } catch (e) {
    return { ok: false, error: e instanceof Error ? e.message : fallbackError };
  }
}

/**
 * Pick one or more images from the device's photo library.
 *
 * On iOS 14+, `launchImageLibraryAsync` uses the out-of-process
 * `PHPickerViewController`, which does not require Photo Library permission —
 * gating on `requestMediaLibraryPermissionsAsync()` unnecessarily blocks users
 * who denied full library access. Web also uses the browser file picker with
 * no permission prompt.
 */
export async function pickLibraryImages(): Promise<PickImagesResult> {
  if (Platform.OS !== 'ios' && Platform.OS !== 'web') {
    const perm = await ImagePicker.requestMediaLibraryPermissionsAsync();
    if (!perm.granted) {
      return {
        ok: false,
        error: 'Photo access is off — enable it in Settings to attach images.',
      };
    }
  }
  return runPicker(
    () => ImagePicker.launchImageLibraryAsync(libraryPickerOptions()),
    'Could not open photo library.',
  );
}

/** Take a photo with the device camera. */
export async function captureCameraImage(): Promise<PickImagesResult> {
  const perm = await ImagePicker.requestCameraPermissionsAsync();
  if (!perm.granted) {
    return {
      ok: false,
      error: 'Camera access is off — enable it in Settings to take a photo.',
    };
  }
  return runPicker(
    () => ImagePicker.launchCameraAsync(cameraPickerOptions()),
    'Could not open camera.',
  );
}

/**
 * Defer presenting a native picker after dismissing an iOS `Alert.alert`.
 *
 * UIKit rejects `present(picker)` if the `UIAlertController` dismissal
 * transition is still in flight, which leaves `expo-image-picker`'s promise
 * permanently unresolved. A short tick lets the alert finish dismissing.
 */
export function deferAfterAlert(fn: () => void, delayMs = 150): void {
  if (Platform.OS === 'ios') {
    setTimeout(fn, delayMs);
  } else {
    fn();
  }
}
