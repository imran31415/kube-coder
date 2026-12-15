import { useEffect, useRef, useState } from 'preact/hooks';
import { installHarness, listHarnesses, type HarnessStatus } from '../../api/harnesses';
import { Button } from '../../components/primitives/Button';
import { Pill } from '../../components/primitives/Pill';
import { Icon } from '../../components/Icon';
import { pushToast } from '../../store/ui';
import { refreshHypervisorConfig } from '../../store/hypervisor';

const POLL_MS = 2000;

type BadgeTone = 'neutral' | 'success' | 'warn' | 'accent';

function statusBadge(h: HarnessStatus): { label: string; tone: BadgeTone } {
  if (h.installing || h.state === 'installing') {
    return { label: 'Installing…', tone: 'accent' };
  }
  switch (h.state) {
    case 'installed':
      return { label: 'Installed', tone: 'success' };
    case 'outdated':
      return { label: 'Update available', tone: 'warn' };
    case 'image':
      return { label: 'Built-in', tone: 'success' };
    case 'available':
    default:
      return { label: 'Available', tone: 'neutral' };
  }
}

function actionLabel(h: HarnessStatus): string {
  if (h.installing || h.state === 'installing') return 'Installing…';
  if (h.state === 'outdated') return 'Update';
  if (h.state === 'installed') return 'Installed';
  if (h.state === 'image') return 'Pin to PVC';
  return 'Install';
}

/**
 * Settings → Providers → Agent harnesses (#1039 slice 2).
 *
 * Lists every CLI harness in `harness_manifest.json` with its live availability
 * (`installed`, `image`, `outdated`, `available`, `installing`) and lets the
 * user install or update any harness onto the persistent volume with one click,
 * without rebuilding or restarting the workspace image.
 */
export function HarnessesSection() {
  const [harnesses, setHarnesses] = useState<HarnessStatus[] | null>(null);
  const [starting, setStarting] = useState<Record<string, boolean>>({});
  const prevInstallingRef = useRef<Set<string>>(new Set());

  async function refresh(notifyTransitions = false) {
    try {
      const next = await listHarnesses();
      if (notifyTransitions) {
        let finishedAny = false;
        for (const h of next) {
          const wasInstalling = prevInstallingRef.current.has(h.id);
          const stillInstalling = Boolean(h.installing || h.state === 'installing');
          if (wasInstalling && !stillInstalling) {
            if (h.error) {
              pushToast(`${h.title} install failed: ${h.error}`, { kind: 'danger' });
            } else {
              finishedAny = true;
              pushToast(`${h.title} ${h.pinned_version} is ready`, { kind: 'success' });
            }
          }
        }
        if (finishedAny) {
          void refreshHypervisorConfig();
        }
      }
      prevInstallingRef.current = new Set(
        next.filter((h) => h.installing || h.state === 'installing').map((h) => h.id),
      );
      setHarnesses(next);
    } catch {
      // Server unavailable or older image without /api/harnesses — stay hidden.
    }
  }

  useEffect(() => {
    void refresh(false);
  }, []);

  const anyInstalling = Boolean(
    harnesses?.some((h) => h.installing || h.state === 'installing'),
  );

  useEffect(() => {
    if (!anyInstalling) return;
    const timer = window.setInterval(() => {
      void refresh(true);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [anyInstalling]);

  if (!harnesses || harnesses.length === 0) return null;

  async function onInstall(h: HarnessStatus) {
    setStarting((s) => ({ ...s, [h.id]: true }));
    try {
      const res = await installHarness(h.id);
      prevInstallingRef.current.add(h.id);
      setHarnesses((prev) =>
        prev
          ? prev.map((row) =>
              row.id === h.id
                ? { ...row, ...(res.harness || {}), state: 'installing', installing: true, error: null }
                : row,
            )
          : prev,
      );
      pushToast(`Installing ${h.title} ${h.pinned_version}…`, { kind: 'info' });
    } catch (err) {
      pushToast(
        err instanceof Error ? err.message : `Could not install ${h.title}`,
        { kind: 'danger' },
      );
    } finally {
      setStarting((s) => ({ ...s, [h.id]: false }));
    }
  }

  return (
    <section class="settings-section" aria-label="Agent harnesses">
      <h2 class="settings-section-title">Agent harnesses</h2>
      <p class="settings-radio-hint muted" style={{ marginBottom: '12px' }}>
        Install or update pinned, digest-verified agent CLIs onto your workspace volume on demand.
        Installed harnesses persist across restarts and appear in Chat and Build pickers immediately.
      </p>
      {harnesses.map((h) => {
        const badge = statusBadge(h);
        const busy = Boolean(starting[h.id] || h.installing || h.state === 'installing');
        const alreadyInstalled = h.state === 'installed' && !busy;
        const versionText =
          h.state === 'outdated' && h.installed_version
            ? `${h.installed_version} → ${h.pinned_version}`
            : h.pinned_version;
        return (
          <div class="settings-row" key={h.id}>
            <div class="settings-row-label">
              <strong>{h.title}</strong>
              {' '}
              <Pill tone={badge.tone}>{badge.label}</Pill>
              {' '}
              <Pill tone="neutral" mono>{versionText}</Pill>
              {h.log && (busy || !h.error) ? (
                <div class="settings-radio-hint muted">{h.log}</div>
              ) : null}
              {h.error && !busy ? (
                <div class="settings-radio-hint" role="alert" style={{ color: 'var(--danger, #e5534b)' }}>
                  {h.error}
                </div>
              ) : null}
            </div>
            <div class="settings-row-control">
              <Button
                variant={h.state === 'available' || h.state === 'outdated' ? 'primary' : 'secondary'}
                disabled={busy || alreadyInstalled}
                onClick={() => void onInstall(h)}
                aria-label={`${actionLabel(h)} ${h.title}`}
              >
                {alreadyInstalled ? <Icon name="check" size={14} /> : null}
                {actionLabel(h)}
              </Button>
            </div>
          </div>
        );
      })}
    </section>
  );
}
