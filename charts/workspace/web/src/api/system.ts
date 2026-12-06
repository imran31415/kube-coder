import { apiGet } from './client';

export interface Health {
  vscode?: boolean;
  t3?: boolean;
  terminal?: boolean;
  browser?: boolean;
  /** server.py adds an aggregate 'ok' field in some shapes; allow any */
  [k: string]: unknown;
}

export const getHealth = () => apiGet<Health>('/health');

export interface ServerMode {
  readOnly: boolean;
  authed: boolean;
  authMode: 'basic' | 'oauth2' | 'none' | string;
  /** Public-demo "show everything" hint. When true (only on the read-only
   *  demo deploy), MutatorOnly renders mutation controls disabled instead of
   *  hiding them, so visitors see the full UI. The server still 403s writes. */
  demoShowAll?: boolean;
  /** AI CTO feature gate (#467). Re-read in #683 as "CTO mode is offered"
   *  rather than "the /cto page exists": undefined/true → Chat shows the Mode
   *  picker and the Feed is a nav item; false hides both (deployment set
   *  `cto.enabled: false`, or the Hypervisor it rides is off). */
  ctoEnabled?: boolean;
  /** devcontainer.json support (#594). Independent of ctoEnabled — reading a
   *  repo's own environment file is a workspace capability, not part of the
   *  AI CTO. False hides the Dev container card and 404s /api/devcontainer*. */
  devcontainerEnabled?: boolean;
  /** Board Processor (#588/#589). Independent of ctoEnabled — working an
   *  external tracker and running an AI CTO over our own projects are separate
   *  capabilities. False hides the /board nav item and route. */
  boardEnabled?: boolean;
  /** Security scanning (#726). Independent of every other gate: it needs a
   *  container runtime in the pod rather than an assistant, so a workspace can
   *  have all the others and not this. False hides /security entirely. */
  scansEnabled?: boolean;
  /** T3 Code web UI & coding agent control plane. False hides the T3 tab and
   *  404s /api/t3-proxy/*. */
  t3Enabled?: boolean;
  /** code-server (VS Code) availability (#976). Undefined/true shows VS Code
   *  in the System Apps menu; false hides it when codeServer.enabled=false. */
  codeServerEnabled?: boolean;
  /** In-pod virtual browser / noVNC availability (#976). Undefined/true shows
   *  Browser (VNC) in System Apps; false hides it when browser.enabled=false. */
  browserEnabled?: boolean;
}

export const getMode = () => apiGet<ServerMode>('/api/mode');
