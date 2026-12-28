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
 */

/** Shown as they are, with nothing but their contents. */
const PLAIN = new Set(
  ('b blockquote br code del div em h1 h2 h3 h4 h5 h6 hr i kbd li p pre s strong sub ' +
    'summary sup table tbody thead tr tt ul').split(' '),
);
/** What is inside these is not text. */
const DROPPED = new Set(['iframe', 'math', 'script', 'style', 'svg', 'template']);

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
        src: address('src'),
        alt: attr('alt') ?? '',
        width: attr('width'),
        height: attr('height'),
        loading: 'lazy',
        referrerpolicy: 'no-referrer',
      };
    case 'video':
      return { src: address('src'), controls: true, preload: 'metadata' };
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

function contentsOf(parent: Node): ComponentChildren[] {
  return [...parent.childNodes].map((node) => {
    if (node.nodeType === Node.TEXT_NODE) return node.textContent;
    if (node.nodeType !== Node.ELEMENT_NODE) return null;
    const el = node as Element;
    if (DROPPED.has(el.localName)) return null;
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
