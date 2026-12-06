import { useEffect, useRef, useState } from 'preact/hooks';
import { getHealth } from '../api/system';
import { visibleSystemApps, type SystemAppHealthKey } from '../config/systemApps';
import { serverMode } from '../store/server-mode';
import { Icon } from './Icon';
import { Portal } from './Portal';
import './SystemAppsMenu.css';

type ServiceState = 'up' | 'down' | 'unknown';

function extractServiceStatus(raw: unknown, key: SystemAppHealthKey): ServiceState {
  if (!raw || typeof raw !== 'object') return 'unknown';
  const obj = raw as Record<string, unknown>;
  const services = obj.services as Record<string, { status?: string }> | undefined;
  const nested = services?.[key]?.status;
  if (nested === 'up') return 'up';
  if (nested === 'down') return 'down';
  const flat = obj[key];
  if (flat === true) return 'up';
  if (flat === false) return 'down';
  return 'unknown';
}

export function SystemAppsMenu() {
  const mode = serverMode.value;
  const apps = visibleSystemApps(mode);
  const [open, setOpen] = useState(false);
  const [health, setHealth] = useState<Record<string, ServiceState>>({});
  // The topbar clips overflow (overflow: hidden) and, through backdrop-filter,
  // is the containing block even for position: fixed -- so a menu rendered
  // inside it was cut off and never visible. Portal it to <body> and pin it to
  // the viewport under the trigger.
  const [pos, setPos] = useState<{ top: number; right: number } | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    void getHealth()
      .then((h) => {
        if (cancelled) return;
        setHealth({
          vscode: extractServiceStatus(h, 'vscode'),
          t3: extractServiceStatus(h, 't3'),
          terminal: extractServiceStatus(h, 'terminal'),
          browser: extractServiceStatus(h, 'browser'),
        });
      })
      .catch(() => {
        if (!cancelled) setHealth({});
      });
    return () => { cancelled = true; };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function place() {
      const r = triggerRef.current?.getBoundingClientRect();
      if (r) setPos({ top: r.bottom + 6, right: Math.max(8, window.innerWidth - r.right) });
    }
    place();
    window.addEventListener('resize', place);
    return () => window.removeEventListener('resize', place);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function onDocClick(e: MouseEvent) {
      const t = e.target as Node;
      // The menu is portaled to <body>, so it is not inside rootRef.
      if (rootRef.current && !rootRef.current.contains(t)
          && !menuRef.current?.contains(t)) {
        setOpen(false);
      }
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        setOpen(false);
        triggerRef.current?.focus();
      }
    }
    document.addEventListener('mousedown', onDocClick);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  if (apps.length === 0) return null;

  // Read-only demo with a single scripted terminal entry keeps 1-click access.
  if (mode.readOnly && apps.length === 1) {
    const only = apps[0];
    return (
      <button
        type="button"
        class="topbar-link topbar-link-strong"
        onClick={() => { void only.launch(); }}
        title={only.hint}
      >
        {only.label} ↗
      </button>
    );
  }

  return (
    <div class="sysapps" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        class={`topbar-link topbar-link-strong sysapps-trigger ${open ? 'is-open' : ''}`}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Open System Apps menu"
        title="System Apps (VS Code, T3 Code, Terminal, Browser)"
        onClick={() => setOpen((v) => !v)}
      >
        <Icon name="apps" size={14} />
        <span>System Apps</span>
        <Icon name={open ? 'chevron-up' : 'chevron-down'} size={12} />
      </button>

      {open && (
        <Portal>
        <div
          ref={menuRef}
          class="sysapps-menu"
          role="menu"
          aria-label="System Apps"
          style={pos ? { top: `${pos.top}px`, right: `${pos.right}px` } : undefined}
        >
          <div class="sysapps-header">System Apps</div>
          {apps.map((app) => {
            const st = health[app.healthKey] ?? 'unknown';
            const statusLabel = st === 'up' ? 'Running' : st === 'down' ? 'Stopped' : '';
            const content = (
              <>
                <span class="sysapps-item-icon" aria-hidden="true">
                  <Icon name={app.icon} size={15} />
                </span>
                <span class="sysapps-item-body">
                  <span class="sysapps-item-title">
                    {app.label}
                    {st !== 'unknown' && (
                      <span
                        class={`sysapps-dot sysapps-dot-${st}`}
                        title={statusLabel}
                        aria-label={statusLabel}
                      />
                    )}
                  </span>
                  <span class="sysapps-item-hint">{app.hint}</span>
                </span>
                <span class="sysapps-item-ext" aria-hidden="true">↗</span>
              </>
            );
            if (app.href) {
              return (
                <a
                  key={app.id}
                  role="menuitem"
                  class="sysapps-item"
                  href={app.href()}
                  target="_blank"
                  rel="noopener"
                  onClick={() => setOpen(false)}
                >
                  {content}
                </a>
              );
            }
            return (
              <button
                key={app.id}
                type="button"
                role="menuitem"
                class="sysapps-item"
                onClick={() => {
                  setOpen(false);
                  void app.launch();
                }}
              >
                {content}
              </button>
            );
          })}
        </div>
        </Portal>
      )}
    </div>
  );
}
