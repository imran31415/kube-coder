import { describe, it, expect } from 'vitest';
import {
  buildTaskId,
  buildTurns,
  groupActivity,
  renderMarkdown,
  turnCopyText,
  type Block,
  type HvEvent,
  type RenderBlock,
} from './transcript';

function ev(partial: Partial<HvEvent> & Pick<HvEvent, 'role' | 'type'>, seq: number): HvEvent {
  return { seq, ts: seq, ...partial } as HvEvent;
}

describe('buildTurns', () => {
  it('returns nothing for an empty event list', () => {
    expect(buildTurns([])).toEqual([]);
  });

  it('renders show_app_preview as an embed block', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 'p1',
           tool: { name: 'mcp__dashboard__show_app_preview', input: { port: '3000', title: 'Vite', height: 320 } } }, 1),
      ev({ role: 'system', type: 'tool_result', tool_use_id: 'p1', text: 'Embedding…' }, 2),
    ]);
    if (turns[0].role === 'agent') {
      expect(turns[0].blocks).toHaveLength(1); // result swallowed
      const b = turns[0].blocks[0];
      expect(b).toEqual({ kind: 'embed', port: 3000, title: 'Vite', height: 320 });
    }
  });

  it('renders show_media (path/image) and (url/video) as media blocks', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 'm1',
           tool: { name: 'mcp__dashboard__show_media', input: { media_kind: 'image', path: 'shot.png' } } }, 1),
      ev({ role: 'assistant', type: 'tool_call', tool_id: 'm2',
           tool: { name: 'mcp__dashboard__show_media', input: { media_kind: 'video', url: 'https://x/c.mp4' } } }, 2),
    ]);
    if (turns[0].role === 'agent') {
      expect(turns[0].blocks[0]).toEqual({ kind: 'media', mediaKind: 'image', path: 'shot.png', url: undefined, title: undefined, height: undefined });
      expect(turns[0].blocks[1]).toEqual({ kind: 'media', mediaKind: 'video', path: undefined, url: 'https://x/c.mp4', title: undefined, height: undefined });
    }
  });

  it('renders show_file as a file block (and drops it when path is missing)', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 'f1',
           tool: { name: 'mcp__dashboard__show_file', input: { path: 'docs/plan.md', title: 'Plan', height: 500 } } }, 1),
      ev({ role: 'assistant', type: 'tool_call', tool_id: 'f2',
           tool: { name: 'mcp__dashboard__show_file', input: {} } }, 2),
    ]);
    if (turns[0].role === 'agent') {
      // path-less call renders no file block; it degrades to an activity chip.
      const files = turns[0].blocks.filter((b) => b.kind === 'file');
      expect(files).toEqual([{ kind: 'file', path: 'docs/plan.md', title: 'Plan', height: 500 }]);
    }
  });

  it('keeps a render tool error visible instead of swallowing it', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 'm1',
           tool: { name: 'mcp__dashboard__show_media', input: { media_kind: 'image', path: 'x.png' } } }, 1),
      ev({ role: 'system', type: 'tool_result', tool_use_id: 'm1', is_error: true, text: 'file not found' }, 2),
    ]);
    if (turns[0].role === 'agent') {
      const hasError = turns[0].blocks.some((b) => b.kind === 'activity' && b.error);
      expect(hasError).toBe(true);
    }
  });

  it('falls back to an activity chip for an unrenderable render call (missing port)', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 'p1',
           tool: { name: 'mcp__dashboard__show_app_preview', input: {} } }, 1),
    ]);
    if (turns[0].role === 'agent') {
      expect(turns[0].blocks[0].kind).toBe('activity');
    }
  });

  it('groups a user turn then an agent prose turn', () => {
    const turns = buildTurns([
      ev({ role: 'user', type: 'message', text: 'hi' }, 1),
      ev({ role: 'assistant', type: 'message', text: 'Everything looks healthy.' }, 2),
    ]);
    expect(turns).toHaveLength(2);
    expect(turns[0]).toEqual({ role: 'user', text: 'hi' });
    expect(turns[1].role).toBe('agent');
    if (turns[1].role === 'agent') {
      expect(turns[1].blocks[0]).toEqual({ kind: 'prose', text: 'Everything looks healthy.' });
    }
  });

  it('renders a tool call as a friendly activity chip', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 't1',
           tool: { name: 'Bash', input: { command: 'ps -eo pid,pcpu' } } }, 1),
    ]);
    expect(turns).toHaveLength(1);
    if (turns[0].role === 'agent') {
      const b = turns[0].blocks[0];
      expect(b.kind).toBe('activity');
      if (b.kind === 'activity') {
        expect(b.label).toBe('Ran command');
        expect(b.detail).toContain('ps -eo');
      }
    }
  });

  it('folds a tool_result into the preceding tool call and marks it resolved', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 't1',
           tool: { name: 'Bash', input: { command: 'echo hi' } } }, 1),
      ev({ role: 'system', type: 'tool_result', tool_use_id: 't1', text: 'hi' }, 2),
    ]);
    if (turns[0].role === 'agent') {
      expect(turns[0].blocks).toHaveLength(1);
      const b = turns[0].blocks[0];
      if (b.kind === 'activity') {
        expect(b.detail).toContain('hi');
        expect(b.ok).toBe(true); // ✓ outcome distinguishes a resolved run
        expect(b.error).toBeFalsy();
      }
    }
  });

  it('marks an unresolved tool call as neither ok nor error', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 't1',
           tool: { name: 'Bash', input: { command: 'sleep 5' } } }, 1),
    ]);
    if (turns[0].role === 'agent') {
      const b = turns[0].blocks[0];
      if (b.kind === 'activity') {
        expect(b.ok).toBeFalsy();
        expect(b.error).toBeFalsy();
      }
    }
  });

  it('marks an errored tool_result as error, not ok', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 't1',
           tool: { name: 'Read', input: { file_path: '/nope' } } }, 1),
      ev({ role: 'system', type: 'tool_result', tool_use_id: 't1', is_error: true, text: 'not found' }, 2),
    ]);
    if (turns[0].role === 'agent') {
      const b = turns[0].blocks[0];
      if (b.kind === 'activity') {
        expect(b.error).toBe(true);
        expect(b.ok).toBeFalsy();
      }
    }
  });

  it('surfaces an error event as an error activity', () => {
    const turns = buildTurns([
      ev({ role: 'system', type: 'error', text: 'claude exited with code 1' }, 1),
    ]);
    if (turns[0].role === 'agent') {
      const b = turns[0].blocks[0];
      expect(b.kind).toBe('activity');
      if (b.kind === 'activity') {
        expect(b.error).toBe(true);
        expect(b.detail).toMatch(/exited with code 1/);
      }
    }
  });

  it('ignores status events (no chat content)', () => {
    const turns = buildTurns([ev({ role: 'system', type: 'status', status: 'idle' }, 1)]);
    expect(turns).toEqual([]);
  });

  it('renders a choice event as a choice block with options', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'message', text: 'Pick a database:' }, 1),
      ev({ role: 'assistant', type: 'choice', question: 'Which database?', options: ['Postgres', 'MySQL'] }, 2),
    ]);
    expect(turns).toHaveLength(1);
    if (turns[0].role === 'agent') {
      expect(turns[0].blocks[0]).toEqual({ kind: 'prose', text: 'Pick a database:' });
      expect(turns[0].blocks[1]).toEqual({ kind: 'choice', question: 'Which database?', options: ['Postgres', 'MySQL'] });
    }
  });

  it('ignores a choice event with no options', () => {
    const turns = buildTurns([ev({ role: 'assistant', type: 'choice', options: [] }, 1)]);
    expect(turns).toEqual([]);
  });

  it('maps an MCP tool name to its tool part', () => {
    const turns = buildTurns([
      ev({ role: 'assistant', type: 'tool_call', tool_id: 't1',
           tool: { name: 'mcp__dashboard__get_metrics', input: {} } }, 1),
    ]);
    if (turns[0].role === 'agent') {
      const b = turns[0].blocks[0];
      if (b.kind === 'activity') expect(b.label).toBe('get metrics');
    }
  });
});

describe('Build chips (#1159)', () => {
  const call = (id: string, seq: number, name = 'mcp__dashboard__create_task') =>
    ev({ role: 'assistant', type: 'tool_call', tool_id: id,
         tool: { name, input: { prompt: 'Add dark mode', isolate: true } } }, seq);
  const result = (id: string, seq: number, text: string, is_error = false) =>
    ev({ role: 'system', type: 'tool_result', tool_use_id: id, text, is_error }, seq);
  const blocksOf = (events: HvEvent[]) => {
    const t = buildTurns(events);
    if (t[0].role !== 'agent') throw new Error('expected an agent turn');
    return t[0].blocks;
  };

  it('a create_task call with its result is a Build block naming the task', () => {
    const meta = JSON.stringify({ task_id: '1798406661-bac64ae8', status: 'running', prompt: 'x' }, null, 2);
    expect(blocksOf([call('c1', 1), result('c1', 2, meta)])).toEqual([
      { kind: 'build', toolId: 'c1', taskId: '1798406661-bac64ae8' },
    ]);
  });

  it('a call whose result has not arrived yet is a starting Build block while its turn runs', () => {
    expect(buildTurns([call('c1', 1)], { running: true })).toEqual([
      { role: 'agent', blocks: [{ kind: 'build', toolId: 'c1' }] },
    ]);
  });

  it('a call that can no longer get a result falls back to the plain chip', () => {
    const plain = { kind: 'activity', label: 'create task', detail: JSON.stringify({ prompt: 'Add dark mode', isolate: true }, null, 2) };
    // Stopped or restarted mid-call: the last turn, but the thread is idle.
    expect(buildTurns([call('c1', 1)], { running: false })).toEqual([{ role: 'agent', blocks: [plain] }]);
    expect(buildTurns([call('c1', 1)])).toEqual([{ role: 'agent', blocks: [plain] }]);
    // An earlier turn never gets its result, even while a later one runs.
    const turns = buildTurns([call('c1', 1), ev({ role: 'user', type: 'message', text: 'next' }, 2), call('c2', 3)], { running: true });
    expect(turns[0]).toEqual({ role: 'agent', blocks: [plain] });
    expect(turns[2]).toEqual({ role: 'agent', blocks: [{ kind: 'build', toolId: 'c2' }] });
  });

  it('an error result keeps the plain error chip', () => {
    const blocks = blocksOf([call('c1', 1), result('c1', 2, 'dashboard API POST /api/claude/tasks returned HTTP 429: at capacity', true)]);
    expect(blocks).toHaveLength(1);
    const b = blocks[0];
    expect(b.kind).toBe('activity');
    if (b.kind === 'activity') {
      expect(b.label).toBe('create task');
      expect(b.error).toBe(true);
      expect(b.detail).toContain('Add dark mode');
      expect(b.detail).toContain('HTTP 429');
    }
  });

  it('a result that does not parse falls back to the plain chip and never throws', () => {
    for (const text of ['not json at all', '{"task_id": 42}', '[1,2]', '{"task_id":"../etc"}', '', 'null']) {
      const blocks = blocksOf([call('c1', 1), result('c1', 2, text)]);
      expect(blocks).toHaveLength(1);
      expect(blocks[0].kind).toBe('activity');
      if (blocks[0].kind === 'activity') {
        expect(blocks[0].label).toBe('create task');
        expect(blocks[0].ok).toBe(true);
        expect(blocks[0].error).toBeUndefined();
      }
    }
  });

  it('a result the dashboard MCP clipped mid-JSON still names its task', () => {
    const long = JSON.stringify({ task_id: '1798406661-aaaa0001', prompt: 'p'.repeat(9000) }, null, 2);
    const clipped = long.slice(0, 8000) + `\n… (truncated, ${long.length} chars total)`;
    expect(buildTaskId(clipped)).toBe('1798406661-aaaa0001');
    expect(blocksOf([call('c1', 1), result('c1', 2, clipped)])[0])
      .toEqual({ kind: 'build', toolId: 'c1', taskId: '1798406661-aaaa0001' });
  });

  it('rejects a task id that is not a plain name, so /tasks/.. can never be built (#1159)', () => {
    for (const id of ['.', '..', '-rf', '_x', '.hidden']) {
      expect(buildTaskId(JSON.stringify({ task_id: id }))).toBeNull();
      // The clipped-result path too.
      expect(buildTaskId(`{\n  "task_id": "${id}",\n  "prompt": "x`)).toBeNull();
    }
    expect(buildTaskId('{"task_id":"1798406661-bac64ae8"}')).toBe('1798406661-bac64ae8');
    expect(buildTaskId('{"task_id":"a.b-c_d"}')).toBe('a.b-c_d');
  });

  it('a spawn_agent call is a Build block too', () => {
    const text = JSON.stringify({ task_id: '1798406700-0badcafe', status: 'running', assistant: 'claude' });
    expect(blocksOf([call('s1', 1, 'mcp__agent-orchestrator__spawn_agent'), result('s1', 2, text)]))
      .toEqual([{ kind: 'build', toolId: 's1', taskId: '1798406700-0badcafe' }]);
  });

  it('pairs results by tool_use_id across several Builds and other tools', () => {
    const blocks = blocksOf([
      call('c1', 1),
      call('c2', 2),
      ev({ role: 'assistant', type: 'tool_call', tool_id: 'b1', tool: { name: 'Bash', input: { command: 'ls' } } }, 3),
      result('c2', 4, '{"task_id":"t-2"}'),
      result('b1', 5, 'README.md'),
      result('c1', 6, '{"task_id":"t-1"}'),
    ]);
    expect(blocks[0]).toEqual({ kind: 'build', toolId: 'c1', taskId: 't-1' });
    expect(blocks[1]).toEqual({ kind: 'build', toolId: 'c2', taskId: 't-2' });
    expect(blocks[2]).toMatchObject({ kind: 'activity', label: 'Ran command', ok: true });
    expect((blocks[2] as { detail: string }).detail).toContain('README.md');
  });

  it('a call with no tool_id cannot be paired, so it stays a plain chip', () => {
    const blocks = blocksOf([
      ev({ role: 'assistant', type: 'tool_call', tool: { name: 'mcp__dashboard__create_task', input: { prompt: 'x' } } }, 1),
    ]);
    expect(blocks[0]).toMatchObject({ kind: 'activity', label: 'create task' });
  });

  it('a Build block breaks an activity run and is not prose to copy', () => {
    const bash = (n: number) => ev({ role: 'assistant', type: 'tool_call', tool_id: `b${n}`,
      tool: { name: 'Bash', input: { command: 'ls' } } }, n);
    const blocks = blocksOf([bash(1), bash(2), bash(3), call('c1', 4), result('c1', 5, '{"task_id":"t-1"}')]);
    expect(groupActivity(blocks).map((b) => b.kind)).toEqual(['activity_group', 'build']);
    expect(turnCopyText(blocks)).toBe('');
  });
});

describe('renderMarkdown code copy (issue #351)', () => {
  it('wraps a fenced code block with a Copy button that survives sanitizing', () => {
    // Leading paragraph: happy-dom + DOMPurify unwraps the FIRST element of a
    // sanitized fragment (test-env quirk only — browsers keep it), so don't
    // let the codewrap be first.
    const html = renderMarkdown('Run this:\n\n```bash\nls -la\n```');
    expect(html).toContain('class="hv-codewrap"');
    expect(html).toContain('class="hv-code-copy"');
    expect(html).toContain('<pre><code class="language-bash">ls -la');
  });

  it('escapes code content and strips a hostile language tag', () => {
    const html = renderMarkdown('x\n\n```<img src=x onerror=alert(1)>\n<script>alert(1)</script>\n```');
    expect(html).not.toContain('<script>');
    expect(html).not.toContain('<img');
    expect(html).toContain('&lt;script&gt;');
  });

  it('leaves inline code without a copy button', () => {
    const html = renderMarkdown('run `ls -la` now');
    expect(html).toContain('<code>ls -la</code>');
    expect(html).not.toContain('hv-code-copy');
  });
});

describe('renderMarkdown workspace-path links (#940)', () => {
  // A leading word keeps the link off the fragment's first element (see the
  // happy-dom + DOMPurify note above).
  function links(md: string): HTMLAnchorElement[] {
    const host = document.createElement('div');
    host.innerHTML = renderMarkdown(md);
    return Array.from(host.querySelectorAll('a'));
  }

  it('turns a code-span path into a Files link that survives sanitizing', () => {
    const [a] = links('Create `/home/dev/.credentials/dubsado-session.json` first.');
    expect(a.getAttribute('href')).toBe('/files?path=.credentials/dubsado-session.json');
    expect(a.getAttribute('data-kc-file')).toBe('.credentials/dubsado-session.json');
    expect(a.querySelector('code')?.textContent).toBe('/home/dev/.credentials/dubsado-session.json');
  });

  it('leaves a command in a code span as plain code', () => {
    expect(links('Run `ls /home/dev/projects` now')).toHaveLength(0);
    expect(renderMarkdown('Run `ls /home/dev/projects` now')).toContain('<code>ls /home/dev/projects</code>');
  });

  it('links a plain-text path without the sentence punctuation', () => {
    const [a] = links('The worktree is at /home/dev/.worktrees/app/main.');
    expect(a.textContent).toBe('/home/dev/.worktrees/app/main');
    expect(a.getAttribute('data-kc-file')).toBe('.worktrees/app/main');
  });

  it('never nests a link inside a markdown link', () => {
    const found = links('See [the file /home/dev/x](https://example.com/doc) here');
    expect(found).toHaveLength(1);
    expect(found[0].getAttribute('href')).toBe('https://example.com/doc');
  });

  it('does not hijack a URL that contains the path', () => {
    const found = links('Open https://example.com/home/dev/x today');
    expect(found).toHaveLength(1);
    expect(found[0].getAttribute('href')).toBe('https://example.com/home/dev/x');
  });

  it('ignores the path when it is the tail of a longer word', () => {
    expect(links('mount it at srv/home/dev/x please')).toHaveLength(0);
    expect(links('Look in /home/devops/x')).toHaveLength(0);
  });

  it('leaves fenced code alone, Copy button included', () => {
    const html = renderMarkdown('Do this:\n\n```\ncat /home/dev/x.json\n```');
    expect(html).toContain('class="hv-code-copy"');
    expect(html).not.toContain('data-kc-file');
  });
});

describe('renderMarkdown chat file links (bare names, relative, ~/, markdown links)', () => {
  const chat = { workdir: '/home/dev/proj', known: ['jobs/NOTE-v1-before-small-rooms.md', 'jobs/resume.pdf'] };
  function links(md: string, ctx: typeof chat | null = chat): HTMLAnchorElement[] {
    const host = document.createElement('div');
    host.innerHTML = renderMarkdown(md, ctx);
    return Array.from(host.querySelectorAll('a'));
  }

  it('still links an absolute path', () => {
    const [a] = links('Saved `/home/dev/jobs/NOTE-v1.md` for you.');
    expect(a.getAttribute('data-kc-file')).toBe('jobs/NOTE-v1.md');
    expect(a.getAttribute('href')).toBe('/files?path=jobs/NOTE-v1.md');
  });

  it('links a bare name in a code span to the file the chat touched', () => {
    const [a] = links('Updated `NOTE-v1-before-small-rooms.md` as asked.');
    expect(a.getAttribute('data-kc-file')).toBe('jobs/NOTE-v1-before-small-rooms.md');
    expect(a.querySelector('code')?.textContent).toBe('NOTE-v1-before-small-rooms.md');
  });

  it('links a bare name in prose to the file the chat touched', () => {
    const [a] = links('I updated NOTE-v1-before-small-rooms.md, take a look.');
    expect(a.textContent).toBe('NOTE-v1-before-small-rooms.md');
    expect(a.getAttribute('data-kc-file')).toBe('jobs/NOTE-v1-before-small-rooms.md');
  });

  it('turns a name the chat never touched into a search', () => {
    const [a] = links('Open `cover-letter.docx` when ready.');
    expect(a.getAttribute('data-kc-file')).toBeNull();
    expect(a.getAttribute('data-kc-file-find')).toBe('cover-letter.docx');
    expect(a.getAttribute('href')).toBe('/files?find=cover-letter.docx');
    expect(a.getAttribute('title')).toBe('Find in Files');
  });

  it('resolves a relative path against the chat folder', () => {
    const [a] = links('Wrote `notes/today.md` just now.');
    expect(a.getAttribute('data-kc-file')).toBe('proj/notes/today.md');
  });

  it('reads ~/ as /home/dev, in code and in prose', () => {
    expect(links('Look in `~/jobs/x.md` now')[0].getAttribute('data-kc-file')).toBe('jobs/x.md');
    expect(links('Look in ~/jobs/x.md now')[0].getAttribute('data-kc-file')).toBe('jobs/x.md');
  });

  it('makes a markdown link to a workspace file open Files', () => {
    const [a] = links('Here is [your resume](resume.pdf) and more.');
    expect(a.getAttribute('data-kc-file')).toBe('jobs/resume.pdf');
    expect(a.textContent).toBe('your resume');
    const [b] = links('See [the note](/home/dev/x.md) here.');
    expect(b.getAttribute('href')).toBe('/files?path=x.md');
  });

  it('leaves an external link untouched', () => {
    const [a] = links('Read [the docs](https://example.com/guide.md) first.');
    expect(a.getAttribute('href')).toBe('https://example.com/guide.md');
    expect(a.hasAttribute('data-kc-file')).toBe(false);
    expect(a.hasAttribute('data-kc-file-find')).toBe(false);
  });

  it('leaves a link to a bare domain (no scheme) alone', () => {
    for (const href of ['www.example.com', 'example.com', 'www.example.com/docs', 'docs.example.org/guide.md']) {
      const [a] = links(`Visit [the site](${href}) now.`);
      expect(a.getAttribute('href'), href).toBe(href);
      expect(a.hasAttribute('data-kc-file'), href).toBe(false);
      expect(a.hasAttribute('data-kc-file-find'), href).toBe(false);
    }
    // A file name with a known extension still opens Files.
    expect(links('Open [notes](notes.txt).')[0].getAttribute('data-kc-file-find')).toBe('notes.txt');
  });

  it('does not link a name inside a link, a URL or a longer word', () => {
    expect(links('See [NOTE-v1-before-small-rooms.md](https://example.com) ok')).toHaveLength(1);
    expect(links('Fetch https://example.com/jobs/resume.pdf now')[0].getAttribute('href'))
      .toBe('https://example.com/jobs/resume.pdf');
    expect(links('x/resume.pdf is not relative to anything known here', null)).toHaveLength(0);
  });

  it('leaves ordinary words and commands alone', () => {
    expect(links('Built with Node.js and Next.js, run `npm test`.')).toHaveLength(0);
  });

  it('escapes agent-supplied names in link text and attributes', () => {
    const tricky = chat.known.concat([`jobs/a"b.md`, 'jobs/<b>x</b>.md']);
    const ctx = { ...chat, known: tricky };
    const host = document.createElement('div');
    host.innerHTML = renderMarkdown(
      [
        'See [one](%22onmouseover=%22alert(1)%22.md) and [two](%3Cimg%20src=x%20onerror=alert(1)%3E.md),',
        '[three](a&b%3Cs%3E.pdf), [four](javascript:alert(1)) and [five](JAVASCRIPT:alert(1).md),',
        'then `a"b.md`, `<b>x</b>.md`, javascript:alert(1).md and ~/"x<y>&z.md.',
      ].join(' '),
      ctx,
    );
    for (const el of Array.from(host.querySelectorAll('*'))) {
      for (const attr of Array.from(el.attributes)) {
        expect(attr.name.startsWith('on'), `${el.tagName} ${attr.name}`).toBe(false);
      }
    }
    expect(host.querySelector('img, script, b, s')).toBeNull();
    // Every file link goes to Files; a `javascript:` target never becomes one
    // (it keeps marked's default link, which DOMPurify strips in a browser:
    // happy-dom's DOMPurify does not, so that part is not asserted here).
    const fileLinks = Array.from(host.querySelectorAll('a.kc-file-link'));
    for (const a of fileLinks) expect(a.getAttribute('href')).toMatch(/^\/files(\?|$)/);
    for (const a of Array.from(host.querySelectorAll('a'))) {
      if (/javascript:/i.test(a.getAttribute('href') ?? '')) expect(a.classList.contains('kc-file-link')).toBe(false);
    }
    // The names round-trip as text: escaped, not dropped.
    const finds = fileLinks.map((a) => a.getAttribute('data-kc-file-find')).filter(Boolean);
    expect(finds).toEqual(['"onmouseover="alert(1)".md', '<img src=x onerror=alert(1)>.md', 'a&b<s>.pdf']);
    expect(host.textContent).toContain('<b>x</b>.md');
  });

  it('keeps Feed and scan reports (no chat context) to absolute paths only', () => {
    expect(links('Updated `NOTE-v1-before-small-rooms.md` and [r](resume.pdf).', null)
      .filter((a) => a.hasAttribute('data-kc-file') || a.hasAttribute('data-kc-file-find'))).toHaveLength(0);
  });
});

describe('turnCopyText', () => {
  it('joins prose blocks and skips activity/embed blocks', () => {
    const blocks: Block[] = [
      { kind: 'prose', text: 'First paragraph.' },
      { kind: 'activity', label: 'Ran command', detail: 'ls' },
      { kind: 'embed', port: 3000 },
      { kind: 'prose', text: 'Second paragraph.' },
    ];
    expect(turnCopyText(blocks)).toBe('First paragraph.\n\nSecond paragraph.');
  });

  it('returns an empty string for a turn with no prose', () => {
    expect(turnCopyText([{ kind: 'activity', label: 'Ran command', detail: 'ls' }])).toBe('');
  });
});

describe('groupActivity (#546)', () => {
  const act = (label: string, detail = '', error?: boolean): Block => ({
    kind: 'activity',
    label,
    detail,
    ...(error ? { error: true } : {}),
  });

  it('is a no-op for an empty list and for turns with no activity', () => {
    expect(groupActivity([])).toEqual([]);
    const prose: Block[] = [{ kind: 'prose', text: 'hi' }, { kind: 'embed', port: 3000 }];
    expect(groupActivity(prose)).toEqual(prose);
  });

  it('leaves a run shorter than GROUP_MIN untouched', () => {
    const blocks: Block[] = [act('Ran command', 'ls'), act('Ran command', 'pwd')];
    expect(groupActivity(blocks)).toEqual(blocks);
  });

  it('folds a run of GROUP_MIN+ into one group, preserving order', () => {
    const blocks: Block[] = [act('Ran command', 'a'), act('Ran command', 'b'), act('Ran command', 'c')];
    const out = groupActivity(blocks);
    expect(out).toHaveLength(1);
    const g = out[0] as Extract<RenderBlock, { kind: 'activity_group' }>;
    expect(g.kind).toBe('activity_group');
    expect(g.label).toBe('Ran 3 commands');
    expect(g.errors).toBe(0);
    expect(g.items.map((b) => b.detail)).toEqual(['a', 'b', 'c']);
  });

  it('breaks the run on prose and keeps narrative order', () => {
    const blocks: Block[] = [
      act('Ran command', 'a'),
      act('Ran command', 'b'),
      act('Ran command', 'c'),
      { kind: 'prose', text: 'now the answer' },
      act('Read file', 'x'),
      act('Read file', 'y'),
      act('Read file', 'z'),
      act('Read file', 'w'),
    ];
    const out = groupActivity(blocks);
    expect(out.map((b) => b.kind)).toEqual(['activity_group', 'prose', 'activity_group']);
    expect((out[0] as { label: string }).label).toBe('Ran 3 commands');
    expect((out[2] as { label: string }).label).toBe('Read 4 files');
  });

  it('pluralises known labels and falls back to ×N for unknown (MCP) ones', () => {
    const label = (l: string, n: number) =>
      (groupActivity(Array.from({ length: n }, () => act(l)))[0] as { label: string }).label;
    expect(label('Wrote file', 3)).toBe('Wrote 3 files');
    expect(label('Edited file', 5)).toBe('Edited 5 files');
    expect(label('Searched', 4)).toBe('Searched 4 times');
    expect(label('Ran a task', 3)).toBe('Ran 3 tasks');
    expect(label('Fetched a page', 3)).toBe('Fetched 3 pages');
    expect(label('show app preview', 4)).toBe('show app preview ×4');
  });

  it('summarises a mixed run as "Ran N tools"', () => {
    const blocks: Block[] = [act('Ran command'), act('Read file'), act('Edited file')];
    expect((groupActivity(blocks)[0] as { label: string }).label).toBe('Ran 3 tools');
  });

  it('counts failures and never hides them', () => {
    const blocks: Block[] = [act('Ran command', 'a'), act('Ran command', 'b', true), act('Ran command', 'c')];
    const g = groupActivity(blocks)[0] as Extract<RenderBlock, { kind: 'activity_group' }>;
    expect(g.errors).toBe(1);
    expect(g.label).toBe('Ran 3 commands · 1 failed');
  });
});

describe('renderMarkdown tables', () => {
  it('wraps a GFM table in the .hv-tablewrap scroller', () => {
    const html = renderMarkdown(
      'Top orgs:\n\n| # | Org | Receipts |\n|---|---|---|\n| 1 | State Street Ballet | $263K |',
    );
    expect(html).toContain('<div class="hv-tablewrap"><table>');
    expect(html).toMatch(/<\/table>\s*<\/div>/);
    expect(html).toContain('<td>$263K</td>');
    expect(html).toContain('<th>Receipts</th>');
  });

  it('keeps cell markdown (code, bold) rendering inside the wrapper', () => {
    const html = renderMarkdown('x\n\n| a | b |\n|---|---|\n| **bold** | `code` |');
    expect(html).toContain('<strong>bold</strong>');
    expect(html).toContain('<code>code</code>');
  });
});
