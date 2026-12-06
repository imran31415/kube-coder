import {
  createTerminalTask,
  t3Url,
  terminalUrl,
  vncUrl,
  vscodeUrl,
} from '../api/tasks';
import type { ServerMode } from '../api/system';
import type { IconName } from '../components/Icon';
import { serverMode } from '../store/server-mode';
import { refreshTasks } from '../store/tasks';
import { pushToast } from '../store/ui';

export type SystemAppHealthKey = 'vscode' | 't3' | 'terminal' | 'browser';

export interface SystemAppDef {
  id: 'vscode' | 't3' | 'terminal' | 'browser';
  label: string;
  hint: string;
  icon: IconName;
  healthKey: SystemAppHealthKey;
  /** Static URL for plain <a target="_blank"> links; absent when launching
   *  requires an async step (e.g. registering a terminal task first). */
  href?: () => string;
  /** Launch the app (opens in a new tab). */
  launch: () => void | Promise<void>;
  /** Extra search terms for Command Palette (⌘K). */
  keywords: string;
}

/**
 * Opens a bare ttyd session in a new tab. Registers a plain-bash task first
 * so the session shows up in the task list and can be re-attached if its tab
 * is closed. window.open() runs synchronously inside the click handler so
 * popup blockers don't kill it.
 */
export async function openNewTerminal(): Promise<void> {
  const win = window.open('about:blank', '_blank');
  if (win) {
    win.opener = null;
  }
  if (!serverMode.value.readOnly) {
    try {
      await createTerminalTask();
      void refreshTasks();
      pushToast('Terminal session registered.', { kind: 'success' });
    } catch (e) {
      pushToast(
        e instanceof Error ? e.message : 'Could not register terminal task',
        { kind: 'warn' },
      );
    }
  }
  const url = terminalUrl();
  if (win && !win.closed) {
    win.location.replace(url);
  } else {
    window.location.href = url;
  }
}

/**
 * Single source of truth for built-in workspace "System Apps" (#976) — drives
 * the Topbar System Apps menu, Mobile Workspace sheet, and Command Palette.
 */
export function visibleSystemApps(mode: ServerMode): SystemAppDef[] {
  if (mode.readOnly) {
    if (!mode.demoShowAll) return [];
    return [
      {
        id: 'terminal',
        label: 'View terminal',
        hint: 'Read-only demo terminal (scripted session)',
        icon: 'terminal',
        healthKey: 'terminal',
        launch: () => { void openNewTerminal(); },
        keywords: 'terminal ttyd shell bash demo console',
      },
    ];
  }

  const apps: SystemAppDef[] = [];

  if (mode.codeServerEnabled !== false) {
    apps.push({
      id: 'vscode',
      label: 'VS Code',
      hint: 'code-server editor at /home/dev',
      icon: 'files',
      healthKey: 'vscode',
      href: () => vscodeUrl('/home/dev'),
      launch: () => { window.open(vscodeUrl('/home/dev'), '_blank', 'noopener'); },
      keywords: 'vscode vs code editor ide code-server',
    });
  }

  if (mode.t3Enabled) {
    apps.push({
      id: 't3',
      label: 'T3 Code',
      hint: 'Multi-agent coding UI',
      icon: 'hypervisor',
      healthKey: 't3',
      href: () => t3Url(),
      launch: () => { window.open(t3Url(), '_blank', 'noopener'); },
      keywords: 't3 t3code agent ui coding claude codex',
    });
  }

  apps.push({
    id: 'terminal',
    label: 'Terminal',
    hint: 'Register a bash task and open ttyd',
    icon: 'terminal',
    healthKey: 'terminal',
    launch: () => { void openNewTerminal(); },
    keywords: 'terminal ttyd shell bash tmux console new terminal',
  });

  if (mode.browserEnabled !== false) {
    apps.push({
      id: 'browser',
      label: 'Browser (VNC)',
      hint: 'In-pod virtual desktop via noVNC',
      icon: 'desktop',
      healthKey: 'browser',
      href: () => vncUrl(),
      launch: () => { window.open(vncUrl(), '_blank', 'noopener'); },
      keywords: 'browser vnc novnc virtual desktop display',
    });
  }

  return apps;
}
