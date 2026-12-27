/**
 * Demo-mode Hypervisor chat: threads with pre-populated transcripts, plus a
 * simulated agent that answers what you send.
 *
 * Before demo mode was reachable at runtime (App Review 2.1(a)), the mock
 * backend listed threads but every thread call (open, send, new chat, switch
 * model, rename, stop, delete, restore) went to the network and failed. These
 * handlers keep all of it on the device.
 *
 * The reply is evaluated lazily on read rather than by a timer: a send queues
 * it with a due time, and the next poll after that time folds it in. So there
 * is nothing to clean up when the user leaves, and tests can drive time.
 *
 * Pure (no react-native imports) so the node-side vitest covers it.
 */
import type {
  ContextGauge,
  HvEvent,
  HypervisorThread,
  HypervisorThreadDetail,
} from '../api/types';

type Draft = Omit<HvEvent, 'seq' | 'ts'>;

interface DemoThread {
  thread: HypervisorThread;
  events: HvEvent[];
  /** A queued agent reply: folded in on the first read at or after `due`. */
  pending: { due: number; events: Draft[] } | null;
}

/** How long the simulated agent "works" before its reply lands (ms). */
export const DEMO_REPLY_MS = 2500;

let now: () => number = () => Date.now();
/** Tests drive the clock. */
export function setDemoClock(fn: () => number): void {
  now = fn;
}

const nowS = () => Math.floor(now() / 1000);

const GAUGE: ContextGauge = {
  model: 'claude-opus-5-5', unit: 'turn', at: null,
  context: { tokens: 421_400, window: 1_000_000, pct: 42.1, level: 'ok', warning: '' },
  cache: { pct: 98.3, prev_pct: 99.0, cold: false, cause: '', cause_text: '' },
  split: { input: 14, cache_read: 414_200, cache_write: 7_186, output: 1_240 },
};

/** A `create_task` call and the Build meta it returns, as the dashboard MCP
 *  sends it (#1159). The task ids are mockTasks', so each chip opens a
 *  populated Build screen. */
function buildCall(toolId: string, taskId: string, prompt: string): Draft[] {
  return [
    { role: 'assistant', type: 'tool_call', tool: { name: 'mcp__dashboard__create_task', input: { prompt, isolate: true } }, tool_id: toolId },
    { role: 'system', type: 'tool_result', tool_use_id: toolId, text: JSON.stringify({ task_id: taskId, status: 'running', prompt }, null, 2) },
  ];
}

function seqd(drafts: Draft[], start: number, ts: number): HvEvent[] {
  return drafts.map((d, i) => ({ ...d, seq: start + i, ts: ts + i }));
}

function seed(): Map<string, DemoThread> {
  const t0 = nowS();
  const threads: DemoThread[] = [
    {
      thread: {
        id: 'th-1', title: 'Ship the chart change', assistant: 'claude', model: 'opus',
        workdir: '/home/dev/kube-coder', status: 'idle', created_at: t0 - 9000, updated_at: t0 - 120,
        persona: '', project_id: 'kube-coder', context_gauge: { ...GAUGE, at: t0 - 120 },
      },
      events: seqd([
        // Builds this chat started (#1159): each create_task call shows as a
        // Build chip with its Linked work status (mock/linkedWork.ts).
        { role: 'user', type: 'message', text: 'Start Builds for the /healthz endpoint and the auth middleware refactor, and get the health-check PR reviewed.' },
        { role: 'assistant', type: 'message', text: 'Starting three Builds, one per change.' },
        ...buildCall('bd1', 'a1b2c3', 'Add a /healthz endpoint to server.py and a unit test for it'),
        ...buildCall('bd2', 'd4e5f6', 'Refactor the auth middleware to share the Bearer-token check'),
        ...buildCall('bd3', 'publish-demo', 'Review a completed Build and open a PR'),
        { role: 'assistant', type: 'message', text: "All three are under way. I'll report back as each one finishes; tap a Build above to follow it." },
        { role: 'user', type: 'message', text: 'Bump the chart to 1.90.0, lint it, and show me the storefront preview.' },
        { role: 'assistant', type: 'message', text: "I'll bump the version, lint the chart, then open the running storefront so you can check it." },
        { role: 'assistant', type: 'tool_call', tool: { name: 'Edit', input: { file_path: 'charts/workspace/Chart.yaml' } }, tool_id: 'tu1' },
        { role: 'assistant', type: 'tool_result', tool_use_id: 'tu1', text: 'version: 1.89.0 → 1.90.0' },
        { role: 'assistant', type: 'tool_call', tool: { name: 'Bash', input: { command: 'helm lint charts/workspace' } }, tool_id: 'tu2' },
        { role: 'assistant', type: 'tool_result', tool_use_id: 'tu2', text: '==> Linting charts/workspace\n1 chart(s) linted, 0 chart(s) failed' },
        { role: 'assistant', type: 'tool_call', tool: { name: 'mcp__dashboard__show_app_preview', input: { port: 3000, title: 'storefront', height: 260 } }, tool_id: 'tu3' },
        { role: 'assistant', type: 'tool_result', tool_use_id: 'tu3', text: 'shown' },
        {
          role: 'assistant', type: 'message',
          text: 'Done:\n\n- **Chart.yaml** bumped to `1.90.0`\n- `helm lint` passes\n- The storefront preview is above\n\nShall I open the PR?',
        },
        { role: 'assistant', type: 'choice', question: 'Open the PR now?', options: ['Open the PR', 'Run the full test suite first', 'Not yet'] },
      ], 1, t0 - 9000),
      pending: null,
    },
    {
      thread: {
        id: 'th-cto-1', title: 'What should I focus on?', assistant: 'claude', model: 'opus',
        workdir: '/home/dev/kube-coder', status: 'idle', created_at: t0 - 5000, updated_at: t0 - 300,
        persona: 'cto', project_id: 'kube-coder', context_gauge: null,
      },
      events: seqd([
        { role: 'user', type: 'message', text: 'What should I focus on this week?' },
        { role: 'assistant', type: 'tool_call', tool: { name: 'mcp__dashboard__list_tasks', input: {} }, tool_id: 'c1' },
        { role: 'assistant', type: 'tool_result', tool_use_id: 'c1', text: '3 running · 1 waiting on you · 2 done today' },
        {
          role: 'assistant', type: 'message',
          text: 'Three things, in order:\n\n1. **Answer the auth-middleware Build** — it has been waiting on you for 10 minutes and blocks the release.\n2. **Review the two green PRs** for the Feed backend; they are the critical path.\n3. **Triage the OOM report** in the Factory — it reproduces on 4 GiB workspaces.\n\nEverything else can wait until the release is out.',
        },
      ], 1, t0 - 5000),
      pending: null,
    },
    {
      thread: {
        id: 'th-board-1', title: 'Triage KC-214', assistant: 'claude', model: 'sonnet',
        workdir: '/home/dev/kube-coder', status: 'idle', created_at: t0 - 40000, updated_at: t0 - 20000,
        persona: 'board', project_id: 'kube-coder', context_gauge: null,
      },
      events: seqd([
        { role: 'user', type: 'message', text: 'Triage KC-214: "Terminal scroll jumps to the top on resize".' },
        { role: 'assistant', type: 'tool_call', tool: { name: 'Grep', input: { pattern: 'scrollToEnd' } }, tool_id: 'b1' },
        { role: 'assistant', type: 'tool_result', tool_use_id: 'b1', text: 'src/components/TerminalView.tsx:212' },
        {
          role: 'assistant', type: 'message',
          text: 'Reproduced. The terminal re-measures on resize and loses its pinned-to-bottom flag. I staged a one-line fix and a comment for the reporter; both are waiting for your approval on the **Factory** screen.',
        },
        { role: 'user', type: 'message', text: 'While that waits, start a Build to polish the onboarding animation.' },
        ...buildCall('bp1', 'p7q8r9', 'Polish the onboarding animation and add haptics to the connect button'),
        { role: 'assistant', type: 'message', text: 'Started. It is on the Build above, and I will tell you when it is done.' },
      ], 1, t0 - 40000),
      pending: null,
    },
    {
      // The chat card on Mission Control opens this thread.
      thread: {
        id: 'th-landing-copy', title: 'Landing page copy refresh', assistant: 'claude', model: 'opus',
        workdir: '/home/dev/hosted', status: 'idle', created_at: t0 - 7440, updated_at: t0 - 90,
        persona: '', project_id: '', context_gauge: null,
      },
      events: seqd([
        { role: 'user', type: 'message', text: 'Tighten the pricing section copy. Keep it under 40 words per tier.' },
        { role: 'assistant', type: 'tool_call', tool: { name: 'Read', input: { file_path: 'src/pages/pricing.tsx' } }, tool_id: 'l1' },
        { role: 'assistant', type: 'tool_result', tool_use_id: 'l1', text: '3 tiers · 61 / 48 / 72 words' },
        {
          role: 'assistant', type: 'message',
          text: 'Trimmed all three tiers (now 34 / 31 / 38 words) and kept the feature order. The Vite build is running so you can check the page in **Apps → storefront**.',
        },
      ], 1, t0 - 7440),
      pending: null,
    },
  ];
  return new Map(threads.map((t) => [t.thread.id, t]));
}

let store = seed();
let nextId = 1;

/** Back to the seeded transcripts (tests, and a fresh demo session). */
export function resetDemoChat(): void {
  store = seed();
  nextId = 1;
}

/** Fold a due reply into its thread. Called on every read. */
function settle(t: DemoThread): void {
  if (!t.pending || now() < t.pending.due) return;
  const start = (t.events[t.events.length - 1]?.seq ?? 0) + 1;
  t.events = t.events.concat(seqd(t.pending.events, start, nowS()));
  t.pending = null;
  t.thread = { ...t.thread, status: 'idle', updated_at: nowS(), context_gauge: { ...GAUGE, at: nowS() } };
}

/** What the simulated agent says back. Honest about being simulated, and
 *  shaped like a real turn (a tool call, its result, then prose). */
export function demoReply(message: string, assistant: string | null, model?: string): Draft[] {
  const text = message.trim();
  const who = [assistant || 'claude', model].filter(Boolean).join(' · ');
  const lower = text.toLowerCase();
  const command = /test/.test(lower)
    ? 'npm test'
    : /deploy|release|ship|pr\b/.test(lower)
      ? 'git status --short && git log --oneline -3'
      : 'ls -la';
  const result = /test/.test(lower)
    ? 'Test Files  43 passed (43)\n     Tests  515 passed (515)'
    : /deploy|release|ship|pr\b/.test(lower)
      ? ' M charts/workspace/Chart.yaml\nd1dd229 chore(release): v1.89.0\n3e84a84 feat(files): clickable paths'
      : 'README.md  charts/  mobile/  scripts/';
  return [
    { role: 'assistant', type: 'tool_call', tool: { name: 'Bash', input: { command } }, tool_id: `demo-${nextId}-t` },
    { role: 'assistant', type: 'tool_result', tool_use_id: `demo-${nextId}-t`, text: result },
    {
      role: 'assistant', type: 'message',
      text:
        `On it. I ran \`${command}\` in the workspace and everything looks healthy.\n\n` +
        `_This is demo mode, so this reply was simulated on your device by **${who}**. ` +
        'Connect your own workspace to run a real agent._',
    },
  ];
}

function queueReply(t: DemoThread, message: string): void {
  t.pending = { due: now() + DEMO_REPLY_MS, events: demoReply(message, t.thread.assistant, t.thread.model) };
  t.thread = { ...t.thread, status: 'running', updated_at: nowS() };
}

function get(id: string): DemoThread {
  const t = store.get(id);
  if (!t) throw new Error('Thread not found');
  settle(t);
  return t;
}

/** The list, newest activity first — soft-deleted threads only when asked. */
export function demoListThreads(deleted = false): HypervisorThread[] {
  const all = [...store.values()];
  all.forEach(settle);
  return all
    .filter((t) => !!t.thread.deleted_at === deleted)
    .map((t) => ({ ...t.thread }))
    .sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0));
}

/** GET /threads/<id>?since — events after `since`, as the server answers. */
export function demoThreadDetail(id: string, since = 0): HypervisorThreadDetail {
  const t = get(id);
  return {
    thread: { ...t.thread },
    events: t.events.filter((e) => e.seq > since),
    source: 'session_log',
  };
}

export function demoCreateThread(input: {
  message: string;
  assistant?: string;
  workdir?: string;
  model?: string;
  persona?: string;
  projectId?: string;
}): HypervisorThread {
  const id = `th-demo-${nextId++}`;
  const title = input.message.split('\n')[0].trim().slice(0, 48) || 'New chat';
  const t: DemoThread = {
    thread: {
      id, title, assistant: input.assistant || 'claude', model: input.model || 'default',
      workdir: input.workdir || '/home/dev', status: 'running', created_at: nowS(), updated_at: nowS(),
      persona: input.persona || '', project_id: input.projectId || '', context_gauge: null,
    },
    events: seqd([{ role: 'user', type: 'message', text: input.message }], 1, nowS()),
    pending: null,
  };
  queueReply(t, input.message);
  store.set(id, t);
  return { ...t.thread };
}

export function demoSendMessage(id: string, message: string): void {
  const t = get(id);
  const start = (t.events[t.events.length - 1]?.seq ?? 0) + 1;
  t.events = t.events.concat(seqd([{ role: 'user', type: 'message', text: message }], start, nowS()));
  queueReply(t, message);
}

export function demoSetModel(id: string, model: string): HypervisorThread {
  const t = get(id);
  t.thread = { ...t.thread, model };
  return { ...t.thread };
}

export function demoRename(id: string, title: string): HypervisorThread {
  const t = get(id);
  t.thread = { ...t.thread, title };
  return { ...t.thread };
}

export function demoStop(id: string): void {
  const t = get(id);
  if (!t.pending) return;
  t.pending = null;
  const start = (t.events[t.events.length - 1]?.seq ?? 0) + 1;
  t.events = t.events.concat(
    seqd([{ role: 'assistant', type: 'message', text: 'Stopped. Send another message when you want me to carry on.' }], start, nowS()),
  );
  t.thread = { ...t.thread, status: 'idle', updated_at: nowS() };
}

export function demoDelete(id: string): void {
  const t = get(id);
  t.thread = { ...t.thread, deleted_at: nowS() };
}

export function demoRestore(id: string): void {
  const t = get(id);
  t.thread = { ...t.thread, deleted_at: null };
}
