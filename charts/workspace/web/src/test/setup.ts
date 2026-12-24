import '@testing-library/jest-dom/vitest';
import { afterEach } from 'vitest';
import { cleanup } from '@testing-library/preact';

afterEach(() => {
  cleanup();
});

// store/ui.ts adds the default skin's web-font <link rel="stylesheet"> when it
// is imported (#1119). happy-dom cannot load external CSS and logs an error
// for every one it sees, so stand a placeholder in for it: ui.ts finds the
// id and adds nothing. ui.test.ts covers the real insertion.
const fontPlaceholder = document.createElement('link');
fontPlaceholder.id = 'kc-web-font';
document.head.appendChild(fontPlaceholder);
