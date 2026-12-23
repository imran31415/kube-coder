import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const platformState = { OS: 'ios' as 'ios' | 'android' | 'web' };

const requestMediaLibraryPermissionsAsync = vi.fn();
const requestCameraPermissionsAsync = vi.fn();
const launchImageLibraryAsync = vi.fn();
const launchCameraAsync = vi.fn();

vi.mock('react-native', () => ({
  Platform: {
    get OS() {
      return platformState.OS;
    },
  },
}));

vi.mock('expo-image-picker', () => ({
  UIImagePickerPreferredAssetRepresentationMode: {
    Automatic: 'automatic',
    Compatible: 'compatible',
    Current: 'current',
  },
  requestMediaLibraryPermissionsAsync: (...args: unknown[]) =>
    requestMediaLibraryPermissionsAsync(...args),
  requestCameraPermissionsAsync: (...args: unknown[]) => requestCameraPermissionsAsync(...args),
  launchImageLibraryAsync: (...args: unknown[]) => launchImageLibraryAsync(...args),
  launchCameraAsync: (...args: unknown[]) => launchCameraAsync(...args),
}));

import {
  captureCameraImage,
  deferAfterAlert,
  libraryPickerOptions,
  pickLibraryImages,
} from './imagePicker';

describe('imagePicker iOS reliability (#1110)', () => {
  beforeEach(() => {
    platformState.OS = 'ios';
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('requests compatible representation and iCloud download in library options', () => {
    const opts = libraryPickerOptions();
    expect(opts.preferredAssetRepresentationMode).toBe('compatible');
    expect(opts.shouldDownloadFromNetwork).toBe(true);
    expect(opts.allowsMultipleSelection).toBe(true);
  });

  it('skips photo library permission gate on iOS (PHPickerViewController) and returns assets', async () => {
    const asset = { uri: 'file:///tmp/photo.jpg', width: 100, height: 100 };
    launchImageLibraryAsync.mockResolvedValue({ canceled: false, assets: [asset] });

    const res = await pickLibraryImages();
    expect(requestMediaLibraryPermissionsAsync).not.toHaveBeenCalled();
    expect(launchImageLibraryAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        preferredAssetRepresentationMode: 'compatible',
        shouldDownloadFromNetwork: true,
      }),
    );
    expect(res).toEqual({ ok: true, canceled: false, assets: [asset] });
  });

  it('catches native picker rejections instead of leaving an unhandled rejection', async () => {
    launchImageLibraryAsync.mockRejectedValue(new Error('FailedCreatingUIImage'));

    const res = await pickLibraryImages();
    expect(res).toEqual({ ok: false, error: 'FailedCreatingUIImage' });
  });

  it('still checks photo library permission on Android', async () => {
    platformState.OS = 'android';
    requestMediaLibraryPermissionsAsync.mockResolvedValue({ granted: false });

    const res = await pickLibraryImages();
    expect(requestMediaLibraryPermissionsAsync).toHaveBeenCalledTimes(1);
    expect(launchImageLibraryAsync).not.toHaveBeenCalled();
    expect(res.ok).toBe(false);
  });

  it('catches camera rejections cleanly', async () => {
    requestCameraPermissionsAsync.mockResolvedValue({ granted: true });
    launchCameraAsync.mockRejectedValue(new Error('Camera unavailable'));

    const res = await captureCameraImage();
    expect(res).toEqual({ ok: false, error: 'Camera unavailable' });
  });

  it('defers picker presentation after Alert dismiss on iOS only', () => {
    vi.useFakeTimers();
    const fn = vi.fn();

    platformState.OS = 'ios';
    deferAfterAlert(fn, 150);
    expect(fn).not.toHaveBeenCalled();
    vi.advanceTimersByTime(150);
    expect(fn).toHaveBeenCalledTimes(1);

    platformState.OS = 'android';
    deferAfterAlert(fn, 150);
    expect(fn).toHaveBeenCalledTimes(2);
  });
});
