# kube-coder dashboard (next)

The next-generation workspace dashboard. Vite + Preact + TypeScript.

## Local dev

Requires Node 20 and yarn 1.22.x.

```
yarn install
yarn dev      # http://localhost:5173, proxies /api → :6080
yarn build    # → dist/
yarn typecheck
```

`yarn dev` proxies API / health / metrics / oauth to a running `server.py` on
port 6080. Start `server.py` first if you want live data.

## Phone picker check

`node scripts/mobile-pickers-e2e.mjs` (after `yarn build`) opens the Chat
settings pickers at 390×844 in real WebKit and Chromium, checks each list lands
under its trigger and on screen, taps the 2nd option, and repeats with the
viewport 300px shorter (an Android keyboard). It serves `dist/` itself with
fixture API data; `--live http://localhost:6080` (with `$KC_API_TOKEN`) reads a
real workspace instead and blocks every non-GET request. `--shots <dir>` saves
screenshots. CI runs it in the Dashboard SPA job.

## Touch VNC viewer

`/vnc-touch` (`src/routes/vnc-touch/`) is a full-screen page, rendered outside
the app shell, that wraps noVNC's RFB client (`@novnc/novnc`, pinned) in a
touch layer: a trackpad cursor, press-and-hold drag, and a floating bar with
modifiers, keys and the soft keyboard. `vncUrl()` sends
coarse-pointer devices there and desktops to stock `/vnc-direct/vnc.html`; the
choice can be forced and is remembered (`src/config/vncViewer.ts`). It connects
over the same `/websockify` path as stock noVNC.

Clipboard, both ways, through the bar:

- **Paste** sends this device's clipboard to the remote clipboard (or opens a
  box to paste into when the browser won't share it). The RFB clipboard is
  Latin-1, so text with characters above U+00FF (smart quotes, dashes, €,
  emoji) is offered as **Type it** instead, which types each character as a
  Unicode keysym.
- **Copy** puts the remote desktop's latest text onto this device's clipboard,
  or shows it to copy by hand where the browser refuses. The pod's x11vnc runs
  without `-noprimary`, so "latest" means the last thing copied (Ctrl+C) *or*
  selected (highlighting): select by touch and tap Copy, no Ctrl+C needed.
  The button lights up when new remote text arrives, and the confirmation
  quotes what was taken. There is deliberately no toast per remote
  selection, since a drag-select would send one on every change. Text comes back through the
  same Latin-1 clipboard, so characters outside it may not survive the trip.

`vite.config.ts` sets `optimizeDeps.esbuildOptions.target: 'es2022'`, because
noVNC uses top-level await and Vite's default pre-bundle target can't compile it
(without that setting `yarn dev` exits on start).

`yarn dev` / `yarn preview` proxy `/websockify` to `ws://localhost:6081`. Set
`KC_VNC_WS_TARGET` to point it at another websockify, e.g. one on the agent
display `:98`, so testing input never touches the user's `:99` screen.

## Production

`yarn build` produces `dist/`. The image's Dockerfile copies it to
`/opt/dashboard-dist/` and `server.py` serves it at `/` (with `/next/`
kept as a legacy alias).

## Layout

```
src/
  main.tsx         entry
  app.tsx          shell + router
  api/             typed fetch wrappers
  store/           signals-based state
  routes/          page-level components (desktop / tasks / memory / triggers / files / docs / settings)
  components/      Drawer / BottomSheet / BottomNav / CommandPalette / Topbar / …
  hooks/           useSSE / useSwipe / useShortcut / useMediaQuery / useEscape / …
  styles/
    tokens.css     design tokens (dark + light)
    reset.css
    globals.css
```
