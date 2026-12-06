import { useEffect, useId, useRef, useState } from 'preact/hooks';
import type { TaskStatus, PendingPrompt, PromptOption } from '../../api/tasks';
import { getTask, sendTaskKey } from '../../api/tasks';
import { sendFollowup } from '../../store/tasks';
import { pushToast } from '../../store/ui';
import { Button } from '../../components/primitives/Button';
import { Icon } from '../../components/Icon';
import { serverMode } from '../../store/server-mode';
import { TerminalPane } from './TerminalPane';
import { getSessionSignals, type DraftAttachment } from './sessionSignals';
import { imagesFromClipboard, isImageFile, uploadTaskImage, screenDuplicates } from './imageAttach';
import { useAttachmentPreview, type PreviewItem } from '../../components/composer/AttachmentLightbox';
import { useComposerSize } from '../../components/composer/useComposerSize';
import { ComposerExpandButton } from '../../components/composer/ComposerExpandButton';
import { pushUploadError } from '../../store/uploadErrors';
import { isAliveStatus } from '../../util/taskStatus';

export interface MessageChatProps {
  taskId: string;
  status: TaskStatus;
  /** Optional human-readable task name for the header line. */
  taskName?: string | null;
}

/** How often the Send-message tab re-checks the live screen for an interactive
 *  prompt while the task is running. The global task poll is SSE-gated to a slow
 *  fallback (~45s), so we run a focused check here — only while this tab is
 *  mounted and visible — to surface quick-reply buttons within a few seconds. */
const PROMPT_POLL_MS = 4000;

/** Validate the server's (untrusted-shape) pending_prompt into a PendingPrompt,
 *  or null. Anything malformed → null so the plain composer stays in control.
 *  Exported for unit tests. */
export function readPendingPrompt(p: unknown): PendingPrompt | null {
  if (!p || typeof p !== 'object') return null;
  const o = p as Record<string, unknown>;
  if (o.kind !== 'choice' && o.kind !== 'yesno') return null;
  if (!Array.isArray(o.options)) return null;
  const options: PromptOption[] = [];
  for (const raw of o.options) {
    if (!raw || typeof raw !== 'object') continue;
    const { index, label } = raw as Record<string, unknown>;
    const okIndex = typeof index === 'number' || typeof index === 'string';
    if (!okIndex || typeof label !== 'string') continue;
    options.push({ index, label });
  }
  if (options.length < 2) return null;
  const question = typeof o.question === 'string' ? o.question : null;
  return { kind: o.kind, question, options };
}

/**
 * Send-message tab. Embeds the live ttyd terminal directly (same attach the
 * Session tab uses) so the user sees the real session — including the
 * auto-detected link badge TerminalPane renders — and pairs it with a friendly
 * composer box below. Typing in the box and hitting Send posts a follow-up to
 * the tmux session; the result streams back in the embedded terminal. This is
 * the mobile-friendly path: composing in a normal <textarea> beats typing into
 * the ttyd iframe on a phone.
 *
 * Images can be pasted (Cmd/Ctrl+V), dropped, or picked via the image button
 * (issue #179). Each is uploaded to the task's attachments dir and its saved
 * absolute path is appended to the outgoing prompt so Claude Code reads it —
 * see imageAttach.ts for why the tmux text path can't carry image bytes.
 */
export function MessageChat({ taskId, status }: MessageChatProps) {
  // Treat "waiting-for-input" as alive too — the task is paused on a prompt and
  // sending a follow-up is exactly how the user unblocks it.
  const isRunning = isAliveStatus(status);

  // Draft state (text + attachment chips) lives in the per-task session-signal
  // store, NOT component state: TaskDetail unmounts this component on every
  // tab switch, and losing a half-composed message when hopping to Session
  // and back was issue #391. Reading .value in render subscribes the
  // component, so these behave exactly like useState during a session.
  // Preview object URLs are revoked on remove/clear/send — deliberately not
  // on unmount, or thumbnails would break when the user returns to the tab.
  const session = getSessionSignals(taskId);
  const msg = session.draftText.value;
  const attachments = session.draftAttachments.value;
  const setMsg = (v: string) => { session.draftText.value = v; };
  const setAttachments = (fn: (a: DraftAttachment[]) => DraftAttachment[]) => {
    session.draftAttachments.value = fn(session.draftAttachments.value);
  };

  const [busy, setBusy] = useState(false);
  const [prompt, setPrompt] = useState<PendingPrompt | null>(null);
  const [interrupting, setInterrupting] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const paneRef = useRef<HTMLDivElement | null>(null);
  const formRef = useRef<HTMLFormElement | null>(null);
  const inputId = useId();

  // Same composer behaviour as the Hypervisor chat: auto-grow to a share of
  // this pane, then scroll; an expand toggle for long replies. The terminal
  // above simply gets shorter (ttyd refits itself).
  const sizer = useComposerSize({ textareaRef: inputRef, paneRef, composerRef: formRef, value: msg });

  // Poll the task's live screen for an interactive prompt (numbered permission
  // menu / yes-no) so we can render quick-reply buttons. Only runs while the
  // task is alive and this tab is visible; a static screen keeps returning the
  // same prompt, and it clears the moment the task moves on. Fail-safe: any
  // fetch error keeps the last state rather than flashing buttons off.
  useEffect(() => {
    if (!isRunning) {
      setPrompt(null);
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      if (typeof document === 'undefined' || !document.hidden) {
        try {
          const t = await getTask(taskId);
          if (!cancelled) setPrompt(readPendingPrompt(t.pending_prompt));
        } catch {
          /* transient fetch error — keep the last known prompt */
        }
      }
      if (!cancelled) timer = setTimeout(tick, PROMPT_POLL_MS);
    };
    void tick();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [taskId, isRunning]);

  const readOnly = serverMode.value.readOnly;
  const uploading = attachments.some((a) => a.status === 'uploading');
  const readyImages = attachments.filter((a) => a.status === 'ready' && a.path);
  const canSend = !busy && !uploading && !readOnly && (!!msg.trim() || readyImages.length > 0);

  // Receive clipboard text from the TaskBar "Paste from clipboard" action and
  // drop it into the composer (appending to whatever's already typed) so the
  // user can review before sending.
  const paste = session.pasteRequest.value;
  const lastPasteNonce = useRef<number>(paste?.nonce ?? 0);
  useEffect(() => {
    if (!paste || paste.nonce === lastPasteNonce.current) return;
    lastPasteNonce.current = paste.nonce;
    const m = session.draftText.value;
    setMsg(m ? `${m}${m.endsWith('\n') ? '' : '\n'}${paste.text}` : paste.text);
    inputRef.current?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paste]);

  // Receive clipboard IMAGES from the same toolbar "Paste" action and run them
  // through the normal attach flow (upload → chip), matching a direct paste.
  const imgPaste = session.imagePasteRequest.value;
  const lastImgPasteNonce = useRef<number>(imgPaste?.nonce ?? 0);
  useEffect(() => {
    if (!imgPaste || imgPaste.nonce === lastImgPasteNonce.current) return;
    lastImgPasteNonce.current = imgPaste.nonce;
    addImageFiles(imgPaste.files);
    // addImageFiles is a stable function declaration; deps intentionally track
    // only the paste request (mirrors the text pasteRequest effect above).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [imgPaste]);

  // Upload each image and track it as a chip. Runs uploads in parallel; each
  // chip flips uploading → ready|error independently.
  function addImageFiles(files: File[]) {
    const imgs = files.filter(isImageFile);
    if (!imgs.length) return;
    if (readOnly) {
      pushToast('Read-only public demo — attachments are disabled.', { kind: 'warn' });
      return;
    }
    // Skip a byte-identical re-paste of an image that is already attached.
    // Read the store, not the render closure: the toolbar Paste arrives via
    // an effect and two pastes can land before a re-render.
    screenDuplicates(imgs, session.draftAttachments.value.map((a) => a.file), {
      accept: (fresh) => fresh.forEach(attachImage),
      duplicate: (f) => pushToast(`Already attached: ${f.name || 'pasted image'}`, { kind: 'info', ttl: 2500 }),
    });
  }

  function attachImage(file: File) {
    const id = `${Date.now().toString(36)}-${Math.round(Math.random() * 1e9).toString(36)}`;
    const previewUrl = URL.createObjectURL(file);
    const att: DraftAttachment = { id, name: file.name || 'pasted image', previewUrl, file, status: 'uploading' };
    setAttachments((a) => [...a, att]);
    void (async () => {
      try {
        const path = await uploadTaskImage(taskId, file);
        setAttachments((a) => a.map((x) => (x.id === id ? { ...x, path, status: 'ready' } : x)));
      } catch (err) {
        setAttachments((a) => a.map((x) => (x.id === id ? { ...x, status: 'error' } : x)));
        pushUploadError(err, 'Image upload failed');
      }
    })();
  }

  function removeAttachment(id: string) {
    setAttachments((a) => {
      const gone = a.find((x) => x.id === id);
      if (gone) URL.revokeObjectURL(gone.previewUrl);
      return a.filter((x) => x.id !== id);
    });
  }

  const imageItems: PreviewItem[] = attachments.map((a) => ({ id: a.id, name: a.name, src: a.previewUrl, size: a.file?.size }));
  const preview = useAttachmentPreview(imageItems, {
    onRemove: removeAttachment,
    fallbackFocus: () => inputRef.current,
  });

  function clearAttachments() {
    for (const a of session.draftAttachments.value) URL.revokeObjectURL(a.previewUrl);
    setAttachments(() => []);
  }

  function onPaste(e: ClipboardEvent) {
    const imgs = imagesFromClipboard(e.clipboardData);
    if (!imgs.length) return; // let normal text paste through
    e.preventDefault(); // don't also dump the image's binary into the textarea
    addImageFiles(imgs);
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setDragOver(false);
    const files = e.dataTransfer ? Array.from(e.dataTransfer.files) : [];
    if (files.some(isImageFile)) addImageFiles(files);
  }

  function onDragOver(e: DragEvent) {
    // Only light up for actual file drags, not text selections.
    if (!e.dataTransfer || !Array.from(e.dataTransfer.types).includes('Files')) return;
    e.preventDefault();
    setDragOver(true);
  }

  function onPickImages(e: Event) {
    const input = e.target as HTMLInputElement;
    const files = input.files ? Array.from(input.files) : [];
    if (files.length) addImageFiles(files);
    input.value = ''; // let the same file be picked again later
  }

  async function onSend(e: Event) {
    e.preventDefault();
    if (!canSend) return;
    const text = msg.trim();
    // Append each uploaded image's absolute path on its own line — Claude Code
    // detects the path and reads the image as vision input.
    const paths = readyImages.map((a) => a.path as string);
    const finalText = [text, ...paths].filter(Boolean).join('\n');
    if (!finalText) return;
    setBusy(true);
    setMsg('');
    clearAttachments();
    sizer.collapse();
    try {
      await sendFollowup(taskId, finalText);
    } finally {
      setBusy(false);
    }
  }

  // Tapping a quick-reply button sends the option's key ("2", "y", …) as a
  // normal follow-up (submit=true) — the same POST /message path typing would
  // use. Hide the buttons immediately (optimistic); the next poll confirms the
  // task moved on. See the parser in server.py for how options are detected.
  async function onChoose(opt: PromptOption) {
    if (busy || readOnly) return;
    setBusy(true);
    setPrompt(null);
    try {
      await sendFollowup(taskId, String(opt.index));
    } finally {
      setBusy(false);
    }
  }

  async function onInterrupt() {
    if (status !== 'running' || readOnly || interrupting) return;
    setInterrupting(true);
    try {
      const res = await sendTaskKey(taskId, 'escape');
      // Distinguish "Escape sent" from "the turn had already finished". Both
      // are successes; saying the same thing for both makes the button feel
      // like it worked when there was nothing to work on.
      if (res?.delivered) pushToast('Interrupt sent', { kind: 'warn' });
      else pushToast('Nothing to interrupt — the turn had already finished', { kind: 'info' });
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Interrupt failed', { kind: 'danger' });
    } finally {
      setInterrupting(false);
    }
  }

  function onKey(e: KeyboardEvent) {
    // Cmd/Ctrl+Enter sends; plain Enter inserts a newline.
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      void onSend(e);
    }
  }

  return (
    <div class="mc" ref={paneRef}>
      <div class="mc-term">
        <TerminalPane taskId={taskId} />
      </div>

      <form
        ref={formRef}
        class={`mc-composer${dragOver ? ' mc-composer--dragover' : ''}`}
        onKeyDown={(e) => sizer.onKeyDown(e)}
        onSubmit={onSend}
        onDrop={onDrop}
        onDragOver={onDragOver}
        onDragLeave={() => setDragOver(false)}
      >
        {prompt && !readOnly && (
          <div class="mc-choice" role="group" aria-label="Quick reply choices">
            {prompt.question && <div class="mc-choice-q">{prompt.question}</div>}
            <div class="mc-choice-opts">
              {prompt.options.map((o) => (
                <button
                  key={String(o.index)}
                  type="button"
                  class="mc-choice-opt"
                  disabled={busy}
                  onClick={() => void onChoose(o)}
                >
                  <span class="mc-choice-num">{o.index}</span>
                  <span class="mc-choice-text">{o.label}</span>
                </button>
              ))}
            </div>
            <div class="mc-choice-hint">Or type your own reply below.</div>
          </div>
        )}

        {attachments.length > 0 && (
          <div class="mc-attachments">
            {attachments.map((a) => (
              <div
                key={a.id}
                class={`mc-chip mc-chip--${a.status}`}
                title={a.status === 'error' ? 'Upload failed' : a.name}
              >
                <button
                  type="button"
                  class="mc-chip-preview"
                  aria-label={`Preview ${a.name}`}
                  onClick={(e) => preview.open(a.id, e.currentTarget as HTMLElement)}
                >
                  <img class="mc-chip-thumb" src={a.previewUrl} alt="" />
                </button>
                {a.status === 'uploading' && <span class="mc-chip-spinner" />}
                {a.status === 'error' && <span class="mc-chip-badge">!</span>}
                <button
                  type="button"
                  class="mc-chip-remove"
                  title="Remove"
                  aria-label={`Remove ${a.name}`}
                  onClick={() => removeAttachment(a.id)}
                >
                  <Icon name="close" size={11} />
                </button>
              </div>
            ))}
          </div>
        )}

        <div class="composer-input-row">
        <textarea
          ref={inputRef}
          id={inputId}
          class="mc-input"
          aria-label="Reply to the assistant"
          placeholder={
            readOnly
              ? 'Read-only public demo — sending follow-ups is disabled.'
              : isRunning
                ? (status === 'waiting-for-input'
                    ? 'Task is waiting for your input — reply here. (⌘/Ctrl+Enter to send)'
                    : 'Reply to the assistant…  Paste or drop an image to attach. (⌘/Ctrl+Enter to send)')
                : 'Task is no longer running; replies will be queued.'
          }
          value={msg}
          onInput={(e) => setMsg((e.target as HTMLTextAreaElement).value)}
          onKeyDown={onKey}
          onPaste={onPaste}
          // rows is just the floor — CSS min-height drives the resting height
          // so it can collapse to a single line on mobile (maximizing the
          // terminal viewport) while staying multi-line on desktop; it then
          // auto-grows with the draft (useComposerSize).
          rows={1}
          disabled={busy || readOnly}
        />
          {sizer.showToggle && (
            <ComposerExpandButton expanded={sizer.expanded} onToggle={sizer.toggle} controls={inputId} />
          )}
        </div>
        <div class="mc-composer-actions">
          <span class="muted mc-hint">
            {uploading ? 'Uploading image…' : 'Sent as a follow-up to the live session above.'}
          </span>
          <div class="mc-composer-buttons">
            <input
              ref={fileRef}
              type="file"
              accept="image/*"
              multiple
              class="mc-file-input"
              onChange={onPickImages}
            />
            <Button
              type="button"
              variant="ghost"
              size="sm"
              iconOnly
              disabled={busy || readOnly}
              title="Attach image"
              onClick={() => fileRef.current?.click()}
            >
              <Icon name="image" size={14} />
            </Button>
            {status === 'running' && (
              <Button
                type="button"
                variant="danger"
                size="sm"
                disabled={interrupting || readOnly}
                title="Interrupt the current assistant turn"
                onClick={onInterrupt}
              >
                <Icon name="close" size={12} /> Stop
              </Button>
            )}
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={!canSend}
              title="Send (⌘/Ctrl+Enter)"
            >
              <Icon name="play" size={12} /> Send
            </Button>
          </div>
        </div>
      </form>
      {preview.lightbox}
    </div>
  );
}
