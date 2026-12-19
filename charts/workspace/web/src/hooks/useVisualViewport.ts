import { useEffect, useState } from 'preact/hooks';

/** The part of the layout viewport the user can actually see. */
export interface VisibleViewport {
  /** Height of the visible area, px — shrinks when a soft keyboard opens. */
  height: number;
  /**
   * How far the visible area's bottom edge sits above the layout viewport's,
   * px — the on-screen keyboard, on browsers that overlay it (iOS Safari, and
   * Chrome on Android since it stopped resizing the layout viewport). A
   * `position: fixed; bottom: 0` element is offset by this to stay above it.
   */
  bottom: number;
}

function read(): VisibleViewport | null {
  const vv = typeof window !== 'undefined' ? window.visualViewport : null;
  if (!vv) return null;
  return {
    height: vv.height,
    bottom: Math.max(0, window.innerHeight - vv.height - vv.offsetTop),
  };
}

/**
 * Track `window.visualViewport` while `active` (null where the browser has
 * none, or while inactive). `vh` units and `window.innerHeight` do not shrink
 * for the iOS keyboard, so anything sized from them is partly behind it.
 */
export function useVisualViewport(active = true): VisibleViewport | null {
  const [vp, setVp] = useState<VisibleViewport | null>(() => (active ? read() : null));
  useEffect(() => {
    if (!active) return;
    const vv = window.visualViewport;
    if (!vv) return;
    const update = () => setVp(read());
    update();
    vv.addEventListener('resize', update);
    vv.addEventListener('scroll', update);
    return () => {
      vv.removeEventListener('resize', update);
      vv.removeEventListener('scroll', update);
    };
  }, [active]);
  return active ? vp : null;
}
