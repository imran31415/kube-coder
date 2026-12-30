import { describe, expect, it } from 'vitest';
import type { HvEvent } from '../routes/hypervisor/transcript';
import {
  chatFileContext,
  collectChatPaths,
  documentFileContext,
  matchProseRefAt,
  ProseRefHinter,
  proseRefStart,
  resolveFileRef,
  resolveLinkHref,
  type FileLinkContext,
} from './fileRefs';

let seq = 0;
function call(name: string, input: unknown): HvEvent {
  seq += 1;
  return { seq, ts: seq, role: 'assistant', type: 'tool_call', tool_id: `t${seq}`, tool: { name, input } };
}
function result(text: string): HvEvent {
  seq += 1;
  return { seq, ts: seq, role: 'system', type: 'tool_result', tool_use_id: `t${seq - 1}`, text };
}

const ctx = (known: string[] = [], workdir = '/home/dev'): FileLinkContext => ({ workdir, known });

describe('collectChatPaths', () => {
  it('collects Read/Write/Edit paths, show_file/show_media paths and Bash paths', () => {
    const evts = [
      call('Read', { file_path: '/home/dev/jobs/NOTE-v1-before-small-rooms.md' }),
      call('Write', { file_path: 'out/report.md' }),
      call('Edit', { file_path: '/home/dev/kube-coder/README.md', old_string: 'a', new_string: 'b' }),
      call('mcp__dashboard__show_file', { path: 'docs/plan.md' }),
      call('mcp__dashboard__show_media', { media_kind: 'image', path: 'shots/a.png' }),
      call('Bash', { command: 'cp ~/jobs/resume.pdf /home/dev/out/ && wc -l notes.txt' }),
    ];
    expect(collectChatPaths(evts, '/home/dev/proj')).toEqual([
      'jobs/NOTE-v1-before-small-rooms.md',
      'proj/out/report.md',
      'kube-coder/README.md',
      'docs/plan.md',
      'shots/a.png',
      'jobs/resume.pdf',
      'out',
      'proj/notes.txt',
    ]);
  });

  it('resolves a command after a leading cd against that folder', () => {
    const evts = [call('Bash', { command: 'cd /home/dev/jobs && cat NOTE.md' })];
    expect(collectChatPaths(evts, '/home/dev')).toContain('jobs/NOTE.md');
    expect(collectChatPaths(evts, '/home/dev')).not.toContain('NOTE.md');
  });

  it('reads workspace paths out of tool results and messages', () => {
    const evts = [
      call('Glob', { pattern: '**/*.docx' }),
      result('/home/dev/jobs/cover-letter.docx\n/home/dev/jobs/resume.docx'),
      { seq: 99, ts: 99, role: 'user', type: 'message', text: 'see /home/dev/uploads/x/photo.png' } as HvEvent,
    ];
    expect(collectChatPaths(evts, '/home/dev')).toEqual([
      'jobs/cover-letter.docx',
      'jobs/resume.docx',
      'uploads/x/photo.png',
    ]);
  });

  it('keeps each path once, at its latest mention, and ignores paths outside /home/dev', () => {
    const evts = [
      call('Read', { file_path: '/home/dev/a.md' }),
      call('Read', { file_path: '/etc/passwd' }),
      call('Read', { file_path: '/home/dev/b.md' }),
      call('Read', { file_path: '/home/dev/a.md' }),
    ];
    expect(collectChatPaths(evts, '/home/dev')).toEqual(['b.md', 'a.md']);
  });

  it('falls back to /home/dev when the chat has no usable workdir', () => {
    const c = chatFileContext([call('Write', { file_path: 'x.md' })], undefined);
    expect(c).toEqual({ workdir: '/home/dev', known: ['x.md'] });
  });
});

describe('resolveFileRef', () => {
  it('keeps absolute /home/dev paths working with or without a chat context', () => {
    expect(resolveFileRef('/home/dev/jobs/NOTE-v1.md', null, 'code')).toEqual({ kind: 'path', rel: 'jobs/NOTE-v1.md' });
    expect(resolveFileRef('/home/dev/jobs/NOTE-v1.md', ctx(), 'code')).toEqual({ kind: 'path', rel: 'jobs/NOTE-v1.md' });
    expect(resolveFileRef('/home/dev/x.py:12', null, 'code')).toEqual({ kind: 'path', rel: 'x.py' });
    expect(resolveFileRef('/etc/hosts', ctx(), 'code')).toBeNull();
    expect(resolveFileRef('/home/devops/x', ctx(), 'code')).toBeNull();
  });

  it('links nothing else without a context (Feed, scan reports stay as before)', () => {
    expect(resolveFileRef('NOTE.md', null, 'code')).toBeNull();
    expect(resolveFileRef('~/x.md', null, 'code')).toBeNull();
    expect(resolveFileRef('jobs/x.md', null, 'code')).toBeNull();
  });

  it('resolves a bare name from the chat steps, latest mention first', () => {
    const c = ctx(['old/NOTE.md', 'jobs/NOTE-v1-before-small-rooms.md', 'new/NOTE.md']);
    expect(resolveFileRef('NOTE-v1-before-small-rooms.md', c, 'code')).toEqual({
      kind: 'path',
      rel: 'jobs/NOTE-v1-before-small-rooms.md',
    });
    expect(resolveFileRef('NOTE.md', c, 'code')).toEqual({ kind: 'path', rel: 'new/NOTE.md' });
    expect(resolveFileRef('NOTE.md:4', c, 'code')).toEqual({ kind: 'path', rel: 'new/NOTE.md' });
  });

  it('searches by name when the chat never touched the file', () => {
    expect(resolveFileRef('NOTE-v1.md', ctx(), 'code')).toEqual({ kind: 'find', name: 'NOTE-v1.md' });
    expect(resolveFileRef('resume.docx', ctx(), 'prose')).toEqual({ kind: 'find', name: 'resume.docx' });
  });

  it('resolves a relative path against a matching step, else the chat folder', () => {
    const c = ctx(['elsewhere/jobs/x.md'], '/home/dev/proj');
    expect(resolveFileRef('jobs/x.md', c, 'code')).toEqual({ kind: 'path', rel: 'elsewhere/jobs/x.md' });
    expect(resolveFileRef('jobs/y.md', c, 'code')).toEqual({ kind: 'path', rel: 'proj/jobs/y.md' });
    expect(resolveFileRef('./jobs/y.md', c, 'code')).toEqual({ kind: 'path', rel: 'proj/jobs/y.md' });
    expect(resolveFileRef('../other/z.md', c, 'code')).toEqual({ kind: 'path', rel: 'other/z.md' });
    expect(resolveFileRef('src/routes/', c, 'code')).toEqual({ kind: 'path', rel: 'proj/src/routes' });
  });

  it('falls back to a name search when a relative path climbs out of /home/dev', () => {
    expect(resolveFileRef('../../x.md', ctx([], '/home/dev'), 'code')).toEqual({ kind: 'find', name: 'x.md' });
  });

  it('reads ~/ as /home/dev in chat', () => {
    expect(resolveFileRef('~/jobs/x.md', ctx(), 'code')).toEqual({ kind: 'path', rel: 'jobs/x.md' });
    expect(resolveFileRef('~/jobs', ctx(), 'prose')).toEqual({ kind: 'path', rel: 'jobs' });
    expect(resolveFileRef('~', ctx(), 'code')).toEqual({ kind: 'path', rel: '' });
    expect(resolveFileRef('~/../etc', ctx(), 'code')).toBeNull();
  });

  it('leaves code spans that are not file names alone', () => {
    const c = ctx();
    for (const t of ['npm test', 'origin/main', 'feat/foo', 'application/json', 'useState', 'v1.2.3', 'example.com', 'www.example.com/a.md']) {
      expect(resolveFileRef(t, c, 'code'), t).toBeNull();
    }
  });

  it('is stricter in prose: code extensions need the chat to know the file', () => {
    const c = ctx(['kube-coder/charts/workspace/server.py', 'notes']);
    expect(resolveFileRef('Node.js', c, 'prose')).toBeNull();
    expect(resolveFileRef('server.py', ctx(), 'prose')).toBeNull();
    expect(resolveFileRef('server.py', c, 'prose')).toEqual({ kind: 'path', rel: 'kube-coder/charts/workspace/server.py' });
    // A folder the chat touched does not turn the word "notes" into a link.
    expect(resolveFileRef('notes', c, 'prose')).toBeNull();
    expect(resolveFileRef('notes', c, 'code')).toEqual({ kind: 'path', rel: 'notes' });
    expect(resolveFileRef('and/or', c, 'prose')).toBeNull();
  });
});

describe('resolveLinkHref', () => {
  it('opens a workspace file named by a markdown link', () => {
    expect(resolveLinkHref('/home/dev/x.md', null)).toEqual({ kind: 'path', rel: 'x.md' });
    expect(resolveLinkHref('file:///home/dev/x.md', null)).toEqual({ kind: 'path', rel: 'x.md' });
    expect(resolveLinkHref('resume.pdf', ctx(['jobs/resume.pdf']))).toEqual({ kind: 'path', rel: 'jobs/resume.pdf' });
    expect(resolveLinkHref('resume.pdf', ctx())).toEqual({ kind: 'find', name: 'resume.pdf' });
    expect(resolveLinkHref('jobs/x.md', ctx([], '/home/dev/proj'))).toEqual({ kind: 'path', rel: 'proj/jobs/x.md' });
    expect(resolveLinkHref('my%20file.md', ctx())).toEqual({ kind: 'find', name: 'my file.md' });
    expect(resolveLinkHref('docs/a.md#intro', ctx())).toEqual({ kind: 'path', rel: 'docs/a.md' });
  });

  it('leaves URLs, anchors and in-app routes alone', () => {
    for (const h of ['https://example.com/x.md', 'http://a/b', 'mailto:a@b.c', '#top', '//cdn/x.js', '/board', '/files?path=x', '?q=1']) {
      expect(resolveLinkHref(h, ctx()), h).toBeNull();
    }
  });

  it('leaves a bare domain without a scheme alone', () => {
    for (const h of ['www.example.com', 'example.com', 'www.example.com/docs', 'docs.example.org/guide.md']) {
      expect(resolveLinkHref(h, ctx()), h).toBeNull();
    }
    // A file of a known type is still a file, and a name the chat touched wins.
    expect(resolveLinkHref('notes.txt', ctx())).toEqual({ kind: 'find', name: 'notes.txt' });
    expect(resolveLinkHref('report', ctx())).toEqual({ kind: 'find', name: 'report' });
  });

  it('links only absolute workspace paths without a chat context', () => {
    expect(resolveLinkHref('resume.pdf', null)).toBeNull();
    expect(resolveLinkHref('~/x.md', null)).toBeNull();
  });
});

describe('prose matching', () => {
  it('matches a name at the start of the text without the sentence punctuation', () => {
    expect(matchProseRefAt('NOTE-v1.md. Next', ctx())).toEqual({ raw: 'NOTE-v1.md', ref: { kind: 'find', name: 'NOTE-v1.md' } });
    expect(matchProseRefAt('jobs/x.md, then', ctx())?.raw).toBe('jobs/x.md');
    expect(matchProseRefAt('**x.md**', ctx())).toBeNull();
  });

  it('points the lexer at the first candidate', () => {
    expect(proseRefStart('open NOTE.md now')).toBe(5);
    expect(proseRefStart('see ~/jobs')).toBe(4);
    expect(proseRefStart('nothing here')).toBe(-1);
  });

  it('hints every shape a prose name can have', () => {
    expect(proseRefStart('see ~ there')).toBe(4);
    expect(proseRefStart('see ../notes/today')).toBe(4);
    expect(proseRefStart('see ./x')).toBe(4);
    expect(proseRefStart('see a~b.md')).toBe(4);
  });

  it('does not treat an underscore as a word boundary', () => {
    expect(proseRefStart('snake_NOTE.md')).toBe(0);
    expect(proseRefStart('x snake_NOTE.md', 'y'.charCodeAt(0))).toBe(2);
    expect(proseRefStart('_NOTE.md', 'a'.charCodeAt(0))).toBe(-1);
  });

  it('looks through a bounded window and says where to ask again', () => {
    const long = `${'_'.repeat(5000)} NOTE.md`;
    expect(proseRefStart(long)).toBe(256);
    expect(proseRefStart('x'.repeat(300))).toBe(256);
    expect(proseRefStart('word '.repeat(10))).toBe(-1);
  });

  it('ignores a word too long to be a file name', () => {
    expect(matchProseRefAt(`${'a'.repeat(300)}.md`, ctx())).toBeNull();
    expect(matchProseRefAt(`${'a'.repeat(200)}.md`, ctx())?.raw).toBe(`${'a'.repeat(200)}.md`);
    expect(matchProseRefAt(`x.md${'.'.repeat(50)}`, ctx())?.raw).toBe('x.md');
  });

  it('knows the character in front when called on the tail of its last text', () => {
    const hinter = new ProseRefHinter();
    const hint = (src: string) => hinter.start(src);
    const text = ' see a.b/a.b/a.b/c.md';
    expect(hint(text)).toBe(5);
    // The lexer's next call starts inside the word: not a start any more.
    expect(hint(text.slice(6))).toBe(-1);
    expect(hinter.ruledOut(text.slice(7))).toBe(true);
    // Unrelated text: position 0 counts as a start again.
    expect(hint('NOTE.md here and x.md')).toBe(0);
    // A tail before a known start keeps that start.
    expect(hint('NOTE.md here and x.md'.slice(2))).toBe(15);
    expect(hint('NOTE.md here and x.md'.slice(17))).toBe(0);
  });

  // The lexer calls the hint once per text chunk on all the text left, and an
  // underscore ends a chunk. Each call has to be cheap whatever is left.
  const PATHOLOGICAL: [string, string][] = [
    ['5,000 underscores', `Sign: ${'_'.repeat(5000)}`],
    ['a_a_… at 10k characters', 'a_'.repeat(5000)],
    ['10k dots', `Sign: ${'.'.repeat(10000)}`],
    ['10k dots then a letter', `Sign: ${'.'.repeat(10000)}a`],
    ['a long path-like word', `See ${'d.r/'.repeat(2500)}x.md`],
  ];
  for (const [label, text] of PATHOLOGICAL) {
    it(`hints every suffix of ${label} in linear time`, () => {
      // Best of three, so one GC pause on a busy runner doesn't decide it.
      let best = Infinity;
      for (let run = 0; run < 3; run++) {
        const hinter = new ProseRefHinter();
        const t0 = performance.now();
        for (let i = 1; i < text.length; i++) {
          hinter.start(text.slice(i));
          hinter.ruledOut(text.slice(i + 1));
        }
        best = Math.min(best, performance.now() - t0);
      }
      expect(best).toBeLessThan(50);
    }, 30_000);
  }
});

describe('documentFileContext', () => {
  it('resolves a shown document’s own links next to it', () => {
    expect(documentFileContext('docs/plan.md')).toEqual({ workdir: '/home/dev/docs', known: [] });
    expect(documentFileContext('/home/dev/docs/plan.md')).toEqual({ workdir: '/home/dev/docs', known: [] });
    expect(documentFileContext('plan.md')).toEqual({ workdir: '/home/dev', known: [] });
  });
});
