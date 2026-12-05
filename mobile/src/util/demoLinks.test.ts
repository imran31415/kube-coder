import { describe, expect, it } from 'vitest';
import { demoLinkKind } from './demoLinks';
import { demoAppHtml } from '../mock/demoApp';

describe('demoLinkKind', () => {
  it('opens everything as before outside demo mode', () => {
    expect(demoLinkKind('https://demo.kube-coder.invalid/oauth/', false)).toBe('open');
    expect(demoLinkKind('https://github.com/x', false)).toBe('open');
    expect(demoLinkKind('not a url', false)).toBe('open');
  });

  it("explains links into the demo's placeholder workspace", () => {
    expect(demoLinkKind('https://demo.kube-coder.invalid/oauth/api/app-proxy/3000/', true)).toBe('workspace');
    expect(demoLinkKind('https://controller.kube-coder.invalid/', true)).toBe('workspace');
  });

  it('asks before leaving for any other sample-data link', () => {
    expect(demoLinkKind('https://acme.atlassian.net/browse/SUP-812', true)).toBe('ask');
    expect(demoLinkKind('https://wa.me/15555550100?text=1', true)).toBe('ask');
    expect(demoLinkKind('garbage', true)).toBe('ask');
  });
});

describe('demoAppHtml', () => {
  it('renders a working storefront for port 3000, and a service page otherwise', () => {
    expect(demoAppHtml(3000, 'storefront')).toMatch(/Add to cart/);
    expect(demoAppHtml(8080, '')).toMatch(/200 OK/);
    expect(demoAppHtml(8080, '')).toMatch(/Port 8080/);
  });

  it('is self-contained (loads nothing) and escapes the app name', () => {
    const html = demoAppHtml(5173, '<img src=x onerror=alert(1)>');
    expect(html).not.toMatch(/<img/);
    expect(html).not.toMatch(/\b(src|href)=["']?https?:/);
    expect(html).toMatch(/Demo preview/);
  });
});
