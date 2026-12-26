import { render } from 'preact';
import './styles/reset.css';
import './styles/tokens.css';
import './styles/globals.css';
// Retro skin (#1119) — every rule is scoped to :root[data-skin="retro"].
import './styles/retro.css';
import { App } from './app';
import { loadServerMode } from './store/server-mode';
import { normalize } from './store/router';
import { VNC_TOUCH_PATH } from './config/vncViewer';
import { installStaleChunkHandler, reloadForStaleChunk } from './util/chunkReload';
import { installResumeHandlers } from './api/resume';

// An idle tab must recover on its own (#1141): reload once when a code-split
// chunk is gone after a redeploy, and re-check the session + reopen the event
// stream when the tab comes back from sleep, the bfcache or a network drop.
installStaleChunkHandler();
installResumeHandlers();

// Probe deployment mode (read-only public demo vs. authed personal
// workspace) before first paint of any mutation UI. Fire-and-forget — the
// signal defaults to a writable shape, so a slow probe just briefly shows
// the buttons that the public demo will hide once the response lands.
loadServerMode();

const mount = document.getElementById('app');
if (!mount) throw new Error('#app mount point missing');

// The touch VNC viewer (#1113) is a full-screen page with no app shell. It is
// loaded on demand so noVNC stays out of the main bundle.
if (normalize(window.location.pathname) === VNC_TOUCH_PATH) {
  void import('./routes/vnc-touch').then(
    ({ VncTouchPage }) => render(<VncTouchPage />, mount),
    () => reloadForStaleChunk(),
  );
} else {
  render(<App />, mount);
}
