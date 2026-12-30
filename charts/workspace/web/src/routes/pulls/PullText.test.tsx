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
        '<img src="https://camo.githubusercontent.com/a.png" onerror="alert(1)">' +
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
      const text = shown(`<a href="${bad}">a</a><img src="${bad}" alt="pic"><video src="${bad}"></video>`);
      expect(text.querySelectorAll('a')).toHaveLength(1);
      expect(text.querySelectorAll('img, video')).toHaveLength(0);
      expect(text.querySelectorAll('[href], [src]')).toHaveLength(0);
      expect(text.textContent).toBe('apic');
      cleanup();
    }
  });

  it('loads a picture from GitHub only when it is needed, and does not say from where', () => {
    const image = shown(
      '<img src="https://camo.githubusercontent.com/abc/def" width="300" alt="The list">',
    ).querySelector('img');
    expect(image).toHaveAttribute('src', 'https://camo.githubusercontent.com/abc/def');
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

/** Every address the page would load something from. */
function loaded(text: HTMLElement): string[] {
  return [...text.querySelectorAll('[src], [srcset], [poster]')].flatMap((el) =>
    ['src', 'srcset', 'poster'].map((a) => el.getAttribute(a)).filter((v): v is string => v !== null),
  );
}

describe('pictures and videos from a stranger', () => {
  it('loads them over https from GitHub only', () => {
    const ok = [
      'https://camo.githubusercontent.com/0a1b/68747470',
      'https://private-user-images.githubusercontent.com/1/2.png?jwt=x',
      'https://user-images.githubusercontent.com/1/2.png',
      'https://raw.githubusercontent.com/o/r/main/a.png',
      'https://avatars.githubusercontent.com/u/1?v=4',
      'https://github.com/user-attachments/assets/3f2e-11',
    ];
    const text = shown(ok.map((src) => `<img src="${src}">`).join(''));
    expect(loaded(text)).toEqual(ok);
  });

  it('shows a picture from anywhere else as a link to it, never loaded', () => {
    const text = shown('<p><img src="https://evil.test/a.png" alt="The list"></p>');
    expect(text.querySelector('img')).toBeNull();
    expect(loaded(text)).toEqual([]);
    const link = screen.getByRole('link', { name: 'The list' });
    expect(link).toHaveAttribute('href', 'https://evil.test/a.png');
    expect(link).toHaveAttribute('rel', 'noreferrer noopener');
  });

  it('names a picture with no words by its address', () => {
    const text = shown('<img src="https://evil.test/a.png">');
    expect(text.textContent).toBe('https://evil.test/a.png');
    expect(loaded(text)).toEqual([]);
  });

  it('does not put a link inside the link a picture is already in', () => {
    const text = shown('<a href="https://evil.test/page"><img src="https://evil.test/a.png" alt="pic"></a>');
    expect(text.querySelectorAll('a')).toHaveLength(1);
    expect(text.textContent).toBe('pic');
    expect(loaded(text)).toEqual([]);
  });

  it('does not load a picture over plain http, even from GitHub', () => {
    for (const src of ['http://evil.test/a.png', 'http://camo.githubusercontent.com/a.png']) {
      const text = shown(`<img src="${src}" alt="x">`);
      expect(loaded(text)).toEqual([]);
      cleanup();
    }
  });

  it('does not take a look-alike host for GitHub', () => {
    for (const src of [
      'https://githubusercontent.com.evil.test/a.png',
      'https://evilgithubusercontent.com/a.png',
      'https://camo.githubusercontent.com@evil.test/a.png',
      'https://camo.githubusercontent.com:8443/a.png',
      'https://u:p@camo.githubusercontent.com/a.png',
      'https://github.com/o/r/raw/main/a.png',
      'https://github.com.evil.test/user-attachments/a.png',
      'https://evil.test/github.com/user-attachments/a.png',
    ]) {
      const text = shown(`<img src="${src}" alt="x"><video src="${src}"></video>`);
      expect(loaded(text)).toEqual([]);
      cleanup();
    }
  });

  it('loads a video from elsewhere never, and one from GitHub only when asked', () => {
    let text = shown('<video src="https://evil.test/v.mp4" poster="https://evil.test/p.png"></video>');
    expect(text.querySelector('video')).toBeNull();
    expect(loaded(text)).toEqual([]);
    expect(screen.getByRole('link', { name: 'https://evil.test/v.mp4' })).toBeInTheDocument();
    cleanup();
    text = shown('<video src="https://github.com/user-attachments/assets/9b1c" poster="https://evil.test/p.png"></video>');
    const video = text.querySelector('video')!;
    expect(video).toHaveAttribute('src', 'https://github.com/user-attachments/assets/9b1c');
    expect(video).toHaveAttribute('preload', 'none');
    expect(video).toHaveAttribute('referrerpolicy', 'no-referrer');
    expect(video).not.toHaveAttribute('poster');
  });

  it('loads nothing from noscript, srcset, picture or audio', () => {
    const text = shown(
      '<noscript><img src="https://evil.test/n.png"><img src="https://camo.githubusercontent.com/n.png"></noscript>' +
        '<img srcset="https://evil.test/s.png 2x" alt="s">' +
        '<picture><source srcset="https://evil.test/p.png"><img src="https://evil.test/p2.png" alt="p"></picture>' +
        '<audio src="https://evil.test/a.mp3"></audio><object data="https://evil.test/o"></object>' +
        '<embed src="https://evil.test/e"><link rel="stylesheet" href="https://evil.test/c.css">',
    );
    expect(loaded(text)).toEqual([]);
    expect(text.querySelectorAll('img, video, source, audio, object, embed, link')).toHaveLength(0);
    expect(text.textContent).not.toContain('n.png');
  });

  it('sees through an address hidden with entities, spaces or tabs', () => {
    for (const bad of [
      'java&#x73;cript:alert(1)',
      'java&#115;cript:alert(1)',
      ' javascript:alert(1)',
      'java\tscript:alert(1)',
      'java&#9;script:alert(1)',
      '&#x20;javascript:alert(1)',
      'ht&#9;tps://evil.test/a.png',
      ' https://evil.test/a.png',
      'https://camo.githubusercontent.com&#9;.evil.test/a.png',
      'https://camo.githubusercontent.com&#x2e;evil.test/a.png',
    ]) {
      const text = shown(`<a href="${bad}">a</a><img src="${bad}" alt="i"><video src="${bad}"></video>`);
      expect(loaded(text)).toEqual([]);
      // A link that is kept goes to a web page, and never runs anything.
      for (const a of text.querySelectorAll('a[href]')) {
        expect(new URL(a.getAttribute('href')!).protocol).toBe('https:');
      }
      cleanup();
    }
  });
});

describe('a title', () => {
  it('shows code as code and leaves a lone backtick alone', () => {
    const { container } = render(<PullTitle text="Use `a` and `b`, not ` this" />);
    expect(container.textContent).toBe('Use a and b, not ` this');
    expect([...container.querySelectorAll('code')].map((c) => c.textContent)).toEqual(['a', 'b']);
  });
});
