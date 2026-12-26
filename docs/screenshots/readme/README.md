# README screenshots

Every image in this folder except `hero-builds.png` is generated from mock data,
so no real workspace, user or secret appears in it. `hero-builds.png` is a manual
screenshot of a real workspace: check what is on screen before replacing it.
Regenerate the rest after a visual change:

```bash
# Dashboard (Chat, Mission Control, Home, Builds, Settings) — 1440×900 @2x
yarn --cwd charts/workspace/web build
python3 charts/workspace/web/dev_server.py 7070 &
node charts/workspace/web/scripts/shoot-readme.mjs docs/screenshots/readme

# Admin console (workspace list, edit limits, phone layout)
make controller-web
node charts/workspace-controller/web/scripts/shoot-readme.mjs docs/screenshots/readme

# Mobile app (mobile-app.png) — four phone frames from the mock web build
(cd mobile && npm run export:web && node scripts/shoot-readme.mjs)
```

Dashboard and mobile shots use the default Retro skin, except the two
`desktop-home-slate-*` images.

The dashboard and console scripts need a Playwright Chromium; set `KC_CHROMIUM` to its binary if it
isn't found automatically.
