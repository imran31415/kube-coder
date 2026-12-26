/**
 * The app's skin: the Retro look, which is the default, or the Slate look.
 * Retro mirrors the dashboard's (#1119, charts/workspace/web/src/styles/tokens.css).
 *
 * Every screen builds its StyleSheet when its module loads, so a skin cannot
 * be swapped under a running app. src/Boot.tsx reads the saved choice and
 * applies it (applySkin in ./theme) before it loads App; changing the skin
 * saves the choice and reloads the app.
 *
 * Pure, for the node-side vitest: storage is passed in.
 */

export type Skin = 'default' | 'retro';

/** What a device with no saved skin gets. The Slate look keeps the id
 *  'default' from when it was the default, so devices that saved it stay on it. */
export const DEFAULT_SKIN: Skin = 'retro';

/** `kc.` prefixed: the desktop core refuses any other key. */
export const SKIN_KEY = 'kc.skin';

export const SKINS: { id: Skin; label: string }[] = [
  { id: 'retro', label: 'Retro' },
  { id: 'default', label: 'Slate' },
];

/** The saved value as a skin; anything unknown is the default. */
export function parseSkin(raw: string | null | undefined): Skin {
  return raw === 'default' || raw === 'retro' ? raw : DEFAULT_SKIN;
}

/** Read the saved skin. Never throws and never hangs: a storage backend that
 *  does not answer must not keep the app from starting. */
export async function loadSkin(
  getItem: (key: string) => Promise<string | null>,
  timeoutMs = 1500,
): Promise<Skin> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), timeoutMs);
  });
  try {
    return parseSkin(await Promise.race([getItem(SKIN_KEY), timeout]));
  } catch {
    return DEFAULT_SKIN;
  } finally {
    clearTimeout(timer);
  }
}

/** Save the skin and confirm it stuck. storage.ts swallows write errors, and
 *  reloading after a lost write would look like the switch did nothing. */
export async function saveSkin(
  skin: Skin,
  store: {
    getItem: (key: string) => Promise<string | null>;
    setItem: (key: string, value: string) => Promise<void>;
  },
): Promise<boolean> {
  try {
    await store.setItem(SKIN_KEY, skin);
    return parseSkin(await store.getItem(SKIN_KEY)) === skin;
  } catch {
    return false;
  }
}
