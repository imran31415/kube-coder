import { useEffect, useState } from 'preact/hooks';
import { signal } from '@preact/signals';
import { currentPath, navigate, pathSuffix } from '../../store/router';
import { pushToast } from '../../store/ui';
import { Button } from '../../components/primitives/Button';
import { Input } from '../../components/primitives/Input';
import { Pill } from '../../components/primitives/Pill';
import { Icon } from '../../components/Icon';
import { EmptyState } from '../../components/primitives/EmptyState';
import { CardListSkeleton } from '../../components/primitives/Skeleton';
import { MutatorOnly } from '../../components/MutatorOnly';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { Modal } from '../../components/Modal';
import {
  type AppEntry,
  appSection,
  kindReason,
  listApps,
  pinApp,
  unpinApp,
  proxyUrl,
} from '../../api/apps';
import { ApiError } from '../../api/client';
import { requestedPort } from '../../store/scans';
import { serverMode } from '../../store/server-mode';
import { AppEmbed } from './AppEmbed';
import './apps.css';

// Top-level signals — survive across mounts of the route component so
// the list doesn't blank-flash every time the user navigates between
// /apps and /apps/<port>.
const apps = signal<AppEntry[]>([]);
const loaded = signal<boolean>(false);
const error = signal<string | null>(null);
const unavailable = signal<string | null>(null);

async function refresh() {
  try {
    const res = await listApps();
    apps.value = res.apps;
    unavailable.value = res.unavailable_reason;
    error.value = null;
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    loaded.value = true;
  }
}

export function AppsRoute() {
  // Sub-path support: `/apps`         → list view
  //                  `/apps/<port>`   → embedded iframe for that app
  const suffix = pathSuffix(currentPath.value).split('/')[0];
  const embedPort = /^\d+$/.test(suffix) ? Number(suffix) : null;

  useEffect(() => {
    void refresh();
    // The /proc/net/tcp[6] snapshot can change every few seconds when
    // the user is starting/stopping dev servers. A quiet 5s refresh
    // surfaces "stopped" → "running" transitions without being so
    // chatty it hammers the loopback parse on every tick.
    const id = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      void refresh();
    }, 5000);
    return () => window.clearInterval(id);
  }, []);

  if (embedPort !== null) {
    return <AppEmbed port={embedPort} appsList={apps.value} />;
  }
  return <AppsList />;
}

function AppsList() {
  const [pinDraft, setPinDraft] = useState<{ port: string; name: string; strip_prefix: boolean } | null>(null);
  const [confirmUnpin, setConfirmUnpin] = useState<AppEntry | null>(null);

  const rows = apps.value;
  const webRows = rows.filter((a) => appSection(a) === 'web');
  const otherRows = rows.filter((a) => appSection(a) === 'other');
  const internalRows = rows.filter((a) => appSection(a) === 'internal');
  const pinFromRow = (a: AppEntry) =>
    setPinDraft({ port: String(a.port), name: a.name, strip_prefix: false });
  return (
    <div class="route route-apps">
      <header class="route-header route-header-with-action">
        <div>
          <h1 class="route-title">Apps</h1>
          <p class="route-subtitle muted">
            Locally-listening services discovered on this workspace. Pin a
            port to give it a friendly name and access it from the dashboard.
          </p>
        </div>
        <MutatorOnly>
          <Button variant="primary" size="md" onClick={() =>
            setPinDraft({ port: '', name: '', strip_prefix: false })
          }>
            <Icon name="plus" size={14} /> Pin port
          </Button>
        </MutatorOnly>
      </header>

      {unavailable.value && (
        <div class="apps-banner" role="status">
          <strong>Embedded apps disabled.</strong> {unavailable.value}{' '}
          You can still open apps in a new tab.
        </div>
      )}
      {error.value && <div class="apps-error" role="alert">{error.value}</div>}

      {!loaded.value && rows.length === 0 && !error.value ? (
        <section class="apps-section" aria-labelledby="apps-web-title">
          <h2 class="apps-section-title" id="apps-web-title">Web apps</h2>
          <CardListSkeleton count={3} label="Finding running apps…" />
        </section>
      ) : loaded.value && rows.length === 0 ? (
        <EmptyState
          icon={<Icon name="link" size={24} />}
          title="No apps detected"
          description="Start a local server on this workspace (e.g. python3 -m http.server 8000, npm run dev) and it'll appear here. Pin a port to keep it listed even when stopped."
        />
      ) : (
        <>
          <section class="apps-section" aria-labelledby="apps-web-title">
            <h2 class="apps-section-title" id="apps-web-title">Web apps</h2>
            {loaded.value && webRows.length === 0 ? (
              <EmptyState
                icon={<Icon name="link" size={24} />}
                title="No web apps running"
                description="Start a dev server or pin a port."
              />
            ) : (
              <ul class="apps-list" aria-label="Web apps">
                {webRows.map((a) => (
                  <AppRow
                    key={a.port}
                    app={a}
                    canEmbed={!unavailable.value}
                    onUnpin={() => setConfirmUnpin(a)}
                  />
                ))}
              </ul>
            )}
          </section>

          {otherRows.length > 0 && (
            <section class="apps-section" aria-labelledby="apps-other-title">
              <h2 class="apps-section-title" id="apps-other-title">Other services</h2>
              <p class="apps-section-hint muted">
                Listening, but nothing here serves a web page. Pin one to
                treat it as a web app anyway.
              </p>
              <ServiceTable rows={otherRows} label="Other services" onPin={pinFromRow} />
            </section>
          )}

          {internalRows.length > 0 && (
            <details class="apps-section apps-internals">
              <summary class="apps-internals-summary">
                Agent &amp; tool internals{' '}
                <span class="muted">
                  · {internalRows.length} agent {internalRows.length === 1 ? 'port' : 'ports'}
                </span>
              </summary>
              <p class="apps-section-hint muted">
                Ports the agent CLIs running in this workspace hold for
                themselves. Nothing to open here.
              </p>
              <ServiceTable rows={internalRows} label="Agent and tool internals" onPin={pinFromRow} />
            </details>
          )}
        </>
      )}

      {pinDraft && (
        <PinDialog
          draft={pinDraft}
          onChange={setPinDraft}
          onClose={() => setPinDraft(null)}
          onSaved={() => { setPinDraft(null); void refresh(); }}
        />
      )}

      {confirmUnpin && (
        <ConfirmDialog
          open
          title={`Unpin port ${confirmUnpin.port}?`}
          body={`"${confirmUnpin.name}" will be removed from the list. The app keeps running; only the pin record is deleted.`}
          confirmLabel="Unpin"
          destructive
          onCancel={() => setConfirmUnpin(null)}
          onConfirm={async () => {
            const port = confirmUnpin.port;
            setConfirmUnpin(null);
            try {
              await unpinApp(port);
              await refresh();
              pushToast(`Unpinned port ${port}`, { kind: 'success' });
            } catch (e) {
              const msg = e instanceof Error ? e.message : String(e);
              pushToast(`Failed to unpin: ${msg}`, { kind: 'danger', ttl: 6000 });
            }
          }}
        />
      )}
    </div>
  );
}

function AppRow({
  app,
  canEmbed,
  onUnpin,
}: {
  app: AppEntry;
  canEmbed: boolean;
  onUnpin: () => void;
}) {
  const blocked = app.status === 'blocked';
  const stopped = app.status === 'stopped';
  return (
    <li class={`apps-row apps-row-${app.status}`}>
      <div class="apps-row-main">
        <div class="apps-row-name">
          {app.name || <span class="muted">port {app.port}</span>}
          {app.pinned && <Pill tone="info">pinned</Pill>}
          <StatusPill status={app.status} />
          {/* A pin wins over the probe, but the probe's answer is still a
              useful hint when it disagrees (#988). */}
          {app.pinned && app.kind && app.kind !== 'web' && (
            <Pill tone="neutral" title={`Detected: ${kindReason(app.kind)}`}>
              {app.kind}
            </Pill>
          )}
        </div>
        <div class="apps-row-meta muted">
          :{app.port}
          {app.addr && app.addr !== '127.0.0.1' && <> · {app.addr}</>}
          {app.strip_prefix && <> · keeps proxy prefix</>}
        </div>
      </div>
      <div class="apps-row-actions">
        {/* Security scanning (#726). Shown only on an app that is actually
            running, and only where the deployment supports scanning — this is
            where people discover the feature exists, so it lives next to the
            app rather than only behind a nav item they have to already know
            about. */}
        {!blocked && !stopped && serverMode.value.scansEnabled ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              // Carry the app this button belongs to. Without it the start
              // form fell back to "first reachable", so pressing Scan on one
              // app could aim real attack traffic at another.
              requestedPort.value = app.port;
              navigate('/security');
            }}
            title="Check this app for security holes"
          >
            Scan
          </Button>
        ) : null}
        {!blocked && (
          <>
            <Button
              variant="secondary"
              size="sm"
              disabled={stopped || !canEmbed}
              onClick={() => navigate(`/apps/${app.port}`)}
              title={
                !canEmbed
                  ? 'Embedding requires oauth2 auth mode'
                  : stopped
                    ? 'App is not currently listening'
                    : 'Open in dashboard'
              }
            >
              Open here
            </Button>
            <Button
              variant="ghost"
              size="sm"
              iconOnly
              disabled={stopped}
              onClick={() => window.open(proxyUrl(app.port), '_blank', 'noopener')}
              aria-label="Open in new tab"
              title="Open in new tab"
            >
              <Icon name="link" size={14} />
            </Button>
          </>
        )}
        {app.pinned && (
          <MutatorOnly>
            <Button
              variant="ghost"
              size="sm"
              iconOnly
              onClick={onUnpin}
              aria-label="Unpin"
              title="Unpin"
            >
              <Icon name="close" size={14} />
            </Button>
          </MutatorOnly>
        )}
      </div>
    </li>
  );
}

/** Compact rows for listeners that are not web apps (#988): no Open
 *  buttons, and the row says why. */
function ServiceTable({
  rows,
  label,
  onPin,
}: {
  rows: AppEntry[];
  label: string;
  onPin: (app: AppEntry) => void;
}) {
  return (
    <table class="apps-svc" aria-label={label}>
      <thead>
        <tr>
          <th scope="col">Port</th>
          <th scope="col">Process</th>
          <th scope="col" class="apps-svc-bind">Bind</th>
          <th scope="col">Kind</th>
          <th scope="col"><span class="sr-only">Actions</span></th>
        </tr>
      </thead>
      <tbody>
        {rows.map((a) => (
          <tr key={a.port} data-port={a.port}>
            <td class="apps-svc-port">:{a.port}</td>
            <td class="apps-svc-proc">
              {a.owner ? (
                <span class="apps-svc-comm" title={`pid ${a.owner.pid}`}>{a.owner.comm}</span>
              ) : (
                <span class="muted">unknown</span>
              )}
              {a.name && <span class="muted apps-svc-name"> · {a.name}</span>}
            </td>
            <td class="apps-svc-bind">{a.addr || '—'}</td>
            <td>
              <div class="apps-svc-kind">
                {a.kind && <Pill tone="neutral">{a.kind}</Pill>}
                <span class="apps-svc-reason muted">{kindReason(a.kind)}</span>
              </div>
            </td>
            <td class="apps-svc-actions">
              {a.kind === 'http' && serverMode.value.scansEnabled ? (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    requestedPort.value = a.port;
                    navigate('/security');
                  }}
                  title="Check this service for security holes"
                >
                  Scan
                </Button>
              ) : null}
              <MutatorOnly>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => onPin(a)}
                  title="Pin this port to treat it as a web app"
                >
                  Pin
                </Button>
              </MutatorOnly>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function StatusPill({ status }: { status: AppEntry['status'] }) {
  if (status === 'running') return <Pill tone="success">running</Pill>;
  if (status === 'stopped') return <Pill tone="warn">stopped</Pill>;
  return <Pill tone="danger">reserved</Pill>;
}

function PinDialog({
  draft,
  onChange,
  onClose,
  onSaved,
}: {
  draft: { port: string; name: string; strip_prefix: boolean };
  onChange: (next: { port: string; name: string; strip_prefix: boolean }) => void;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    const port = Number(draft.port);
    if (!Number.isFinite(port) || port < 1 || port > 65535) {
      setErr('Port must be between 1 and 65535');
      return;
    }
    if (!draft.name.trim()) {
      setErr('Name is required');
      return;
    }
    setSaving(true);
    setErr(null);
    try {
      await pinApp({ port, name: draft.name.trim(), strip_prefix: draft.strip_prefix });
      pushToast(`Pinned port ${port}`, { kind: 'success' });
      onSaved();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal open onClose={onClose} label="Pin a port" width={440}>
      <h2 class="apps-modal-title">Pin a port</h2>
      <p class="muted apps-modal-hint">
        Pinned ports stay listed even when the app isn't running, and you
        can give them a friendly name.
      </p>
      <div class="apps-modal-row">
        <label class="apps-modal-label">
          Port
          <Input
            type="number"
            min={1}
            max={65535}
            value={draft.port}
            onInput={(e) =>
              onChange({ ...draft, port: (e.target as HTMLInputElement).value })
            }
            placeholder="e.g. 3000"
          />
        </label>
        <label class="apps-modal-label">
          Name
          <Input
            value={draft.name}
            onInput={(e) =>
              onChange({ ...draft, name: (e.target as HTMLInputElement).value })
            }
            placeholder="e.g. Django app"
            maxLength={80}
          />
        </label>
      </div>
      <label class="apps-modal-check">
        <input
          type="checkbox"
          checked={draft.strip_prefix}
          onChange={(e) =>
            onChange({ ...draft, strip_prefix: (e.target as HTMLInputElement).checked })
          }
        />
        <span>
          Keep proxy prefix (for Vite-style dev servers configured with{' '}
          <code>--base /api/app-proxy/&lt;port&gt;/</code>)
        </span>
      </label>
      {err && <div class="apps-modal-err" role="alert">{err}</div>}
      <div class="apps-modal-actions">
        <Button variant="ghost" onClick={onClose} disabled={saving}>
          Cancel
        </Button>
        <Button variant="primary" onClick={submit} disabled={saving}>
          {saving ? 'Pinning…' : 'Pin port'}
        </Button>
      </div>
    </Modal>
  );
}
