import { describe, expect, it } from 'vitest';
import {
  baseName,
  codeSpanPath,
  filesLocation,
  filesPathFromSearch,
  isHiddenPath,
  matchWorkspacePathAt,
  parentDir,
  toWorkspaceRel,
} from './workspacePaths';

describe('toWorkspaceRel (#940)', () => {
  it.each([
    ['/home/dev/.credentials/x.json', '.credentials/x.json'],
    ['/home/dev/projects/app/', 'projects/app'],
    ['/home/dev', ''],
    ['/home/dev/', ''],
    ['projects/app', 'projects/app'],
    ['  /home/dev//a/./b  ', 'a/b'],
    ['', ''],
  ])('%j → %j', (input, rel) => {
    expect(toWorkspaceRel(input)).toBe(rel);
  });

  it.each([
    '/etc/passwd',
    '/home/devops/x',
    '/tmp',
    '~/x',
    '~',
    '/home/dev/../etc',
    'a/../../b',
    'bad\u0000name',
  ])('refuses %j', (input) => {
    expect(toWorkspaceRel(input)).toBeNull();
  });
});

describe('filesLocation ↔ filesPathFromSearch', () => {
  it('opens home without a query', () => {
    expect(filesLocation('')).toBe('/files');
    expect(filesPathFromSearch('')).toBe('');
  });

  it('keeps slashes readable in the link', () => {
    expect(filesLocation('.credentials/x.json')).toBe('/files?path=.credentials/x.json');
  });

  it.each(['.credentials/dubsado-session.json', 'My Docs/a&b=c+d.txt', 'ünï/çødé', 'a?b#c'])(
    'round-trips %j',
    (rel) => {
      const url = filesLocation(rel);
      expect(filesPathFromSearch(url.slice(url.indexOf('?')))).toBe(rel);
    },
  );

  it('accepts an absolute path typed into the URL', () => {
    expect(filesPathFromSearch('?path=/home/dev/sub')).toBe('sub');
  });

  it('reports a path outside the workspace as null', () => {
    expect(filesPathFromSearch('?path=/etc')).toBeNull();
    expect(filesPathFromSearch('?path=../x')).toBeNull();
  });
});

describe('small path helpers', () => {
  it('isHiddenPath looks at every segment', () => {
    expect(isHiddenPath('.credentials')).toBe(true);
    expect(isHiddenPath('.worktrees/app/main/src')).toBe(true);
    expect(isHiddenPath('projects/.git')).toBe(true);
    expect(isHiddenPath('projects/app')).toBe(false);
    expect(isHiddenPath('')).toBe(false);
  });

  it('parentDir and baseName split a path', () => {
    expect(parentDir('a/b/c')).toBe('a/b');
    expect(parentDir('a')).toBe('');
    expect(baseName('a/b/c')).toBe('c');
    expect(baseName('a')).toBe('a');
  });
});

describe('codeSpanPath', () => {
  it('links a span that is exactly one workspace path', () => {
    expect(codeSpanPath('/home/dev/.credentials/x.json')).toBe('.credentials/x.json');
    expect(codeSpanPath(' /home/dev ')).toBe('');
  });

  it.each(['ls /home/dev/x', '/home/dev/x --help', '/etc/hosts', '/home/devops', 'npm test', '~/x'])(
    'leaves %j as code',
    (text) => {
      expect(codeSpanPath(text)).toBeNull();
    },
  );
});

describe('matchWorkspacePathAt', () => {
  it('stops before sentence punctuation', () => {
    expect(matchWorkspacePathAt('/home/dev/x.json. Then')).toEqual({ raw: '/home/dev/x.json', rel: 'x.json' });
    expect(matchWorkspacePathAt('/home/dev/a, b')).toEqual({ raw: '/home/dev/a', rel: 'a' });
    expect(matchWorkspacePathAt('/home/dev.')).toEqual({ raw: '/home/dev', rel: '' });
  });

  it('stops at a closing bracket or quote', () => {
    expect(matchWorkspacePathAt('/home/dev/a) and')?.raw).toBe('/home/dev/a');
    expect(matchWorkspacePathAt('/home/dev/a" x')?.raw).toBe('/home/dev/a');
  });

  it('keeps dots inside the path', () => {
    expect(matchWorkspacePathAt('/home/dev/.worktrees/app/v1.2/x')?.rel).toBe('.worktrees/app/v1.2/x');
  });

  it('ignores look-alikes and text that does not start with the path', () => {
    expect(matchWorkspacePathAt('/home/devops/x')).toBeNull();
    expect(matchWorkspacePathAt('see /home/dev/x')).toBeNull();
    expect(matchWorkspacePathAt('/home/dev/../etc')).toBeNull();
  });
});
