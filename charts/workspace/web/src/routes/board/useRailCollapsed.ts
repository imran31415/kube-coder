import { useState } from 'preact/hooks';

const RAIL_COLLAPSED_KEY = 'kc.boardRailCollapsed';

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(RAIL_COLLAPSED_KEY) === '1';
  } catch {
    return false;
  }
}

/** Whether the Factory page's left list is folded to icons. Remembered, and
 *  shared by both views so switching does not change the layout. */
export function useRailCollapsed(): [boolean, () => void] {
  const [collapsed, setCollapsed] = useState(readCollapsed);
  function toggle() {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(RAIL_COLLAPSED_KEY, next ? '1' : '0');
      } catch {
        /* private mode: the preference just doesn't persist */
      }
      return next;
    });
  }
  return [collapsed, toggle];
}
