import { useEffect, useState } from 'preact/hooks';
import { getHypervisorConfig, type HypervisorConfig } from '../../api/hypervisor';
import { terminalUrl } from '../../api/tasks';
import {
  listProviderKeys,
  setProviderKey,
  deleteProviderKey,
  type ProviderVar,
  type ProviderKeysView,
} from '../../api/providerKeys';
import {
  getSubscriptions,
  logoutSubscription,
  type SubscriptionProvider,
  type SubscriptionStatus,
  type SubscriptionsView,
} from '../../api/subscriptions';
import { Button } from '../../components/primitives/Button';
import { Input } from '../../components/primitives/Input';
import { Pill } from '../../components/primitives/Pill';
import { Icon } from '../../components/Icon';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { ClaudeConnect } from '../../components/ClaudeConnect';
import { AntigravityConnect } from '../../components/AntigravityConnect';
import { pushToast } from '../../store/ui';

const PROVIDERS: { var: ProviderVar; label: string; hint: string }[] = [
  { var: 'OPENCODE_API_KEY', label: 'OpenCode Zen', hint: 'API key for the OpenCode Zen gateway.' },
  { var: 'OPENROUTER_API_KEY', label: 'OpenRouter', hint: 'Powers OpenCode + OpenRouter-backed models.' },
  { var: 'DEEPSEEK_API_KEY', label: 'DeepSeek', hint: 'DeepSeek API key.' },
  { var: 'ANTHROPIC_API_KEY', label: 'Anthropic', hint: 'Overrides the Claude subscription/oauth default when set.' },
  { var: 'OPENAI_API_KEY', label: 'OpenAI', hint: 'Whisper transcription for the voice interface (mobile mic), plus any OpenAI-backed tools.' },
  { var: 'GEMINI_API_KEY', label: 'Gemini (Antigravity)', hint: 'Antigravity uses the Gemini API with this key instead of your Google sign-in.' },
];

const SUBSCRIPTIONS: { id: SubscriptionProvider; label: string }[] = [
  { id: 'claude', label: 'Claude' },
  { id: 'codex', label: 'Codex' },
  { id: 'antigravity', label: 'Antigravity' },
];

/**
 * Antigravity's row (#958). Google sign-in has no headless sign-out in `agy`,
 * so instead of a Log out button the row explains how to sign out from the
 * terminal. A Gemini key, when set, wins over the sign-in and CAN be removed
 * here.
 */
function AntigravityRow({
  st,
  busy,
  onRemoveKey,
  onConnected,
}: {
  st: SubscriptionStatus;
  busy: boolean;
  onRemoveKey: () => void;
  onConnected: () => void;
}) {
  let tone: 'success' | 'warn' | 'neutral' = 'neutral';
  let text = 'not signed in';
  if (st.logged_in) {
    tone = 'success';
    text = 'Google · signed in';
  } else if (st.unknown) {
    text = 'status unknown';
  }
  return (
    <div class="settings-sub-row">
      <div class="settings-sub-label">
        <span class="settings-sub-name">Antigravity</span>
        <Pill tone={tone} mono>{text}</Pill>
        {st.api_key && <Pill tone="success" mono>API key in use</Pill>}
      </div>
      {st.api_key && (
        <div class="settings-sub-control">
          <Button variant="secondary" type="button" disabled={busy} onClick={onRemoveKey}>
            Remove Gemini key
          </Button>
        </div>
      )}
      {st.api_key && (
        <div class="settings-sub-note settings-radio-hint muted">
          {st.logged_in
            ? 'A saved Gemini API key is overriding the Google sign-in.'
            : 'Antigravity uses the saved Gemini API key.'}
        </div>
      )}
      {st.logged_in && (
        <details class="settings-sub-note settings-row-hint">
          <summary>How to sign out of Google</summary>
          <p>
            Antigravity can't sign out from Settings. Open the
            {' '}<a href={terminalUrl()} target="_blank" rel="noopener noreferrer">workspace terminal</a>,
            run <code>agy</code>, then type <code>/logout</code>.
          </p>
        </details>
      )}
      {!st.logged_in && !st.unknown && (
        <div class="settings-sub-note">
          <AntigravityConnect onConnected={onConnected} />
        </div>
      )}
    </div>
  );
}

function formatExpiry(ms: number | null | undefined): string {
  if (!ms) return '';
  try {
    return new Date(ms).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
  } catch {
    return '';
  }
}

/** `?provider=OPENROUTER_API_KEY` (or a runtime id such as `codex`): the row a
 *  sign-in card sent the user to (#1142). */
function linkedProvider(): string {
  try {
    return new URLSearchParams(window.location.search).get('provider') ?? '';
  } catch {
    return '';
  }
}

export function ProviderKeysSection() {
  const [linked] = useState(linkedProvider);
  const [authHelp, setAuthHelp] = useState<HypervisorConfig['authHelp']>();
  const [view, setView] = useState<ProviderKeysView | null>(null);
  const [subs, setSubs] = useState<SubscriptionsView | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [logoutTarget, setLogoutTarget] = useState<SubscriptionProvider | null>(null);

  async function refresh() {
    try {
      const r = await listProviderKeys();
      setView(r.providers);
    } catch {
      // server unavailable — leave view null
    }
  }
  async function refreshSubs() {
    try {
      const r = await getSubscriptions();
      setSubs(r.subscriptions);
    } catch {
      // server unavailable — leave subs null
    }
  }
  useEffect(() => { void refresh(); void refreshSubs(); }, []);
  // Bring the linked row into view once it has rendered.
  useEffect(() => {
    if (!linked) return;
    const el = document.getElementById(`provider-row-${linked}`);
    el?.scrollIntoView?.({ block: 'center' });
  }, [linked, view, authHelp]);
  useEffect(() => {
    let live = true;
    void getHypervisorConfig().then((cfg) => { if (live) setAuthHelp(cfg.authHelp); }).catch(() => {});
    return () => { live = false; };
  }, []);

  async function onSave(p: ProviderVar) {
    const key = (drafts[p] ?? '').trim();
    if (!key) return;
    setBusy(p);
    try {
      await setProviderKey(p, key);
      pushToast('Key saved', { kind: 'success' });
      setDrafts((d) => ({ ...d, [p]: '' }));
      await refresh();
      // A new ANTHROPIC_API_KEY changes whether the Claude subscription is
      // overridden — keep the subscription block in sync.
      await refreshSubs();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Save failed', { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function onClear(p: ProviderVar) {
    setBusy(p);
    try {
      await deleteProviderKey(p);
      pushToast('Key cleared', { kind: 'info' });
      await refresh();
      await refreshSubs();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Clear failed', { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function onLogout(p: SubscriptionProvider) {
    setBusy(`sub:${p}`);
    setLogoutTarget(null);
    try {
      await logoutSubscription(p);
      pushToast('Logged out', { kind: 'info' });
      await refreshSubs();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Logout failed', { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  return (
    <section class="settings-section">
      <h2 class="settings-section-title">Provider API keys</h2>
      <p class="settings-row-hint muted">
        Agent sign-ins belong to this workspace. A login on another computer does not connect it here.
        {' '}<a href={terminalUrl()} target="_blank" rel="noopener noreferrer">Open workspace terminal</a>
      </p>
      {Object.entries(authHelp ?? {}).map(([id, help]) => (
        <details key={id} id={`provider-row-${id}`} class={`settings-row-hint${linked === id ? ' settings-row-linked' : ''}`} open={linked === id || undefined}>
          <summary>{help.label} authentication</summary>
          <p>{help.instructions}</p>
        </details>
      ))}
      <p class="settings-row-hint muted">
        Set your own model-provider keys for this workspace. Stored securely on your workspace disk
        and used the next time an assistant runs — no redeploy. Leave blank to use the workspace default.
      </p>

      {subs && (
        <div class="settings-subs">
          <div class="settings-subs-title muted">Subscription logins</div>
          {SUBSCRIPTIONS.map((s) => {
            const st = subs[s.id];
            // Codex isn't in older images — hide the row entirely when the CLI
            // is absent and there's nothing to report.
            if (s.id === 'codex' && st?.available === false && !st?.logged_in) return null;
            if (s.id === 'antigravity') {
              // Hidden on older servers and when `agy` isn't in this image.
              if (!st || st.available === false) return null;
              return (
                <AntigravityRow
                  key={s.id}
                  st={st}
                  busy={busy === 'GEMINI_API_KEY'}
                  onRemoveKey={() => void onClear('GEMINI_API_KEY')}
                  onConnected={() => void refreshSubs()}
                />
              );
            }
            const busyThis = busy === `sub:${s.id}`;
            let tone: 'success' | 'warn' | 'neutral' = 'neutral';
            let text = 'not signed in';
            if (st?.logged_in) {
              const plan = st.plan ? ` · ${st.plan}` : '';
              if (st.kind === 'api_key') {
                tone = 'success';
                text = 'API key';
              } else if (st.expired) {
                tone = 'warn';
                text = `subscription${plan} · expired`;
              } else {
                tone = 'success';
                const exp = formatExpiry(st.expires_at);
                text = `subscription${plan}${exp ? ` · expires ${exp}` : ''}`;
              }
            }
            return (
              <div class="settings-sub-row" key={s.id}>
                <div class="settings-sub-label">
                  <span class="settings-sub-name">{s.label}</span>
                  <Pill tone={tone} mono>{text}</Pill>
                </div>
                {st?.logged_in && (
                  <div class="settings-sub-control">
                    <Button
                      variant="secondary"
                      type="button"
                      disabled={busyThis}
                      onClick={() => setLogoutTarget(s.id)}
                    >
                      Log out
                    </Button>
                  </div>
                )}
                {st?.overridden_by_key && (
                  <div class="settings-sub-note settings-radio-hint muted">
                    A saved Anthropic API key is overriding this subscription.
                  </div>
                )}
                {s.id === 'claude' && st && (!st.logged_in || st.expired) && (
                  <div class="settings-sub-note">
                    <ClaudeConnect
                      reconnect={!!st.logged_in && !!st.expired}
                      onConnected={() => void refreshSubs()}
                    />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {PROVIDERS.map((prov) => {
        const status = view?.[prov.var];
        return (
          <div class={`settings-row${linked === prov.var ? ' settings-row-linked' : ''}`} key={prov.var} id={`provider-row-${prov.var}`}>
            <div class="settings-row-label">
              {prov.label}
              {' '}
              <Pill tone={status?.set ? 'success' : 'warn'} mono>
                {status?.set ? `set · ${status.hint}` : 'not set'}
              </Pill>
              <div class="settings-radio-hint muted">{prov.hint}</div>
            </div>
            <div class="settings-row-control" style={{ gap: 'var(--size-2)' }}>
              <Input
                fullWidth
                type="password"
                aria-label={`${prov.label} API key`}
                value={drafts[prov.var] ?? ''}
                placeholder={status?.set ? 'Replace key…' : 'Paste key…'}
                autoFocus={linked === prov.var}
                onInput={(e) => setDrafts((d) => ({ ...d, [prov.var]: (e.target as HTMLInputElement).value }))}
              />
              <Button
                variant="primary"
                type="button"
                disabled={busy === prov.var || !(drafts[prov.var] ?? '').trim()}
                onClick={() => onSave(prov.var)}
              >
                <Icon name="check" size={14} /> Save
              </Button>
              {status?.set && (
                <Button
                  variant="secondary"
                  type="button"
                  disabled={busy === prov.var}
                  onClick={() => onClear(prov.var)}
                >
                  Clear
                </Button>
              )}
            </div>
          </div>
        );
      })}

      <ConfirmDialog
        open={logoutTarget !== null}
        title="Log out of subscription?"
        body={
          logoutTarget
            ? `This runs the ${logoutTarget} CLI logout and clears its saved credentials in this workspace. Assistants using it will stop working until you sign in again.`
            : ''
        }
        confirmLabel="Log out"
        destructive
        onConfirm={() => logoutTarget && onLogout(logoutTarget)}
        onCancel={() => setLogoutTarget(null)}
      />
    </section>
  );
}
