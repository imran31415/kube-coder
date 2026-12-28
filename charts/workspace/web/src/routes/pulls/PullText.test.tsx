import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/preact';
import { PullText, PullTitle } from './PullText';

afterEach(cleanup);

/** What is on the page for `html`. */
function shown(html: string): HTMLElement {
  return render(<PullText html={html} />).container.firstElementChild as HTMLElement;
}

describe('text from GitHub', () => {
  it('keeps the layout its author gave it', () => {
    const text = shown(
      '<h2>What this does</h2><p>One <strong>small</strong> <code>fix</code>.</p>' +
        '<ol start="3"><li>third</li></ol><div class="highlight"><pre>npm <span>test</span></pre></div>' +
        '<table><thead><tr><th colspan="2">File</th></tr></thead><tbody><tr><td>a.ts</td><td>b.ts</td></tr></tbody></table>',
    );
    expect(screen.getByRole('heading', { name: 'What this does' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'File' })).toHaveAttribute('colspan', '2');
    expect(text.querySelector('p')!.textContent).toBe('One small fix.');
    expect(text.querySelector('ol')).toHaveAttribute('start', '3');
    expect(text.querySelector('pre')!.textContent).toBe('npm test');
    expect(text.querySelectorAll('strong, code, li, td')).toHaveLength(5);
  });

  it('keeps the words inside a tag it does not know', () => {
    const text = shown('<x-table><table><tbody><tr><td>kept</td></tr></tbody></table></x-table>');
    expect(text.querySelector('x-table')).toBeNull();
    expect(text.querySelector('table')).toHaveTextContent('kept');
  });

  it('never runs, loads or restyles anything', () => {
    const text = shown(
      '<p onclick="alert(1)" style="position:fixed" class="btn" id="app" data-x="1" aria-label="z">hi</p>' +
        '<script>alert(1)</script><style>body{display:none}</style>' +
        '<img src="https://example.test/a.png" onerror="alert(1)">' +
        '<svg onload="alert(1)"><a href="https://example.test">x</a></svg><math><mtext>1</mtext></math>' +
        '<iframe>alert</iframe><template>alert</template>' +
        '<form action="/api"><button>Go</button><textarea name="q">words</textarea></form>',
    );
    expect([...text.querySelectorAll('*')].map((el) => el.localName)).toEqual(['p', 'img']);
    expect(text.textContent).toBe('hiGowords');
    const names = [...text.querySelectorAll('*')].flatMap((el) => el.getAttributeNames());
    expect(names.sort()).toEqual(['alt', 'loading', 'referrerpolicy', 'src']);
  });

  it('opens a link in a new tab', () => {
    const link = shown('<a href="https://example.test/a">a</a>').querySelector('a');
    expect(link).toHaveAttribute('href', 'https://example.test/a');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noreferrer noopener');
  });

  it('drops an address that is not a full web address', () => {
    for (const bad of ['javascript:alert(1)', '/api/secret', '//example.test/a', 'data:text/html,x']) {
      const text = shown(`<a href="${bad}">a</a><img src="${bad}"><video src="${bad}"></video>`);
      expect(text.querySelectorAll('a, img, video')).toHaveLength(3);
      expect(text.querySelectorAll('[href], [src]')).toHaveLength(0);
      cleanup();
    }
  });

  it('loads a picture only when it is needed, and does not say from where', () => {
    const image = shown('<img src="https://example.test/a.png" width="300" alt="The list">').querySelector('img');
    expect(image).toHaveAttribute('src', 'https://example.test/a.png');
    expect(image).toHaveAttribute('width', '300');
    expect(image).toHaveAttribute('alt', 'The list');
    expect(image).toHaveAttribute('loading', 'lazy');
    expect(image).toHaveAttribute('referrerpolicy', 'no-referrer');
  });

  it('turns any field into a box nobody can press', () => {
    shown('<ul><li><input type="checkbox" checked> done</li><li><input type="password" value="x"> not</li></ul>');
    const [done, not] = screen.getAllByRole('checkbox');
    expect(done).toBeChecked();
    expect(not).not.toBeChecked();
    expect(done).toBeDisabled();
    expect(not).toBeDisabled();
  });
});

describe('a title', () => {
  it('shows code as code and leaves a lone backtick alone', () => {
    const { container } = render(<PullTitle text="Use `a` and `b`, not ` this" />);
    expect(container.textContent).toBe('Use a and b, not ` this');
    expect([...container.querySelectorAll('code')].map((c) => c.textContent)).toEqual(['a', 'b']);
  });
});
