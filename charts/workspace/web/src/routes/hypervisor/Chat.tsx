import { ProviderAuthCard } from '../../components/ProviderAuthCard';
import type { ComponentChildren } from 'preact';
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import { BoardRunCards } from './BoardRunCard';
import { Icon } from '../../components/Icon';
import { Button } from '../../components/primitives/Button';
import { EmptyState } from '../../components/primitives/EmptyState';
import { ChatSkeleton } from '../../components/primitives/Skeleton';
import {
  events,
  activeThreadId,
  activeStatus,
  threadLoading,
  sending,
  stopping,
  chatError,
  selectedAssistant,
  assistantMissingKey,
  config,
  threads,
  transcriptSource,
  sendMessage,
  stopMessage,
} from '../../store/hypervisor';
import type { HypervisorCommand } from '../../api/hypervisor';
import { refreshClaudeReady } from '../../store/claude';
import { supportsSlash, slashToken, matchCommands } from './slashPicker';
import { WorkspaceContext } from './WorkspaceContext';
import { ActivityPanel } from './ActivityPanel';
import { LinkedWork } from './LinkedWork';
import { BuildChip } from './BuildChip';
import {
  buildTurns,
  groupActivity,
  renderMarkdown,
  turnCopyText,
  type ActivityBlock,
  type Block,
} from './transcript';
import {
  turnWindow,
  shouldRevealEarlier,
  scrollTopAfterReveal,
  TURN_WINDOW,
  TURN_WINDOW_STEP,
  type RevealAnchor,
} from './transcriptWindow';
import { isFollowing, wasAtBottomBeforeShrink } from './scrollPin';
import { proxyUrl } from '../../api/apps';
import { navigate, routeHref } from '../../store/router';
import { PROVIDER_KEYS_PATH } from '../../util/assistantReady';
import { withOauthPrefix } from '../../api/client';
import { isStorageRefusal } from '../../store/uploadErrors';
import { previewFile, fileRawUrl, fileViewUrl, downloadFile, type FilePreview } from '../../api/files';
import {
  isImageFile,
  isAllowedFile,
  isVideoFile,
  filesFromClipboard,
  uploadTaskFile,
  screenDuplicates,
  docPreviewKind,
  ATTACH_ACCEPT,
} from '../tasks/imageAttach';
import { pushToast } from '../../store/ui';
import { useAttachmentPreview, AttachmentLightbox, type PreviewItem } from '../../components/composer/AttachmentLightbox';
import { useComposerSize } from '../../components/composer/useComposerSize';
import { ComposerExpandButton } from '../../components/composer/ComposerExpandButton';
import {
  recognitionCtor,
  sttSupported,
  speakReplies,
  speakableText,
  sentenceChunks,
  speakText,
  stopSpeaking,
  type SpeechRecognitionLike,
} from './voice';
import { writeClipboard } from '../../util/clipboard';
import { chatFileContext, documentFileContext, type FileLinkContext } from '../../util/fileRefs';
import { filesLocation, toWorkspaceRel } from '../../util/workspacePaths';

/** A user-attached file being uploaded to the workspace so the agent can read
 *  it — same mechanism as the Build tab: upload, then the file's absolute path
 *  is appended to the outgoing message and Claude reads it by path. Images get
 *  an object-URL thumbnail; other allowed types (pdf/md/txt/csv/code/…) render
 *  as an icon + filename pill. Both open the attachment lightbox. */
interface Attachment {
  id: string;
  name: string;
  kind: 'image' | 'file';
  /** Object URL for the thumbnail — images only. */
  previewUrl?: string;
  /** The picked/pasted file: the byte-identical duplicate check hashes it and
   *  the lightbox reads doc previews from it. Optional — without it a doc
   *  previews as an info card. */
  file?: File;
  path?: string;
  status: 'uploading' | 'ready' | 'error';
}

/**
 * The chat transcript + composer. The backend delivers a canonical event stream
 * (assistant prose, tool calls/results, errors); buildTurns() groups it into
 * user bubbles + agent turns, and we render prose as markdown and tool runs as
 * compact activity chips — so the conversation reads as the *Kube-Coder*
 * workspace, not a raw Claude/OpenCode terminal. No screen scraping.
 */

const SUGGESTIONS = [
  "What's running and how much CPU am I using?",
  'Spin up a task to run the tests',
  'Remember that I deploy with `make ship`',
];

/** One tool/command run — collapsed by default, expandable to the raw detail.
 *  A resolved call shows a ✓/✗ outcome so tool activity reads distinctly from
 *  plain messages (and from a still-running call). */
function ActivityChip({ label, detail, error, ok, authRequired, auth }: Omit<ActivityBlock, 'kind'>) {
  const [open, setOpen] = useState(false);
  return (
    <div class={`hv-activity ${open ? 'is-open' : ''} ${error ? 'is-error' : ''} ${ok ? 'is-ok' : ''}`}>
      <button type="button" class="hv-activity-head" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <span class="hv-activity-icon">
          <Icon name={error ? 'close' : ok ? 'check' : 'terminal'} size={12} />
        </span>
        <span class="hv-activity-label">{label}</span>
        <Icon name="chevron-down" size={13} class="hv-activity-caret" />
      </button>
      {/* With a provider payload (#1142) the turn shows the sign-in card
          instead; this sentence is for an older server's bare flag. */}
      {authRequired && !auth && (
        <div class="hv-activity-detail" role="alert">
          Check this agent's authentication and provider setup in{' '}
          <a href={routeHref('/settings/providers#providers')} target="_blank" rel="noopener noreferrer" style={{ textDecoration: 'underline' }}>Provider settings</a>, then retry your message.
        </div>
      )}
      {open && detail && <pre class="hv-activity-detail">{detail}</pre>}
    </div>
  );
}

/** A run of consecutive tool calls, collapsed into one chip (#546) — a turn
 *  with 20 chips buried the actual answer. Expanding renders the very same
 *  ActivityChip per call, so per-call detail and ✓/✗ behaviour is unchanged.
 *  A run containing a failure starts expanded (initial state only, so the user
 *  can still collapse it), and while the agent is working the trailing group
 *  shows its newest child so "what is it doing right now" survives the fold. */
function ActivityGroup({
  label,
  items,
  errors,
  live,
}: {
  label: string;
  items: ActivityBlock[];
  errors: number;
  live?: boolean;
}) {
  const [open, setOpen] = useState(errors > 0);
  const hint = !open && live ? items[items.length - 1]?.label : '';
  return (
    <div class={`hv-activity hv-activity-group ${open ? 'is-open' : ''} ${errors ? 'is-error' : ''}`}>
      <button
        type="button"
        class="hv-activity-head"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span class="hv-activity-icon">
          <Icon name={errors ? 'close' : 'terminal'} size={12} />
        </span>
        <span class="hv-activity-label">
          {label}
          {hint && <span class="hv-activity-hint"> · {hint}…</span>}
        </span>
        <Icon name="chevron-down" size={13} class="hv-activity-caret" />
      </button>
      {open && (
        <div class="hv-activity-group-body">
          {items.map((b, i) => (
            <ActivityChip key={i} label={b.label} detail={b.detail} error={b.error} ok={b.ok} />
          ))}
        </div>
      )}
    </div>
  );
}

/** Live preview of a running app, embedded via the app-proxy iframe (same
 *  machinery as the Apps page). Falls back to an "Open in Apps" link when the
 *  frame can't authenticate (non-oauth2 deployments). */
function EmbedBlock({ port, title, height }: { port: number; title?: string; height?: number }) {
  const [key, setKey] = useState(0);
  const h = height && height >= 80 ? height : 280;
  return (
    <figure class="hv-embed">
      {/* Browser-window chrome: traffic lights, an address bar naming the
          port, and a live tag — reads as "a real page running in your
          sandbox", not a bare iframe. */}
      <figcaption class="hv-embed-head">
        <span class="hv-embed-lights" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        <span class="hv-embed-url">
          <span class="hv-embed-host mono">localhost:{port}</span>
          <span class="hv-embed-title">{title || `App on :${port}`}</span>
        </span>
        <span class="hv-embed-live">
          <span class="hv-embed-live-dot" aria-hidden="true" /> Live
        </span>
        <span class="hv-embed-actions">
          <button
            type="button"
            class="hv-embed-btn"
            onClick={() => setKey((k) => k + 1)}
            title="Reload preview"
          >
            Reload
          </button>
          <a
            class="hv-embed-btn"
            href={routeHref(`/apps/${port}`)}
            onClick={(e) => {
              // Left-click → SPA navigation to the app's Apps-view page (keeps
              // dashboard state, ingress-prefix aware). Modifier-clicks fall
              // through to the browser so "open in new tab" still works.
              if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
              e.preventDefault();
              navigate(`/apps/${port}`);
            }}
          >
            Open in Apps <Icon name="link" size={11} />
          </a>
        </span>
      </figcaption>
      <iframe
        key={key}
        class="hv-embed-frame"
        style={{ height: `${h}px` }}
        src={proxyUrl(port)}
        title={title || `Application on port ${port}`}
        sandbox="allow-same-origin allow-scripts allow-forms allow-popups allow-downloads"
      />
    </figure>
  );
}

/** A transcript image that opens full-size in the same lightbox the composer
 *  uses for attachments — an agent's screenshot shrunk to the column width is
 *  often unreadable inline. */
function ZoomableImage({ src, alt, class: klass, style }: { src: string; alt: string; class: string; style?: Record<string, string> }) {
  const [open, setOpen] = useState(false);
  const items: PreviewItem[] = [{ id: 'img', name: alt, src }];
  return (
    <>
      <button
        type="button"
        class="hv-zoom"
        aria-label={`Enlarge ${alt}`}
        title="Click to enlarge"
        onClick={(e) => {
          (e.currentTarget as HTMLElement).focus();
          setOpen(true);
        }}
      >
        <img class={klass} src={src} alt={alt} loading="lazy" style={style} />
      </button>
      <AttachmentLightbox items={items} openId={open ? 'img' : null} onNavigate={() => {}} onClose={() => setOpen(false)} />
    </>
  );
}

/** An inline image or video. Workspace files go through the authed
 *  /api/files/raw endpoint; external URLs are used directly. */
function MediaBlock({
  mediaKind,
  path,
  url,
  title,
  height,
}: {
  mediaKind: 'image' | 'video';
  path?: string;
  url?: string;
  title?: string;
  height?: number;
}) {
  // An absolute /home/dev path works too: the API takes paths under /home/dev.
  const rel = path ? toWorkspaceRel(path) ?? path : '';
  const src = url || (rel ? `${withOauthPrefix('/api/files/raw')}?path=${encodeURIComponent(rel)}` : '');
  if (!src) return null;
  const maxH = height && height >= 40 ? height : 420;
  return (
    <figure class="hv-media">
      {mediaKind === 'video' ? (
        <video class="hv-media-el" src={src} controls preload="metadata" style={{ maxHeight: `${maxH}px` }} />
      ) : (
        <ZoomableImage class="hv-media-el" src={src} alt={title || 'image'} style={{ maxHeight: `${maxH}px` }} />
      )}
      {title && <figcaption class="hv-media-cap">{title}</figcaption>}
    </figure>
  );
}

const MARKDOWN_RE = /\.(md|markdown|mdx)$/i;

/** A document/file the agent asked to show (via show_file). We classify it with
 *  /api/files/preview and render inline: markdown formatted, text/code in a
 *  scroll box, image/video like MediaBlock, and PDF/HTML/SVG in a sandboxed
 *  <iframe> served by /api/files/view. Every card can open the file's place in
 *  Files; one the card can't preview (a .docx) points there first. */
function FileBlock({ path: rawPath, title, height }: { path: string; title?: string; height?: number }) {
  // The agent may pass `/home/dev/x.md`; the Files API wants `x.md`. A path
  // outside the workspace has no place in Files: no Open in Files for it.
  const rel = toWorkspaceRel(rawPath);
  const path = rel ?? rawPath;
  const canOpen = rel !== null;
  const [preview, setPreview] = useState<FilePreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setPreview(null);
    setError(null);
    previewFile(path)
      .then((p) => live && setPreview(p))
      .catch((e) => live && setError(e?.message || 'could not load'));
    return () => {
      live = false;
    };
  }, [path]);

  const name = path.split('/').pop() || path;
  const openInFiles = () => navigate(filesLocation(path));
  const download = () => {
    downloadFile(path, name).catch((e) => pushToast(e?.message || 'Download failed', { kind: 'danger' }));
  };
  // A file the card can't show: Files is where it lives and opens.
  const noPreview = !!error || preview?.kind === 'binary';
  const frameH = height && height >= 80 ? height : 420;
  const mime = preview?.mime || '';
  const isPdf = mime === 'application/pdf';
  const inFrame =
    isPdf || ['text/html', 'application/xhtml+xml', 'image/svg+xml', 'text/xml', 'application/xml'].includes(mime);

  const head = (
    <figcaption class="hv-file-head">
      <span class="hv-file-name">
        <Icon name="files" size={12} /> {title || name}
      </span>
      {/* A card with no preview carries its actions in the body instead. */}
      {!noPreview && (
        <span class="hv-file-actions">
          {canOpen && (
            <button type="button" class="hv-file-btn" onClick={openInFiles} title={`Open ${path} in Files`}>
              Open in Files <Icon name="files" size={11} />
            </button>
          )}
          <button type="button" class="hv-file-btn" onClick={download}>
            Download <Icon name="download" size={11} />
          </button>
        </span>
      )}
    </figcaption>
  );

  let body;
  if (error) {
    body = (
      <div class="hv-file-msg hv-file-err">
        Couldn’t load {name}: {error}{' '}
        {canOpen && (
          <button type="button" class="hv-file-link" onClick={openInFiles}>Find it in Files</button>
        )}{' '}
        {/* The preview failing doesn't mean the download will: keep it. */}
        <button type="button" class="hv-file-link" onClick={download}>Download</button>
      </div>
    );
  } else if (!preview) {
    body = <div class="hv-file-msg">Loading {name}…</div>;
  } else if (preview.kind === 'image') {
    body = <ZoomableImage class="hv-file-media" src={fileRawUrl(path)} alt={title || name} />;
  } else if (preview.kind === 'video') {
    body = <video class="hv-file-media" src={fileRawUrl(path)} controls preload="metadata" />;
  } else if (inFrame) {
    // PDF needs no sandbox attr (the browser's viewer works framed and can't
    // script the parent); HTML/SVG/XML get an empty sandbox + the server's
    // `CSP: sandbox` so they render but can't touch the dashboard origin.
    body = (
      <iframe
        class="hv-file-frame"
        style={{ height: `${frameH}px` }}
        src={fileViewUrl(path)}
        title={title || name}
        {...(isPdf ? {} : { sandbox: '' as const })}
      />
    );
  } else if (preview.kind === 'text') {
    if (MARKDOWN_RE.test(path) || mime === 'text/markdown') {
      body = (
        <div
          class="hv-prose hv-file-md"
          // eslint-disable-next-line react/no-danger
          dangerouslySetInnerHTML={{ __html: renderMarkdown(preview.content, documentFileContext(path)) }}
        />
      );
    } else {
      body = <pre class="hv-file-code mono">{preview.content}</pre>;
    }
  } else {
    body = (
      <div class="hv-file-msg hv-file-nopreview">
        <span>This file can’t be previewed here.</span>
        <span class="hv-file-msg-actions">
          {canOpen && (
            <button type="button" class="hv-file-primary" onClick={openInFiles}>
              <Icon name="files" size={12} /> Open in Files
            </button>
          )}
          <button type="button" class="hv-file-btn" onClick={download}>
            Download <Icon name="download" size={11} />
          </button>
        </span>
      </div>
    );
  }

  const truncated = preview?.kind === 'text' && preview.truncated;
  return (
    <figure class={`hv-file${noPreview ? ' is-nopreview' : ''}`}>
      {head}
      {body}
      {truncated && <div class="hv-file-note">Preview truncated — download for the full file.</div>}
    </figure>
  );
}

/** A multiple-choice prompt the agent emitted (a ```choice block). Options are
 *  clickable buttons; clicking one sends it as the next message — no need to
 *  type "1". Only the latest turn's picker is `interactive`; historical ones
 *  render disabled so you can't re-answer a resolved question. The composer
 *  stays open for "none of these — let me type my own answer". */
function ChoiceBlock({
  question,
  options,
  interactive,
  onChoose,
  fileCtx,
}: {
  question?: string;
  options: string[];
  interactive: boolean;
  onChoose: (text: string) => void;
  fileCtx: FileLinkContext | null;
}) {
  const disabled = !interactive || sending.value || activeStatus.value === 'running';
  return (
    <div class="hv-choice">
      {question && (
        <div
          class="hv-choice-q"
          // eslint-disable-next-line react/no-danger
          dangerouslySetInnerHTML={{ __html: renderMarkdown(question, fileCtx) }}
        />
      )}
      <div class="hv-choice-opts">
        {options.map((o, i) => (
          <button
            key={i}
            type="button"
            class="hv-choice-opt"
            disabled={disabled}
            onClick={() => onChoose(o)}
          >
            <span class="hv-choice-num">{i + 1}</span>
            <span class="hv-choice-text">{o}</span>
          </button>
        ))}
      </div>
      {interactive && <div class="hv-choice-hint">Or type your own answer below.</div>}
    </div>
  );
}

/** Viewport-gated mount for a heavy inline embed (#525). `show_app_preview`
 *  iframes, `show_media` players and `show_file` frames used to stay live for
 *  every turn ever rendered, so a long transcript leaked unbounded iframes/DOM
 *  until the tab crashed. We only mount the embed while it's near the viewport
 *  and unmount it once it scrolls well away — a `minHeight` placeholder holds
 *  its slot so scroll position and the bottom-pin math stay stable. Falls back
 *  to eager-mount where IntersectionObserver is unavailable (tests, old
 *  browsers) so content is never silently dropped. Mirrors the feed's IO use. */
function LazyBlock({ minHeight, children }: { minHeight: number; children: ComponentChildren }) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [show, setShow] = useState(() => typeof IntersectionObserver === 'undefined');
  // The block's real height, captured the moment before it unmounts. The
  // `minHeight` guess is only right for a block never seen yet: an embed is
  // taller than its iframe (header bar), and media/files vary, so swapping the
  // guess for the real thing — and back — moved everything below by tens to
  // hundreds of px while the reader scrolled past (a visible jolt wherever the
  // browser does not compensate for content changing above the viewport) (#814).
  const measuredRef = useRef(0);
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return;
    const el = ref.current;
    if (!el) return;
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (!e.isIntersecting && el.offsetHeight > 0) measuredRef.current = el.offsetHeight;
          setShow(e.isIntersecting);
        }
      },
      // Mount a screenful early / keep mounted a screenful past the fold so a
      // scrolled-back embed is already there and a slow reload isn't visible.
      { rootMargin: '800px 0px' },
    );
    io.observe(el);
    return () => io.disconnect();
  }, []);
  return (
    <div ref={ref} class="hv-lazyblock" style={show ? undefined : { minHeight: `${measuredRef.current || minHeight}px` }}>
      {show ? children : null}
    </div>
  );
}

function AgentBlocks({
  blocks,
  interactive,
  live,
  onChoose,
  fileCtx,
}: {
  blocks: Block[];
  /** The chat's file context: names in prose link to the files its steps
   *  touched (util/fileRefs.ts). */
  fileCtx: FileLinkContext | null;
  interactive: boolean;
  /** This is the last turn and the agent is still working — lets the trailing
   *  activity group surface the tool it is running right now. */
  live?: boolean;
  onChoose: (text: string) => void;
}) {
  const rendered = useMemo(() => groupActivity(blocks), [blocks]);
  return (
    <>
      {rendered.map((b, i) => {
        switch (b.kind) {
          case 'prose':
            return (
              <div
                key={i}
                class="hv-prose"
                // eslint-disable-next-line react/no-danger
                dangerouslySetInnerHTML={{ __html: renderMarkdown(b.text, fileCtx) }}
              />
            );
          case 'embed':
            return (
              <LazyBlock key={i} minHeight={b.height && b.height >= 80 ? b.height : 280}>
                <EmbedBlock port={b.port} title={b.title} height={b.height} />
              </LazyBlock>
            );
          case 'media':
            return (
              <LazyBlock key={i} minHeight={b.height && b.height >= 40 ? b.height : 260}>
                <MediaBlock
                  mediaKind={b.mediaKind}
                  path={b.path}
                  url={b.url}
                  title={b.title}
                  height={b.height}
                />
              </LazyBlock>
            );
          case 'file':
            return (
              <LazyBlock key={i} minHeight={b.height && b.height >= 80 ? b.height : 260}>
                <FileBlock path={b.path} title={b.title} height={b.height} />
              </LazyBlock>
            );
          case 'choice':
            return (
              <ChoiceBlock
                key={i}
                question={b.question}
                options={b.options}
                interactive={interactive}
                onChoose={onChoose}
                fileCtx={fileCtx}
              />
            );
          case 'build':
            return (
              <div key={i} class="hv-bchip-row">
                <BuildChip taskId={b.taskId} />
              </div>
            );
          case 'activity_group':
            return (
              <ActivityGroup
                key={i}
                label={b.label}
                items={b.items}
                errors={b.errors}
                live={live && i === rendered.length - 1}
              />
            );
          default:
            return <ActivityChip key={i} {...b} />;
        }
      })}
    </>
  );
}

/** The `/` autocomplete popover: skills + custom slash commands filtered by the
 *  typed prefix. Presentational — open/close, filtering and keyboard nav live in
 *  Chat's composer. Renders above the composer (both desktop and mobile, so it
 *  clears the on-screen keyboard) and stays tap- and keyboard-navigable for the
 *  Expo-wrapped app, which has no hover. */
function SlashMenu({
  items,
  activeIndex,
  onHover,
  onPick,
}: {
  items: HypervisorCommand[];
  activeIndex: number;
  onHover: (i: number) => void;
  onPick: (c: HypervisorCommand) => void;
}) {
  return (
    <div class="hv-slash-menu" role="listbox" aria-label="Slash commands and skills">
      <div class="hv-slash-menu-head">
        Slash commands &amp; skills
        <span class="hv-slash-menu-hint">↑↓ to move · Enter to insert</span>
      </div>
      {items.map((c, i) => (
        <button
          key={`${c.kind}:${c.name}`}
          type="button"
          role="option"
          aria-selected={i === activeIndex}
          class={`hv-slash-item ${i === activeIndex ? 'is-active' : ''}`}
          // onMouseDown (not onClick): fires before the textarea's blur so the
          // caret/focus isn't lost mid-pick; preventDefault keeps focus put.
          onMouseDown={(e) => {
            e.preventDefault();
            onPick(c);
          }}
          onMouseEnter={() => onHover(i)}
        >
          <span class="hv-slash-item-main">
            <span class="hv-slash-name">/{c.name}</span>
            {c.argument_hint && <span class="hv-slash-args">{c.argument_hint}</span>}
            <span class={`hv-slash-kind hv-slash-kind-${c.kind}`}>{c.kind}</span>
          </span>
          {c.description && <span class="hv-slash-desc">{c.description}</span>}
        </button>
      ))}
    </div>
  );
}

/** `hideEmptyState` suppresses the built-in new-chat hero + suggestion chips so
 *  an embedding surface (the AI CTO page, #466) can render its own welcome +
 *  starter chips instead, without a duplicate hero. `welcome` is that surface's
 *  hero: it renders *into* the transcript's centring slot (#500) so opener →
 *  chips → composer read as one vertically-centred unit rather than the opener
 *  pinning to the top of the column with a dead gap above the composer.
 *  Defaults keep the Hypervisor tab unchanged. */
export function Chat({
  hideEmptyState = false,
  welcome,
  loading = false,
}: { hideEmptyState?: boolean; welcome?: ComponentChildren; loading?: boolean } = {}) {
  const [draft, setDraft] = useState('');
  const composerId = useId();
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  // Inline feedback when the user tries to attach something we can't send
  // (video, or an unsupported type) — never a silent drop.
  const [attachError, setAttachError] = useState<string | null>(null);
  // Draft text captured by a Send pressed while an attachment upload was still
  // in flight (#755). A phone photo over cellular uploads for several seconds
  // — exactly the window in which the user taps Send — and the old path
  // silently dropped anything not yet 'ready'. Instead the send queues here
  // and dispatches from the settle effect once the last upload lands.
  const [pendingSend, setPendingSend] = useState<string | null>(null);
  // Slash-command / skill picker (issue #302): index of the highlighted entry
  // and a per-Esc dismiss flag (cleared on the next keystroke so re-typing the
  // token reopens it). The menu's *open* state is otherwise derived from the
  // draft — no separate "open" boolean to keep in sync.
  const [menuIndex, setMenuIndex] = useState(0);
  const [menuDismissed, setMenuDismissed] = useState(false);
  // How many turns from the tail to render (#525). A long transcript otherwise
  // kept every turn — and every live embed — in the DOM until the tab crashed;
  // we window to the most recent turns and let the user reveal older ones a
  // page at a time. Grows by TURN_WINDOW_STEP; reset when the thread changes.
  const [visibleTurns, setVisibleTurns] = useState(TURN_WINDOW);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const taRef = useRef<HTMLTextAreaElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  // The chat pane (composer caps are a share of its height) and the composer card.
  const paneRef = useRef<HTMLDivElement | null>(null);
  const formRef = useRef<HTMLFormElement | null>(null);
  // Whether the view is pinned to the bottom. We only auto-scroll on new events
  // while pinned — so scrolling up to read history isn't yanked back down by the
  // 2s poll. Starts true; the scroll handler flips it as the user scrolls.
  const pinnedRef = useRef(true);
  // Per-message copy feedback (issue #351): key of the message whose button
  // currently reads "Copied", reverted after a beat.
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const copiedTimer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (copiedTimer.current) clearTimeout(copiedTimer.current);
    },
    [],
  );

  // ── Voice input (issue #396, tier 0) ───────────────────────────────────────
  // Push-to-talk via the browser's SpeechRecognition: tap to record, tap again
  // to stop. Final transcripts accumulate into the draft (interims show live),
  // so the user can review/edit before the existing send path fires — voice is
  // an input method, not a separate pipeline.
  const [listening, setListening] = useState(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const recRef = useRef<SpeechRecognitionLike | null>(null);
  // Draft text present when recording started, and finalized speech so far —
  // each result event re-renders draft as base + finals + current interim.
  const micBaseRef = useRef('');
  const micFinalRef = useRef('');

  function stopMic() {
    try {
      recRef.current?.stop();
    } catch {
      /* already stopped */
    }
  }

  function toggleMic() {
    if (listening) {
      stopMic();
      return;
    }
    const Ctor = recognitionCtor();
    if (!Ctor) return;
    const rec = new Ctor();
    rec.lang = navigator.language || 'en-US';
    rec.interimResults = true;
    rec.continuous = true;
    micBaseRef.current = draft.trim();
    micFinalRef.current = '';
    rec.onresult = (e) => {
      let interim = '';
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        const piece = r[0]?.transcript ?? '';
        if (r.isFinal) micFinalRef.current = `${micFinalRef.current} ${piece}`.trim();
        else interim += piece;
      }
      setDraft(
        [micBaseRef.current, micFinalRef.current, interim.trim()].filter(Boolean).join(' '),
      );
    };
    rec.onerror = (e) => {
      // 'no-speech' (silence timeout) and 'aborted' are routine, not failures.
      if (e.error && e.error !== 'no-speech' && e.error !== 'aborted') {
        setVoiceError(
          e.error === 'not-allowed' || e.error === 'service-not-allowed'
            ? 'Microphone access was denied. Voice input needs mic permission and an HTTPS page.'
            : `Voice input failed: ${e.error}`,
        );
      }
    };
    // The engine also ends itself (silence timeout, tab switch) — reflect that.
    rec.onend = () => {
      recRef.current = null;
      setListening(false);
      taRef.current?.focus();
    };
    recRef.current = rec;
    setVoiceError(null);
    try {
      rec.start();
      setListening(true);
    } catch {
      recRef.current = null;
    }
  }

  // Kill the mic and any queued speech when the chat unmounts.
  useEffect(
    () => () => {
      try {
        recRef.current?.abort();
      } catch {
        /* noop */
      }
      stopSpeaking();
    },
    [],
  );

  async function copyMessage(key: string, text: string) {
    if (!text) return;
    try {
      await writeClipboard(text);
      setCopiedKey(key);
      if (copiedTimer.current) clearTimeout(copiedTimer.current);
      copiedTimer.current = window.setTimeout(() => setCopiedKey(null), 1500);
    } catch {
      pushToast("Couldn't copy — select the text and copy it by hand", { kind: 'warn' });
    }
  }

  // Fenced-code Copy buttons live inside sanitized markdown HTML (see
  // renderMarkdown), so clicks are delegated from the transcript container
  // instead of bound per-button. Feedback mutates the button directly — it's
  // static HTML outside the vdom, so there's no state to render from.
  function onTranscriptClick(e: MouseEvent) {
    const btn = (e.target as HTMLElement).closest?.('.hv-code-copy');
    if (!(btn instanceof HTMLButtonElement)) return;
    const code = btn.parentElement?.querySelector('pre')?.textContent ?? '';
    void (async () => {
      try {
        await writeClipboard(code.replace(/\n$/, ''));
        btn.textContent = 'Copied';
        btn.classList.add('is-copied');
        setTimeout(() => {
          btn.textContent = 'Copy';
          btn.classList.remove('is-copied');
        }, 1500);
      } catch {
        pushToast("Couldn't copy — select the text and copy it by hand", { kind: 'warn' });
      }
    })();
  }

  function addFiles(files: File[]) {
    if (!files.length) return;
    const allowed = files.filter(isAllowedFile);
    const rejected = files.filter((f) => !isAllowedFile(f));
    // Surface a clear reason for anything we drop — video gets its own message
    // since it's a "not yet" rather than a "never".
    if (rejected.length) {
      setAttachError(
        rejected.some(isVideoFile)
          ? "Video can't be read by the Hypervisor yet."
          : "This file type can't be sent to the Hypervisor.",
      );
    } else if (allowed.length) {
      setAttachError(null);
    }
    // Byte-identical to something already attached → skip it and say so. New
    // files (no size match) are accepted synchronously, so paste → Enter
    // still carries the picture.
    screenDuplicates(allowed, attachments.map((a) => a.file), {
      accept: (fresh) => fresh.forEach(attachOne),
      duplicate: (f) => pushToast(`Already attached: ${f.name || 'image'}`, { kind: 'info', ttl: 2500 }),
    });
  }

  function attachOne(file: File) {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const kind = isImageFile(file) ? 'image' : 'file';
    // Only images get an object-URL thumbnail; other types show an icon chip.
    const previewUrl = kind === 'image' ? URL.createObjectURL(file) : undefined;
    const name = file.name || (kind === 'image' ? 'image' : 'file');
    setAttachments((a) => [...a, { id, name, kind, previewUrl, file, status: 'uploading' }]);
    // Reuse the Build tab's uploader; 'hypervisor' → .claude-tasks/hypervisor/attachments.
    void uploadTaskFile('hypervisor', file)
      .then((path) =>
        setAttachments((a) => a.map((x) => (x.id === id ? { ...x, path, status: 'ready' } : x))),
      )
      .catch((err: unknown) => {
        setAttachments((a) => a.map((x) => (x.id === id ? { ...x, status: 'error' } : x)));
        // Say so out loud — an error chip alone is easy to miss, and a photo
        // that silently never reaches the agent is the bug this guards (#755).
        // A storage refusal (#556) won't be cured by retrying, so say why.
        setAttachError(
          isStorageRefusal(err)
            ? `${name} was not uploaded. ${err.message}`
            : `${name} failed to upload — remove it and try again.`,
        );
      });
  }

  function removeAttachment(id: string) {
    setAttachments((a) => {
      const x = a.find((t) => t.id === id);
      if (x?.previewUrl) URL.revokeObjectURL(x.previewUrl);
      return a.filter((t) => t.id !== id);
    });
  }

  const active = activeThreadId.value;
  const status = activeStatus.value;
  const evts = events.value;

  // Only a running thread's last turn can still get a Build call's result (#1159).
  const turns = useMemo(() => buildTurns(evts, { running: status === 'running' }), [evts, status]);
  // Which files this chat's steps touched, so a bare name in a reply can link
  // to the right one. Relative names resolve against the thread's folder.
  const threadWorkdir = threads.value.find((t) => t.id === active)?.workdir || config.value?.workdir;
  const fileCtx = useMemo(() => chatFileContext(evts, threadWorkdir), [evts, threadWorkdir]);
  const hasAgentTail = turns.length > 0 && turns[turns.length - 1].role === 'agent';
  // Bounded render window over the tail of the transcript (#525).
  const { start: turnStart, hidden: hiddenTurns } = turnWindow(turns.length, visibleTurns);

  // Composer auto-grow + expand toggle (shared with the Builds composer). The
  // resize still happens in one rAF so the intermediate height:auto used to
  // measure is never painted (#348) — see useComposerSize. The transcript
  // stays pinned through it via the viewport-shrink rule in the
  // ResizeObserver below.
  const sizer = useComposerSize({ textareaRef: taRef, paneRef, composerRef: formRef, value: draft });

  // Click a thumbnail or a doc pill → the lightbox, which steps through every
  // attachment in order: images full size, docs as text / PDF / an info card.
  const previewItems: PreviewItem[] = attachments.map((a) =>
    a.kind === 'image' && a.previewUrl
      ? { id: a.id, name: a.name, src: a.previewUrl, size: a.file?.size }
      : {
          id: a.id,
          kind: 'doc',
          name: a.name,
          file: a.file,
          size: a.file?.size,
          type: a.file?.type,
          preview: docPreviewKind({ name: a.name, type: a.file?.type }),
        },
  );
  const preview = useAttachmentPreview(previewItems, {
    onRemove: removeAttachment,
    fallbackFocus: () => taRef.current,
  });

  // The pin write below dispatches a real `scroll` event; remembering the exact
  // offset we wrote lets onTranscriptScroll tell that echo apart from a user
  // gesture — mid-composer-resize it re-measured a stale clientHeight and
  // closed the jiggle feedback loop (#348).
  const programmaticTopRef = useRef<number | null>(null);
  const pinRafRef = useRef(0);
  // Set while a transcript *swap* is re-laying out, so the scroll events that
  // reflow fires are not mistaken for the reader leaving the bottom (#644).
  const swapEchoRef = useRef(false);
  const swapRafRef = useRef(0);
  // The scroller's geometry just before older turns were prepended, so the
  // layout effect after revealEarlier can put the reader back on the message
  // they were looking at (#814). Non-null only while a reveal is in flight.
  const revealAnchorRef = useRef<RevealAnchor | null>(null);

  /** One scroll write: park the viewport on the newest message. */
  function writeBottom() {
    const el = scrollRef.current;
    if (!el) return;
    const before = el.scrollTop;
    el.scrollTop = el.scrollHeight;
    // Only remember the offset when the viewport actually moved — an unmoved
    // scrollTop fires no event to swallow.
    if (el.scrollTop !== before) programmaticTopRef.current = el.scrollTop;
  }

  /** Pin to the newest message, now *and* on the next frame — content laid out
   *  after this tick would otherwise leave the view short of the bottom (#530):
   *  the "Working…" placeholder that appears once a send is in flight, the
   *  composer's rAF auto-grow/collapse (#348), late-measured markdown or media. */
  function pinToBottom() {
    writeBottom();
    if (typeof requestAnimationFrame !== 'function') return;
    cancelAnimationFrame(pinRafRef.current);
    pinRafRef.current = requestAnimationFrame(writeBottom);
  }

  useEffect(() => () => cancelAnimationFrame(pinRafRef.current), []);

  // Track pin state: pinned while the reader is still following the bottom —
  // scrollPin.ts owns that threshold. Scrolling up unpins (so polls stop
  // yanking down); scrolling back to the bottom re-pins.
  function onTranscriptScroll() {
    const el = scrollRef.current;
    if (!el) return;
    // Reading back through history: pull the next page of older turns in before
    // the reader hits the wall, rather than stopping dead at the top of the
    // window until they find the "Show earlier" button (#814).
    if (shouldRevealEarlier(hiddenTurns, el.scrollTop)) revealEarlier();
    if (isFollowing(el)) {
      pinnedRef.current = true;
      return;
    }
    // Not at the bottom, yet sitting exactly where we last pinned: this is the
    // echo of our own write measured against a stale mid-resize clientHeight,
    // not the user scrolling away (#348). Leave the pin as it is.
    if (
      programmaticTopRef.current !== null &&
      Math.abs(el.scrollTop - programmaticTopRef.current) <= 1
    ) {
      return;
    }
    // Mid-swap the browser is re-laying out a transcript that was replaced
    // wholesale, and clamping scrollTop as the flow's height changes under it.
    // Those scrolls are the reflow talking, not the reader (#644) — keep the
    // pin, and put the viewport back on the newest message, since the offset
    // the clamp chose is meaningless in the document that just replaced it.
    // This settles rather than loops: the write lands at the bottom, so the
    // scroll it fires takes the `< 80` branch above.
    if (swapEchoRef.current) {
      pinToBottom();
      return;
    }
    pinnedRef.current = false;
  }

  // A freshly opened thread starts pinned to the bottom, and re-windowed to the
  // tail so switching threads never inherits a huge revealed range (#525).
  useEffect(() => {
    pinnedRef.current = true;
    revealAnchorRef.current = null; // a reveal in flight belongs to the old thread
    setVisibleTurns(TURN_WINDOW);
  }, [active]);

  // The transcript source flips from `capture` to `session_log` the moment a
  // turn completes, and that swap replaces every event: seqs are re-stamped, so
  // the whole flow re-renders and the browser clamps scrollTop while the new
  // heights settle. The clamp fires a `scroll` event that onTranscriptScroll
  // read as "the reader chose to leave the bottom", unpinning someone who never
  // touched the page — and because the session log is the *fuller* record
  // (structured tool runs the live capture never showed), the offset it strands
  // them at sits well up in older messages. That is the reported jump: the view
  // leaps backwards exactly when the answer they were waiting for arrives
  // (#644).
  //
  // Raised during render rather than from an effect, for two reasons: the
  // reflow's scroll can land before effects flush (by then the echo would have
  // cleared the pin, and nothing could tell that reader from one who genuinely
  // scrolled up), and the hold's lifetime must not depend on effect ordering —
  // an effect that early-returns leaves it stuck on, which would pin the reader
  // to the bottom for good.
  const lastSourceRef = useRef(transcriptSource.value);
  if (lastSourceRef.current !== transcriptSource.value) {
    lastSourceRef.current = transcriptSource.value;
    // A reader who had already scrolled up keeps their place — a swap is not a
    // reason to yank them down.
    if (pinnedRef.current) {
      swapEchoRef.current = true;
      if (typeof requestAnimationFrame === 'function') {
        // Two frames: one for the swapped-in content to lay out and fire its
        // clamp, one for our own follow-up pin write to land. Scoped to the
        // flip, so a reader scrolling away mid-stream still unpins immediately.
        cancelAnimationFrame(swapRafRef.current);
        swapRafRef.current = requestAnimationFrame(() => {
          swapRafRef.current = requestAnimationFrame(() => {
            swapEchoRef.current = false;
          });
        });
      } else {
        swapEchoRef.current = false;
      }
    }
  }

  useEffect(() => () => cancelAnimationFrame(swapRafRef.current), []);

  /** Grow the window by one page of older turns. The "Show earlier" button and
   *  the near-top auto-load share this one path, so both keep the reader's
   *  place the same way (#814). */
  function revealEarlier() {
    // Revealing older turns must not yank the view to the bottom — unpin so the
    // auto-scroll effect leaves the reader where they are.
    pinnedRef.current = false;
    // One reveal at a time: a second request before the first has laid out would
    // capture a stale height and over-correct.
    if (revealAnchorRef.current) return;
    const el = scrollRef.current;
    if (el) revealAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
    setVisibleTurns((v) => v + TURN_WINDOW_STEP);
  }

  // Older turns are inserted *above* the viewport. Browsers only compensate for
  // that when scrollTop > 0 (scroll anchoring is suspended at the very top, and
  // Safari has none at all), so the message being read was shoved a whole
  // window's height down the page and the reader landed at the oldest edge of
  // the new block with no context (#814). Shift scrollTop by exactly what was
  // added. Runs before paint, so the reader never sees the intermediate frame.
  useLayoutEffect(() => {
    const anchor = revealAnchorRef.current;
    // Clear first, unconditionally: a stale anchor would make revealEarlier
    // skip every later request, leaving both the auto-load and the button dead.
    revealAnchorRef.current = null;
    const el = scrollRef.current;
    if (!anchor || !el) return;
    const top = scrollTopAfterReveal(anchor, el.scrollHeight);
    if (top === null) return;
    el.scrollTop = top;
    // Our own write fires a scroll event; don't read it as the reader moving.
    programmaticTopRef.current = el.scrollTop;
  }, [visibleTurns]);

  /** The actual dispatch — only called once every attachment has settled, so
   *  nothing still uploading can be silently left behind (#755). */
  function doSend(value: string) {
    // Append each uploaded image's absolute path on its own line — Claude Code
    // reads the image by path (same as the Build tab composer).
    const paths = attachments
      .filter((a) => a.status === 'ready' && a.path)
      .map((a) => a.path as string);
    if (!value && paths.length === 0) return;
    const finalText = [value, ...paths].filter(Boolean).join('\n');
    // The credential guard runs synchronously, before any request. Keep the
    // composer and attachments intact when it refuses the send.
    void sendMessage(finalText);
    if (chatError.value) return;
    setDraft('');
    attachments.forEach((a) => a.previewUrl && URL.revokeObjectURL(a.previewUrl));
    setAttachments([]);
    setAttachError(null);
    // A long prompt was written in the expanded box; the reply belongs to the
    // transcript, so give it the room back.
    sizer.collapse();
    taRef.current?.focus();
  }

  function submit(text?: string) {
    if (blocked) return;
    // Enter-to-send bypasses the disabled button, so the gate lives here too.
    if (missingKey) return;
    stopMic(); // sending finalizes dictation — don't keep transcribing into the next draft
    pinnedRef.current = true; // sending your own message re-pins to the bottom
    pinToBottom();
    const value = (text ?? draft).trim();
    if (!value && attachments.every((a) => a.status === 'error')) return;
    // A failed upload never sends silently without its file: refuse, and keep
    // the draft and chips intact so nothing is lost (#755).
    if (attachments.some((a) => a.status === 'error')) {
      setAttachError('An attachment failed to upload — remove it to send.');
      return;
    }
    // Uploads still in flight (a phone photo on a slow link): queue the send
    // instead of dropping the picture. The settle effect below dispatches the
    // moment the last upload lands; `blocked` locks the composer meanwhile.
    if (attachments.some((a) => a.status === 'uploading')) {
      setPendingSend(value);
      return;
    }
    doSend(value);
  }

  // Dispatch a queued send once every upload has settled (#755). On any
  // failure the queue cancels with an inline error — draft and chips stay put.
  useEffect(() => {
    if (pendingSend === null) return;
    if (attachments.some((a) => a.status === 'uploading')) return;
    setPendingSend(null);
    if (attachments.some((a) => a.status === 'error')) {
      setAttachError('An attachment failed to upload — message not sent. Remove it and try again.');
      return;
    }
    doSend(pendingSend);
    // doSend is recreated per render but only reads this render's state, which
    // is exactly the settled attachment set this effect just observed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attachments, pendingSend]);

  const busy = sending.value;
  const working = status === 'running';
  // Input is locked whenever a turn is in flight — not just during the brief
  // send request — so the user can't queue a message the server would reject
  // (409 "assistant is still responding"). Stop is the only action then.
  // A send queued behind an in-flight upload locks it too (#755): the message
  // dispatches the moment the upload lands, so edits would be lost anyway.
  const blocked = busy || working || pendingSend !== null;
  const readOnly = config.value?.readOnly;
  const empty = !active && evts.length === 0;
  const cli = (active
    ? threads.value.find((t) => t.id === active)?.assistant
    : selectedAssistant.value) || 'agent';
  useEffect(() => {
    if (cli !== 'claude') return;
    // Setup opens separately so the draft survives. Refresh readiness when
    // returning from sign-in rather than retaining a stale connection gate.
    const refresh = () => { void refreshClaudeReady(); };
    window.addEventListener('focus', refresh);
    return () => window.removeEventListener('focus', refresh);
  }, [cli]);
  // The agent a NEW chat would open on is installed but has no provider key
  // (#702). The composer stays typeable — losing a half-written draft to a
  // missing key would be its own bug — but Send is off and the banner says
  // which key to save. An OPEN thread is exempt: it exists already, and its
  // turns surface their own auth errors through chatError.
  const missingKey = active ? null : assistantMissingKey(cli);
  // Show the thinking indicator while the agent is working, or right after we
  // sent and no assistant turn has landed yet.
  const thinking = working || (busy && active !== null && !hasAgentTail);
  // An attachment still uploading counts as sendable — Send queues behind it
  // (#755) rather than sitting greyed-out with no explanation on mobile.
  const canSend =
    !missingKey &&
    (!!draft.trim() ||
      attachments.some((a) => a.status === 'ready' || a.status === 'uploading'));

  // New events re-pin, and so does the thinking placeholder appearing or being
  // replaced by the real turn — it is rendered outside `turns`, so on its own
  // the transcript effect below would leave the newest message off-screen by
  // exactly the placeholder's height right after a send (#530).
  useEffect(() => {
    if (pinnedRef.current) pinToBottom();
  }, [turns, thinking]);

  // Content that resizes without a new event — images finishing load, the
  // composer growing under the transcript, a CTO side pane collapsing (#530) —
  // must not strand a pinned reader above the newest message either.
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    // The viewport's height at the previous callback, to tell "the viewport
    // shrank under the reader" apart from "the content reflowed".
    let lastViewport = el.clientHeight;
    const ro = new ResizeObserver(() => {
      const viewport = el.clientHeight;
      const shrunkBy = lastViewport - viewport;
      lastViewport = viewport;
      if (!pinnedRef.current) return;
      // `pinnedRef` stays true across the whole 80px "still following" fuzz
      // zone onTranscriptScroll uses — right for deciding whether a *new*
      // message should pull the reader along, but wrong here: any incidental
      // reflow elsewhere in the transcript (a lazily-mounted embed/image
      // entering view as the reader scrolls past it, a thumbnail finishing
      // load) also fires this observer, and correcting on that loose signal
      // forced readers back to the literal bottom before they could scroll
      // more than ~80px away — so scrolling up never progressed (#790). Only
      // correct a reader who is still glued to the exact bottom, measured
      // fresh here rather than from the flag.
      //
      // Same strictness when the *viewport* shrank (the composer growing or
      // expanding, attachments or a banner appearing): the question is asked
      // of the moment before the shrink, since a scroller losing height from
      // below keeps its scrollTop and leaves a glued reader `shrunkBy` short.
      // Without this, a composer that actually grows (#348's auto-grow had
      // been silently pinned at its min-height) buried the newest message.
      if (!wasAtBottomBeforeShrink(el, shrunkBy)) return;
      writeBottom();
    });
    ro.observe(el); // the viewport (composer resize shrinks/grows it)
    const flow = el.firstElementChild;
    if (flow) ro.observe(flow); // the content (streaming text, media)
    return () => ro.disconnect();
  }, [empty]);

  // ── Spoken replies (issue #396, tier 0) ────────────────────────────────────
  // When the topbar "speak replies" toggle is on, read the agent's prose aloud
  // via speechSynthesis. Text is enqueued at sentence boundaries as it streams
  // in, so playback starts before the turn completes; the remainder flushes
  // when the turn goes idle. Tracking is per-turn: a turn first seen while NOT
  // live (history loading on thread open, or the toggle just flipped on) is
  // marked already-spoken so we never narrate the past.
  const speakOn = speakReplies.value;
  const live = working || busy;
  const spokenRef = useRef({ key: '', chars: 0 });
  useEffect(() => {
    if (!speakOn) return;
    const last = turns[turns.length - 1];
    if (!last || last.role !== 'agent') return;
    const key = `${active ?? ''}#${turns.length - 1}`;
    const full = speakableText(last.blocks);
    if (spokenRef.current.key !== key) {
      spokenRef.current = { key, chars: live ? 0 : full.length };
    }
    if (full.length <= spokenRef.current.chars) return;
    const fresh = full.slice(spokenRef.current.chars);
    if (live) {
      const { complete } = sentenceChunks(fresh);
      if (!complete) return;
      speakText(complete);
      spokenRef.current.chars += complete.length;
    } else {
      speakText(fresh);
      spokenRef.current.chars = full.length;
    }
  }, [turns, speakOn, live, active]);

  // ── Slash-command / skill picker (issue #302) ──────────────────────────────
  // The agent a message will actually run under: the active thread's fixed
  // assistant, or — for a not-yet-created chat — the sidebar selection. The
  // picker only appears when that agent expands `/name` (Claude today).
  const activeThread = threads.value.find((t) => t.id === active);
  const effectiveAssistant = active ? activeThread?.assistant ?? '' : selectedAssistant.value;
  const slashEnabled = supportsSlash(effectiveAssistant) && !readOnly;
  const commands = config.value?.commands ?? [];
  const token = slashEnabled ? slashToken(draft) : null;
  const matches = useMemo(
    () => (token === null ? [] : matchCommands(commands, token)),
    [token, commands],
  );
  const showMenu = token !== null && !menuDismissed && !blocked && matches.length > 0;
  // Keep the highlight in range as the filtered list shrinks/grows.
  useEffect(() => {
    setMenuIndex((i) => (i >= matches.length ? 0 : i));
  }, [matches.length]);

  function pickCommand(cmd: HypervisorCommand) {
    // Insert `/<name> ` — the trailing space both completes the token (closing
    // the menu, since slashToken() now returns null) and positions the caret to
    // type arguments. Command stays the first token so Claude expands it.
    setDraft(`/${cmd.name} `);
    setMenuDismissed(false);
    setMenuIndex(0);
    taRef.current?.focus();
  }

  function onDraftInput(value: string) {
    setDraft(value);
    // Any edit clears a prior Esc-dismiss so re-typing the token reopens the menu.
    if (menuDismissed) setMenuDismissed(false);
  }

  function onKeyDown(e: KeyboardEvent) {
    if (showMenu) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setMenuIndex((i) => (i + 1) % matches.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setMenuIndex((i) => (i - 1 + matches.length) % matches.length);
        return;
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        pickCommand(matches[Math.min(menuIndex, matches.length - 1)]);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        setMenuDismissed(true);
        return;
      }
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  }

  // Inside the transcript flow, after the newest message, so an approval is on
  // screen for a reader following the bottom and the flow's resize observer
  // sees it. An empty thread has no flow, so there it leads the transcript.
  const boardCards = active && (
    <BoardRunCards key={active} threadId={active} onChange={() => { if (pinnedRef.current) pinToBottom(); }} />
  );

  return (
    <div class="hv-chat" ref={paneRef}>
      {active && (
        <ActivityPanel threadId={active} running={working}>
          <WorkspaceContext />
        </ActivityPanel>
      )}
      {/* What this chat started (#1157). Nothing at all until there is some. */}
      {active && <LinkedWork key={active} threadId={active} running={working} />}

      <div class="hv-transcript" ref={scrollRef} onScroll={onTranscriptScroll} onClick={onTranscriptClick}>
        {empty && !loading && !(active && threadLoading.value) && boardCards}
        {loading || (active && threadLoading.value && turns.length === 0) ? (
          <ChatSkeleton />
        ) : empty && hideEmptyState ? (
          // Embedding surface (CTO page) supplies its own hero — host it in the
          // centring slot so it sits mid-column, right above the composer. With
          // no hero passed the slot stays blank (the two heroes never stack).
          <div class="hv-welcome-host hv-welcome-blank">{welcome}</div>
        ) : empty ? (
          <div class="hv-welcome-host">
            <EmptyState
              icon={<Icon name="hypervisor" size={26} />}
              title="Kube-Coder"
              description={
                <>
                  Ask about your workspace or tell it what to do — it reads live
                  state and acts on it through your tools.
                </>
              }
            />
            <div class="hv-suggests">
              {SUGGESTIONS.map((s) => (
                <button
                  key={s}
                  type="button"
                  class="hv-suggest"
                  onClick={() => submit(s)}
                  disabled={blocked}
                >
                  {s}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div class="hv-transcript-flow" role="log" aria-label="Chat transcript" aria-busy={thinking}>
            {transcriptSource.value === 'session_log' && (
              <div class="hv-source-chip" title="Rendered from Claude Code's own JSONL session log — the complete, structured record of this thread.">
                <Icon name="check" size={11} /> Structured transcript · session log
              </div>
            )}
            {hiddenTurns > 0 && (
              <div class="hv-earlier">
                <button type="button" class="hv-earlier-btn" onClick={revealEarlier}>
                  <Icon name="chevron-down" size={13} class="hv-earlier-caret" />
                  Show {Math.min(hiddenTurns, TURN_WINDOW_STEP)} earlier message
                  {Math.min(hiddenTurns, TURN_WINDOW_STEP) === 1 ? '' : 's'}
                  <span class="hv-earlier-count">{hiddenTurns} hidden</span>
                </button>
              </div>
            )}
            {turns.slice(turnStart).map((t, j) => {
              const i = turnStart + j;
              return t.role === 'user' ? (
                <div key={i} class="hv-msg hv-msg-user">
                  <div class="hv-bubble">{t.text}</div>
                  <button
                    type="button"
                    class="hv-copy-btn hv-msg-copy"
                    onClick={() => void copyMessage(`u${i}`, t.text)}
                    title="Copy message"
                    aria-label="Copy message"
                  >
                    <Icon name={copiedKey === `u${i}` ? 'check' : 'copy'} size={12} />
                    {copiedKey === `u${i}` ? 'Copied' : 'Copy'}
                  </button>
                </div>
              ) : (
                <div key={i} class="hv-turn">
                  <div class="hv-avatar" aria-hidden="true">
                    <Icon name="hypervisor" size={15} />
                  </div>
                  <div class="hv-turn-body">
                    <div class="hv-turn-head">
                      <span class="hv-turn-name">Kube-Coder</span>
                      <span class="hv-turn-via">via {cli}</span>
                      {thinking && i === turns.length - 1 && (
                        <span class="hv-typing" role="img" aria-label="Working">
                          <i />
                          <i />
                          <i />
                        </span>
                      )}
                      {turnCopyText(t.blocks) && (
                        <button
                          type="button"
                          class="hv-copy-btn hv-turn-copy"
                          onClick={() => void copyMessage(`a${i}`, turnCopyText(t.blocks))}
                          title="Copy message"
                          aria-label="Copy message"
                        >
                          <Icon name={copiedKey === `a${i}` ? 'check' : 'copy'} size={12} />
                          {copiedKey === `a${i}` ? 'Copied' : 'Copy'}
                        </button>
                      )}
                    </div>
                    <AgentBlocks
                      blocks={t.blocks}
                      interactive={i === turns.length - 1 && !working}
                      live={i === turns.length - 1 && thinking}
                      onChoose={submit}
                      fileCtx={fileCtx}
                    />
                    {(() => {
                      // Its provider refused the turn (#1142): the sign-in card,
                      // on the latest turn only, whose Retry re-sends the prompt.
                      const failed = t.blocks.find((b): b is ActivityBlock => b.kind === 'activity' && !!b.authRequired);
                      const previous = turns[i - 1];
                      if (!failed || previous?.role !== 'user') return null;
                      const canRetry = !readOnly && !blocked;
                      if (failed.auth && i === turns.length - 1) {
                        return (
                          <ProviderAuthCard
                            auth={failed.auth}
                            retryLabel="Retry message"
                            onRetry={canRetry && !working ? () => submit(previous.text) : undefined}
                          />
                        );
                      }
                      return canRetry && (
                        <Button variant="secondary" type="button" onClick={() => {
                          setDraft(previous.text);
                          taRef.current?.focus();
                        }}>Use prompt again</Button>
                      );
                    })()}
                  </div>
                </div>
              );
            })}

            {/* Agent is working but hasn't emitted its turn block yet. */}
            {active && thinking && !hasAgentTail && (
              <div class="hv-turn">
                <div class="hv-avatar" aria-hidden="true">
                  <Icon name="hypervisor" size={15} />
                </div>
                <div class="hv-turn-body">
                  <div class="hv-turn-head">
                    <span class="hv-turn-name">Kube-Coder</span>
                    <span class="hv-turn-via">via {cli}</span>
                    <span class="hv-typing" role="img" aria-label="Working">
                      <i />
                      <i />
                      <i />
                    </span>
                  </div>
                  <div class="hv-prose hv-prose-muted">Working…</div>
                </div>
              </div>
            )}

            {boardCards}
          </div>
        )}
      </div>

      {chatError.value && <div class="hv-banner hv-banner-error" role="alert">
        {chatError.value}
        {chatError.value.startsWith('Authentication required:') && (
          <> <a href={routeHref('/settings/providers#providers')} target="_blank" rel="noopener noreferrer">Provider settings</a></>
        )}
      </div>}

      {missingKey && (
        <div class="hv-banner hv-banner-warn" role="alert">
          {missingKey}{' '}
          <a
            href={routeHref(PROVIDER_KEYS_PATH)}
            target="_blank"
            rel="noopener noreferrer"
          >
            Open provider settings
          </a>
        </div>
      )}

      {attachError && (
        <div class="hv-banner hv-banner-error" role="alert">
          {attachError}
          <button
            type="button"
            class="hv-banner-x"
            onClick={() => setAttachError(null)}
            aria-label="Dismiss"
          >
            <Icon name="close" size={11} />
          </button>
        </div>
      )}

      {voiceError && (
        <div class="hv-banner hv-banner-error" role="alert">
          {voiceError}
          <button
            type="button"
            class="hv-banner-x"
            onClick={() => setVoiceError(null)}
            aria-label="Dismiss"
          >
            <Icon name="close" size={11} />
          </button>
        </div>
      )}

      <form
        ref={formRef}
        class={`hv-composer${sizer.expanded ? ' is-expanded' : ''}`}
        onKeyDown={(e) => sizer.onKeyDown(e)}
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
        onDrop={(e) => {
          const files = Array.from(e.dataTransfer?.files || []);
          if (files.length) {
            e.preventDefault();
            addFiles(files);
          }
        }}
        onDragOver={(e) => e.preventDefault()}
      >
        {attachments.length > 0 && (
          <div class="hv-attachments">
            {attachments.map((a) => (
              <div
                key={a.id}
                class={`hv-attachment is-${a.status} ${a.kind === 'file' ? 'is-doc' : ''}`}
                title={a.name}
              >
                {a.kind === 'image' && a.previewUrl ? (
                  // The whole thumbnail opens the preview; the ✕ is a separate
                  // sibling button, so removing never opens it.
                  <button
                    type="button"
                    class="hv-attachment-preview"
                    aria-label={`Preview ${a.name}`}
                    onClick={(e) => preview.open(a.id, e.currentTarget as HTMLElement)}
                  >
                    <img src={a.previewUrl} alt="" />
                  </button>
                ) : (
                  <button
                    type="button"
                    class="hv-attachment-doc"
                    aria-label={`Preview ${a.name}`}
                    onClick={(e) => preview.open(a.id, e.currentTarget as HTMLElement)}
                  >
                    <Icon name="files" size={16} />
                    <span class="hv-attachment-name">{a.name}</span>
                  </button>
                )}
                <button
                  type="button"
                  class="hv-attachment-x"
                  onClick={() => removeAttachment(a.id)}
                  title="Remove"
                  aria-label={`Remove ${a.name}`}
                >
                  <Icon name="close" size={10} />
                </button>
              </div>
            ))}
          </div>
        )}
        {showMenu && (
          <SlashMenu
            items={matches}
            activeIndex={Math.min(menuIndex, matches.length - 1)}
            onHover={setMenuIndex}
            onPick={pickCommand}
          />
        )}
        <input
          ref={fileRef}
          type="file"
          accept={ATTACH_ACCEPT}
          multiple
          style={{ display: 'none' }}
          onChange={(e) => {
            const input = e.target as HTMLInputElement;
            addFiles(Array.from(input.files || []));
            input.value = '';
          }}
        />
        <div class="composer-input-row">
        <textarea
          ref={taRef}
          id={composerId}
          class="hv-composer-input"
          aria-label="Message Kube-Coder"
          value={draft}
          placeholder={
            readOnly
              ? 'Read-only workspace — you can still ask about state'
              : working
                ? 'Kube-Coder is working… press Stop to interrupt'
                : listening
                  ? 'Listening… tap the mic again to stop'
                  : 'Message Kube-Coder…  (paste, attach, or / for agent commands)'
          }
          onInput={(e) => onDraftInput((e.target as HTMLTextAreaElement).value)}
          onKeyDown={onKeyDown}
          onPaste={(e) => {
            const files = filesFromClipboard(e.clipboardData);
            if (files.length) {
              e.preventDefault();
              addFiles(files);
            }
          }}
          rows={1}
          disabled={blocked}
        />
          {sizer.showToggle && (
            <ComposerExpandButton expanded={sizer.expanded} onToggle={sizer.toggle} controls={composerId} />
          )}
        </div>
        <div class="hv-composer-bar">
          <div class="hv-composer-tools">
        <button
          type="button"
          class="hv-attach-btn"
          onClick={() => fileRef.current?.click()}
          disabled={blocked}
          title="Attach a file (image, pdf, text, code…)"
          aria-label="Attach a file"
        >
          <Icon name="plus" size={16} />
        </button>
        {slashEnabled && commands.length > 0 && (
          <button
            type="button"
            class="hv-attach-btn hv-slash-btn"
            onClick={() => {
              // Tap-only affordance (mobile): seed the token so the menu opens
              // without a physical `/` key. No-op if a command is already typed.
              if (slashToken(draft) === null) onDraftInput('/');
              setMenuDismissed(false);
              taRef.current?.focus();
            }}
            disabled={blocked}
            title="Slash commands & skills"
            aria-label="Slash commands and skills"
          >
            <span class="hv-slash-glyph">/</span>
          </button>
        )}
        {sttSupported() && !readOnly && (
          <button
            type="button"
            class={`hv-attach-btn hv-mic-btn ${listening ? 'is-listening' : ''}`}
            onClick={toggleMic}
            disabled={blocked}
            title={listening ? 'Stop recording' : 'Dictate a message (push to talk)'}
            aria-label={listening ? 'Stop recording' : 'Dictate a message'}
            aria-pressed={listening}
          >
            <Icon name="mic" size={16} />
          </button>
        )}
          </div>
          <span class="hv-composer-hint" aria-hidden="true">
            <kbd>↵</kbd> send <span class="hv-composer-hint-sep">·</span> <kbd>⇧↵</kbd> newline
          </span>
        {working ? (
          <Button
            type="button"
            variant="danger"
            onClick={() => void stopMessage()}
            disabled={stopping.value}
            title="Stop execution"
          >
            <Icon name="close" size={12} /> {stopping.value ? 'Stopping…' : 'Stop'}
          </Button>
        ) : (
          <Button
            type="submit"
            variant="primary"
            disabled={blocked || !canSend}
            title={pendingSend !== null ? 'Sends when the upload finishes' : 'Send (Enter)'}
          >
            <Icon name="play" size={12} /> {pendingSend !== null ? 'Uploading…' : 'Send'}
          </Button>
        )}
        </div>
      </form>
      {preview.lightbox}
    </div>
  );
}
