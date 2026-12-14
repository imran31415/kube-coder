import { useEffect, useRef, useState } from 'preact/hooks';
import { fmtAgo } from '../format';
import {
  ACCESS_DENIALS, signupRequest, SignupFailure,
  type AccessState, type SignupMe, type SignupOperation, type SignupProblem,
} from '../api/signup';

const stages: Record<SignupOperation['stage'], string> = {
  identity: 'Preparing sign-in', configuration: 'Saving configuration',
  deployment: 'Starting workspace', readiness: 'Checking readiness', ready: 'Your workspace is ready',
  failed: 'Workspace setup needs attention', deleted: 'Your workspace was removed',
};
const INTRO = 'Sign in with GitHub. We’ll take care of setting up your workspace.';
const WAITLIST_POLL_MS = 60000;
/** "Taking longer than usual" never shows before this, whatever the typical time. */
const SLOW_FLOOR_SECONDS = 300;

/** A failed request. `again` is set only when no button on the page already
 *  repeats it: a failed create, join or retry keeps its own button. */
interface Failure { problem: SignupProblem; again?: () => void }

export function SignupPage() {
  const [me, setMe] = useState<SignupMe | null>(null);
  const [signedOut, setSignedOut] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [uncertain, setUncertain] = useState(false);
  const [checked, setChecked] = useState<number | null>(null);
  const inFlight = useRef(false);
  const submitting = useRef(false);
  const mounted = useRef(true);
  const removed = me?.operation?.stage === 'deleted';
  // A removed workspace shows only while it can simply be recreated. With no
  // way back in, or with a seat that just came from the line, the access
  // screen says what happens next ("We're at capacity", "It's your turn").
  const operation = me?.operation && !(removed && (!me.eligible || me.access.position)) ? me.operation : null;
  const active = !!operation && !['ready', 'failed', 'deleted'].includes(operation.stage);
  const waiting = !operation && me?.access.state === 'waitlisted';
  const ready = operation?.stage === 'ready';

  async function refresh(signal?: AbortSignal) {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      const result = await signupRequest<SignupMe>('me', undefined, signal);
      if (signal?.aborted || !mounted.current) return;
      setMe(result); setSignedOut(false); setFailure(null); setUncertain(false); setChecked(Date.now());
    } catch (e) {
      if (signal?.aborted || !mounted.current) return;
      const failed = e as SignupFailure;
      if (failed.status === 401) { setSignedOut(true); setMe(null); }
      else setFailure({ problem: failed.problem, again: () => void checkAgain() });
    } finally {
      inFlight.current = false;
      if (mounted.current) setLoading(false);
    }
  }

  async function checkAgain() {
    setChecking(true);
    await refresh();
    if (mounted.current) setChecking(false);
  }

  /** One place decides what a failed action shows. `started` marks a create or
   *  retry: a lost response there may still have started setup. */
  function fail(failed: SignupFailure, started: boolean) {
    if (failed.status === 401) { setSignedOut(true); setMe(null); return; }
    // The rules changed under the page (a seat went, a block): show why.
    if (ACCESS_DENIALS.has(failed.problem.code)) { void refresh(); return; }
    if (started && failed.status === 0) { setUncertain(true); return; }   // observe before any replay
    setFailure({ problem: failed.problem });
  }

  async function act(run: () => Promise<void>, started: boolean) {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true); setFailure(null);
    try { await run(); }
    catch (e) { if (mounted.current) fail(e as SignupFailure, started); }
    finally { submitting.current = false; if (mounted.current) setBusy(false); }
  }

  function submit(retry: boolean) {
    if (!me || uncertain) return;
    void act(async () => {
      const result = await signupRequest<{ operation: SignupOperation }>(retry ? 'retry' : 'workspace', me.csrfToken);
      if (mounted.current) setMe(current => current && { ...current, operation: result.operation });
    }, true);
  }

  function join() {
    if (!me) return;
    void act(async () => {
      const { access } = await signupRequest<{ access: AccessState }>('waitlist', me.csrfToken);
      if (mounted.current) setMe(current => current && { ...current, access, eligible: access.state === 'allowed' });
    }, false);
  }

  useEffect(() => {
    mounted.current = true;
    const abort = new AbortController();
    void refresh(abort.signal);
    return () => { mounted.current = false; abort.abort(); };
  }, []);

  // Setup in progress (or an unanswered create): follow it closely.
  useEffect(() => {
    if (!active && !uncertain) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let delay = 3000;
    async function poll() {
      await refresh(abort.signal);
      if (!abort.signal.aborted) {
        delay = Math.min(delay * 1.3, 15000);
        timer = setTimeout(poll, delay);
      }
    }
    timer = setTimeout(poll, delay);
    return () => { abort.abort(); clearTimeout(timer); };
  }, [active, uncertain]);

  // In line: a slow, jittered check while the tab is visible, and one at once
  // when the person comes back to it.
  useEffect(() => {
    if (!waiting) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => { timer = setTimeout(check, WAITLIST_POLL_MS * (0.9 + Math.random() * 0.2)); };
    async function check() {
      clearTimeout(timer);
      await refresh(abort.signal);
      if (!abort.signal.aborted && !document.hidden) schedule();
    }
    const onVisibility = () => { if (document.hidden) clearTimeout(timer); else void check(); };
    document.addEventListener('visibilitychange', onVisibility);
    if (!document.hidden) schedule();
    return () => { abort.abort(); clearTimeout(timer); document.removeEventListener('visibilitychange', onVisibility); };
  }, [waiting]);

  // A finished setup is visible from another tab.
  useEffect(() => {
    if (!ready) return;
    const previous = document.title;
    document.title = 'Your workspace is ready';
    return () => { document.title = previous; };
  }, [ready]);

  const view = me && !operation ? accessCopy(me.access) : null;
  const problem = failure?.problem ?? operation?.error ?? null;
  return <main class="signup-shell">
    <div class="signup-brand">Kube Coder</div>
    <section class="signup-card" aria-busy={loading || busy}>
      <p class="signup-eyebrow">YOUR DEVELOPMENT SPACE</p>
      <h1>{operation ? stages[operation.stage] : view?.title ?? 'A workspace of your own'}</h1>
      <p class="sub">{view ? view.line : INTRO}</p>
      {loading && <p role="status">Checking your session…</p>}
      {!loading && signedOut && <>
        <a class="btn start signup-primary" href="/oauth2/start?rd=%2Fsignup">Continue with GitHub</a>
        <p class="signup-note">You’ll need a Claude Pro or Max plan, or an Anthropic API key.</p>
      </>}
      {!loading && me && !signedOut && <>
        <div class="signup-account">Signed in as <strong>@{me.login}</strong><a href="/oauth2/sign_out?rd=%2Fsignup">Sign out</a></div>
        {!operation && <AccessAction
          me={me} busy={busy} checking={checking} uncertain={uncertain}
          // A removed workspace is recreated through retry: create would return the old record.
          onCreate={() => submit(removed)} onJoin={join} onCheck={() => void checkAgain()}
        />}
        {operation && <div aria-live="polite" role="status">
          <p class="signup-workspace">{operation.slug}</p>
          {active && <ol class="signup-stages">{(['identity', 'configuration', 'deployment', 'readiness'] as const).map(stage => <li key={stage} aria-current={stage === operation.stage ? 'step' : undefined}>{stages[stage]}</li>)}</ol>}
          {active && <Progress operation={operation} typicalSeconds={me.typicalSeconds} />}
          {ready && operation.url && <>
            <a class="btn start signup-primary" href={operation.url}>Open workspace →</a>
            <p class="signup-note">Using the phone app? Open Settings → Mobile app in your workspace.</p>
          </>}
          {operation.stage === 'deleted' && me.eligible && <button class="btn" disabled={busy} onClick={() => submit(true)}>{busy ? 'Starting…' : 'Create workspace again'}</button>}
          {operation.stage === 'failed' && operation.error?.retryable && me.eligible && <button class="btn" disabled={busy || uncertain} onClick={() => submit(true)}>{busy ? 'Retrying…' : 'Retry setup'}</button>}
        </div>}
      </>}
      {problem && !uncertain && <ProblemNote problem={problem} again={failure?.again} supportUrl={me?.supportUrl} />}
      {uncertain && <p role="status">Checking whether setup started. Please don’t submit again.</p>}
      {checked && <p class="signup-updated">Last checked {new Date(checked).toLocaleTimeString()}</p>}
    </section>
    <p class="signup-footnote">Private by default. Only your GitHub account can open your workspace.</p>
  </main>;
}

/** The heading and one line for each access state. */
function accessCopy(access: AccessState): { title: string; line: string } {
  switch (access.state) {
    case 'allowed': return access.position
      ? { title: 'It’s your turn', line: 'A seat is free. Create your workspace now.' }
      : { title: 'A workspace of your own', line: INTRO };
    case 'joinable': return { title: 'We’re at capacity', line: 'Join the waitlist and we’ll keep your place.' };
    case 'waitlisted': return { title: `You’re #${access.position ?? '?'} in line`, line: 'We’ll keep your place, but we won’t message you when a seat frees: come back here to check. This page updates on its own while it’s open.' };
    case 'full': return { title: 'We’re at capacity', line: 'No seats are free right now. Check back later.' };
    case 'too_new': return { title: 'Your GitHub account is too new', line: `You can sign up from ${fmtDay(access.availableOn)}.` };
    case 'blocked': return { title: 'Signup isn’t available for this account', line: 'This GitHub account can’t create a workspace.' };
    case 'closed': return { title: 'Signup is invite-only right now', line: 'Your GitHub account isn’t on the list yet.' };
  }
}

/** The single action an access state offers, if any. */
function AccessAction({ me, busy, checking, uncertain, onCreate, onJoin, onCheck }: {
  me: SignupMe; busy: boolean; checking: boolean; uncertain: boolean;
  onCreate: () => void; onJoin: () => void; onCheck: () => void;
}) {
  switch (me.access.state) {
    case 'allowed':
      return <button class="btn start signup-primary" disabled={busy || uncertain} onClick={onCreate}>{busy ? 'Starting…' : 'Create workspace'}</button>;
    case 'joinable':
      return <button class="btn start signup-primary" disabled={busy} onClick={onJoin}>{busy ? 'Joining…' : 'Join the waitlist'}</button>;
    case 'waitlisted': case 'full':
      return <CheckAgain checking={checking} onCheck={onCheck} />;
    case 'closed':
      // Invite-only: without a way to ask, the visitor has nowhere to go (#1024).
      return <>
        <CheckAgain checking={checking} onCheck={onCheck} />
        {me.supportUrl && <SupportLink url={me.supportUrl} label="Ask for access" />}
      </>;
    case 'blocked':
      return me.supportUrl ? <SupportLink url={me.supportUrl} /> : null;
    case 'too_new':
      return null;
  }
}

/** How long setup has run, and how long it usually takes. */
function Progress({ operation, typicalSeconds }: { operation: SignupOperation; typicalSeconds: number | null }) {
  const started = operation.startedAt ?? operation.updatedAt;
  const elapsed = Date.now() / 1000 - started;
  const usually = typicalSeconds
    ? `Usually ready in about ${Math.max(1, Math.round(typicalSeconds / 60))} min`
    : 'This can take a few minutes';
  const slow = elapsed > Math.max(2 * (typicalSeconds ?? 0), SLOW_FLOOR_SECONDS);
  return <>
    <p class="signup-eta">Started {fmtAgo(started)} · {usually}</p>
    {slow && <p>Taking longer than usual. You can close this page; setup keeps going.</p>}
  </>;
}

/** One short sentence and one way forward. A reference shows only when
 *  trying again can't help, so it is there for a support request. */
function ProblemNote({ problem, again, supportUrl }: { problem: SignupProblem; again?: () => void; supportUrl?: string }) {
  return <div class="signup-error" role="alert">
    <p>{problem.error}</p>
    {problem.retryable
      ? again && <button class="btn ghost" onClick={again}>Try again</button>
      : <div class="signup-error-actions">
        {problem.error_id && <span class="signup-ref">Ref {problem.error_id}</span>}
        {supportUrl ? <SupportLink url={supportUrl} /> : problem.error_id && <CopyRef id={problem.error_id} />}
      </div>}
  </div>;
}

function CheckAgain({ checking, onCheck }: { checking: boolean; onCheck: () => void }) {
  return <button class="btn" disabled={checking} onClick={onCheck}>{checking ? 'Checking…' : 'Check again'}</button>;
}

function SupportLink({ url, label = 'Contact support' }: { url: string; label?: string }) {
  return <a class="btn" href={url} target="_blank" rel="noreferrer">{label}</a>;
}

function CopyRef({ id }: { id: string }) {
  const [copied, setCopied] = useState(false);
  // Without clipboard access the reference stays on screen to copy by hand.
  const copy = () => { void navigator.clipboard?.writeText(id).then(() => setCopied(true), () => {}); };
  return <button class="btn ghost" onClick={copy}>{copied ? 'Copied' : 'Copy reference'}</button>;
}

function fmtDay(day: string | undefined): string {
  const date = day ? new Date(`${day}T00:00:00Z`) : null;
  if (!date || Number.isNaN(date.getTime())) return 'a later date';
  return date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
}
