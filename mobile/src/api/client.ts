/**
 * Typed API client for the kube-coder workspace backend (server.py).
 *
 * Auth: a Bearer token (config.token) is attached to every request. The base
 * URL is config.host, pointing at the workspace's OAuth-free ingress
 * (charts/workspace/templates/ingress-claude-api.yaml, broadened to also serve
 * /api/memory, /metrics and /health for the mobile client).
 *
 * In demo mode (config.mock) every call resolves from src/mock instead of the
 * network, so the screenshot/web build renders a full UI with no workspace.
 *
 * SSE is intentionally not used: EventSource can't send an Authorization
 * header, so screens poll getTaskOutput()/listTasks() on an interval — the
 * same fallback the dashboard SPA uses when the event stream is unavailable.
 * The desktop app (#833) is the exception: its Rust core holds the stream with
 * the header and forwards events (src/store/liveEvents.ts), and every request
 * goes through that core rather than `fetch` (./transport).
 */
import { invoke, isDesktop } from '../desktop/bridge';
import { getConfig } from '../store/config';
import { reportAwake, reportDown } from '../store/workspaceState';
import { normStatus } from '../util/taskStatus';
import { validateHost } from '../util/urlPolicy';
import { classifyDown, DOWN_MESSAGES, SLEEPING, UNREACHABLE } from '../util/workspaceReach';
import {
  mockApps,
  mockDesktop,
  mockFileListing,
  mockFilePreview,
  mockHealth,
  mockMemory,
  mockMetrics,
  mockMissionQueue,
  mockPreviewControl,
  mockPreviewSend,
  mockPreviewState,
  mockSkills,
  mockTaskDetail,
  mockTasks,
  mockWorkdirs,
  mockProjects,
  mockProjectBrief,
  mockFeed,
  mockWebhooks,
  mockCrons,
  mockPageWatches,
  mockDocsManifest,
  mockDocsPage,
  mockBoards,
  mockBoardReview,
  mockBoardRecent,
  mockBoardStanding,
  mockDecideBoardItem,
  mockMarkFeedRead,
  mockWorktreeDiff,
  mockWorktreeView,
  mockScans,
  mockScanDetail,
  mockScanReport,
  mockScanTargets,
  mockScanConnection,
  mockSleep,
  wakeMockWorkspace,
  mockCreateScan,
  mockDeleteFile,
  mockDismissFeed,
  mockFeedUnread,
  mockListScans,
  mockRenameFile,
  mockReplyToBuild,
  mockSetDisposition,
  mockStartBuild,
  mockStopScan,
  mockTickBuilds,
} from '../mock/mockData';
import {
  demoCreateThread,
  demoDelete,
  demoListThreads,
  demoRename,
  demoRestore,
  demoSendMessage,
  demoSetModel,
  demoStop,
  demoThreadDetail,
} from '../mock/demoChat';
import { mockLinkedWork } from '../mock/linkedWork';
import {
  DEMO_GATEWAY_PROVIDERS,
  demoCreateGatewayLink,
  demoDeleteGatewayCredentials,
  demoDeleteGatewayLink,
  demoDeleteMcp,
  demoDeleteProviderKey,
  demoGatewayCredentials,
  demoGatewayLinks,
  demoGenerateSshKey,
  demoInstallHarness,
  demoListHarnesses,
  demoGithubStatus,
  demoListMcp,
  demoPutGatewayCredentials,
  demoProviderKeys,
  demoRolling,
  demoRunUpdate,
  demoSaveMcp,
  demoSetGitConfig,
  demoSetProviderKey,
  demoTestGateway,
  demoWorkspaceVersion,
} from '../mock/demoSettings';
import { DEMO_IMAGE_URI } from '../mock/demoImage';
import type {
  AppEntry,
  DesktopItem,
  DesktopItemDraft,
  FileListing,
  FilePreview,
  Health,
  WorkspaceMode,
  HypervisorConfig,
  HypervisorThread,
  HypervisorThreadDetail,
  LaunchResult,
  MemoryRecord,
  Metrics,
  MissionCard,
  MissionPulse,
  MissionQueue,
  PreviewControlAction,
  PreviewControlResult,
  PreviewSendResult,
  PreviewState,
  GatewayProviderSpec,
  GatewayCredentialsView,
  GatewayLink,
  GatewayPairingCode,
  SkillRecord,
  TaskDetail,
  TaskSummary,
  WorkdirOption,
  Project,
  ProjectBrief,
  FeedItem,
  FeedKind,
  CreateCronInput,
  CreatePageWatchInput,
  PageWatchRecord,
  CreateWebhookInput,
  CronRecord,
  DocsManifest,
  DocsPage,
  BoardSummary,
  BoardMetrics,
  BoardReviewGroup,
  BoardRecentRow,
  BoardReviewItem,
  BoardStanding,
  WebhookRecord,
  TaskWorktreeView,
  WorktreeDiff,
  ScanSummary,
  ScanDetail,
  ScanTarget,
  ScanMode,
  ScanConnection,
} from './types';
import { desktopFetch, type ResponseLike, type WorkspaceInit } from './transport';

export class ApiError extends Error {
  status: number;
  /** The server's stable error code when it sends one (`dirty`, `live`,
   *  `worktree_cap`, …) — switch on this, never on the message. */
  code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

interface ReqOpts {
  method?: string;
  body?: unknown;
  query?: Record<string, string | number | undefined>;
  /** A keeper route (#728): its answer says nothing about the workspace pod. */
  keeper?: boolean;
}

function buildUrl(host: string, path: string, query?: ReqOpts['query']): string {
  const base = host.replace(/\/+$/, '');
  let url = `${base}${path}`;
  if (query) {
    const qs = Object.entries(query)
      .filter(([, v]) => v !== undefined && v !== '')
      .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
      .join('&');
    if (qs) url += `?${qs}`;
  }
  return url;
}

// A stalled connection should fail visibly, not spin forever — polling screens
// recover on the next tick, and one-shot actions surface a real error.
const REQUEST_TIMEOUT_MS = 15000;

/** `fetch` for a workspace URL — or, in the desktop app, the desktop core,
 *  which holds the real token and refuses any other host (./transport). */
const workspaceFetch: (url: string, init: WorkspaceInit) => Promise<ResponseLike> = isDesktop()
  ? desktopFetch(invoke, () => getConfig().host)
  : (url, init) => fetch(url, init as RequestInit);

async function request<T>(path: string, opts: ReqOpts = {}): Promise<T> {
  const { host, token } = getConfig();
  if (!host || !token) throw new ApiError('Not configured', 0);
  // Defense in depth: never attach the Bearer token to a host the transport
  // policy rejects (non-loopback cleartext, etc.), even if a stale/forced host
  // slipped past onboarding validation.
  const policy = validateHost(host, 'workspace');
  if (!policy.ok) throw new ApiError(policy.reason ?? 'Insecure host', 0);
  const url = buildUrl(host, path, opts.query);
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), REQUEST_TIMEOUT_MS);
  let res: ResponseLike;
  try {
    res = await workspaceFetch(url, {
      method: opts.method ?? 'GET',
      headers: {
        Accept: 'application/json',
        Authorization: `Bearer ${token}`,
        ...(opts.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      // RN fetch auto-follows redirects and hides the intermediate Location, so
      // we can't inspect a hop to strip the token or block a downgrade. Take the
      // strict route on credentialed calls: refuse to follow ANY redirect. These
      // JSON endpoints answer 200 directly; a 3xx here is unexpected and would
      // risk moving the token to another (or cleartext) origin.
      redirect: 'manual',
      signal: abort.signal,
    });
  } catch (e) {
    const aborted = (e as Error).name === 'AbortError';
    throw new ApiError(aborted ? 'Request timed out' : `Network error: ${(e as Error).message}`, 0);
  } finally {
    clearTimeout(timer);
  }
  if (res.type === 'opaqueredirect' || (res.status >= 300 && res.status < 400)) {
    throw new ApiError(
      'Refusing to follow a redirect on an authenticated request (possible downgrade or cross-origin hop).',
      res.status || 0,
    );
  }
  const isJson = (res.headers.get('Content-Type') || '').includes('application/json');
  const parsed: unknown = isJson ? await res.json().catch(() => null) : await res.text();
  // A sleeping/stopped workspace never answers itself: the ingress (or the
  // keeper) does. Report it app-wide and throw an error screens can recognise.
  const down = res.ok ? null : classifyDown(res.status, isJson, parsed);
  if (down) {
    reportDown(down);
    throw new ApiError(DOWN_MESSAGES[down], res.status, down);
  }
  if (!opts.keeper) reportAwake();
  if (!res.ok) {
    const msg =
      parsed && typeof parsed === 'object' && 'error' in parsed
        ? String((parsed as { error: unknown }).error)
        : `${res.status} ${res.statusText}`;
    const code =
      parsed && typeof parsed === 'object' && typeof (parsed as { code?: unknown }).code === 'string'
        ? (parsed as { code: string }).code
        : undefined;
    throw new ApiError(msg, res.status, code);
  }
  return parsed as T;
}

const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));

// ---- Connection validation -------------------------------------------------

/** Cheap authed call used by onboarding to validate host + token. */
export async function ping(): Promise<boolean> {
  if (getConfig().mock) return true;
  await request<{ tasks?: unknown }>('/api/claude/tasks');
  return true;
}

/** Code from the dashboard's "Open in app" link was used, expired or replaced. */
export const PAIRING_EXPIRED = 'This link has expired. Open it again from Settings → Mobile app.';

/**
 * Trades a one-time "Open in app" code for the workspace's API token (#963).
 * Phones only (the desktop core reaches nothing but the connected host). No
 * Authorization header: the code is the credential, and no saved token may
 * travel to a host the person has only just been shown.
 */
export async function claimPairing(host: string, code: string): Promise<string> {
  const policy = validateHost(host, 'workspace');
  if (!policy.ok) throw new ApiError(policy.reason ?? 'Insecure host', 0);
  const base = policy.url ?? host;
  const unreachable = `Couldn't reach ${base.replace(/^https?:\/\//i, '')}. Try again.`;
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), REQUEST_TIMEOUT_MS);
  let res: Response;
  try {
    res = await fetch(buildUrl(base, '/api/claude/auth/pair/claim'), {
      method: 'POST',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ code }),
      redirect: 'manual',
      signal: abort.signal,
    });
  } catch {
    throw new ApiError(unreachable, 0, 'unreachable');
  } finally {
    clearTimeout(timer);
  }
  const data: unknown = await res.json().catch(() => null);
  const body = data && typeof data === 'object' ? (data as { code?: unknown; token?: unknown }) : {};
  if (res.status === 410 || body.code === 'pairing_expired') {
    throw new ApiError(PAIRING_EXPIRED, 410, 'pairing_expired');
  }
  if (!res.ok || typeof body.token !== 'string' || !body.token) {
    throw new ApiError(unreachable, res.status, 'unreachable');
  }
  return body.token;
}

// ---- Tasks -----------------------------------------------------------------

// The server (and the dashboard SPA) name the task id `task_id`; the app uses
// `id` internally. Adapt the server shape here so the screens + mock data stay
// on one consistent shape. Without this, `id` is undefined → list keys break and
// the detail fetch hits /api/claude/tasks/ (empty id) → 404 → stuck loading.
//
// Status is also normalized to the app's canonical set: the server emits
// `waiting-for-input` / `completed`, but the status pill + the "active"
// (can-send-a-message) checks expect `waiting` / `done`.
function withId<T extends { id?: string; task_id?: string; status?: string }>(
  t: T,
): T & { id: string; status: string } {
  return { ...t, id: t.task_id ?? t.id ?? '', status: normStatus(t.status) };
}

export async function listTasks(): Promise<TaskSummary[]> {
  if (getConfig().mock) {
    await delay(120);
    mockTickBuilds();
    return mockTasks.map((t) => ({ ...t }));
  }
  const data = await request<{ tasks?: TaskSummary[] } | TaskSummary[]>('/api/claude/tasks');
  const list = Array.isArray(data) ? data : data.tasks ?? [];
  return list.map(withId);
}

export async function getTask(id: string): Promise<TaskDetail> {
  if (getConfig().mock) {
    await delay(80);
    const d = mockTaskDetail(id);
    if (!d) throw new ApiError('Task not found', 404);
    return d;
  }
  return withId(await request<TaskDetail>(`/api/claude/tasks/${id}`));
}

export async function getTaskOutput(id: string, tail = 200): Promise<string> {
  if (getConfig().mock) {
    await delay(80);
    return mockTaskDetail(id)?.output ?? '';
  }
  // ansi=1 keeps the SGR color escapes; the detail view parses + cleans them
  // (util/ansi → parseAnsiLines: colored spans, divider rules + blank runs dropped).
  const data = await request<{ output?: string } | string>(`/api/claude/tasks/${id}/output`, {
    query: { tail, ansi: 1 },
  });
  return typeof data === 'string' ? data : data.output ?? '';
}

/** Send one control key (shift-tab, escape, up, down, enter, ctrl-c, …) to the
 * live session — for the mobile key bar (no physical keyboard). */
export async function sendKey(id: string, key: string): Promise<void> {
  if (getConfig().mock) {
    await delay(60);
    return;
  }
  await request(`/api/claude/tasks/${id}/key`, { method: 'POST', body: { key } });
}

/** Point the workspace's shared ttyd entrypoint at this task's tmux session
 * (writes the one-shot pending file terminal-entry.sh claims). Call right
 * before mounting the terminal WebView. session_ready=false ⇒ the tmux
 * session is gone (finished task) and the caller should render the archived
 * output instead. */
export async function prepareTerminal(
  id: string,
): Promise<{ ok: boolean; session?: string; session_ready?: boolean }> {
  if (getConfig().mock) {
    await delay(80);
    return { ok: true, session: `claude-${id}`, session_ready: false };
  }
  return request(`/api/claude/tasks/${id}/prepare-terminal`, { method: 'POST', body: {} });
}

/**
 * URL + headers for embedding the live ttyd terminal in a WebView — same
 * session-cookie bootstrap as appEmbedSource, landing on /api/terminal-proxy/
 * (server.py's fixed proxy to ttyd:7681). Cache-busted so ttyd re-runs its
 * entrypoint (which attaches the pending tmux session) on every mount.
 */
export function terminalEmbedSource(): { uri: string; headers: Record<string, string> } {
  const { host, token } = getConfig();
  const next = encodeURIComponent(`/api/terminal-proxy/?t=${Date.now()}`);
  return {
    uri: `${host.replace(/\/+$/, '')}/api/claude/apps/session?next=${next}`,
    headers: { Authorization: `Bearer ${token}` },
  };
}

/** The workspace operator's identity, for the Desktop masthead. Resolves the
 *  gh CLI login (or the configured git user name); returns null on any error
 *  so the header can degrade to a neutral label instead of throwing. */
export interface GithubStatus {
  ssh?: { configured?: boolean; key_type?: string; key_fingerprint?: string; public_key?: string };
  gh_cli?: { installed?: boolean; authenticated?: boolean; username?: string | null };
  git_config?: { user_name?: string; user_email?: string };
}

export async function githubDisplayName(): Promise<string | null> {
  if (getConfig().mock) return demoGithubStatus().gh_cli?.username ?? null;
  try {
    const s = await request<GithubStatus>('/api/github/status');
    return s?.gh_cli?.username?.trim() || s?.git_config?.user_name?.trim() || null;
  } catch {
    return null;
  }
}

// ---- Git identity & SSH ----------------------------------------------------
// The Settings > GitHub & SSH card. Backs onto the same endpoints as the web
// dashboard's GitSection: /api/github/status (nested payload above), POST
// /api/github/config (set name+email) and POST /api/github/ssh/generate.

/** Full GitHub/SSH/identity status. Unlike githubDisplayName() this surfaces
 *  the whole payload so the Settings card can render SSH + identity state. */
export async function getGithubStatus(): Promise<GithubStatus> {
  if (getConfig().mock) {
    await delay(80);
    return demoGithubStatus();
  }
  return request<GithubStatus>('/api/github/status');
}

/** Persist git user.name / user.email globally on the workspace. */
export async function setGitConfig(name: string, email: string): Promise<void> {
  if (getConfig().mock) {
    await delay(150);
    demoSetGitConfig(name, email);
    return;
  }
  await request('/api/github/config', { method: 'POST', body: { name, email } });
}

/** Register this device's Expo push token so the workspace can send high-signal
 *  alerts (an agent waiting on you, a decision) to the phone. Idempotent. */
export async function registerPushToken(
  token: string,
  platform: 'ios' | 'android',
): Promise<void> {
  if (getConfig().mock) return;
  await request('/api/push/register', { method: 'POST', body: { token, platform, workspace_host: getConfig().host } });
}

/** Drop this device's push token (on disconnect). Idempotent. */
export async function unregisterPushToken(token: string): Promise<void> {
  if (getConfig().mock) return;
  await request('/api/push/unregister', { method: 'POST', body: { token } });
}

/** Generate a fresh ed25519 key pair (overwrites any existing one) and return
 *  the refreshed SSH status, including the new public key to add to GitHub. */
export async function generateSshKey(email: string): Promise<GithubStatus['ssh']> {
  if (getConfig().mock) {
    await delay(300);
    return demoGenerateSshKey(email);
  }
  return request<NonNullable<GithubStatus['ssh']>>('/api/github/ssh/generate', {
    method: 'POST',
    body: { email },
  });
}

export async function createTask(input: {
  prompt: string;
  workdir?: string;
  assistant?: string;
  /** Run in an isolated git worktree on its own branch and port (#701). */
  isolate?: boolean;
  /** With isolate: continue in this worktree instead of a fresh one. */
  worktree_slug?: string;
}): Promise<TaskSummary> {
  if (getConfig().mock) {
    await delay(150);
    const t: TaskSummary = {
      id: Math.random().toString(36).slice(2, 8),
      prompt: input.prompt,
      status: 'running',
      assistant: input.assistant ?? 'claude',
      workdir: input.workdir ?? '/home/dev',
      created_at: Math.floor(Date.now() / 1000),
    };
    mockTasks.unshift(t);
    mockStartBuild(t.id);
    return t;
  }
  return withId(await request<TaskSummary>('/api/claude/tasks', { method: 'POST', body: input }));
}

/** Candidate working directories for the new-chat/new-task pickers — the
 *  top-level folders under /home/dev, same /api/workspace/dirs endpoint the
 *  web Build tab and Hypervisor Folder picker use. */
export async function listWorkspaceDirs(): Promise<WorkdirOption[]> {
  if (getConfig().mock) {
    await delay(80);
    return [...mockWorkdirs];
  }
  const d = await request<{ dirs?: WorkdirOption[] }>('/api/workspace/dirs');
  return d.dirs ?? [];
}

export async function sendMessage(id: string, prompt: string): Promise<void> {
  if (getConfig().mock) {
    await delay(120);
    const t = mockTasks.find((x) => x.id === id);
    if (t) {
      t.status = 'running';
      t.waiting_for_input = false;
    }
    mockReplyToBuild(id, prompt);
    return;
  }
  await request(`/api/claude/tasks/${id}/message`, { method: 'POST', body: { prompt, submit: true } });
}

// Claude Code keys an image's type off the file EXTENSION, not magic bytes
// (anthropics/claude-code#35866), so uploads are saved with an extension that
// matches the picked asset's MIME type (falling back to its filename, then jpg).
const IMAGE_MIME_EXT: Record<string, string> = {
  'image/png': 'png',
  'image/jpeg': 'jpg',
  'image/jpg': 'jpg',
  'image/webp': 'webp',
  'image/gif': 'gif',
  'image/heic': 'heic',
  'image/heif': 'heif',
  'image/bmp': 'bmp',
  'image/tiff': 'tiff',
};

function imageExt(mime?: string, fileName?: string | null, uri?: string): string {
  const m = mime?.toLowerCase();
  if (m && IMAGE_MIME_EXT[m]) return IMAGE_MIME_EXT[m];
  for (const candidate of [fileName, uri?.split('?')[0]]) {
    const dot = candidate?.match(/\.([a-z0-9]+)$/i);
    if (dot) return dot[1].toLowerCase();
  }
  return 'jpg';
}

let _imgSeq = 0;

// Large iPhone photos over cellular can exceed the 30s default — give binary
// uploads a 2-minute window (matching mobile web, which has no short cap).
const UPLOAD_TIMEOUT_MS = 120_000;
const UPLOAD_RETRY_DELAY_MS = 400;

function isTransientUploadStatus(status: number): boolean {
  return status === 0 || status === 408 || status === 502 || status === 503 || status === 504;
}

async function readAssetBlob(asset: { uri: string; file?: Blob }): Promise<Blob> {
  if (asset.file && asset.file.size > 0) return asset.file;
  let blob: Blob;
  try {
    const fileResp = await fetch(asset.uri);
    if ('ok' in fileResp && fileResp.ok === false) {
      throw new Error(`HTTP ${fileResp.status}`);
    }
    blob = await fileResp.blob();
  } catch (e) {
    throw new ApiError(`Could not read image: ${(e as Error).message}`, 0);
  }
  if (!blob || blob.size === 0) {
    throw new ApiError('Selected image was empty — please try picking it again.', 0);
  }
  return blob;
}

function isRetryableUploadError(err: unknown): boolean {
  return (
    err instanceof ApiError &&
    isTransientUploadStatus(err.status) &&
    !err.message.startsWith('Could not read image:') &&
    !err.message.startsWith('Selected image was empty')
  );
}

async function postImageAsset(
  url: string,
  token: string,
  destPath: string,
  seq: string,
  asset: { uri: string; mimeType?: string; fileName?: string | null; file?: Blob },
): Promise<string> {
  const blob = await readAssetBlob(asset);
  const mime = asset.mimeType || blob.type || 'application/octet-stream';
  const ext = imageExt(asset.mimeType || blob.type, asset.fileName, asset.uri);
  const filename = `pasted-${Date.now().toString(36)}-${seq}.${ext}`;

  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), UPLOAD_TIMEOUT_MS);
  let res: ResponseLike;
  try {
    res = await workspaceFetch(url, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        // Both headers are URL-encoded — HTTP header values are ISO-8859-1 and
        // the server unquotes them (same contract as the web uploadFile()).
        'X-Dest-Path': encodeURIComponent(destPath),
        'X-Filename': encodeURIComponent(filename),
        'Content-Type': mime,
      },
      body: blob,
      signal: abort.signal,
    });
  } catch (e) {
    const aborted = (e as Error).name === 'AbortError';
    throw new ApiError(aborted ? 'Upload timed out' : `Network error: ${(e as Error).message}`, 0);
  } finally {
    clearTimeout(timer);
  }
  const parsed = (await res.json().catch(() => null)) as
    | { absolute_path?: string; error?: string }
    | null;
  if (!res.ok || !parsed?.absolute_path) {
    throw new ApiError(parsed?.error || `Upload failed (${res.status})`, res.status);
  }
  return parsed.absolute_path;
}

/**
 * Upload a picked image into the task's attachments dir (reusing the workspace
 * /api/files/upload endpoint) and return its saved absolute path — the same
 * path the web composer injects into the prompt so Claude Code reads the image.
 * The follow-up path is text-only, so the image travels as a file reference,
 * not inline bytes.
 *
 * React Native can't stream a file:// path as a raw request body, so we fetch
 * the local asset into a Blob first and POST the bytes (Content-Length comes
 * from the blob). On iOS, returning from the system photo picker can leave
 * pooled HTTP connections stale, so transient transport/5xx errors retry once
 * with a fresh local blob read (#1110).
 */
export async function uploadTaskImage(
  taskId: string,
  asset: { uri: string; mimeType?: string; fileName?: string | null; file?: Blob },
): Promise<string> {
  if (getConfig().mock) {
    const ext = imageExt(asset.mimeType, asset.fileName, asset.uri);
    await delay(200);
    return `/home/dev/.claude-tasks/${taskId}/attachments/pasted-mock.${ext}`;
  }
  const { host, token } = getConfig();
  if (!host || !token) throw new ApiError('Not configured', 0);
  const policy = validateHost(host, 'workspace');
  if (!policy.ok) throw new ApiError(policy.reason ?? 'Insecure host', 0);

  const destPath = `.claude-tasks/${taskId}/attachments`;
  const url = buildUrl(host, '/api/files/upload');
  const seq = (_imgSeq++).toString(36);

  try {
    return await postImageAsset(url, token, destPath, seq, asset);
  } catch (err) {
    if (!isRetryableUploadError(err)) throw err;
    await delay(UPLOAD_RETRY_DELAY_MS);
    return postImageAsset(url, token, destPath, seq, asset);
  }
}

// ---- Isolated worktrees (#701) -------------------------------------------

/** An isolated Build's branch, what it changed, and whether it can be removed. */
export async function getTaskWorktree(id: string, fresh = false): Promise<TaskWorktreeView> {
  if (getConfig().mock) {
    await delay(100);
    const v = mockWorktreeView(id);
    if (!v) throw new ApiError('this Build does not run in an isolated worktree', 404, 'no_worktree');
    return v;
  }
  return request<TaskWorktreeView>(`/api/claude/tasks/${id}/worktree`,
    { query: fresh ? { fresh: 1 } : undefined });
}

/** One changed file's diff against the worktree's base. */
export async function getTaskWorktreeDiff(id: string, file: string): Promise<WorktreeDiff> {
  if (getConfig().mock) {
    await delay(80);
    return mockWorktreeDiff(file);
  }
  return request<WorktreeDiff>(`/api/claude/tasks/${id}/worktree/diff`, { query: { file } });
}

/** Delete the worktree folder. Its branch is always kept. `force` discards
 *  uncommitted changes; without it a dirty tree answers 409 `dirty`. */
export async function removeTaskWorktree(
  id: string,
  force = false,
): Promise<{ removed: boolean; branch?: string }> {
  if (getConfig().mock) {
    await delay(120);
    return { removed: true, branch: mockWorktreeView(id)?.worktree.branch };
  }
  return request(`/api/claude/tasks/${id}/worktree`,
    { method: 'DELETE', query: force ? { force: 1 } : undefined });
}

export async function killTask(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(100);
    const t = mockTasks.find((x) => x.id === id);
    if (t) {
      t.status = 'killed';
      t.waiting_for_input = false;
      t.updated_at = Math.floor(Date.now() / 1000);
    }
    return;
  }
  await request(`/api/claude/tasks/${id}`, { method: 'DELETE' });
}

/** Start a new Build that picks up one a restart stopped (#957), in the same
 *  folder. Resolves to the new Build. A refusal throws an ApiError whose
 *  message is one short sentence for people and whose `code` is stable
 *  (`already_continued`, `at_capacity`, …). */
export async function continueTask(id: string): Promise<TaskSummary> {
  if (getConfig().mock) {
    await delay(150);
    const old = mockTasks.find((x) => x.id === id);
    if (!old) throw new ApiError('This build no longer exists.', 404, 'not_found');
    if (old.continued_by) {
      throw new ApiError('This build was already continued.', 409, 'already_continued');
    }
    const t: TaskSummary = {
      id: Math.random().toString(36).slice(2, 8),
      prompt: old.prompt,
      status: 'running',
      assistant: old.assistant,
      workdir: old.workdir,
      created_at: Math.floor(Date.now() / 1000),
      continued_from: old.id,
    };
    old.continued_by = t.id;
    mockTasks.unshift(t);
    mockStartBuild(t.id);
    return t;
  }
  try {
    return withId(await request<TaskSummary>(`/api/claude/tasks/${id}/continue`, {
      method: 'POST',
      body: {},
    }));
  } catch (e) {
    // Status 0 = it never reached the workspace (offline, timeout). Say that
    // in one short line rather than the raw transport text.
    if (e instanceof ApiError && e.status === 0) {
      throw new ApiError("Couldn't reach the workspace. Try again.", 0, e.code);
    }
    throw e;
  }
}

// ---- Mission Control (issue #425) ------------------------------------------

const EMPTY_MISSION_PULSE: MissionPulse = {
  running: 0,
  waiting: 0,
  done_today: 0,
  oldest_wait_s: 0,
  generated_at: 0,
};

/** The unified agent queue (builds + chats + sub-agents), pre-sorted by
 *  priority server-side (waiting first). Polled like every other screen. */
export async function getMissionQueue(): Promise<MissionQueue> {
  if (getConfig().mock) {
    await delay(120);
    return mockMissionQueue();
  }
  const d = await request<{ cards?: MissionCard[]; pulse?: MissionPulse }>(
    '/api/missioncontrol/queue',
  );
  return { cards: d.cards ?? [], pulse: d.pulse ?? EMPTY_MISSION_PULSE };
}

// ---- Memory ----------------------------------------------------------------

export async function listMemory(): Promise<MemoryRecord[]> {
  if (getConfig().mock) {
    await delay(120);
    return [...mockMemory];
  }
  // The server wraps records under `memories`; accept `entries` too defensively.
  const data = await request<{ memories?: RawMemory[]; entries?: RawMemory[] } | RawMemory[]>(
    '/api/memory',
  );
  const recs = Array.isArray(data) ? data : data.memories ?? data.entries ?? [];
  return recs.map(normalizeMemory);
}

// The server sends `tags` as a comma-joined string and the real array under
// `tags_list`; the app wants `tags: string[]`. Normalize so MemoryScreen's
// `tags.map()` doesn't crash on a string ("undefined is not a function").
type RawMemory = Omit<MemoryRecord, 'tags'> & { tags?: unknown; tags_list?: string[] };

function normalizeMemory(m: RawMemory): MemoryRecord {
  const tags = Array.isArray(m.tags_list)
    ? m.tags_list
    : Array.isArray(m.tags)
      ? (m.tags as string[])
      : typeof m.tags === 'string' && m.tags.trim()
        ? m.tags.split(',').map((s) => s.trim()).filter(Boolean)
        : [];
  return { ...m, tags };
}

// ---- Skills ------------------------------------------------------------------

/** Multi-harness skills (issue #187): normalized SKILL.md records discovered
 *  from every agent harness (Claude Code, OpenCode, …) by the backend. */
export async function listSkills(): Promise<SkillRecord[]> {
  if (getConfig().mock) {
    await delay(120);
    return [...mockSkills];
  }
  const data = await request<{ skills?: RawSkill[] } | RawSkill[]>('/api/skills');
  const recs = Array.isArray(data) ? data : data.skills ?? [];
  return recs.map(normalizeSkill);
}

type RawSkill = Omit<SkillRecord, 'systems' | 'allowed_tools'> & {
  systems?: unknown;
  allowed_tools?: unknown;
};

function normalizeSkill(s: RawSkill): SkillRecord {
  return {
    ...s,
    systems: Array.isArray(s.systems) ? (s.systems as string[]) : [],
    allowed_tools: Array.isArray(s.allowed_tools) ? (s.allowed_tools as string[]) : [],
  };
}

// ---- Desktop launcher --------------------------------------------------------

export async function listDesktop(): Promise<DesktopItem[]> {
  if (getConfig().mock) {
    await delay(120);
    return [...mockDesktop];
  }
  const data = await request<{ items?: DesktopItem[] }>('/api/desktop');
  return data.items ?? [];
}

export async function createDesktopItem(draft: DesktopItemDraft): Promise<DesktopItem> {
  if (getConfig().mock) {
    await delay(120);
    const item: DesktopItem = { ...draft, id: Math.random().toString(36).slice(2, 10) };
    mockDesktop.push(item);
    return item;
  }
  return request<DesktopItem>('/api/desktop', { method: 'POST', body: draft });
}

export async function updateDesktopItem(id: string, draft: DesktopItemDraft): Promise<DesktopItem> {
  if (getConfig().mock) {
    await delay(120);
    const i = mockDesktop.findIndex((d) => d.id === id);
    const item: DesktopItem = { ...draft, id };
    if (i >= 0) mockDesktop[i] = item;
    return item;
  }
  return request<DesktopItem>(`/api/desktop/${id}`, { method: 'POST', body: draft });
}

export async function deleteDesktopItem(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(100);
    const i = mockDesktop.findIndex((d) => d.id === id);
    if (i >= 0) mockDesktop.splice(i, 1);
    return;
  }
  await request(`/api/desktop/${id}`, { method: 'DELETE' });
}

export async function reorderDesktop(orderedIds: string[]): Promise<DesktopItem[]> {
  if (getConfig().mock) {
    await delay(100);
    mockDesktop.sort((a, b) => orderedIds.indexOf(a.id) - orderedIds.indexOf(b.id));
    return [...mockDesktop];
  }
  const data = await request<{ items?: DesktopItem[] }>('/api/desktop/_reorder', {
    method: 'POST',
    body: { order: orderedIds },
  });
  return data.items ?? [];
}

/** Run a task/shell icon server-side (url icons open client-side, same as web). */
export async function launchDesktopItem(id: string): Promise<LaunchResult> {
  if (getConfig().mock) {
    await delay(200);
    const item = mockDesktop.find((d) => d.id === id);
    if (item?.action.type === 'shell') {
      return { kind: 'shell', exit_code: 0, stdout: 'ok\n', stderr: '' };
    }
    const t: TaskSummary = {
      id: Math.random().toString(36).slice(2, 8),
      prompt: item?.action.type === 'task' ? item.action.prompt : 'demo task',
      status: 'running',
      assistant: 'claude',
      workdir: '/home/dev',
      created_at: Math.floor(Date.now() / 1000),
    };
    mockTasks.unshift(t);
    mockStartBuild(t.id);
    return { kind: 'task', task_id: t.id };
  }
  return request<LaunchResult>(`/api/desktop/${id}/launch`, { method: 'POST', body: {} });
}

// ---- Applications ------------------------------------------------------------

/** Apps running in the workspace (auto-discovered listeners + pins). */
export async function listApps(): Promise<AppEntry[]> {
  if (getConfig().mock) {
    await delay(120);
    return [...mockApps];
  }
  const data = await request<{ apps?: AppEntry[] }>('/api/apps');
  return data.apps ?? [];
}

// ---- Security scans (#726) ---------------------------------------------------

/** Scans in this workspace, newest first. */
export async function listScans(): Promise<ScanSummary[]> {
  if (getConfig().mock) {
    await delay(120);
    return mockListScans();
  }
  const data = await request<{ scans?: ScanSummary[] }>('/api/scans');
  return data.scans ?? [];
}

export async function getScan(id: string): Promise<ScanDetail> {
  if (getConfig().mock) {
    await delay(120);
    return mockScanDetail(id);
  }
  return request<ScanDetail>(`/api/scans/${id}`);
}

/** The apps a scan may point at — running only, each saying whether the
 *  scanner can actually reach it. */
export async function listScanTargets(): Promise<ScanTarget[]> {
  if (getConfig().mock) {
    await delay(100);
    return [...mockScanTargets];
  }
  const data = await request<{ targets?: ScanTarget[] }>('/api/scans/targets');
  return data.targets ?? [];
}

export async function createScan(input: {
  port: number;
  mode: ScanMode;
  budget_usd?: number | null;
  instruction?: string;
}): Promise<string> {
  if (getConfig().mock) {
    await delay(150);
    return mockCreateScan(input);
  }
  const res = await request<{ scan_id: string }>('/api/scans', {
    method: 'POST',
    body: input,
  });
  return res.scan_id;
}

export async function stopScan(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(120);
    mockStopScan(id);
    return;
  }
  await request(`/api/scans/${id}/stop`, { method: 'POST', body: {} });
}

/**
 * The scan's final report as text, to hand to the share sheet. The server
 * builds it; secrets are already removed. `name` is a file name for it.
 */
export async function getScanReport(id: string): Promise<{ text: string; name: string }> {
  if (getConfig().mock) {
    await delay(120);
    return mockScanReport(id);
  }
  return request<{ text: string; name: string }>(`/api/scans/${id}/report`);
}

export async function setFindingDisposition(
  scanId: string,
  findingId: string,
  disposition: 'open' | 'dismissed',
): Promise<Record<string, 'dismissed'>> {
  if (getConfig().mock) return mockSetDisposition(scanId, findingId, disposition);
  const res = await request<{ dispositions: Record<string, 'dismissed'> }>(
    `/api/scans/${scanId}/findings/${encodeURIComponent(findingId)}/disposition`,
    { method: 'POST', body: { disposition } },
  );
  return res.dispositions;
}

/** The saved model settings. Never includes the key itself. */
export async function getScanConnection(): Promise<ScanConnection> {
  if (getConfig().mock) {
    await delay(80);
    return mockScanConnection;
  }
  return request<ScanConnection>('/api/scans/connection');
}

export async function saveScanConnection(body: {
  model?: string;
  api_key?: string;
  api_base?: string;
}): Promise<ScanConnection> {
  if (getConfig().mock) return mockScanConnection;
  return request<ScanConnection>('/api/scans/connection', { method: 'POST', body });
}

export async function testScanConnection(): Promise<{ ok: boolean; detail: string }> {
  if (getConfig().mock) return { ok: true, detail: 'The model answered.' };
  return request<{ ok: boolean; detail: string }>('/api/scans/connection/test', {
    method: 'POST',
    body: {},
  });
}

/**
 * URL + headers for embedding an app in the WebView.
 *
 * A WebView only attaches headers to its FIRST request, so we point it at the
 * Bearer-authenticated session bootstrap (/api/claude/apps/session): the server
 * validates the token, sets a short-lived app-session cookie scoped to the app
 * proxy, and 302s into /api/app-proxy/<port>/. Every sub-resource the embedded
 * app loads after that authenticates via the cookie the WebView just stored.
 */
export function appEmbedSource(port: number): { uri: string; headers: Record<string, string> } {
  const { host, token } = getConfig();
  const next = encodeURIComponent(`/api/app-proxy/${port}/`);
  return {
    uri: `${host.replace(/\/+$/, '')}/api/claude/apps/session?next=${next}`,
    headers: { Authorization: `Bearer ${token}` },
  };
}

/** Bare proxy URL (Bearer/cookie auth only) — the WebView's post-bootstrap
 *  destination. A plain browser can't authenticate against this. */
export function appProxyUrl(port: number): string {
  return `${getConfig().host.replace(/\/+$/, '')}/api/app-proxy/${port}/`;
}

/** Browser-facing proxy URL for "open in browser": the /oauth-prefixed route
 *  (same one the web dashboard uses), where the user's oauth2 session cookie —
 *  or a GitHub login redirect — authenticates. The bare Bearer-only URL renders
 *  a blank 401 in a browser. Works for the public demo too (its ingress serves
 *  /oauth/* unauthenticated). */
export function appBrowserUrl(port: number): string {
  return `${getConfig().host.replace(/\/+$/, '')}/oauth/api/app-proxy/${port}/`;
}

/** Browser URL for a workspace dashboard route ('/tasks', '/settings', …) —
 *  the oauth-authenticated SPA. Used by Desktop url-icons that store the web
 *  dashboard's relative routes. */
export function dashboardUrl(route: string): string {
  return `${getConfig().host.replace(/\/+$/, '')}/oauth${route.startsWith('/') ? route : `/${route}`}`;
}

/**
 * URL + headers for embedding T3 Code in a WebView — uses the same
 * Bearer-authenticated session-cookie bootstrap as appEmbedSource/terminalEmbedSource,
 * landing on /api/t3-proxy/ where server.py auto-bootstraps T3's browser session.
 */
export function t3EmbedSource(): { uri: string; headers: Record<string, string> } {
  const { host, token } = getConfig();
  const next = encodeURIComponent('/api/t3-proxy/');
  return {
    uri: `${host.replace(/\/+$/, '')}/api/claude/apps/session?next=${next}`,
    headers: { Authorization: `Bearer ${token}` },
  };
}

/** Browser-facing URL for opening T3 Code in the system browser (OAuth2 route). */
export function t3BrowserUrl(): string {
  return `${getConfig().host.replace(/\/+$/, '')}/oauth/api/t3-proxy/`;
}

/** Fetch workspace deployment capabilities (GET /api/mode). */
export async function getWorkspaceMode(): Promise<WorkspaceMode> {
  if (getConfig().mock) {
    await delay(60);
    return {
      readOnly: false,
      authed: true,
      authMode: 'demo',
      t3Enabled: true,
      codeServerEnabled: true,
      browserEnabled: true,
    };
  }
  return request<WorkspaceMode>('/api/mode');
}

// ---- Metrics / health ------------------------------------------------------

// server.py /metrics is nested ({cpu:{usage_percent}, memory:{used_mb,total_mb},
// disk:{used_gb,total_gb}}); the app + mock use a flat shape. Flatten here.
interface RawMetrics {
  cpu?: { usage_percent?: number };
  memory?: { used_mb?: number; total_mb?: number };
  disk?: { used_gb?: number; total_gb?: number };
  uploads?: { used_bytes?: number; quota_bytes?: number };
}

export async function getMetrics(): Promise<Metrics> {
  if (getConfig().mock) {
    await delay(100);
    return mockMetrics;
  }
  const d = await request<RawMetrics>('/metrics');
  return {
    cpu_percent: d.cpu?.usage_percent ?? 0,
    memory_used_mb: d.memory?.used_mb ?? 0,
    memory_total_mb: d.memory?.total_mb ?? 0,
    disk_used_gb: d.disk?.used_gb ?? 0,
    disk_total_gb: d.disk?.total_gb ?? 0,
    uploads_used_bytes: d.uploads?.used_bytes ?? 0,
    uploads_quota_bytes: d.uploads?.quota_bytes ?? 0,
  };
}

// server.py /health is { status, services: { vscode, terminal, browser } }; the
// app wants flat booleans. Map services → flat + derive `ok` from status.
interface RawHealth {
  status?: string;
  services?: { vscode?: boolean; terminal?: boolean; browser?: boolean };
}

export async function getHealth(): Promise<Health> {
  if (getConfig().mock) {
    await delay(100);
    if (mockSleep.asleep) throw new ApiError(DOWN_MESSAGES[SLEEPING], 503, SLEEPING);
    // Settings → Updates' simulated restart reads as a pod going down.
    if (demoRolling()) return { ...mockHealth, ok: false };
    return mockHealth;
  }
  const d = await request<RawHealth>('/health');
  return {
    vscode: d.services?.vscode,
    terminal: d.services?.terminal,
    browser: d.services?.browser,
    ok: d.status === 'healthy',
  };
}

/**
 * Ask the always-on keeper (#728 step 3) to wake the workspace. False when no
 * keeper sits in front of it yet: the request then dies at the bare ingress
 * (HTML 50x) or reaches a server.py without the route (404/405).
 */
export async function wakeViaKeeper(): Promise<boolean> {
  if (getConfig().mock) {
    wakeMockWorkspace();
    return true;
  }
  try {
    await request('/api/keeper/wake', { method: 'POST', keeper: true });
    return true;
  } catch (e) {
    if (e instanceof ApiError && (e.code === UNREACHABLE || e.status === 404 || e.status === 405)) {
      return false;
    }
    throw e;
  }
}

// ---- Hypervisor chat -------------------------------------------------------
// Threads are structured agent sessions; the server returns a canonical event
// stream we poll with ?since (see charts/workspace/hypervisor_session.py). No
// SSE — same polling model as the task screens.

export async function getHypervisorConfig(): Promise<HypervisorConfig> {
  if (getConfig().mock) {
    await delay(80);
    return {
      enabled: true,
      defaultAssistant: 'claude',
      workdir: '/home/dev',
      readOnly: false,
      assistants: [
        {
          id: 'claude',
          label: 'Claude Code',
          default: true,
          models: ['default', 'opus', 'sonnet', 'haiku', 'claude-fable-5-2'],
        },
        { id: 'codex', label: 'Codex', models: ['default', 'gpt-5-codex', 'gpt-5-codex-mini'] },
        { id: 'ante', label: 'Ante CLI', model: 'openrouter/auto', models: [] },
      ],
      stt: true,
    };
  }
  return request<HypervisorConfig>('/api/hypervisor/config');
}

/** Voice input (issue #396): upload recorded audio to the workspace's
 *  server-side STT (POST /api/hypervisor/transcribe) and return the
 *  transcript. React Native has no browser SpeechRecognition, so unlike the
 *  web dashboard the mobile mic always goes through the server. */
export async function transcribeAudio(uri: string, mimeType = 'audio/m4a'): Promise<string> {
  if (getConfig().mock) {
    await delay(400);
    return 'Spin up a task to run the tests';
  }
  const { host, token } = getConfig();
  if (!host || !token) throw new ApiError('Not configured', 0);
  const policy = validateHost(host, 'workspace');
  if (!policy.ok) throw new ApiError(policy.reason ?? 'Insecure host', 0);
  const fileResp = await fetch(uri);
  const blob = await fileResp.blob();
  const url = buildUrl(host, '/api/hypervisor/transcribe');
  const abort = new AbortController();
  // Transcription rides an upload + a provider round-trip — give it the same
  // doubled budget as file uploads.
  const timer = setTimeout(() => abort.abort(), REQUEST_TIMEOUT_MS * 2);
  let res: ResponseLike;
  try {
    res = await workspaceFetch(url, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        // The server derives the container format (and provider filename)
        // from this — expo-audio records m4a on both platforms.
        'Content-Type': mimeType || blob.type || 'application/octet-stream',
      },
      body: blob,
      signal: abort.signal,
    });
  } catch (e) {
    const aborted = (e as Error).name === 'AbortError';
    throw new ApiError(aborted ? 'Transcription timed out' : `Network error: ${(e as Error).message}`, 0);
  } finally {
    clearTimeout(timer);
  }
  const parsed = (await res.json().catch(() => null)) as { text?: string; error?: string } | null;
  if (!res.ok || typeof parsed?.text !== 'string') {
    throw new ApiError(parsed?.error || `Transcription failed (${res.status})`, res.status);
  }
  return parsed.text;
}

export async function listThreads(filter?: {
  persona?: 'cto' | 'default';
  project?: string;
}): Promise<HypervisorThread[]> {
  if (getConfig().mock) {
    await delay(80);
    // One list (#683): no filter → every thread, whatever its persona. The
    // server-side filter is still honoured so the mock and the real endpoint
    // answer the same question the same way.
    const all = demoListThreads();
    if (filter?.project) return all.filter((t) => t.project_id === filter.project);
    if (filter?.persona === 'cto') return all.filter((t) => t.persona === 'cto');
    if (filter?.persona === 'default') return all.filter((t) => !t.persona);
    return all;
  }
  const d = await request<{ threads?: HypervisorThread[] }>('/api/hypervisor/threads', {
    query: { persona: filter?.persona, project: filter?.project },
  });
  return d.threads ?? [];
}

/** The "Recently deleted" trash view — soft-deleted threads only. */
export async function listDeletedThreads(): Promise<HypervisorThread[]> {
  if (getConfig().mock) {
    await delay(80);
    return demoListThreads(true);
  }
  const d = await request<{ threads?: HypervisorThread[] }>('/api/hypervisor/threads', {
    query: { deleted: 1 },
  });
  return d.threads ?? [];
}

export async function createThread(
  message: string,
  assistant?: string,
  workdir?: string,
  model?: string,
  // AI CTO (#465): bind a new thread to the CTO persona + a project. A CTO
  // thread omits workdir so the server defaults it to the project's workdir.
  persona?: string,
  projectId?: string,
): Promise<HypervisorThread> {
  if (getConfig().mock) {
    await delay(200);
    return demoCreateThread({ message, assistant, workdir, model, persona, projectId });
  }
  const d = await request<{ thread: HypervisorThread }>('/api/hypervisor/threads', {
    method: 'POST',
    // `model` is validated server-side by resolve_model(); omit when unset so
    // the assistant's default applies (parity with the web createThread).
    body: { message, assistant, workdir, model, persona, project_id: projectId },
  });
  return d.thread;
}

/** Switch a live thread's model (#308). Takes effect on the next turn (the
 *  server carries the session via --resume) and is persisted in the thread's
 *  meta. Mirrors the web setThreadModel. */
export async function setThreadModel(id: string, model: string): Promise<HypervisorThread> {
  if (getConfig().mock) {
    await delay(100);
    return demoSetModel(id, model);
  }
  const d = await request<{ thread: HypervisorThread }>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/model`,
    { method: 'POST', body: { model } },
  );
  return d.thread;
}

export async function getThreadDetail(id: string, since = 0): Promise<HypervisorThreadDetail> {
  if (getConfig().mock) {
    await delay(60);
    try {
      return demoThreadDetail(id, since);
    } catch {
      throw new ApiError('Thread not found', 404);
    }
  }
  return request<HypervisorThreadDetail>(`/api/hypervisor/threads/${encodeURIComponent(id)}`, {
    query: { since },
  });
}

/** Everything this chat started: its Builds, Factory runs and watchers (#1157). */
export async function getThreadLinked(id: string): Promise<import('./types').LinkedWorkResponse> {
  if (getConfig().mock) return mockLinkedWork(id);
  return request(`/api/hypervisor/threads/${encodeURIComponent(id)}/linked`);
}

export async function listBoardRequests(id: string): Promise<{ requests: import('./types').BoardHandoffRequest[] }> {
  if (getConfig().mock) return { requests: [] };
  return request(`/api/hypervisor/threads/${encodeURIComponent(id)}/board-requests`);
}

export async function sendThreadMessage(id: string, message: string): Promise<void> {
  if (getConfig().mock) {
    await delay(150);
    demoSendMessage(id, message);
    return;
  }
  await request(`/api/hypervisor/threads/${encodeURIComponent(id)}/messages`, {
    method: 'POST',
    body: { message },
  });
}

export async function renameThread(id: string, title: string): Promise<HypervisorThread> {
  if (getConfig().mock) {
    await delay(80);
    return demoRename(id, title);
  }
  const d = await request<{ thread: HypervisorThread }>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/rename`,
    { method: 'POST', body: { title } },
  );
  return d.thread;
}

export async function stopThread(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(80);
    demoStop(id);
    return;
  }
  await request(`/api/hypervisor/threads/${encodeURIComponent(id)}/stop`, { method: 'POST' });
}

export async function deleteThread(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(80);
    demoDelete(id);
    return;
  }
  await request(`/api/hypervisor/threads/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** Undo a soft-delete: clears deleted_at so the chat reappears in the list. */
export async function restoreThread(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(80);
    demoRestore(id);
    return;
  }
  await request(`/api/hypervisor/threads/${encodeURIComponent(id)}/restore`, { method: 'POST' });
}

// ---- Walkie-Talkie (internal loopback preview) -----------------------------
// The in-app loopback channel: messages run through the same Conversation
// Gateway core a real messaging channel would use and come back as chat
// bubbles. Only the internal loopback transport is connected today; other
// providers will be added soon. Polled with ?since like the other streams — no
// SSE (EventSource can't send a Bearer header). Mirrors the web client at
// charts/workspace/web/src/api/gatewayPreview.ts. Text/quick-reply only.

/** Poll the preview transcript (both directions, each with its wire payload)
 *  since a cursor, plus link/simulate/thread status. */
export async function fetchPreview(since = 0): Promise<PreviewState> {
  if (getConfig().mock) {
    await delay(120);
    return mockPreviewState();
  }
  return request<PreviewState>('/api/gateway/internal/transcript', { query: { since } });
}

/** Send a message into the internal loopback channel. Pass a quick-reply label
 *  as `button`; otherwise `text` is the typed message. */
export async function sendPreview(text: string, button?: string): Promise<PreviewSendResult> {
  if (getConfig().mock) {
    await delay(150);
    return mockPreviewSend(text, button);
  }
  return request<PreviewSendResult>('/api/gateway/internal/inbound', {
    method: 'POST',
    body: button ? { button } : { text },
  });
}

/** Link (auto-pair so the preview is usable), toggle the out-of-window
 *  simulation (`on`), or reset the transcript. */
export async function previewControl(
  action: PreviewControlAction,
  on?: boolean,
): Promise<PreviewControlResult> {
  if (getConfig().mock) {
    await delay(100);
    return mockPreviewControl(action, on);
  }
  return request<PreviewControlResult>('/api/gateway/internal/control', {
    method: 'POST',
    body: { action, on },
  });
}

/** Absolute URL for a workspace media file served by /api/files/raw. Pair with
 *  authHeaders() on an <Image>/<VideoView> so the Bearer token authenticates
 *  the request (RN Image/expo-video support request headers). */
export function fileRawUrl(path: string): string {
  // Demo mode has no workspace to serve the bytes: show a bundled picture.
  if (getConfig().mock) return DEMO_IMAGE_URI;
  const { host } = getConfig();
  return `${(host || '').replace(/\/+$/, '')}/api/files/raw?path=${encodeURIComponent(path)}`;
}

/** Absolute URL for viewing a document inline (PDF/HTML/SVG/XML) served by
 *  /api/files/view. Non-PDF docs are CSP-sandboxed server-side. Pair with
 *  authHeaders() on a WebView so the Bearer token authenticates the top-level
 *  request (single self-contained doc — no app-session cookie bootstrap). */
export function fileViewUrl(path: string): string {
  const { host } = getConfig();
  return `${(host || '').replace(/\/+$/, '')}/api/files/view?path=${encodeURIComponent(path)}`;
}

export function authHeaders(): Record<string, string> {
  const { token } = getConfig();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

// ---- Files -----------------------------------------------------------------
// Mirrors the dashboard's Files route: browse /home/dev, preview a file, and
// (write-gated server-side by READONLY_MODE) rename / delete. Download-to-disk
// is a web/desktop affordance; on a phone the useful actions are browse +
// preview + manage, so this client stops there.

/** List a directory under /home/dev (empty string = the root). */
export async function listFiles(path = ''): Promise<FileListing> {
  if (getConfig().mock) {
    await delay(120);
    return mockFileListing(path);
  }
  return request<FileListing>('/api/files/list', { query: { path } });
}

/** Fetch the preview descriptor for a file. */
export async function previewFile(path: string): Promise<FilePreview> {
  if (getConfig().mock) {
    await delay(80);
    return mockFilePreview(path);
  }
  return request<FilePreview>('/api/files/preview', { query: { path } });
}

/** Delete a file or empty directory (server enforces the traversal guard +
 *  read-only gate). */
export async function deleteFile(path: string): Promise<void> {
  if (getConfig().mock) {
    await delay(100);
    try {
      mockDeleteFile(path);
    } catch (e) {
      throw new ApiError((e as Error).message, 400);
    }
    return;
  }
  await request('/api/files', { method: 'DELETE', query: { path } });
}

/** Move/rename within /home/dev. Returns the new path the server settled on. */
export async function renameFile(from: string, to: string): Promise<string> {
  if (getConfig().mock) {
    await delay(100);
    try {
      return mockRenameFile(from, to);
    } catch (e) {
      throw new ApiError((e as Error).message, 400);
    }
  }
  const r = await request<{ ok: boolean; path: string }>('/api/files/rename', {
    method: 'POST',
    body: { from, to },
  });
  return r.path;
}

/** Absolute URL for downloading any file as an attachment. Pair with
 *  authHeaders() (FileSystem.downloadAsync) or use for the web export. */
export function fileDownloadUrl(path: string): string {
  const { host } = getConfig();
  return `${(host || '').replace(/\/+$/, '')}/api/files/download?path=${encodeURIComponent(path)}`;
}

/** Browser-facing download URL for "open / download" from a phone: the
 *  /oauth-prefixed route (like appBrowserUrl), where the user's oauth2 session
 *  cookie authenticates — the bare Bearer-only URL 401s in a system browser
 *  (Linking.openURL can't attach a header). Works for the public demo too. */
export function fileDownloadBrowserUrl(path: string): string {
  const { host } = getConfig();
  return `${(host || '').replace(/\/+$/, '')}/oauth/api/files/download?path=${encodeURIComponent(path)}`;
}

// ---- Provider keys ---------------------------------------------------------
// User-settable model-provider keys for this workspace. Must match server.py
// ProviderKeysManager.ALLOWED. GET returns a masked view (never the key).

export type ProviderVar =
  | 'OPENCODE_API_KEY'
  | 'OPENROUTER_API_KEY'
  | 'DEEPSEEK_API_KEY'
  | 'ANTHROPIC_API_KEY'
  | 'OPENAI_API_KEY'
  | 'GEMINI_API_KEY';

export interface ProviderKeyStatus {
  set: boolean;
  hint: string;
}

export type ProviderKeysView = Record<ProviderVar, ProviderKeyStatus>;

const EMPTY_PROVIDER_VIEW: ProviderKeysView = {
  OPENCODE_API_KEY: { set: false, hint: '' },
  OPENROUTER_API_KEY: { set: false, hint: '' },
  DEEPSEEK_API_KEY: { set: false, hint: '' },
  ANTHROPIC_API_KEY: { set: false, hint: '' },
  OPENAI_API_KEY: { set: false, hint: '' },
  GEMINI_API_KEY: { set: false, hint: '' },
};

export async function listProviderKeys(): Promise<ProviderKeysView> {
  if (getConfig().mock) {
    await delay(80);
    return demoProviderKeys();
  }
  const r = await request<{ providers: ProviderKeysView }>('/api/provider-keys');
  return r.providers;
}

export async function setProviderKey(provider: ProviderVar, key: string): Promise<void> {
  if (getConfig().mock) {
    await delay(150);
    demoSetProviderKey(provider, key);
    return;
  }
  await request('/api/provider-keys', { method: 'POST', body: { provider, key } });
}

export async function deleteProviderKey(provider: ProviderVar): Promise<void> {
  if (getConfig().mock) {
    await delay(100);
    demoDeleteProviderKey(provider);
    return;
  }
  await request(`/api/provider-keys/${provider}`, { method: 'DELETE' });
}

// ---- Agent sign-ins --------------------------------------------------------
// Subscription / account logins per agent (GET /api/subscriptions). Status
// only — the server never returns token material. Antigravity (#958) signs in
// with Google, or uses GEMINI_API_KEY when one is saved.

export interface SubscriptionStatus {
  logged_in: boolean;
  kind?: 'subscription' | 'api_key' | 'google';
  plan?: string;
  expires_at?: number | null;
  expired?: boolean;
  overridden_by_key?: boolean;
  /** False when the agent's CLI isn't in this image. */
  available?: boolean;
  /** Antigravity: a GEMINI_API_KEY is configured. */
  api_key?: boolean;
  /** Antigravity: false — `agy` has no headless sign-out. */
  can_logout?: boolean;
  /** Antigravity: sign-in state could not be determined. */
  unknown?: boolean;
}

export interface SubscriptionsResponse {
  subscriptions: {
    claude?: SubscriptionStatus;
    codex?: SubscriptionStatus;
    antigravity?: SubscriptionStatus;
  };
  claude_ready: boolean;
  /** Gemini key OR Google sign-in; absent on older servers. */
  antigravity_ready?: boolean;
}

export async function getSubscriptions(): Promise<SubscriptionsResponse> {
  if (getConfig().mock) return { subscriptions: {}, claude_ready: true };
  return request<SubscriptionsResponse>('/api/subscriptions');
}

/** Paste-code Google sign-in for Antigravity, same four steps as the web. */
export interface AgentConnectPoll {
  connected: boolean;
  in_progress: boolean;
  state?: string;
  error?: string;
  subscriptions?: SubscriptionsResponse['subscriptions'];
}

export async function startAntigravityConnect(): Promise<{ url: string; in_progress: boolean }> {
  return request('/api/subscriptions/antigravity/login/start', { method: 'POST' });
}

/** `code` may be the authorization code or the full URL of the page it was on. */
export async function submitAntigravityConnectCode(code: string): Promise<void> {
  await request('/api/subscriptions/antigravity/login/code', { method: 'POST', body: { code } });
}

export async function pollAntigravityConnect(): Promise<AgentConnectPoll> {
  return request<AgentConnectPoll>('/api/subscriptions/antigravity/login/poll', { method: 'POST' });
}

export async function cancelAntigravityConnect(): Promise<void> {
  await request('/api/subscriptions/antigravity/login/cancel', { method: 'POST' });
}

/** The same paste-code sign-in for either agent that has one (#1142): the
 *  sign-in card opens it in place for Claude as well as Antigravity. */
export type ConnectProvider = 'claude' | 'antigravity';

export async function startAgentConnect(p: ConnectProvider): Promise<{ url: string; in_progress: boolean }> {
  return request(`/api/subscriptions/${p}/login/start`, { method: 'POST' });
}

export async function submitAgentConnectCode(p: ConnectProvider, code: string): Promise<void> {
  await request(`/api/subscriptions/${p}/login/code`, { method: 'POST', body: { code } });
}

export async function pollAgentConnect(p: ConnectProvider): Promise<AgentConnectPoll> {
  return request<AgentConnectPoll>(`/api/subscriptions/${p}/login/poll`, { method: 'POST' });
}

export async function cancelAgentConnect(p: ConnectProvider): Promise<void> {
  await request(`/api/subscriptions/${p}/login/cancel`, { method: 'POST' });
}

// ---- Default agent ---------------------------------------------------------
// What new chats and Builds start on (#958). '' = the workspace default.

export interface DefaultAssistantView {
  default_assistant: string;
  effective: string;
  workspace_default: string;
}

export async function getDefaultAssistant(): Promise<DefaultAssistantView> {
  if (getConfig().mock) {
    return { default_assistant: '', effective: 'claude', workspace_default: 'claude' };
  }
  return request<DefaultAssistantView>('/api/settings/default-assistant');
}

/** Pass '' to go back to the workspace default. Rejects when the agent isn't ready. */
export async function setDefaultAssistant(assistant: string): Promise<DefaultAssistantView> {
  return request<DefaultAssistantView>('/api/settings/default-assistant', {
    method: 'POST',
    body: { assistant },
  });
}

// ---- On-demand agent harnesses (#1039) -------------------------------------

export type HarnessState =
  | 'installed'
  | 'outdated'
  | 'image'
  | 'available'
  | 'installing';

export interface HarnessStatus {
  id: string;
  title: string;
  assistants: string[];
  bins: string[];
  pinned_version: string;
  installed_version: string | null;
  image_provided: boolean;
  state: HarnessState;
  installing?: boolean;
  log?: string;
  error?: string | null;
}

export async function listHarnesses(): Promise<HarnessStatus[]> {
  if (getConfig().mock) return demoListHarnesses();
  const r = await request<{ harnesses: HarnessStatus[] }>('/api/harnesses');
  return r.harnesses ?? [];
}

export async function installHarness(id: string): Promise<{ ok: true; harness: HarnessStatus }> {
  if (getConfig().mock) return { ok: true, harness: demoInstallHarness(id) };
  return request<{ ok: true; harness: HarnessStatus }>(
    `/api/harnesses/${encodeURIComponent(id)}/install`,
    { method: 'POST' },
  );
}

// ---- MCP servers -----------------------------------------------------------
// User-defined MCP servers (issue #353), fanned out by the workspace to every
// MCP-capable assistant's config. Must match server.py's mcp-servers handlers
// / mcp_registry.py. GET is redacted: env values are last-4 hints, never the
// real value; a blank value on save keeps the stored secret.

export interface McpServerEntry {
  name: string;
  // Remote servers (#815). Optional: a workspace older than that omits them,
  // and every entry it lists is stdio.
  type?: 'stdio' | 'http' | 'sse';
  command: string;
  args: string[];
  env: Record<string, string>; // redacted hints like "…cc18"
  url?: string;
  headers?: Record<string, string>; // redacted like env
  enabled: boolean;
}

// provider → 'ok' | 'skipped: …' | 'error: …'
export type McpSyncResults = Record<string, string>;

export interface McpServerInput {
  name: string;
  command: string;
  args: string[];
  env: Record<string, string>; // real values on input; blank = keep stored
  type?: 'stdio' | 'http' | 'sse'; // omitted = keep the stored transport
  url?: string;
  headers?: Record<string, string>; // blank = keep stored, like env
  enabled?: boolean;
}

export async function listMcpServers(): Promise<McpServerEntry[]> {
  if (getConfig().mock) {
    await delay(80);
    return demoListMcp();
  }
  const r = await request<{ servers: McpServerEntry[] }>('/api/mcp-servers');
  return r.servers;
}

export async function saveMcpServer(entry: McpServerInput): Promise<McpSyncResults> {
  if (getConfig().mock) {
    await delay(200);
    return demoSaveMcp(entry);
  }
  const r = await request<{ ok: true; sync: McpSyncResults }>('/api/mcp-servers', {
    method: 'POST',
    body: entry,
  });
  return r.sync;
}

export async function deleteMcpServer(name: string): Promise<McpSyncResults> {
  if (getConfig().mock) {
    await delay(150);
    return demoDeleteMcp(name);
  }
  const r = await request<{ ok: true; sync: McpSyncResults }>(
    `/api/mcp-servers/${encodeURIComponent(name)}`,
    { method: 'DELETE' },
  );
  return r.sync;
}

// ---- Messaging gateway config (issues #328/#329/#330) ----------------------
// Same endpoints the web dashboard uses; the provider catalog drives the
// Settings card so a new provider needs zero mobile changes.

export async function getGatewayProviders(): Promise<GatewayProviderSpec[]> {
  if (getConfig().mock) return DEMO_GATEWAY_PROVIDERS;
  const r = await request<{ providers: GatewayProviderSpec[]; available: boolean }>('/api/gateway/providers');
  return r.providers || [];
}

export async function getGatewayCredentials(): Promise<GatewayCredentialsView> {
  if (getConfig().mock) return demoGatewayCredentials();
  const r = await request<{ credentials: GatewayCredentialsView }>('/api/gateway/credentials');
  return r.credentials;
}

export async function putGatewayCredentials(body: {
  provider_id: string;
  creds: Record<string, string>;
  sender_number?: string;
}): Promise<GatewayCredentialsView> {
  if (getConfig().mock) {
    await delay(200);
    return demoPutGatewayCredentials(body);
  }
  const r = await request<{ ok: boolean; credentials: GatewayCredentialsView }>('/api/gateway/credentials', {
    method: 'PUT',
    body,
  });
  return r.credentials;
}

export async function deleteGatewayCredentials(): Promise<void> {
  if (getConfig().mock) {
    demoDeleteGatewayCredentials();
    return;
  }
  await request('/api/gateway/credentials', { method: 'DELETE' });
}

export async function testGatewayConnection(): Promise<{ ok: boolean; detail: string }> {
  if (getConfig().mock) {
    await delay(400);
    return demoTestGateway();
  }
  return request<{ ok: boolean; detail: string }>('/api/gateway/test', { method: 'POST', body: {} });
}

export async function createGatewayLink(workspace = 'workspace'): Promise<GatewayPairingCode> {
  if (getConfig().mock) {
    await delay(150);
    return demoCreateGatewayLink(workspace);
  }
  return request<GatewayPairingCode>('/api/gateway/link', { method: 'POST', body: { workspace } });
}

export async function listGatewayLinks(): Promise<GatewayLink[]> {
  if (getConfig().mock) return demoGatewayLinks();
  const r = await request<{ links: GatewayLink[]; available: boolean }>('/api/gateway/links');
  return r.links || [];
}

export async function deleteGatewayLink(id: string): Promise<void> {
  if (getConfig().mock) {
    demoDeleteGatewayLink(id);
    return;
  }
  await request(`/api/gateway/link/${id}`, { method: 'DELETE' });
}

// ---- Assistants ------------------------------------------------------------
// The set of AI harnesses the workspace has enabled (claude/ante/codex/opencode
// /…), gated backend-side on binary + key presence. Drives the New Task picker
// so it always reflects what's actually usable (incl. Codex when logged in).

export interface Assistant {
  id: string;
  label?: string;
  default?: boolean;
  model?: string;
  /** Zero-cost provider (e.g. opencode-zen, #395) — drives the "free" marker. */
  free?: boolean;
  /** Provider may train on submitted data (Zen free models) — drives the
   *  data-training disclosure note near the picker. */
  trainingDisclosure?: boolean;
  /** False when the assistant is installed but not authenticated (#702) —
   *  still listed, but no task may be started until `needs` is saved in
   *  Settings. Absent is read as ready (older server payloads). */
  ready?: boolean;
  /** The provider key a not-ready entry is waiting for, e.g. DEEPSEEK_API_KEY. */
  needs?: string;
}

export async function listAssistants(): Promise<Assistant[]> {
  if (getConfig().mock) {
    return [
      { id: 'claude', label: 'Claude Code', default: true },
      { id: 'ante', label: 'Ante CLI' },
      { id: 'codex', label: 'Codex' },
    ];
  }
  const r = await request<{ assistants?: Assistant[] }>('/api/claude/assistants');
  return r.assistants ?? [];
}

// ---- Workspace updates (self-serve) ----------------------------------------
// Settings > Updates. Mirrors the web dashboard's UpdatesSection: read current
// vs latest version from the controller, then broker a "restart & pull latest".
// `available` is false when self-serve updates aren't wired for this deployment
// — the card then hides itself, exactly like the SPA does.

export interface WorkspaceVersion {
  available: boolean;
  reason?: string;
  user?: string;
  version?: string | null;
  imageTag?: string | null;
  latestVersion?: string | null;
  updateAvailable?: boolean;
  state?: string;
  error?: string;
}

export interface UpdateResult {
  ok?: boolean;
  user?: string;
  fromVersion?: string | null;
  toVersion?: string;
  imageTag?: string;
  rolled?: boolean;
  persisted?: boolean;
  persistError?: string | null;
  error?: string;
}

export async function getWorkspaceVersion(): Promise<WorkspaceVersion> {
  if (getConfig().mock) return demoWorkspaceVersion();
  return request<WorkspaceVersion>('/api/workspace/version');
}

export async function updateWorkspace(): Promise<UpdateResult> {
  if (getConfig().mock) {
    await delay(300);
    return demoRunUpdate();
  }
  return request<UpdateResult>('/api/workspace/update', { method: 'POST', body: {} });
}

// ---- AI CTO / Projects (#464-#467) -----------------------------------------
// The project registry the CTO screen's rail + brief render. The chat itself
// rides the hypervisor thread API (createThread persona='cto', project id).

export async function listProjects(): Promise<Project[]> {
  if (getConfig().mock) {
    await delay(100);
    return [...mockProjects];
  }
  const d = await request<{ projects?: Project[] }>('/api/projects');
  return d.projects ?? [];
}

export async function getProjectBrief(id: string): Promise<ProjectBrief> {
  if (getConfig().mock) {
    await delay(100);
    return mockProjectBrief(id);
  }
  return request<ProjectBrief>(`/api/projects/${encodeURIComponent(id)}/brief`);
}

// ---- Feed (#469/#470) ------------------------------------------------------

export async function listFeed(opts: { kinds?: FeedKind[]; project?: string } = {}): Promise<FeedItem[]> {
  if (getConfig().mock) {
    await delay(100);
    let items = mockFeed();
    if (opts.kinds && opts.kinds.length) items = items.filter((i) => opts.kinds!.includes(i.kind));
    if (opts.project) items = items.filter((i) => i.project_id === opts.project);
    return items;
  }
  const d = await request<{ items?: FeedItem[] }>('/api/feed', {
    query: {
      kinds: opts.kinds && opts.kinds.length ? opts.kinds.join(',') : undefined,
      project: opts.project,
    },
  });
  return d.items ?? [];
}

export async function feedUnreadCount(): Promise<number> {
  if (getConfig().mock) return mockFeedUnread();
  const d = await request<{ count?: number }>('/api/feed/unread_count');
  return d.count ?? 0;
}

export async function markFeedRead(id: string): Promise<void> {
  if (getConfig().mock) {
    mockMarkFeedRead(id);
    return;
  }
  await request(`/api/feed/${encodeURIComponent(id)}/read`, { method: 'POST' });
}

export async function dismissFeedItem(id: string): Promise<void> {
  if (getConfig().mock) {
    mockDismissFeed(id);
    return;
  }
  await request(`/api/feed/${encodeURIComponent(id)}/dismiss`, { method: 'POST' });
}

// ---- Triggers: webhooks + crons (#250) -------------------------------------
// Same endpoints as the dashboard's Triggers route. Both kinds are listed
// separately by the server and folded into one stream client-side
// (src/util/triggers.ts mergeTriggers).

export async function listWebhooks(): Promise<WebhookRecord[]> {
  if (getConfig().mock) {
    await delay(100);
    return [...mockWebhooks];
  }
  const d = await request<{ webhooks?: WebhookRecord[] }>('/api/webhooks');
  return d.webhooks ?? [];
}

export async function listCrons(): Promise<CronRecord[]> {
  if (getConfig().mock) {
    await delay(100);
    return [...mockCrons];
  }
  const d = await request<{ crons?: CronRecord[] }>('/api/crons');
  return d.crons ?? [];
}

/**
 * Create or replace a webhook. The server upserts on id, and re-mints the HMAC
 * secret whenever the request omits one — so an "edit" hands back a fresh
 * `hmac_secret_once` that the sender must be updated with. The screen says so
 * before saving.
 */
export async function saveWebhook(input: CreateWebhookInput): Promise<WebhookRecord> {
  if (getConfig().mock) {
    await delay(150);
    const rec: WebhookRecord = {
      id: input.id,
      prompt_template: input.prompt_template,
      workdir: input.workdir || '/home/dev',
      interpolate_mode: 'attach',
      provider: 'generic',
      created_at: Math.floor(Date.now() / 1000),
      hmac_secret_set: true,
      unsigned: false,
      hmac_secret_once: 'demo-secret-not-a-real-key',
      receive_url: `https://demo.kube-coder.dev/api/webhooks/${input.id}`,
    };
    const i = mockWebhooks.findIndex((w) => w.id === input.id);
    if (i >= 0) mockWebhooks[i] = rec;
    else mockWebhooks.unshift(rec);
    return rec;
  }
  return request<WebhookRecord>('/api/webhooks', { method: 'POST', body: input });
}

export async function deleteWebhook(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(100);
    const i = mockWebhooks.findIndex((w) => w.id === id);
    if (i >= 0) mockWebhooks.splice(i, 1);
    return;
  }
  await request(`/api/webhooks/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** Fire a webhook from inside the workspace, as if an external sender had
 *  posted to it — the dashboard's "Fire now". */
export async function testWebhook(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(200);
    return;
  }
  await request(`/api/webhooks/${encodeURIComponent(id)}/test`, { method: 'POST', body: {} });
}

/** Create or replace a cron. The server also applies the k8s CronJob; a 202
 *  carries a `warning` when the config saved but kubectl apply failed. */
export async function saveCron(input: CreateCronInput): Promise<CronRecord & { warning?: string }> {
  if (getConfig().mock) {
    await delay(150);
    const rec: CronRecord = {
      id: input.id,
      schedule: input.schedule,
      prompt_template: input.prompt_template,
      workdir: input.workdir || '/home/dev',
      timezone: input.timezone || 'UTC',
      suspended: false,
      created_at: Math.floor(Date.now() / 1000),
      fire_token_set: true,
    };
    const i = mockCrons.findIndex((c) => c.id === input.id);
    if (i >= 0) mockCrons[i] = rec;
    else mockCrons.unshift(rec);
    return rec;
  }
  return request<CronRecord & { warning?: string }>('/api/crons', { method: 'POST', body: input });
}

export async function deleteCron(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(100);
    const i = mockCrons.findIndex((c) => c.id === id);
    if (i >= 0) mockCrons.splice(i, 1);
    return;
  }
  await request(`/api/crons/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** suspend | resume | run — the cron row's pause/resume and "Fire now". */
// ---- Page watches (#681) ---------------------------------------------------
// A page-watch is a cron whose fire is conditional on a URL's content
// changing, so its surface mirrors the cron one above.

export async function listPageWatches(): Promise<PageWatchRecord[]> {
  if (getConfig().mock) {
    await delay(100);
    return [...mockPageWatches];
  }
  const d = await request<{ page_watches?: PageWatchRecord[] }>('/api/page-watches');
  return d.page_watches ?? [];
}

export async function savePageWatch(
  input: CreatePageWatchInput,
): Promise<PageWatchRecord & { warning?: string }> {
  if (getConfig().mock) {
    await delay(150);
    const rec: PageWatchRecord = {
      id: input.id,
      url: input.url,
      selector: input.selector || null,
      schedule: input.schedule,
      prompt_template: input.prompt_template,
      workdir: input.workdir || '/home/dev',
      timezone: input.timezone || 'UTC',
      include_content: !!input.include_content,
      render: false,
      suspended: false,
      created_at: Math.floor(Date.now() / 1000),
      fire_token_set: true,
      // A new watch has taken no baseline yet, so the row reads
      // "waiting for first check" rather than claiming it is healthy.
      last_hash: null,
      last_checked_at: null,
      last_changed_at: null,
      last_error: null,
      consecutive_failures: 0,
    };
    const i = mockPageWatches.findIndex((c) => c.id === input.id);
    if (i >= 0) mockPageWatches[i] = rec;
    else mockPageWatches.unshift(rec);
    return rec;
  }
  return request<PageWatchRecord & { warning?: string }>('/api/page-watches', {
    method: 'POST',
    body: input,
  });
}

export async function deletePageWatch(id: string): Promise<void> {
  if (getConfig().mock) {
    await delay(120);
    const i = mockPageWatches.findIndex((c) => c.id === id);
    if (i >= 0) mockPageWatches.splice(i, 1);
    return;
  }
  await request(`/api/page-watches/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** 'check' runs the same code path as the scheduled check and returns what
 *  actually happened — it does not necessarily fire anything. */
export async function pageWatchAction(
  id: string,
  action: 'suspend' | 'resume' | 'check',
): Promise<{ outcome?: string; error?: string }> {
  if (getConfig().mock) {
    await delay(150);
    const c = mockPageWatches.find((x) => x.id === id);
    if (c && action !== 'check') c.suspended = action === 'suspend';
    return { outcome: action === 'check' ? 'unchanged' : undefined };
  }
  return request<{ outcome?: string; error?: string }>(
    `/api/page-watches/${encodeURIComponent(id)}/${action}`,
    { method: 'POST', body: {} },
  );
}

export async function cronAction(id: string, action: 'suspend' | 'resume' | 'run'): Promise<void> {
  if (getConfig().mock) {
    await delay(150);
    const c = mockCrons.find((x) => x.id === id);
    if (c && action !== 'run') c.suspended = action === 'suspend';
    return;
  }
  await request(`/api/crons/${encodeURIComponent(id)}/${action}`, { method: 'POST', body: {} });
}

// ---- Docs (in-app documentation site, #250) --------------------------------

export async function getDocsManifest(): Promise<DocsManifest> {
  if (getConfig().mock) {
    await delay(100);
    return mockDocsManifest;
  }
  return request<DocsManifest>('/api/docs');
}

export async function getDocsPage(id: string): Promise<DocsPage> {
  if (getConfig().mock) {
    await delay(120);
    const page = mockDocsPage(id);
    if (!page) throw new ApiError(`Unknown doc page: ${id}`, 404);
    return page;
  }
  return request<DocsPage>(`/api/docs/${encodeURIComponent(id)}`);
}

// ---- Board Processor review (#588 Phase 6) ---------------------------------
// Mobile LEADS the review design: approving five staged replies from a phone
// is the realistic workflow; running a board from a phone is not. So the phone
// gets the review queue and the decisions, and nothing else.

export async function listBoards(): Promise<BoardSummary[]> {
  if (getConfig().mock) {
    await delay(120);
    return mockBoards;
  }
  const d = await request<{ boards?: BoardSummary[] }>('/api/boards');
  return d.boards ?? [];
}

/**
 * What the board is doing right now (#712).
 *
 * The phone showed the review queue and nothing else, so a board with nothing
 * staged — the normal state of a board between runs — rendered as an empty
 * screen with no way to tell whether anything was happening. This is the one
 * board endpoint that reads only local workspace state, so polling it costs
 * the vendor's rate limit nothing.
 */
export async function getBoardStanding(
  boardId: string,
): Promise<BoardStanding> {
  if (getConfig().mock) {
    await delay(90);
    return mockBoardStanding(boardId);
  }
  return request<BoardStanding>(
    `/api/boards/${encodeURIComponent(boardId)}/standing`,
  );
}

/** Items awaiting a human on one board, grouped by disposition (needs_review
 *  first — the group you opened the screen for). */
export async function getBoardReview(
  boardId: string,
  openOnly = true,
): Promise<BoardReviewGroup[]> {
  if (getConfig().mock) {
    await delay(150);
    // Filter by BOARD as the real endpoint does. Returning every board's items
    // made switching boards look like a no-op in the demo build, and hid the
    // cross-board deep link the Playwright gate now exercises.
    const items = mockBoardReview.filter(
      (i) => i.board_id === boardId && (!openOnly || i.open),
    );
    const byDisposition = new Map<string, BoardReviewItem[]>();
    for (const item of items) {
      const key = item.disposition ?? 'unreported';
      byDisposition.set(key, [...(byDisposition.get(key) ?? []), item]);
    }
    return [...byDisposition.entries()].map(([disposition, group]) => ({
      disposition,
      count: group.length,
      items: group,
    }));
  }
  const d = await request<{ groups?: BoardReviewGroup[] }>(
    `/api/boards/${encodeURIComponent(boardId)}/review`,
    { query: openOnly ? { open: '1' } : undefined },
  );
  return d.groups ?? [];
}

/**
 * The phone's Working and Done rows for one board (#709 Part 3): the newest
 * runs' items with their review state and Feed read flag joined in, in ONE
 * local read rather than the run list plus a detail fetch per run.
 */
export async function getBoardRecent(boardId: string): Promise<BoardRecentRow[]> {
  if (getConfig().mock) {
    await delay(110);
    return mockBoardRecent(boardId);
  }
  const d = await request<{ rows?: BoardRecentRow[] }>(
    `/api/boards/${encodeURIComponent(boardId)}/recent`,
  );
  return d.rows ?? [];
}

/** Local-only Factory throughput metrics for one board (#1032). */
export async function getBoardMetrics(boardId: string): Promise<BoardMetrics> {
  if (getConfig().mock) {
    await delay(80);
    return {
      board_id: boardId,
      decided: 4,
      approved: 3,
      approval_rate: 0.75,
      open: mockBoardReview.filter((i) => i.board_id === boardId && i.open).length,
      in_flight: 1,
      shipped: 3,
      verified_total: 4,
      verified_first_pass: 3,
      first_pass_check_rate: 0.75,
      prs_opened: 3,
      prs_merged: 2,
    };
  }
  return request<BoardMetrics>(
    `/api/boards/${encodeURIComponent(boardId)}/metrics`,
  );
}

/**
 * Send one decision. Returns the HTTP status rather than throwing on a 4xx,
 * because the OFFLINE QUEUE needs the status to decide whether to retry: a 409
 * is terminal (the human must look again), a 503 is not.
 */
export async function decideBoardItem(
  boardId: string,
  itemId: string,
  decision: 'approve' | 'reject' | 'send-back',
  // `note` is what send-back sends and the server REQUIRES it — the agent is
  // about to work the item again and this is the only thing telling it what to
  // change. `reason` stays for reject, where it really is a reason and is
  // optional.
  body: {
    approval_id: string;
    content_hash?: string;
    reason?: string;
    note?: string;
    merge_pr?: boolean;
    pr_head_sha?: string;
  },
): Promise<{ status: number; error?: string; code?: string }> {
  if (getConfig().mock) {
    await delay(200);
    mockDecideBoardItem(
      itemId,
      decision === 'approve' ? 'approved'
        : decision === 'reject' ? 'rejected' : 'sent_back',
    );
    return { status: 200 };
  }
  try {
    await request(
      `/api/boards/${encodeURIComponent(boardId)}/staged/${encodeURIComponent(itemId)}/${decision}`,
      { method: 'POST', body },
    );
    return { status: 200 };
  } catch (e) {
    if (e instanceof ApiError) return { status: e.status, error: e.message, code: e.code };
    throw e;
  }
}


// Durable Build publishing (#710). Old servers return 404; consumers hide it.
import type { PublishStatus } from './publishTypes';
import { mockPublish, mockPublishAction, mockPull, mockPullList } from '../mock/publish';
const publishPath = (id: string) => `/api/claude/tasks/${encodeURIComponent(id)}/publish`;
export const getBuildPublish = (id: string) => getConfig().mock
  ? Promise.resolve(mockPublish(id))
  : request<PublishStatus>(publishPath(id));
export const buildPublishAction = (id: string, action: string, body: unknown = {}) =>
  getConfig().mock ? Promise.resolve().then(() => mockPublishAction(id, action, body)) : request<PublishStatus>(publishPath(id) + (action ? '/' + action : ''), { method: 'POST', body });
export const getBuildPublishDiff = (id: string, preparation: string, file: string) =>
  getConfig().mock ? Promise.resolve({ diff: `diff --git a/${file} b/${file}\n+Health check implementation`, truncated: false }) : request<{ diff: string; truncated: boolean }>(publishPath(id) + '/diff', { query: { preparation_id: preparation, file } });

// A pull request's live checks, review and merge state. `repo` is
// `owner/name`; `fresh` skips the server's short cache (the Retry button).
// A workspace older than this answers 404 and the strip shows a plain link.
import type { Pull, PullList, PullScope } from './pullTypes';
export const getPull = (repo: string, number: number, fresh = false) => getConfig().mock
  ? Promise.resolve(mockPull(repo, number))
  : request<Pull>(`/api/pulls/${repo.split('/').map(encodeURIComponent).join('/')}/${number}`, { query: { fresh: fresh ? 1 : undefined } });
// The open pull requests of the workspace's repositories, already grouped.
export const getPulls = (scope: PullScope, fresh = false) => getConfig().mock
  ? Promise.resolve(mockPullList(scope))
  : request<PullList>('/api/pulls', { query: { scope, fresh: fresh ? 1 : undefined } });

// How much of each provider's limit is used, and when it resets (#1164).
// `refresh` re-reads providers whose answer is a minute old or more.
import type { UsageLimits } from './usageTypes';
import { mockUsageLimits } from '../mock/usage';
export const getUsageLimits = (refresh = false) => getConfig().mock
  ? Promise.resolve(mockUsageLimits())
  : request<UsageLimits>('/api/usage-limits', { query: { refresh: refresh ? 1 : undefined } });

// Walkie-Talkie voice settings: loopback local Whisper STT + opt-in Realtime Voice (#1066 slice 2).
import type { LocalSttProbeResult, VoiceSettingsView } from './types';

let _mockVoiceSettings: VoiceSettingsView = {
  stt_mode: 'auto',
  local_stt_url: '',
  local_stt_model: 'whisper-1',
  realtime_enabled: false,
  realtime_provider: 'openai',
  realtime_voice: 'alloy',
  realtime_model: '',
  stt: {
    effective_mode: 'cloud',
    available: true,
    url: 'https://api.openai.com/v1/audio/transcriptions',
    model: 'whisper-1',
    loopback_guarded: false,
    error: null,
    default_local_url: 'http://127.0.0.1:8178/v1/audio/transcriptions',
  },
  realtime: {
    enabled: false,
    available: false,
    provider: 'openai',
    voice: 'alloy',
    model: 'gpt-4o-realtime-preview',
    providers: {
      openai: {
        ready: true,
        needs: 'OPENAI_API_KEY',
        default_model: 'gpt-4o-realtime-preview',
        voices: ['alloy', 'ash', 'ballad', 'coral', 'echo', 'sage', 'shimmer', 'verse'],
      },
      gemini: {
        ready: false,
        needs: 'GEMINI_API_KEY',
        default_model: 'models/gemini-2.5-flash-native-audio-preview-12-2025',
        voices: ['Aoede', 'Charon', 'Fenrir', 'Kore', 'Puck'],
      },
    },
  },
};

export async function getVoiceSettings(): Promise<VoiceSettingsView> {
  if (getConfig().mock) {
    await delay(60);
    return _mockVoiceSettings;
  }
  return request<VoiceSettingsView>('/api/settings/voice');
}

export async function updateVoiceSettings(
  patch: Partial<Pick<
    VoiceSettingsView,
    | 'stt_mode'
    | 'local_stt_url'
    | 'local_stt_model'
    | 'realtime_enabled'
    | 'realtime_provider'
    | 'realtime_voice'
    | 'realtime_model'
  >>,
): Promise<VoiceSettingsView> {
  if (getConfig().mock) {
    await delay(80);
    const nextMode = patch.stt_mode ?? _mockVoiceSettings.stt_mode;
    const nextUrl = patch.local_stt_url ?? _mockVoiceSettings.local_stt_url;
    const isLocal = nextMode === 'local' || (nextMode === 'auto' && !!nextUrl);
    const nextProvider = patch.realtime_provider ?? _mockVoiceSettings.realtime_provider;
    const nextRtOn = patch.realtime_enabled ?? _mockVoiceSettings.realtime_enabled;
    _mockVoiceSettings = {
      ..._mockVoiceSettings,
      ...patch,
      stt: {
        ..._mockVoiceSettings.stt,
        effective_mode: isLocal ? 'local' : 'cloud',
        url: isLocal ? (nextUrl || _mockVoiceSettings.stt.default_local_url) : 'https://api.openai.com/v1/audio/transcriptions',
        loopback_guarded: isLocal,
      },
      realtime: {
        ..._mockVoiceSettings.realtime,
        enabled: nextRtOn,
        provider: nextProvider,
        available: nextRtOn && _mockVoiceSettings.realtime.providers[nextProvider].ready,
      },
    };
    return _mockVoiceSettings;
  }
  return request<VoiceSettingsView>('/api/settings/voice', { method: 'POST', body: patch });
}

export async function testLocalStt(url?: string): Promise<LocalSttProbeResult> {
  if (getConfig().mock) {
    await delay(80);
    return {
      ok: true,
      reachable: true,
      url: url || _mockVoiceSettings.stt.default_local_url,
    };
  }
  return request<LocalSttProbeResult>('/api/settings/voice/stt/test', {
    method: 'POST',
    body: url ? { url } : {},
  });
}
