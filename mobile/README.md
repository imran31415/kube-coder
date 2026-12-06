# kube-coder mobile

A native iOS + Android app to drive your kube-coder workspace from your phone:
list / create / message / kill Claude tasks, tail their output, and browse
memory and metrics — all over the workspace's Bearer-token API.

Built with **Expo (React Native)** so it can be built and shipped from this
Linux workspace via **EAS cloud builds** (no Mac needed to produce an
uploadable iOS build) and submitted to the App Store / Play Store.

> **Why Expo and not Capacitor?** The original plan wrapped the existing
> dashboard SPA in Capacitor. We pivoted because the requirement is
> `eas build --profile production` → upload to iOS, and EAS is the Expo
> toolchain. EAS Build also compiles iOS in the cloud, which is the only way
> to produce a signed `.ipa` from Linux. The app reuses the workspace's API
> contract and auth model (Bearer token), not the SPA's code.

## Layout

```
mobile/
├── app.config.ts        # Expo config: bundle IDs, icons, splash, scheme
├── eas.json             # EAS build + submit profiles (development/preview/production)
├── App.tsx              # root: boot gate → Onboarding or tab navigator
├── src/
│   ├── api/             # client.ts (Bearer fetch), types.ts
│   ├── store/           # config (host+token, secure storage), hooks
│   ├── mock/            # mock backend for the demo/screenshot build
│   ├── screens/         # Onboarding, Tasks, TaskDetail, NewTask, Memory, Metrics, Settings
│   ├── components/      # shared UI primitives
│   └── theme.ts         # design tokens (mirrors the dashboard's dark theme)
└── scripts/
    └── screenshots.mjs  # captures store-sized screenshots from the web build
```

## Develop

```bash
npm install
npm run typecheck         # tsc --noEmit
npm run web               # run in a browser (react-native-web)
npm start                 # Expo dev server (scan QR with Expo Go on a device)
```

## Connect to a workspace

The host is **fully configurable** — point the app at any kube-coder workspace.
The first screen takes a **host** and an **API token**, both of which the
dashboard hands you: open the workspace in a browser → **Settings → Mobile app**
→ Copy the host and token. The token is stored in the device keychain/keystore
via `expo-secure-store`. The app talks to the workspace's Bearer-token API
(`charts/workspace/templates/ingress-claude-api.yaml` — tasks, memory, metrics,
health on port 6080), never the OAuth-gated browser routes. Tasks, memory and
metrics require the token; `/health` is a public liveness probe.

**Cloud / public host** (the normal case):

```
Host:  https://<your-login>.<your-domain>     # e.g. https://imran.dev.scalebase.io
Token: <copy from that workspace's dashboard → Settings>
```

**Local / minikube / any cluster without a public host** — port-forward the
workspace's API port to your machine, then point the app at localhost:

```bash
make mobile-forward USER=<name>            # kubectl port-forward svc/ws-<name> 6080:6080
```
```
Host:  http://localhost:6080               # iOS Simulator (shares the Mac's network)
       http://<your-Mac-LAN-IP>:6080       # physical device, or Android emulator
Token: kubectl -n <ns> exec deploy/ws-<name> -c ide -- cat /home/dev/.claude-tasks/.api-token
```

> **HTTP is allowed on purpose.** Production hosts are HTTPS (cert-manager), but
> a self-hosted or port-forwarded workspace is plain HTTP on a LAN/localhost
> address. iOS ATS (`NSAllowsArbitraryLoads` + `NSAllowsLocalNetworking`) and
> Android cleartext (`expo-build-properties → usesCleartextTraffic`) are enabled
> in `app.config.ts` so both platforms can reach those hosts.

### Demo / mock mode

Demo mode serves every API call from `src/mock/` — pre-populated tasks, chats,
boards, memory, files, settings and more — with **no network**. Actions work
against that on-device state (a chat send gets a simulated reply, a new Build
progresses, a scan runs and reports, Settings cards save). Anything that needs
a real third party (a WhatsApp provider test, an SSH key GitHub accepts, a
link into the workspace's web dashboard) answers with a result labelled
"simulated in demo mode".

It is reachable two ways:

- **At runtime, in every build** (including the App Store build): onboarding's
  **Try the demo — no account needed** button. The choice is persisted, so the
  app reopens in the demo; **Settings → Exit demo mode** returns to host/token
  entry (restoring any real connection saved before). This is what App Review
  uses (guideline 2.1(a)). It replaced "Explore the public demo", which
  connected to the live read-only workspace, where every write was refused.
- **At build time**: `EXPO_PUBLIC_MOCK=1` skips onboarding straight into the
  demo — used for screenshots and previews.

`npm run check:demo` guards the runtime path: it exports a production build
(no `EXPO_PUBLIC_MOCK`, into `dist-production/`), enters the demo from
onboarding, walks every screen asserting no error banner and no off-page
network request, exercises the main actions, then exits the demo
(`SHOTS_DIR=… npm run check:demo` also saves a screenshot per screen).

### Pre-seeding a connection (CI / e2e / kiosk)

Set `EXPO_PUBLIC_HOST` + `EXPO_PUBLIC_TOKEN` to skip onboarding and connect to a
real workspace on launch — handy for automated tests, a kiosk device, or a quick
local check. Both must be set; the token comes from the env, never hardcoded:

```bash
EXPO_PUBLIC_HOST=https://imran.dev.scalebase.io \
  EXPO_PUBLIC_TOKEN="$(kubectl -n coder exec deploy/ws-imran -c ide -- cat /home/dev/.claude-tasks/.api-token)" \
  npm run ios
```

These are read only when set (production builds leave them unset → normal onboarding).

### Connecting with "Open in app"

On the phone, the workspace dashboard's **Settings → Mobile app → Open in app**
opens `kubecoder://connect?host=…&code=…`. The app names the host and asks
before connecting (any web page can open such a link), trades the one-time code
for the API token (`POST /api/claude/auth/pair/claim`; the code works once and
for 5 minutes), and connects. A failure puts the previous connection, or the
demo, back. Phones only: the desktop app keeps using host + token.

`EXPO_PUBLIC_SIGNUP_URL` (an `https://` URL, e.g. the public signup page) adds
**New here? Get a workspace** to onboarding; unset, the link is hidden. Put it in
`.env` or the EAS build profile, not inline before an npm script (that never
reaches the bundle on Windows), and start Metro with `--clear` after changing it.

### Push notifications

Once connected, the app registers this phone with the workspace, which pushes
the high-signal Feed items: an agent waiting on you, or a recorded decision.
**Settings → Notifications** turns that off for this phone without
disconnecting. The choice is saved on the device, and the Feed still shows
every alert.

The same alert (say, one task that keeps going back to "waiting") is not sent
again until you have read or dismissed it, and then at most every 30 minutes.
A repeat replaces the earlier notification instead of stacking beside it.
Tapping a notification marks it read (#685).

A Build a chat dispatched is reported by that chat, not by the Build (#929).
You get one notification once the chat has replied, titled with the chat's
name, and tapping it opens the chat. You don't also get "Task waiting on you"
for the Build. If the chat can't report it (its watch expired or was
cancelled, the chat was deleted, or its reply failed), the Build's own alert
comes back.

## Screenshots (store assets)

Generating the App Store / Play Store screenshots is a **single, reusable,
deterministic command** — no device, simulator, or live workspace required:

```bash
make mobile-screenshots      # from the repo root  (preferred)
# or, from this directory:
npm run screenshots
```

Output lands in [`../ios-assets/`](../ios-assets) and
[`../android-assets/`](../android-assets), one folder per device class, ready to
upload to App Store Connect / Play Console (each has its own README mapping
folders → store requirements).

### How it works

`scripts/screenshots.mjs` is a small pipeline:

1. **Export** the app's web build in demo mode
   (`EXPO_PUBLIC_MOCK=1 expo export --platform web` → `dist/`), so the UI is
   fully populated from `src/mock/` with no backend.
2. **Serve** `dist/` on a local port.
3. For every entry in the **`DEVICES` matrix**, launch headless Chromium
   (Playwright) at that device's CSS viewport × `deviceScaleFactor` — which
   yields the *exact* pixel size each store expects — then walk the app's
   **screen steps** (tasks → task detail → new task → memory → metrics),
   saving a PNG per screen.

Everything is deterministic apart from relative-time labels ("1m ago"), so
re-running only changes those few frames.

### The variation matrix (single source of truth)

The set of variations lives in one array near the top of
`scripts/screenshots.mjs`. Each row defines one device class:

```js
// device CSS viewport × scale = final PNG pixels (the store-required size)
const DEVICES = [
  { platform: 'ios',     name: 'iphone-6.7', w: 430,  h: 932,  scale: 3 }, // 1290×2796
  { platform: 'ios',     name: 'iphone-6.5', w: 414,  h: 896,  scale: 3 }, // 1242×2688
  { platform: 'ios',     name: 'ipad-12.9',  w: 1024, h: 1366, scale: 2 }, // 2048×2732
  { platform: 'android', name: 'phone',      w: 360,  h: 640,  scale: 3 }, // 1080×1920
  { platform: 'android', name: 'tablet-10',  w: 800,  h: 1280, scale: 2 }, // 1600×2560
];
```

These 5 classes (× 5 screens = 25 images) cover what both stores **require**.
To add another variation — a new device size, or a second pass once a light
theme exists — **add one row** here (and, for a new screen, one step in the
`shots()` function) and re-run the command. `make mobile-screenshots` discovers
everything from this matrix; nothing else changes.

> Tooling note: the script uses Playwright + `serve-handler` (dev dependencies).
> `make mobile-screenshots` runs `npx playwright install chromium` first so the
> headless browser is present in CI.

## Build for the stores (EAS)

Prerequisites (one-time, run while logged in to your Expo account):

```bash
npm i -g eas-cli
eas login
eas init                  # creates the EAS project, writes extra.eas.projectId
```

In CI, pin the project instead of `eas init` by setting `EAS_PROJECT_ID` and
`EAS_OWNER` (read by `app.config.ts`) plus `EXPO_TOKEN` for auth.

Then:

```bash
# Production builds (cloud — iOS is built on EAS macOS workers)
eas build --profile production --platform ios       # → .ipa
eas build --profile production --platform android   # → .aab
eas build --profile production --platform all

# Upload to App Store Connect (TestFlight / review)
eas submit --profile production --platform ios
```

Use `make mobile-build-ios` (or `make mobile-build`) for store builds. EAS only
increments the build number, and Apple refuses uploads to a version that already
has an approved binary. These targets first check App Store Connect and bump
`version` in `app.config.ts` if it is closed; plain `eas build` skips that check.
The check needs the API key in `fastlane/.env` and `make mobile-fastlane-install`.

iOS submission additionally requires an **Apple Developer account** ($99/yr).
Fill the placeholders in `eas.json` (`appleId`, `ascAppId`, `appleTeamId`) or
pass them via `eas submit` flags / env. Android submission needs a Play
service-account JSON (`submit.production.android.serviceAccountKeyPath`).

All of the above is also wired into the repo `Makefile` — see
`make help | grep mobile`.
