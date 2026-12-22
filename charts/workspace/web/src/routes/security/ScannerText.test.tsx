import { render } from '@testing-library/preact';
import { describe, expect, it } from 'vitest';
import { ScannerText, hidesText } from './ScannerText';

describe('hidesText', () => {
  it('is false for ordinary Markdown', () => {
    expect(hidesText('A **bold** claim, with `code` and a list:\n\n- one\n- two')).toBe(false);
    expect(hidesText('The total went below zero (quantity < 0).')).toBe(false);
  });

  it('is false when the HTML sits inside a code block or a code span', () => {
    expect(hidesText('The page answered:\n\n```http\nHTTP/1.1 200 OK\n\n<html></html>\n```')).toBe(false);
    expect(hidesText('The payload `<script>alert(1)</script>` came back.')).toBe(false);
    expect(hidesText('~~~\n<b>x</b>\n~~~')).toBe(false);
  });

  it('is true for HTML outside any code, which sanitising would remove', () => {
    expect(hidesText('HTTP/1.1 200 OK\n\n<html><body>hi</body></html>')).toBe(true);
    expect(hidesText('It echoed <script>alert(1)</script> back.')).toBe(true);
    expect(hidesText('```\nfine\n```\n\nthen <img src=x onerror=alert(1)>')).toBe(true);
  });

  it('treats a code block that never closes as code to its end', () => {
    expect(hidesText('```html\n<div>cut off')).toBe(false);
  });
});

describe('ScannerText', () => {
  it('lays Markdown out', () => {
    const { container } = render(<ScannerText text={'Use **parameterised** queries.\n\n- one\n- two'} />);
    expect(container.querySelector('strong')?.textContent).toBe('parameterised');
    expect(container.querySelectorAll('li')).toHaveLength(2);
  });

  it('shows text with bare HTML exactly, and runs none of it', () => {
    const text = 'Body: <img src=x onerror="window.__pwned = 1"> end';
    const { container } = render(<ScannerText text={text} />);
    expect(container.querySelector('pre.scanner-text.is-exact')?.textContent).toBe(text);
    expect(container.querySelector('img')).toBeNull();
  });
});
