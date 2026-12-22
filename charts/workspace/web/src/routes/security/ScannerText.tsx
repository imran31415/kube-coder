import { useMemo } from 'preact/hooks';
// The one Markdown path in this SPA. It sanitises what it renders, which is
// required here: this text is written by a language model after talking to
// the scanned app.
import { renderMarkdown } from '../hypervisor/transcript';

/**
 * Would laying this text out as Markdown hide part of it?
 *
 * Sanitising removes raw HTML, which is right for prose and wrong for proof:
 * a response body quoted outside a code block would simply disappear. Code
 * blocks and code spans are safe, since Markdown shows those as written.
 */
export function hidesText(text: string): boolean {
  const prose = text.replace(/(`{3,}|~{3,})[\s\S]*?(\1|$)/g, '').replace(/`[^`\n]*`/g, '');
  return /<[a-z!/?]/i.test(prose);
}

/**
 * Text the scanner wrote, shown the way it was meant to read.
 *
 * The scanner writes Markdown, so that is how it is laid out. Text that
 * Markdown would hide part of is shown exactly as written instead, so the
 * page never drops evidence. `markdownOnly` is for the long write-up, where
 * the layout is what makes it readable.
 *
 * This is the only place in the security pages that renders HTML.
 */
export function ScannerText({ text, markdownOnly = false }: { text: string; markdownOnly?: boolean }) {
  // The page re-renders on every scan update, and a write-up runs to 256 KB:
  // parsing and sanitising it again each time would make scrolling stutter.
  const html = useMemo(
    () => (markdownOnly || !hidesText(text) ? renderMarkdown(text) : null),
    [text, markdownOnly],
  );
  if (html === null) return <pre class="scanner-text is-exact">{text}</pre>;
  return <div class="scanner-text" dangerouslySetInnerHTML={{ __html: html }} />;
}
