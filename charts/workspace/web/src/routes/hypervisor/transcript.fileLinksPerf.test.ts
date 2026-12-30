import { describe, expect, it } from 'vitest';
import { renderMarkdown } from './transcript';

/**
 * Chat file links must stay linear in the message length (#1172 review). The
 * markdown lexer asks the prose hint for a start once per text chunk, over all
 * the text left, and an underscore ends a chunk: a backtracking regex there
 * made one reply of 2,000 underscores take seconds, and the chat re-renders
 * every visible turn on each streamed event.
 *
 * Measured through the full renderMarkdown path. marked's own cost on some of
 * these inputs is not linear (it is there without a chat context too), so a
 * render with the chat context is held to the same render without it: the
 * file-link work may add at most half again plus 50 ms (best of three each,
 * so a GC pause on a shared CI runner doesn't decide it). Before the fix the
 * 5,000-underscore case alone took minutes.
 */
const chat = { workdir: '/home/dev/proj', known: ['jobs/NOTE.md'] };

function fastest(text: string, ctx: typeof chat | null): number {
  let best = Infinity;
  for (let i = 0; i < 3; i++) {
    const t0 = performance.now();
    renderMarkdown(text, ctx);
    best = Math.min(best, performance.now() - t0);
  }
  return best;
}

const CASES: [string, string][] = [
  ['5,000 underscores', `Sign: ${'_'.repeat(5000)}`],
  ['a_a_… at 10k characters', 'a_'.repeat(5000)],
  ['10k dots', `Sign: ${'.'.repeat(10000)}`],
  ['10k dots then a letter', `Sign: ${'.'.repeat(10000)}a`],
  ['a long path-like word', `See ${'d.r/'.repeat(2500)}x.md`],
  ['a long path of folders', `See ${'dir/'.repeat(2500)}x`],
];

describe('renderMarkdown chat file links stay linear', () => {
  renderMarkdown('warm up NOTE.md', chat);
  for (const [label, text] of CASES) {
    it(`renders ${label} with file links as fast as without`, () => {
      const without = fastest(text, null);
      const withLinks = fastest(text, chat);
      expect(withLinks).toBeLessThan(without * 1.5 + 50);
    }, 30_000);
  }

  it('still links names around a pathological run', () => {
    const host = document.createElement('div');
    host.innerHTML = renderMarkdown(`See NOTE.md then ${'_'.repeat(3000)} and ${'d.r/'.repeat(300)}x.md, also ~/jobs/x.md.`, chat);
    const files = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('data-kc-file'));
    expect(files).toEqual(['jobs/NOTE.md', 'jobs/x.md']);
  });
});
