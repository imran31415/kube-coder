import { useEffect, useRef, useState } from 'preact/hooks';
import { navigate } from '../router';
import { fmtAgo } from '../format';
import type { Problem } from '../api/problem';
import {
  type AccessEntry,
  type AccessOverview,
  type AccessPolicy,
  type AccessWorkspace,
  type BlockedEntry,
  type GithubAccount,
  type WaitlistEntry,
  accessProblem,
  admitWaitlisted,
  allowAccount,
  blockAccount,
  getAccessList,
  lookupAccount,
  removeAccount,
  removeWaitlisted,
  unblockAccount,
} from '../api/allowlist';
import { ResourceStatus } from './ResourceStatus';

// Who may create a workspace at public signup. Adding someone takes
// effect within seconds on both controller replicas; removing them stops new
// signups only — an existing workspace keeps working until it is deleted.
// The waitlist and the block list work the same way; the approval rules
// themselves live in the Helm values and are only shown here.

const LOGIN_RE = /^[a-zA-Z0-9](?:-?[a-zA-Z0-9]){0,38}$/;
const PAGE_SIZE = 20;
const SEARCH_FROM = 8;
const SLOW_MS = 8000;
// GitHub.com, like the rest of the controller (GITHUB_API in controller.py).
const GITHUB_WEB = 'https://github.com';
const GITHUB_AVATARS = 'https://avatars.githubusercontent.com';

export function SignupAccess() {
  const [data, setData] = useState<AccessOverview | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [loading, setLoading] = useState(true);
  const [slow, setSlow] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [fresh, setFresh] = useState<string | null>(null);
  const current = useRef<AbortController | null>(null);

  async function load() {
    current.current?.abort();
    const abort = new AbortController();
    current.current = abort;
    setLoading(true);
    setSlow(false);
    const slowTimer = setTimeout(() => setSlow(true), SLOW_MS);
    try {
      const result = await getAccessList(abort.signal);
      if (abort.signal.aborted) return;
      setData(result);
      setProblem(null);
      setUpdatedAt(Date.now());
    } catch (e) {
      if (!abort.signal.aborted) setProblem(accessProblem(e));
    } finally {
      clearTimeout(slowTimer);
      if (current.current === abort) {
        setLoading(false);
        setSlow(false);
      }
    }
  }

  useEffect(() => {
    void load();
    return () => current.current?.abort();
  }, []);

  function added(entry: AccessEntry) {
    setData((d) => d && { ...d, entries: [entry, ...d.entries.filter((e) => e.githubId !== entry.githubId)] });
    setFresh(entry.githubId);
    setNotice(`${label(entry)} can now sign up.`);
  }

  function removed(entry: AccessEntry) {
    setData((d) => d && { ...d, entries: d.entries.filter((e) => e.githubId !== entry.githubId) });
    setNotice(`${label(entry)} removed. ${entry.workspace ? 'Their existing workspace keeps working.' : ''}`.trim());
  }

  // Positions and held seats are the server's to compute: after a change to
  // the line or the block list, show the result at once, then re-read.
  function letIn(entry: AccessEntry) {
    setData((d) => d && { ...d, waitlist: d.waitlist.filter((w) => w.githubId !== entry.githubId) });
    added(entry);
    void load();
  }

  function unwaited(entry: WaitlistEntry) {
    setData((d) => d && { ...d, waitlist: d.waitlist.filter((w) => w.githubId !== entry.githubId) });
    setNotice(`${label(entry)} removed from the waitlist.`);
    void load();
  }

  function blocked(entry: BlockedEntry, workspace: AccessWorkspace | null) {
    setData((d) => d && { ...d, blocked: [entry, ...d.blocked.filter((b) => b.githubId !== entry.githubId)] });
    setNotice(`${label(entry)} is blocked.${workspace ? ' Their existing workspace keeps working.' : ''}`);
    void load();
  }

  function unblocked(githubId: string, name: string) {
    setData((d) => d && { ...d, blocked: d.blocked.filter((b) => b.githubId !== githubId) });
    setNotice(`${name} is unblocked.`);
    void load();
  }

  const host = hostOf(data?.signupUrl);
  return (
    <div class="app">
      <header class="hdr">
        <div>
          <button class="crumb" onClick={() => navigate('/')}>← Workspaces</button>
          <h1>Signup access</h1>
          <p class="sub">
            People who can create their own workspace{host ? <> at <strong>{host}</strong></> : ''}. Changes
            apply within seconds — no redeploy.
          </p>
          {data && <Rules policy={data.policy} />}
        </div>
        <div class="hdr-actions">
          <button class="btn ghost" disabled={loading} onClick={() => void load()}>
            {loading && data ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </header>

      <AddPerson
        noteMax={data?.noteMax}
        onAdded={added}
        onBlocked={blocked}
        onUnblocked={unblocked}
        onUncertain={() => void load()}
        onStart={() => setNotice(null)}
      />

      {notice && (
        <div class="banner ok access-notice" role="status">
          <span>✓ {notice}</span>
          {data?.signupUrl && <CopyLink url={data.signupUrl} />}
        </div>
      )}

      {problem && (
        <ResourceStatus problem={problem} refreshing={loading} updatedAt={updatedAt} stale={!!data} retry={() => void load()} />
      )}

      {!data && loading && !problem && (
        <div class="empty loading" role="status">
          <span class="spinner" aria-hidden="true" />
          {slow ? (
            <span>
              Still loading — the controller is slow to answer.{' '}
              <button class="btn ghost" onClick={() => void load()}>Retry</button>
            </span>
          ) : (
            'Loading signup access…'
          )}
        </div>
      )}

      {data && <Waitlist data={data} onLetIn={letIn} onRemoved={unwaited} onUncertain={() => void load()} />}
      {data && <AccessList data={data} fresh={fresh} onRemoved={removed} onUncertain={() => void load()} />}
      {data && <BlockedList entries={data.blocked} onUnblocked={unblocked} onUncertain={() => void load()} />}
    </div>
  );
}

/** The approval rules in one line. Read-only: they come from the Helm values. */
function Rules({ policy }: { policy: AccessPolicy }) {
  const parts = policy.autoApprove
    ? ['Automatic approval on',
      policy.minAccountAgeDays ? `accounts ${policy.minAccountAgeDays}+ days old` : 'any account age',
      `${policy.seats.used} of ${policy.seats.limit} seats used`]
    : ['Automatic approval off', 'only people on the list can sign up'];
  if (policy.waitlist) parts.push('waitlist on');
  return (
    <p class="access-rules">
      {parts.join(' · ')} <span class="access-muted">Set in the Helm values</span>
    </p>
  );
}

type Decision = 'allow' | 'block' | 'unblock';

function AddPerson({ noteMax, onAdded, onBlocked, onUnblocked, onUncertain, onStart }: {
  /** From the server; unknown until the list loads (the server checks it anyway). */
  noteMax?: number;
  onAdded: (entry: AccessEntry) => void;
  onBlocked: (entry: BlockedEntry, workspace: AccessWorkspace | null) => void;
  onUnblocked: (githubId: string, name: string) => void;
  onUncertain: () => void;
  onStart: () => void;
}) {
  const [login, setLogin] = useState('');
  const [hint, setHint] = useState<string | null>(null);
  const [looking, setLooking] = useState(false);
  const [account, setAccount] = useState<GithubAccount | null>(null);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState<Decision | null>(null);
  const [last, setLast] = useState<Decision>('allow');
  const [problem, setProblem] = useState<Problem | null>(null);
  const input = useRef<HTMLInputElement>(null);

  async function lookUp(e?: Event) {
    e?.preventDefault();
    const name = login.trim().replace(/^@/, '');
    if (!name || looking) return;
    if (!LOGIN_RE.test(name)) {
      setHint('GitHub usernames use letters, numbers and single hyphens.');
      return;
    }
    onStart();
    setLooking(true);
    setHint(null);
    setProblem(null);
    setAccount(null);
    try {
      setAccount(await lookupAccount(name));
      setNote('');
    } catch (e2) {
      setProblem(accessProblem(e2));
    } finally {
      setLooking(false);
    }
  }

  /** Allow, block or unblock the account in the preview. */
  async function decide(kind: Decision) {
    if (!account || busy) return;
    setBusy(kind);
    setLast(kind);
    setProblem(null);
    try {
      if (kind === 'allow') {
        onAdded((await allowAccount(account.login, account.githubId, note.trim())).entry);
      } else if (kind === 'block') {
        onBlocked((await blockAccount(account.login, account.githubId, note.trim())).entry, account.workspace);
      } else {
        await unblockAccount(account.githubId);
        onUnblocked(account.githubId, `@${account.login}`);
      }
      setAccount(null);
      setLogin('');
      setNote('');
      input.current?.focus();
    } catch (e2) {
      const p = accessProblem(e2);
      if (p.code === 'request_timeout') {
        // The write may still have landed: re-read instead of guessing.
        p.error += ' Refreshing the list to check.';
        onUncertain();
      }
      if (p.code === 'github_user_changed') setAccount(null);
      setProblem(p);
    } finally {
      setBusy(null);
    }
  }

  function cancel() {
    setAccount(null);
    setProblem(null);
    input.current?.focus();
  }

  return (
    <section class="access-add" aria-label="Add a person">
      <form class="field" onSubmit={lookUp}>
        <label class="field-label" for="access-login">Add a person by GitHub username</label>
        <div class="field-row">
          <input
            ref={input}
            id="access-login"
            class="input"
            type="text"
            autocomplete="off"
            autocapitalize="none"
            spellcheck={false}
            placeholder="octocat"
            value={login}
            disabled={looking}
            aria-invalid={!!hint}
            onInput={(e) => {
              setLogin((e.target as HTMLInputElement).value);
              setHint(null);
            }}
          />
          <button class="btn" type="submit" disabled={looking || !login.trim()}>
            {looking ? 'Looking up…' : 'Look up'}
          </button>
        </div>
        {hint && <div class="access-hint" role="alert">{hint}</div>}
      </form>

      {problem && <InlineProblem problem={problem} retry={account ? () => decide(last) : lookUp} />}

      {account && (
        <div class="prov-preview" onKeyDown={(e) => e.key === 'Escape' && cancel()}>
          <div class="prov-user">
            <Avatar id={account.githubId} login={account.login} src={account.avatarUrl} />
            <div class="access-text">
              <div class="prov-name">{account.name || account.login}</div>
              <div class="row-meta">@{account.login} · ID {account.githubId}</div>
            </div>
            <WorkspaceLink workspace={account.workspace} quiet />
          </div>
          {account.blocked ? (
            <div class="access-actions">
              <span class="sub">Blocked — they can’t sign up or join the waitlist.</span>
              <button class="btn ghost" disabled={!!busy} onClick={() => void decide('unblock')}>
                {busy === 'unblock' ? 'Unblocking…' : `Unblock @${account.login}`}
              </button>
              <button class="btn ghost" disabled={!!busy} onClick={cancel}>Done</button>
            </div>
          ) : account.allowed ? (
            <div class="access-actions">
              <span class="sub">
                {account.source === 'helm' ? 'Already allowed by the Helm values.' : 'Already on the list.'}
              </span>
              <button class="btn ghost" onClick={cancel}>Done</button>
            </div>
          ) : (
            <>
              <label class="field">
                <span class="field-label">Note (optional)</span>
                <input
                  class="input"
                  maxLength={noteMax}
                  placeholder="e.g. Spring intern"
                  value={note}
                  onInput={(e) => setNote((e.target as HTMLInputElement).value)}
                />
              </label>
              <div class="access-actions">
                <button class="btn start" disabled={!!busy} onClick={() => void decide('allow')}>
                  {busy === 'allow' ? 'Allowing…' : `Allow @${account.login}`}
                </button>
                <button class="btn ghost" disabled={!!busy} onClick={() => void decide('block')}>
                  {busy === 'block' ? 'Blocking…' : 'Block'}
                </button>
                <button class="btn ghost" disabled={!!busy} onClick={cancel}>Cancel</button>
              </div>
            </>
          )}
        </div>
      )}
    </section>
  );
}

/** People in line, first in first served. Shown while the waitlist is on, or
 *  while anyone is still in it. */
function Waitlist({ data, onLetIn, onRemoved, onUncertain }: {
  data: AccessOverview;
  onLetIn: (entry: AccessEntry) => void;
  onRemoved: (entry: WaitlistEntry) => void;
  onUncertain: () => void;
}) {
  const [page, setPage] = useState(0);
  const waiting = data.waitlist;
  if (!data.policy.waitlist && waiting.length === 0) return null;
  const { rows, cur, pages } = paged(waiting, page);
  return (
    <section class="access-section" aria-label="Waitlist">
      <h2 class="access-title">Waitlist <span class="access-count">{waiting.length}</span></h2>
      {waiting.length === 0 ? (
        <div class="empty">No one is waiting.</div>
      ) : (
        <ul class="list" aria-label="Waitlist">
          {rows.map((w) => (
            <WaitRow key={w.githubId} entry={w} onLetIn={onLetIn} onRemoved={onRemoved} onUncertain={onUncertain} />
          ))}
        </ul>
      )}
      <Pager total={waiting.length} cur={cur} pages={pages} onPage={setPage} />
    </section>
  );
}

function WaitRow({ entry, onLetIn, onRemoved, onUncertain }: {
  entry: WaitlistEntry;
  onLetIn: (entry: AccessEntry) => void;
  onRemoved: (entry: WaitlistEntry) => void;
  onUncertain: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const write = useWrite(onUncertain);
  const name = label(entry);
  const letIn = () => write.run('admit', () => admitWaitlisted(entry.githubId), (r) => onLetIn(r.entry));
  const remove = () => write.run('remove', () => removeWaitlisted(entry.githubId), () => onRemoved(entry));
  return (
    <li class="access-row">
      <div class="access-main">
        <Avatar id={entry.githubId} login={entry.login} />
        <div class="access-text">
          <div class="access-name">
            <span class="access-position">#{entry.position}</span>
            <ProfileLink login={entry.login} name={name} />
            {entry.seatHeld && (
              <span class="pill pill-running" title="A seat is free for them: they can create a workspace now">Seat held</span>
            )}
          </div>
          <div class="row-meta">{['ID ' + entry.githubId, entry.joinedAt && `joined ${fmtAgo(entry.joinedAt)}`].filter(Boolean).join(' · ')}</div>
        </div>
        {!confirming && (
          <div class="access-actions">
            <button class="btn start" disabled={!!write.busy} aria-label={`Let ${name} in`} onClick={() => void letIn()}>
              {write.busy === 'admit' ? 'Letting in…' : 'Let in'}
            </button>
            <button class="btn ghost" disabled={!!write.busy} aria-label={`Remove ${name} from the waitlist`} onClick={() => setConfirming(true)}>
              Remove
            </button>
          </div>
        )}
      </div>
      {confirming && (
        <div class="access-confirm" role="group" aria-label={`Confirm removing ${name} from the waitlist`}>
          <p>Remove {name} from the waitlist? They can rejoin at the back of the line.</p>
          <div class="access-actions">
            <button class="btn stop" disabled={!!write.busy} onClick={() => void remove()}>
              {write.busy === 'remove' ? 'Removing…' : 'Remove'}
            </button>
            <button class="btn ghost" disabled={!!write.busy} onClick={() => { setConfirming(false); write.clear(); }}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {write.problem && <InlineProblem problem={write.problem} retry={write.retry} />}
    </li>
  );
}

function AccessList({ data, fresh, onRemoved, onUncertain }: {
  data: AccessOverview;
  fresh: string | null;
  onRemoved: (entry: AccessEntry) => void;
  onUncertain: () => void;
}) {
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(0);
  const entries = data.entries;
  if (entries.length === 0) {
    return (
      <div class="empty">
        No one is on the list yet.
        <div class="access-empty-sub">Look up a GitHub username above to let them sign up.</div>
      </div>
    );
  }
  const q = query.trim().toLowerCase().replace(/^@/, '');
  const shown = q ? entries.filter((e) => [e.login, e.githubId, e.note, e.addedBy]
    .some((v) => v?.toLowerCase().includes(q))) : entries;
  const { rows, cur, pages } = paged(shown, page);
  return (
    <section class="access-section" aria-label="People who can sign up">
      <div class="access-head">
        <span>{entries.length} {entries.length === 1 ? 'person' : 'people'}</span>
        {entries.length > SEARCH_FROM && (
          <input
            class="search access-search"
            type="search"
            placeholder="Search…"
            aria-label="Search people"
            value={query}
            onInput={(e) => { setQuery((e.target as HTMLInputElement).value); setPage(0); }}
          />
        )}
      </div>
      {entries.filter((e) => e.source === 'console').length >= data.limit && (
        <div class="banner warn" role="status">The list is full ({data.limit}). Remove someone to add another person.</div>
      )}
      {rows.length === 0 ? (
        <div class="empty">No one matches “{query.trim()}”.</div>
      ) : (
        <ul class="list" aria-label="People who can sign up">
          {rows.map((e) => (
            <AccessRow key={e.githubId} entry={e} fresh={fresh === e.githubId} onRemoved={onRemoved} onUncertain={onUncertain} />
          ))}
        </ul>
      )}
      <Pager total={shown.length} cur={cur} pages={pages} onPage={setPage} />
    </section>
  );
}

function AccessRow({ entry, fresh, onRemoved, onUncertain }: {
  entry: AccessEntry;
  fresh: boolean;
  onRemoved: (entry: AccessEntry) => void;
  onUncertain: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const write = useWrite(onUncertain);
  const name = label(entry);
  const remove = () => write.run('remove', () => removeAccount(entry.githubId), () => onRemoved(entry));

  const meta = entry.source === 'helm'
    ? `${entry.login ? `ID ${entry.githubId} · ` : ''}Set in the Helm values — change it there`
    : [`ID ${entry.githubId}`, entry.addedBy && `added by ${entry.addedBy}`, fmtAgo(entry.addedAt)]
      .filter(Boolean).join(' · ');
  return (
    <li class={`access-row${fresh ? ' fresh' : ''}`}>
      <div class="access-main">
        <Avatar id={entry.githubId} login={entry.login} />
        <div class="access-text">
          <div class="access-name">
            <ProfileLink login={entry.login} name={name} />
            {entry.source === 'helm' && <span class="pill pill-helm" title="Set in the Helm values">Helm</span>}
          </div>
          <div class="row-meta" title={entry.addedAt ? new Date(entry.addedAt * 1000).toLocaleString() : undefined}>{meta}</div>
          {entry.note && <div class="access-note">{entry.note}</div>}
        </div>
        <WorkspaceLink workspace={entry.workspace} />
        {entry.source === 'console' && !confirming && (
          <button class="btn ghost access-remove" aria-label={`Remove ${name}`} onClick={() => setConfirming(true)}>
            Remove
          </button>
        )}
      </div>
      {confirming && (
        <div class="access-confirm" role="group" aria-label={`Confirm removing ${name}`}>
          <p>
            Remove {name}? They won’t be able to create a new workspace.
            {entry.workspace && ' Their existing workspace keeps working — delete it from its page if access must end.'}
          </p>
          <div class="access-actions">
            <button class="btn stop" disabled={!!write.busy} onClick={() => void remove()}>
              {write.busy ? 'Removing…' : 'Remove'}
            </button>
            <button class="btn ghost" disabled={!!write.busy} onClick={() => { setConfirming(false); write.clear(); }}>
              Cancel
            </button>
          </div>
          {write.problem && <InlineProblem problem={write.problem} retry={write.retry} />}
        </div>
      )}
    </li>
  );
}

/** Accounts that can't sign up or join the waitlist. Hidden while empty:
 *  blocking starts from a lookup. */
function BlockedList({ entries, onUnblocked, onUncertain }: {
  entries: BlockedEntry[];
  onUnblocked: (githubId: string, name: string) => void;
  onUncertain: () => void;
}) {
  const [page, setPage] = useState(0);
  if (entries.length === 0) return null;
  const { rows, cur, pages } = paged(entries, page);
  return (
    <section class="access-section" aria-label="Blocked">
      <h2 class="access-title">Blocked <span class="access-count">{entries.length}</span></h2>
      <ul class="list" aria-label="Blocked">
        {rows.map((b) => <BlockedRow key={b.githubId} entry={b} onUnblocked={onUnblocked} onUncertain={onUncertain} />)}
      </ul>
      <Pager total={entries.length} cur={cur} pages={pages} onPage={setPage} />
    </section>
  );
}

function BlockedRow({ entry, onUnblocked, onUncertain }: {
  entry: BlockedEntry;
  onUnblocked: (githubId: string, name: string) => void;
  onUncertain: () => void;
}) {
  const write = useWrite(onUncertain);
  const name = label(entry);
  const unblock = () => write.run('unblock', () => unblockAccount(entry.githubId), () => onUnblocked(entry.githubId, name));
  return (
    <li class="access-row">
      <div class="access-main">
        <Avatar id={entry.githubId} login={entry.login} />
        <div class="access-text">
          <div class="access-name"><ProfileLink login={entry.login} name={name} /></div>
          <div class="row-meta">
            {[`ID ${entry.githubId}`, entry.addedBy && `blocked by ${entry.addedBy}`, fmtAgo(entry.addedAt)].filter(Boolean).join(' · ')}
          </div>
          {entry.note && <div class="access-note">{entry.note}</div>}
        </div>
        <button class="btn ghost" disabled={!!write.busy} aria-label={`Unblock ${name}`} onClick={() => void unblock()}>
          {write.busy ? 'Unblocking…' : 'Unblock'}
        </button>
      </div>
      {write.problem && <InlineProblem problem={write.problem} retry={write.retry} />}
    </li>
  );
}

/** One write from a row: which action is running, and its failure as a short
 *  problem with Retry. A timed-out write may still have landed, so the list
 *  is re-read instead of guessing. */
function useWrite(onUncertain: () => void) {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const again = useRef<() => void>(() => {});

  async function run<T>(action: string, call: () => Promise<T>, done: (result: T) => void) {
    if (busy) return;
    again.current = () => void run(action, call, done);
    setBusy(action);
    setProblem(null);
    try {
      const result = await call();
      setBusy(null);
      done(result);
    } catch (e) {
      const p = accessProblem(e);
      if (p.code === 'request_timeout') {
        p.error += ' Refreshing the list to check.';
        onUncertain();
      }
      setProblem(p);
      setBusy(null);
    }
  }

  return { busy, problem, run, retry: () => again.current(), clear: () => setProblem(null) };
}

/** The rows of one page, clamped when the list shrinks under the pager. */
function paged<T>(items: T[], page: number) {
  const pages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const cur = Math.min(page, pages - 1);
  return { rows: items.slice(cur * PAGE_SIZE, (cur + 1) * PAGE_SIZE), cur, pages };
}

function Pager({ total, cur, pages, onPage }: { total: number; cur: number; pages: number; onPage: (page: number) => void }) {
  if (pages <= 1) return null;
  return (
    <div class="pager">
      <span class="pager-info">{cur * PAGE_SIZE + 1}–{Math.min((cur + 1) * PAGE_SIZE, total)} of {total}</span>
      <div class="pager-btns">
        <button class="btn ghost" disabled={cur === 0} onClick={() => onPage(cur - 1)}>← Prev</button>
        <span class="pager-pos">Page {cur + 1} / {pages}</span>
        <button class="btn ghost" disabled={cur >= pages - 1} onClick={() => onPage(cur + 1)}>Next →</button>
      </div>
    </div>
  );
}

function ProfileLink({ login, name }: { login: string | null; name: string }) {
  return login ? <a href={`${GITHUB_WEB}/${login}`} target="_blank" rel="noreferrer">{name}</a> : <>{name}</>;
}

function WorkspaceLink({ workspace, quiet }: { workspace: AccessWorkspace | null; quiet?: boolean }) {
  if (!workspace) return quiet ? null : <span class="access-none">No workspace yet</span>;
  if (workspace.stage === 'ready') {
    return <a class="pill pill-running access-ws" href={`#/w/${workspace.slug}`}>Workspace →</a>;
  }
  const failed = workspace.stage === 'failed';
  return (
    <a class={`pill ${failed ? 'pill-degraded' : 'pill-transitioning'} access-ws`} href={`#/provision/${workspace.slug}`}>
      {failed ? 'Setup failed' : 'Setting up'}
    </a>
  );
}

function InlineProblem({ problem, retry }: { problem: Problem; retry: () => void }) {
  return (
    <div class="access-problem" role="alert">
      <span>{problem.error}</span>
      {problem.retryable && <button class="chip" onClick={() => void retry()}>Retry</button>}
      {problem.code === 'unauthorized' && <a class="panel-link" href="/oauth2/start">Sign in</a>}
      {/* A reference only helps with a fault on our side, not with a typo. */}
      {problem.retryable && problem.error_id && <span class="access-ref">Ref {problem.error_id}</span>}
    </div>
  );
}

function Avatar({ id, login, src }: { id: string; login: string | null; src?: string }) {
  const [failed, setFailed] = useState(false);
  // The initial sits under the photo, so the circle is never blank while the
  // photo loads (slow networks) and stays meaningful if it fails.
  return (
    <span class="access-avatar access-initial" aria-hidden="true">
      {(login || '#')[0].toUpperCase()}
      {!failed && (
        <img
          src={src || `${GITHUB_AVATARS}/u/${id}?s=80`}
          alt=""
          width={36}
          height={36}
          onError={() => setFailed(true)}
        />
      )}
    </span>
  );
}

function CopyLink({ url }: { url: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      setState('copied');
    } catch {
      setState('failed');   // e.g. no clipboard permission: show the link to copy by hand
    }
  }
  if (state === 'failed') return <code class="access-url">{url}</code>;
  return <button class="btn ghost" onClick={() => void copy()}>{state === 'copied' ? 'Copied' : 'Copy signup link'}</button>;
}

function label(entry: { login: string | null; githubId: string }): string {
  return entry.login ? `@${entry.login}` : `GitHub ID ${entry.githubId}`;
}

function hostOf(url: string | undefined): string {
  try {
    return url ? new URL(url).host : '';
  } catch {
    return '';
  }
}
