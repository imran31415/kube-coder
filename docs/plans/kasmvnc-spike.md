# Spike: KasmVNC as a replacement for Xvfb + x11vnc + websockify (#1114)

Status: spike write-up, 2026-12-26. Nothing in the image, chart or SPA changes
with this document. Related: #1113 (mobile/touch VNC viewer).

Every number below is tagged:

- **[measured]**: produced by a command run for this spike (method in
  [Appendix A](#appendix-a-method)).
- **[estimated]**: derived from measured inputs, such as package sizes or an
  apt simulation, without building or running the real thing.
- **[cited]**: taken from upstream source or documentation, with a link.

## Verdict: Go, as an opt-in backend behind a values flag. Not a default switch.

KasmVNC works as a container-native replacement for the human display `:99`.
It runs unprivileged and fits our Ingress + oauth2-proxy layout with no path
changes. It halves the idle memory of the VNC stack. Its biggest gain is on
high-latency links: about 3–5× more screen updates per second at 100 ms RTT,
because its updates are pushed instead of requested once per round trip. Two
findings block a straight swap and shape the plan:

1. **KasmVNC is not RFB wire-compatible with stock VNC clients.** Its
   `PointerEvent` is 11 bytes; standard RFB's is 6. Stock noVNC 1.7 connects,
   draws, and is disconnected on the first mouse click. The server also refuses
   the WebSocket upgrade unless the client offers `Sec-WebSocket-Protocol:
   binary`, which noVNC stopped sending in 1.4. #1113 plans a
   dashboard-owned client built on upstream `@novnc/novnc`. **#1113 and this
   backend switch must agree on one client stack** before either ships (see
   [Coupling with #1113](#coupling-with-1113-mobile-touch-viewer)).
2. **KasmVNC spends more server CPU while the screen moves.** During a
   continuous scroll, `Xvnc` used 52–72 % of one core with Kasm's own client
   (WebP on), against 35–50 % for Xvfb + x11vnc + websockify. With a
   JPEG-only client it used 30–35 %. On a 2–3 core pod this needs tuning
   (frame-rate cap, WebP off) and a soak before it can become the default.

Keep it low priority, behind First-Win Moment work, as the issue asks. Pick it
up when noVNC performance becomes a user-reported bottleneck, or together with
#1113.

## Answers to the spike questions

### 1. License and supply chain: acceptable

| Item | Finding |
| --- | --- |
| License | KasmVNC is **GPL-2.0** (GitHub license API, `kasmtech/KasmVNC`) [measured]. We already ship a GPL-2.0 VNC server: `x11vnc` (Ubuntu `x11vnc 0.9.16-10`). Like x11vnc, ttyd and Firefox, KasmVNC would be a separate binary started from `start.sh` and reached over HTTP/WebSocket, never linked into kube-coder's MIT code. The bundled web client is Kasm's fork of noVNC (`kasmtech/noVNC`; upstream noVNC is MPL-2.0, and GitHub reports the fork as `NOASSERTION`, so confirm its LICENSE file when implementing). |
| Latest stable | **v1.5.2**, published 2026-10-24, not a prerelease. Release notes: "Fixed a potential buffer overflow when parsing WebSocket handshake requests" [measured]. |
| Release assets | `kasmvncserver_ubuntu_noble_1.5.2_amd64.deb`, 2,687,950 bytes, <https://github.com/kasmtech/KasmVNC/releases/download/v1.5.2/kasmvncserver_ubuntu_noble_1.5.2_amd64.deb> · `kasmvncserver_ubuntu_noble_1.5.2_arm64.deb`, 2,538,148 bytes, <https://github.com/kasmtech/KasmVNC/releases/download/v1.5.2/kasmvncserver_ubuntu_noble_1.5.2_arm64.deb> |
| sha256 amd64 | `89a5d1fbe9e032b122202be158a2b25f15c97e0a5b8dcf92a5e6835c7b7b2acd` [measured: `sha256sum` of the downloaded file, equal to the GitHub release API `digest`] |
| sha256 arm64 | `4d680f3d1eb77fb155ae67af7f9fa25d7fbd38a7f69ae146784c7f738e2eed1a` [measured: same method] |
| Pinning pattern | Same as code-server, T3 and herdr in `docs/SUPPLY_CHAIN.md`: `KASMVNC_VERSION` plus per-arch `KASMVNC_SHA256_{AMD64,ARM64}` taken from the release API `digest`, checked with `sha256sum -c` in the Dockerfile, and bumped by Renovate through a recompute script. Both debs declare the same runtime `Depends:` apart from a `libgcc-s1` floor [measured, `dpkg-deb -f`]. |
| Package shape | `kasmvncserver 1.5.2-1` installs `Xkasmvnc` (the `Xvnc` alternative), a 3.5 MB web client in `/usr/share/kasmvnc/www`, and Perl wrappers (`kasmvncserver`, `kasmvncpasswd`, `kasmvncconfig`). We would run `Xvnc` directly, but the deb still pulls Perl modules through `Depends:` [measured]. |

### 2. Image size and idle RAM: smaller and lighter

**Comparison images** [measured, `docker image inspect .Size`, uncompressed,
amd64, built FROM `ubuntu:24.04` through the DinD sidecar]:

| Image | Packages | Size | Δ vs current |
| --- | --- | --- | --- |
| base | `ubuntu:24.04` + a user | 78.2 MB | — |
| current, minimal | `xvfb x11vnc novnc websockify fluxbox x11-xserver-utils` (`--no-install-recommends`) | 700.8 MB | — |
| KasmVNC, minimal | `fluxbox` + KasmVNC deb (`--no-install-recommends`) | 526.6 MB | **−174.2 MB** |
| current, `full`-style layer | the `devlaptop/Dockerfile` browser `apt-get` line as written (with Recommends) | 924.2 MB | — |
| KasmVNC, `full`-style, keeps `xvfb` for `:98` | same line, x11vnc/novnc/websockify swapped for the deb | 853.1 MB | **−71.1 MB** |
| KasmVNC, `full`-style, no `xvfb` | as above without `xvfb` | 843.4 MB | −80.8 MB |

Packages in the `full`-style KasmVNC layer that the current layer lacks: 63,
121 MiB installed. The largest are `intel-media-va-driver-non-free` (35 MiB,
pulled in as a Recommends), Perl (`libperl5.38t64` 29 MiB, `perl-modules-5.38`
19 MiB, `libdatetime-*-perl` 26 MiB) and `kasmvncserver` itself (8.8 MiB).
Packages only in the current layer: 92, 182 MiB. The largest are an apt
`nodejs`/`libnode109` that novnc pulls in (50 MiB plus 15 MiB `nodejs-doc`),
`python-babel-localedata` (29 MiB) and `python3-numpy` (23 MiB). x11vnc itself
is only 2.1 MiB [measured, `dpkg-query` in both images].

**Inside the real `full` image** [estimated]: this spike ran in a pod built
from the `full` target, so the delta can be checked against its real dpkg
state without a 15+ minute image build:

- `apt-get -s remove --auto-remove x11vnc novnc websockify python3-websockify`
  would remove **89 packages, 179 MiB installed**. Most of that is the apt
  `nodejs`/`libnode109` and `numpy` that only novnc/websockify depend on.
  Our real Node comes from the pinned `node:20` image, not apt [measured
  simulation].
- Of KasmVNC's packages, **58 (73 MiB) are not already installed**. Perl
  itself is present (git needs it). Installing with `--no-install-recommends`
  drops the 35 MiB Intel VA driver, which brings it to ~37 MiB [estimated].
- Net after the old stack is removed (phase 3 below): roughly **−105 to
  −140 MiB installed**. While both stacks ship behind the flag (phases 0–2) the
  image **grows by ~37–73 MiB** [estimated]. Compressed registry deltas will be
  smaller. A real `full` build is a step of the implementation PR.

**`core` profile**: unaffected by construction. Every install would sit in the
same `full`-only layer as today's `xvfb x11vnc novnc websockify` line, and
`start.sh` already hides the Browser tab when the binaries are missing
(`command -v Xvfb … x11vnc … websockify`). That probe gains an `Xvnc` arm
[verified by reading `devlaptop/Dockerfile`, `docs/image-targets.md` and
`charts/workspace/start.sh`; no `core` build was run].

**Idle memory** [measured: 1920x1280x24 framebuffer, fluxbox running, no
client connected, idle >60 s, uid 1001, `--cap-drop ALL --security-opt
no-new-privileges`]:

| | Current stack | KasmVNC |
| --- | --- | --- |
| `docker stats` container memory | 84.8 MiB | **47.2 MiB** |
| Display/VNC process RSS | Xvfb 24.4 MB + x11vnc 20.5 MB + websockify 37.9 MB = **82.8 MB** | Xvnc **41.3 MB** |
| Same, PSS | 21.3 + 17.0 + 33.8 = 72.1 MB | 35.3 MB |
| fluxbox (both) | 11.6 MB | 11.6 MB |

With one client connected and the page scrolling (1280x720) [measured]:
current = websockify parent 38.1 MB + a forked per-connection child ~27–31 MB +
Xvfb 26.9 MB + x11vnc 23.7 MB. KasmVNC = Xvnc **59.2 MB**. websockify forks
for every HTTP request and every WebSocket, so its RSS grows with each open
viewer.

### 3. Unprivileged pod and security posture: fits

All [measured] in the comparison containers (uid 1001, `--cap-drop ALL`,
`--security-opt no-new-privileges`):

- `Xvnc` starts and serves as a non-root user with no capabilities and no
  `setuid`. Nothing needs `allowPrivilegeEscalation`. Our pod already runs
  `runAsNonRoot`, `allowPrivilegeEscalation: false` and drops all capabilities
  (`charts/workspace/templates/deployment.yaml`).
- **No password prompt and no auth conflict.** The Perl `kasmvncserver`
  wrapper asks for a user on first run. Calling `Xvnc` directly with
  `-disableBasicAuth -SecurityTypes None` skips both, and the browser
  connects with no prompt. Authentication stays with nginx basic auth or
  oauth2-proxy, exactly as for websockify today.
- KasmVNC's HTTP API (`/api/get_screenshot`, `/api/get_users`,
  `/api/get_frame_stats`, …) **still returns 401** with basic auth disabled,
  so turning off its auth does not open those endpoints.
- `-interface 127.0.0.1` binds the WebSocket to loopback only (checked in
  `/proc/net/tcp`). `-rfbport -1` turns off the raw RFB TCP port entirely,
  which replaces x11vnc's `-listen localhost`. The only listening socket is the
  WebSocket port, and X has no TCP listener.
- Note for the chart: the WebSocket port must stay reachable by the ingress
  controller, just as websockify's `6081` is today (it binds every interface).
  So in the pod it binds `0.0.0.0:6081`, and the NetworkPolicy plus the
  ingress auth keep guarding it. Use `-interface 127.0.0.1` only behind an
  in-pod proxy such as `deployments/docker/nginx.conf`.
- TLS terminates at the ingress. `-sslOnly 0` serves plain `ws://` behind it,
  and the Kasm client picks `wss://` from `location.protocol` [cited: the
  client's `initSetting("encrypt", window.location.protocol==="https:")` in
  the shipped bundle].
- The WebSocket upgrade must carry an `Origin` header and offer the `binary`
  subprotocol, or Xvnc answers **404** [measured, raw handshakes:
  Origin+binary → 101; no `binary` → 404; no Origin → 404]. Browsers always
  send `Origin`, and nginx-ingress passes both headers through unchanged.

### 4. Iframe and mobile: works, with URL parameters

[measured with Playwright 1.58 / Chromium 158]

- **Framing**: Xvnc's HTTP server sends no `X-Frame-Options` and no CSP
  (response headers are only `Server: KasmVNC/4.0`, `Content-type`,
  `Content-length`). A cross-origin iframe loads and connects. `Xvnc
  -http-header name=val` can add `Content-Security-Policy: frame-ancestors
  'self'` if we want to restrict framing.
- **Paths**: the client loads its assets with relative URLs (`./assets/…`) and
  connects to `<path>` (default `websockify`). That maps onto the existing
  `/vnc-direct/(.*)` → `6081` and `/websockify` → `6081` routes, and onto
  `/oauth/...` with `?path=oauth/websockify`, the same trick `vncWsPath()`
  uses today. **No ingress, Service or nginx.conf path changes.**
- **Dynamic resize on pane drag**: inside an iframe the Kasm client turns
  remote resize **off** by default. Its bundle runs `initSetting("resize","off")`
  when `window.self !== window.top`, and also turns off WebP and the
  clipboard. With `?resize=remote` the server framebuffer followed the iframe
  to **1200x700 → 900x600 → 390x700**, arbitrary sizes, with no xrandr
  modelines registered. The synthetic-modeline block in `start.sh` is not
  needed on this path.
- **Idle disconnect**: the client defaults to `idle_disconnect=20` (minutes
  without input). A Preview pane where someone watches an agent and never
  types would drop after 20 minutes unless the dashboard overrides it.
- **Mobile emulation** (iPhone 13 profile, touch): the Kasm client connected,
  resized the session to the device (585x996, the 390x664 viewport times 1.5
  for DPR), and taps landed as clicks in the remote xterm. Real iOS Safari and
  the `mobile/` WebView were **not tested** (no device in this environment).
- The Kasm client UI carries Kasm branding and its own control bar, which is
  hidden when framed unless `show_control_bar` is set.

### 5. `DISPLAY=:99` apps, `kc-gui` and the agent display `:98`: compatible

- `Xvnc :99` is an X server like `Xvfb :99`. fluxbox, xterm and headed
  Chromium ran on it unchanged [measured].
- `kc-gui` (ctypes libX11 + XTEST + XGetImage), run inside the KasmVNC
  container: `info` (root 1280x720), `screenshot` (1280x720 PNG), `click`,
  `key`, `windows` (lists the xterm) and `type -w <xterm>` all worked
  [measured]. Against a kiosk Chromium, `windows` returned 0 on both stacks,
  so behavior matches.
- **`:98` stays `Xvfb`, untouched.** It has no viewer, so there is nothing to
  gain, and keeping `xvfb` installed also keeps x11vnc available as the
  rollback backend. That costs ~10 MB of the size win (the "keeps xvfb" row
  above).
- Apple Silicon / arm64: the arm64 deb's checksum is verified and its runtime
  `Depends:` match amd64. It was **not run**: the DinD sidecar has no arm64
  emulation (`exec format error`). Verifying it is a step of the
  implementation plan (`docs/getting-started-apple-container-macos.md`).

### 6. Latency, frame rate and bandwidth: better at high RTT, costs CPU

A Playwright client scrolled a deterministic long page continuously (text,
tables and photo-like canvases, ~360 px/s) in a headed Chromium on `:99` at
1280x720. It ran direct, through a delay proxy (+50 ms each way = **100 ms
RTT**), and through the proxy plus a **5 Mbit/s** downstream cap. Each run
lasted 20 s and the main pairs were repeated (r1/r2) [measured]. "Visible
updates/s" counts how often a 1-pixel column of the viewer canvas changed per
animation frame.

| Link | Stack (client) | rx kB/s | visible updates/s | server CPU % of one core |
| --- | --- | --- | --- | --- |
| LAN | current (noVNC 1.3) | 1865 / 1238 | 11.4 / 7.5 | 45 / 38 |
| LAN | KasmVNC (Kasm client) | 2479 / 2543 | 23.4 / ≥15.8\* | 70 / 54 |
| 100 ms RTT | current (noVNC 1.3) | 790 / 605 | 4.8 / 3.7 | 44 / 37 |
| 100 ms RTT | KasmVNC (Kasm client) | 2385 / 2251 | 23.1 / ≥14.2\* | 66 / 52 |
| 100 ms + 5 Mbit/s | current (noVNC 1.3) | 511 / 254 | 3.1 / 1.5 | 50 / 35 |
| 100 ms + 5 Mbit/s | KasmVNC (Kasm client) | 497 / 372 | 5.0 / 2.7 | 72 / 53 |
| LAN / 100 ms / 5 Mbit | current (noVNC 1.7 app) | 1497 / 837 / 310 | 9.2 / 5.2 / 1.9 | 43 / 43 / 42 |
| LAN / 100 ms / 5 Mbit | KasmVNC (noVNC 1.7 core + `binary`) | 2705 / 2009 / 434 | ≥19.9\* / ≥14.8\* / 2.9 | 30 / 32 / 35 |

\* The sampler topped out (its rate equalled the animation-frame rate, about
20/s, on a CPU-contended pod), so these are lower bounds.

How to read it:

- **Latency hurts the current stack most.** x11vnc serves one
  `FramebufferUpdateRequest` per round trip, so its update rate fell by about
  half from LAN to 100 ms RTT. KasmVNC pushes continuous updates (its client
  sent 0 bytes upstream during the scroll), so its rate barely moved: **3–5×
  more updates at 100 ms RTT**. This is the "sluggish on high-latency/mobile"
  symptom the issue describes.
- **On a constrained link KasmVNC gives ~1.6–1.8× the update rate** for about
  the same bytes (it uses ~100–140 kB per update against ~165 kB for x11vnc).
- **It does not use "dramatically less bandwidth" in default settings.** When
  the link allows, it spends the headroom on frames (2.2–2.7 MB/s against
  0.6–1.9 MB/s). Its quality and frame-rate knobs (`-FrameRate`,
  `DynamicQualityMin/Max`, WebP/JPEG video quality, the client's
  `video_quality`) can trade that back.
- **Typing** in xterm, keypress to first screen update, p50 / p90:
  LAN 37/54 ms (current) vs 28/55 ms (KasmVNC); 100 ms RTT 174/208 ms vs
  169/190 ms. That is equivalent, as expected: both are dominated by one round
  trip. Treat these as approximate: the measure is the next received frame,
  which can occasionally be an unrelated update.
- **Idle stream**: 0.7 kB/s (current) vs 1.4 kB/s (KasmVNC) with a static
  screen.
- Limits: one machine, a CPU-contended pod (the sidecar, both Chromiums and
  the client share 2–3 cores), synthetic latency (no jitter or loss), and
  r1→r2 spread of up to ~2×. The direction is consistent across both runs; the
  exact ratios are rough.

## Coupling with #1113 (mobile touch viewer)

#1113 proposes a dashboard-owned viewer built on upstream `@novnc/novnc`'s
`RFB` class. Against KasmVNC that client **breaks** [measured]:

- Without `wsProtocols: ['binary']` the WebSocket upgrade is refused (404).
- With it, the client connects and draws (KeyEvent works: a `y` typed through
  it reached the xterm). But the **first pointer event desynchronizes the
  stream and the server drops the client**. Xvnc logs `unknown message type
  44` for a click at y=300 and `77` for y=333, the low byte of the y
  coordinate. The cause, from KasmVNC v1.5.2 `common/rfb/SMsgReader.cxx`
  `readPointerEvent()`: `U16 mask, U16 x, U16 y, S16 scrollX, S16 scrollY` (11
  bytes with the type byte). Standard RFB sends `U8 mask, U16 x, U16 y` (6
  bytes) [cited:
  <https://github.com/kasmtech/KasmVNC/blob/v1.5.2/common/rfb/SMsgReader.cxx>].

So whoever picks up #1113 or this plan first must choose one of these:

- **A. Stay on x11vnc and build #1113 on upstream `@novnc/novnc`.** No
  KasmVNC.
- **B. Adopt KasmVNC and build #1113's touch overlay on Kasm's client or on
  `kasmtech/noVNC`'s `RFB` core.** Kasm's client already has touch gestures, a
  virtual keyboard and DPR-aware resize, so part of #1113 comes free. The
  overlay (trackpad mode, modifier bar) stays ours either way.
- **C. Support both backends in the dashboard viewer.** Pick the RFB
  implementation from the backend the server reports. This costs the most,
  but it is what an opt-in flag with a rollback path really needs.

Recommendation: decide this in #1113's scoping checkbox ("Interaction with
KasmVNC evaluation"). If we Go here, choose **B** for the KasmVNC backend,
keep stock noVNC for the x11vnc backend during the flag period (that is C,
limited to stock pages: no custom client yet), and build the #1113 overlay
only once a default is chosen.

## Implementation plan (if picked up)

All of it ships behind a flag that defaults to the current stack.

**Phase 0: plumbing, default off (one PR)**

1. `devlaptop/Dockerfile` (`full` layer only): add `ARG KASMVNC_VERSION=1.5.2`
   and `KASMVNC_SHA256_{AMD64,ARM64}` (values above). Download the per-arch
   noble deb, run `sha256sum -c`, then `apt-get install -y
   --no-install-recommends ./kasmvncserver_….deb`. Keep `xvfb x11vnc novnc
   websockify` for now.
2. `scripts/renovate/` plus `renovate.json`: a recompute script modeled on
   `code-server-sha.mjs`, so a version bump also rewrites both digests.
   Add a row to the `docs/SUPPLY_CHAIN.md` table.
3. `charts/workspace/values.yaml`: `browser.backend: x11vnc` (`x11vnc` |
   `kasmvnc`), plus `browser.kasmvnc.frameRate: 30` and
   `browser.kasmvnc.webp: false`. CPU found above makes these the safer
   defaults. Validate the enum in the template.
4. `charts/workspace/start.sh` (use the `kc-entrypoint-change` skill): in the
   `browser.enabled` block, branch on the backend.
   `kasmvnc` runs `Xvnc :99 -geometry 1920x1280 -depth 24 -interface 0.0.0.0
   -websocketPort 6081 -rfbport -1 -disableBasicAuth -SecurityTypes None
   -sslOnly 0 -httpd /usr/share/kasmvnc/www -FrameRate <n>` and then
   fluxbox, and skips the xrandr modelines, x11vnc and websockify. Fall back to
   x11vnc with a `log_stage` line if `Xvnc` is missing. Mirror the branch in
   the watchdog: it probes `:6081` and restarts websockify today, so for
   KasmVNC it must restart `Xvnc` and log that apps on `:99` died with it.
   Leave `:98` alone.
5. `server.py` system info: expose `browser_backend`. `api/system.ts`
   already carries the browser flag.
6. `web/src/api/tasks.ts` `vncUrl()`: for `kasmvnc` return
   `…/vnc-direct/index.html?path=<vncWsPath()>&resize=remote&idle_disconnect=<large>&t=…`.
   Update `vncUrl.test.ts`. Check `TerminalPane` Preview: `resize=scale`
   vs `remote` behavior when a device frame is active.
7. Tests: helm-unittest renders both branches and rejects an unknown backend.
   Shell syntax check. Vitest for `vncUrl`.

**Phase 1: dogfood and soak.** Enable it on one workspace. Track Xvnc CPU and
RSS through `/metrics` over a working day. Check: iOS Safari plus the
`mobile/` WebView; the Preview pane drag; clipboard (`clipboard_up/down` are
off inside iframes by default); `kc-gui` and Playwright headed runs on `:99`;
`:98` untouched; an arm64 / Apple container run
(`docs/getting-started-apple-container-macos.md`).

**Phase 2: default for new workspaces,** if the soak shows acceptable CPU.
The #1113 client decision (above) must be settled before this point.

**Phase 3: remove `x11vnc novnc websockify`** from the image (estimated −179
MiB installed before KasmVNC's additions) and delete the modeline block, once
one release has shipped with KasmVNC as the default without rollbacks.

**Rollback** (phases 0–2): set `browser.backend: x11vnc` and restart the pod.
Both stacks are in the image, the ports and ingress paths are identical, and
`:98` never changes. After phase 3, rollback means pinning the previous image
tag.

## Appendix A: method

Everything ran on 2026-12-26 in this workspace pod (amd64) against the DinD
sidecar (Docker 27.5.1). All spike containers, images and build-cache records
were removed afterwards.

- **Checksums**: downloaded both noble debs with `curl`, ran `sha256sum`, and
  compared against `gh api repos/kasmtech/KasmVNC/releases/latest`
  `.assets[].digest`.
- **Images**: small `FROM ubuntu:24.04` Dockerfiles, one per row of the size
  table; `docker image inspect --format '{{.Size}}'`; `dpkg-query -W
  -f='${Installed-Size}'` diffs between images.
- **Full-image estimate**: `apt-get -s remove --auto-remove …` against this
  pod's dpkg state, and a `dpkg-query` check of which KasmVNC dependencies are
  already installed.
- **Runtime**: `docker run --security-opt no-new-privileges --cap-drop ALL`,
  user `dev2` (uid 1001). Current stack = the `start.sh` flags (`Xvfb :99
  -screen 0 1920x1280x24 +extension RANDR`, `x11vnc -display :99 -nopw -listen
  localhost -xkb -forever -shared -repeat -cursor -cursorpos -24to32 -nobell
  -noipv6 -xrandr resize`, `websockify --web=/usr/share/novnc --heartbeat=30
  6081 localhost:5900`). KasmVNC = `Xvnc :99 -geometry 1920x1280 -depth 24
  -interface 0.0.0.0 -websocketPort 6081 -rfbport -1 -disableBasicAuth
  -SecurityTypes None -sslOnly 0 -httpd /usr/share/kasmvnc/www`. Memory from
  `docker stats --no-stream` and `/proc/<pid>/status`, `smaps_rollup`.
- **Benchmark**: separate images added Chromium 158 (Playwright's
  `chromium-1254` build) to both stacks at 1280x720. The client was Playwright
  (headless Chromium, `--disable-accelerated-2d-canvas`), counting WebSocket
  bytes and frames through CDP `Network.webSocketFrame*`. Server CPU is the
  `utime+stime` delta of Xvfb + x11vnc + websockify vs Xvnc. Latency and
  bandwidth came from an asyncio TCP proxy (fixed 50 ms one-way delay, optional
  token-rate cap). noVNC 1.7.0 came from the GitHub release tarball. Typing:
  25 keypresses into xterm, 600 ms apart, measured from CDP `FrameSent` to the
  next `FrameReceived`.
