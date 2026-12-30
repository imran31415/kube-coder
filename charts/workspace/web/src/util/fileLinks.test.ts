import { beforeEach, describe, expect, it } from 'vitest';
import { currentPath, currentSearch } from '../store/router';
import { fileLinkHtml, fileRefHtml, handleFileLinkClick } from './fileLinks';

function linkFrom(html: string): HTMLAnchorElement {
  const host = document.createElement('div');
  host.innerHTML = html;
  document.body.appendChild(host);
  return host.querySelector('a') as HTMLAnchorElement;
}

function click(target: Element, init: MouseEventInit = {}): MouseEvent {
  const e = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0, ...init });
  target.dispatchEvent(e);
  return e;
}

beforeEach(() => {
  document.body.innerHTML = '';
  window.history.replaceState({}, '', '/hypervisor');
  currentPath.value = '/hypervisor';
  currentSearch.value = '';
  document.addEventListener('click', handleFileLinkClick);
  return () => document.removeEventListener('click', handleFileLinkClick);
});

describe('fileLinkHtml (#940)', () => {
  it('builds a Files link that keeps the label and the path', () => {
    const a = linkFrom(fileLinkHtml('.credentials/x.json', '/home/dev/.credentials/x.json', true));
    expect(a.getAttribute('href')).toBe('/files?path=.credentials/x.json');
    expect(a.getAttribute('data-kc-file')).toBe('.credentials/x.json');
    expect(a.querySelector('code')?.textContent).toBe('/home/dev/.credentials/x.json');
  });

  it('escapes the label and the path', () => {
    const html = fileLinkHtml('a"b<c', '/home/dev/a"b<c', false);
    expect(html).not.toContain('<c');
    expect(html).toContain('&quot;');
    expect(linkFrom(html).getAttribute('data-kc-file')).toBe('a"b<c');
  });

  it('carries the ingress prefix so a new tab stays signed in', () => {
    window.history.replaceState({}, '', '/oauth/hypervisor');
    const a = linkFrom(fileLinkHtml('sub', '/home/dev/sub', false));
    expect(a.getAttribute('href')).toBe('/oauth/files?path=sub');
  });
});

describe('handleFileLinkClick', () => {
  it('opens Files in-app on a plain click', () => {
    const e = click(linkFrom(fileLinkHtml('.credentials/x.json', 'x', false)));
    expect(e.defaultPrevented).toBe(true);
    expect(currentPath.value).toBe('/files');
    expect(currentSearch.value).toBe('?path=.credentials/x.json');
  });

  it('works when the click lands on the code inside the link', () => {
    const a = linkFrom(fileLinkHtml('sub', '/home/dev/sub', true));
    click(a.querySelector('code') as Element);
    expect(currentPath.value).toBe('/files');
  });

  it.each([{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { button: 1 }])(
    'leaves %o to the browser (new tab or window)',
    (init) => {
      const e = click(linkFrom(fileLinkHtml('sub', 'x', false)), init);
      expect(e.defaultPrevented).toBe(false);
      expect(currentPath.value).toBe('/hypervisor');
    },
  );

  it('ignores a link whose path is not a workspace path', () => {
    const e = click(linkFrom('<a href="/files" data-kc-file="../../etc">x</a>'));
    expect(e.defaultPrevented).toBe(false);
    expect(currentPath.value).toBe('/hypervisor');
  });

  it('ignores ordinary links', () => {
    const e = click(linkFrom('<a href="/docs">x</a>'));
    expect(e.defaultPrevented).toBe(false);
  });

  it('opens a name search in Files for a name the chat never touched', () => {
    const a = linkFrom(fileRefHtml({ kind: 'find', name: 'cover letter.docx' }, 'cover letter.docx', true));
    expect(a.getAttribute('href')).toBe('/files?find=cover%20letter.docx');
    const e = click(a);
    expect(e.defaultPrevented).toBe(true);
    expect(currentPath.value).toBe('/files');
    expect(currentSearch.value).toBe('?find=cover%20letter.docx');
  });

  it('ignores a search link whose name carries a folder', () => {
    const e = click(linkFrom('<a href="/files" data-kc-file-find="../etc/passwd">x</a>'));
    expect(e.defaultPrevented).toBe(false);
    expect(currentPath.value).toBe('/hypervisor');
  });
});
