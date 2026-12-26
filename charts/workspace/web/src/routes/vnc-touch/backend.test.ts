import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { describe, expect, it } from 'vitest';

// The overlay calls noVNC's private RFB._sendMouse (there is no public
// pointer API). Pin the installed noVNC's shape so a version bump that renames
// or re-signatures it fails here, not silently on a phone. Read as source
// rather than imported: rfb.js pulls in WebCodecs probing with top-level await.
const require = createRequire(import.meta.url);
// The package's `exports` map only exposes core/rfb.js, so resolve that.
const rfbPath = require.resolve('@novnc/novnc');
const rfbSrc = readFileSync(rfbPath, 'utf8');
const pkgPath = rfbPath.replace(/core[\\/]rfb\.js$/, 'package.json');
const pkg = JSON.parse(readFileSync(pkgPath, 'utf8')) as { version: string; license: string };

describe('noVNC RFB contract the touch viewer relies on', () => {
  it('is the pinned, MPL-2.0 release', () => {
    expect(pkg.version).toBe('1.7.0');
    expect(pkg.license).toBe('MPL-2.0');
  });

  it('has _sendMouse(x, y, mask) taking canvas-relative coordinates', () => {
    expect(rfbSrc).toMatch(/\n {4}_sendMouse\(x, y, mask\) \{/);
    // It maps through the display's scaling, i.e. x/y are scaled CSS px.
    expect(rfbSrc).toMatch(/this\._display\.absX\(x\)/);
  });

  it('has the public calls the session uses', () => {
    for (const sig of ['sendKey(keysym, code, down)', 'clipboardPasteFrom(text)', 'disconnect()']) {
      expect(rfbSrc).toContain(`\n    ${sig} {`);
    }
    for (const prop of ['scaleViewport', 'clipViewport', 'resizeSession', 'showDotCursor', 'background']) {
      expect(rfbSrc).toContain(`set ${prop}(`);
    }
    // A plain field, read when the canvas is clicked.
    expect(rfbSrc).toContain('this.focusOnClick = true;');
    expect(rfbSrc).toContain('this._canvas = document.createElement(\'canvas\')');
  });
});
