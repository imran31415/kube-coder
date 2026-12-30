import { h, type ComponentChildren } from 'preact';
import { useMemo } from 'preact/hooks';
import { safeHref } from '../../api/pulls';

/**
 * Text people wrote on GitHub: a pull request's title, its description and
 * the comments under it.
 *
 * The description and comments arrive as the HTML GitHub made of them, so
 * headings, tables, links and pictures look the way their author meant. The
 * author may be a stranger, so that HTML is only ever read, never put on the
 * page: the page is built from new elements, and only the tags and
 * attributes named in this file exist. No script, style, class or id can get
 * through, so the text cannot act for the user or dress up as KubeCoder.
 *
 * A picture or video is fetched the moment the page shows it, so where it
 * comes from matters as much as what it is: a server of the author's choosing
 * would learn the user's address and when they read the pull request. Only
 * GitHub's own hosts are loaded from (`mediaSrc`); anything else becomes a
 * link the user may follow, or not.
 */

/** Shown as they are, with nothing but their contents. */
const PLAIN = new Set(
  ('b blockquote br code del div em h1 h2 h3 h4 h5 h6 hr i kbd li p pre s strong sub ' +
    'summary sup table tbody thead tr tt ul').split(' '),
);
/** What is inside these is not text. */
// `noscript` only repeats, for a browser without scripts, what is already
// shown; its pictures would be loaded a second time.
const DROPPED = new Set(['iframe', 'math', 'noscript', 'script', 'style', 'svg', 'template']);

/**
 * `url` if a picture or video may be loaded from it, else null: over https
 * only, from GitHub's own hosts. GitHub serves what people attach from
 * `*.githubusercontent.com` (`private-user-images`, `user-images`, `raw`,
 * `avatars`) and `github.com/user-attachments/`, and proxies every other
 * picture in a description through `camo.githubusercontent.com`. A login,
 * a port, or any host GitHub does not run is refused. The address is read
 * the way the browser will read it (entities decoded by the parser, tabs and
 * new lines dropped by `URL`), and it is that reading that is loaded.
 */
export function mediaSrc(url: string | null | undefined): string | null {
  if (typeof url !== 'string') return null;
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'https:' || parsed.username || parsed.password || parsed.port) {
    return null;
  }
  const host = parsed.hostname.toLowerCase();
  const github =
    host.endsWith('.githubusercontent.com') ||
    (host === 'github.com' && parsed.pathname.startsWith('/user-attachments/'));
  return github ? parsed.href : null;
}

type Props = Record<string, string | boolean | undefined>;

/** The attributes `el` may keep; undefined for a tag that is not shown. */
function propsOf(el: Element): Props | undefined {
  const attr = (name: string) => el.getAttribute(name) ?? undefined;
  // Only a full web address: a relative one would mean KubeCoder itself.
  const address = (name: string) => safeHref(attr(name)) ?? undefined;
  switch (el.localName) {
    case 'a':
      return { href: address('href'), target: '_blank', rel: 'noreferrer noopener' };
    case 'img':
      return {
        src: mediaSrc(attr('src')) ?? undefined,
        alt: attr('alt') ?? '',
        width: attr('width'),
        height: attr('height'),
        loading: 'lazy',
        referrerpolicy: 'no-referrer',
      };
    case 'video':
      // Nothing is fetched until the user presses play.
      return {
        src: mediaSrc(attr('src')) ?? undefined,
        controls: true,
        preload: 'none',
        referrerpolicy: 'no-referrer',
      };
    case 'input':
      // A task list's box. It shows a state; it is never a field to fill in.
      return { type: 'checkbox', checked: el.hasAttribute('checked'), disabled: true };
    case 'details':
      return { open: el.hasAttribute('open') };
    case 'ol':
      return { start: attr('start') };
    case 'td':
    case 'th':
      return { colspan: attr('colspan'), rowspan: attr('rowspan') };
    default:
      return PLAIN.has(el.localName) ? {} : undefined;
  }
}

/** A picture or video that is not loaded: its words (or its address), as a
 *  link to it when it has a web address and is not already inside a link. */
function notLoaded(el: Element): ComponentChildren {
  const src = el.getAttribute('src') ?? '';
  const href = safeHref(src);
  const words = el.getAttribute('alt') || (href ? src : '');
  if (!href || el.closest('a')) return words;
  return h('a', { href, target: '_blank', rel: 'noreferrer noopener' }, words);
}

function contentsOf(parent: Node): ComponentChildren[] {
  return [...parent.childNodes].map((node) => {
    if (node.nodeType === Node.TEXT_NODE) return node.textContent;
    if (node.nodeType !== Node.ELEMENT_NODE) return null;
    const el = node as Element;
    if (DROPPED.has(el.localName)) return null;
    if ((el.localName === 'img' || el.localName === 'video') && !mediaSrc(el.getAttribute('src'))) {
      return notLoaded(el);
    }
    const props = propsOf(el);
    // A tag that is not shown still has its words shown.
    return props ? h(el.localName, props, ...contentsOf(el)) : contentsOf(el);
  });
}

export function PullText({ html }: { html: string }) {
  // The page renders again on every poll; the text only changes with `html`.
  // A parsed document is inert: nothing in it runs or loads.
  const contents = useMemo(
    () => contentsOf(new DOMParser().parseFromString(html, 'text/html').body),
    [html],
  );
  return <div class="pulls-text">{contents}</div>;
}

/** A title, with `code` in it shown as code instead of with its backticks. */
export function PullTitle({ text }: { text: string }) {
  return (
    <>
      {text.split(/`([^`]+)`/).map((part, i) => (i % 2 ? <code key={i}>{part}</code> : part))}
    </>
  );
}
