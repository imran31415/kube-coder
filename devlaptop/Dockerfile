# syntax=docker/dockerfile:1.29@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# devlaptop/Dockerfile
#
# Build stages:
#   dashboard-builder  builds the dashboard SPA (charts/workspace/web/) with
#                      Vite. Its ~200MB of dev deps never reach an image.
#   node-dist,         digest-pinned official Node images the runtime copies
#   node22-dist        its Node 20 (and dsh's side-by-side Node 22) from.
#   app-src            the workspace's own files (dashboard dist + the Python
#                      backend), gathered once and copied into both targets.
#   core-base          the lean workspace: Ubuntu, Node 20, Python, git/gh,
#                      tmux, ttyd, Claude Code, the MCP/memory deps, and
#                      small shell tools (curl, jq, ripwire, herdr).
#   full-base          core-base plus the heavy toolchains and desktop: the
#                      language SDKs (JDK 17, Go, build-essential,
#                      mysql-client), the other agent CLIs (OpenCode, Codex,
#                      dsh, agy, Ante, LibreFang), the Docker CLI + compose,
#                      kubectl, code-server, T3 Code, and Firefox with
#                      Xvfb/noVNC.
#
# Image targets (#1038):
#   core     `docker build --target core` (or `make build-core`). Dashboard,
#            terminal and Claude Code, without the other agents, the SDKs,
#            code-server, T3 or the browser desktop. start.sh notices which binaries are missing and turns
#            those services off, so the dashboard hides their tabs instead of
#            linking to dead ports. See docs/image-targets.md.
#   runtime  everything. Kept under its historical name because CI and older
#            build scripts pass `--target runtime`.
#   full     alias for `runtime` and the LAST stage, so a build with no
#            --target (make build, make push, release.yml, local-build) still
#            produces the full image every existing Helm chart expects.
#
# Both targets end by copying app-src, so a backend-only edit rebuilds a
# couple of small COPY layers, never the SDK or desktop layers below them.

# Build the SPA on the NATIVE build platform (not the emulated target). The
# dist/ output is architecture-independent static JS/CSS/HTML, so building it
# under QEMU emulation buys nothing — and newer esbuild (via vite 6) crashes
# with "The service was stopped" when emulated (amd64-on-arm64). $BUILDPLATFORM
# keeps this stage native (fast + stable) while the runtime stage stays on the
# target arch. See the runtime `FROM` below.
FROM --platform=$BUILDPLATFORM node:20-bookworm-slim@sha256:2cf067cfed83d5ea958367df9f966191a942351a2df77d6f0193e162b5febfc0 AS dashboard-builder
WORKDIR /web
# Every registry install in this file goes through `retry` — a transient 404
# or reset from registry.npmjs.org used to fail the whole build outright. See
# the header of devlaptop/retry.sh for the incident that motivated it.
COPY devlaptop/retry.sh /usr/local/bin/retry
# Copy package manifests first so dep-install layer is cacheable.
COPY charts/workspace/web/package.json ./package.json
COPY charts/workspace/web/yarn.lock* ./
RUN if [ -f yarn.lock ]; then retry yarn install --frozen-lockfile; else retry yarn install; fi
COPY charts/workspace/web/ ./
RUN yarn build

# The runtime's Node.js comes from this same digest-pinned official image (see
# the Node section in the runtime stage for the why). Deliberately NO
# `--platform` here — unlike dashboard-builder, whose output is
# architecture-independent, these are real binaries and must match the TARGET
# arch. The digest names a multi-arch index, so it resolves per-platform.
FROM node:20-bookworm-slim@sha256:2cf067cfed83d5ea958367df9f966191a942351a2df77d6f0193e162b5febfc0 AS node-dist

# DeepSeek Harness (`dsh`, issue #639) needs a NEWER Node than the rest of the
# workspace: its plugin tree imports `node:zlib`'s `createZstdDecompress`
# (Node >= 22.15) and `Promise.withResolvers` (Node >= 22.0), so booting it on
# the runtime's Node 20 fails outright at plugin load, not at first use:
#   Error: dsh: plugin tree failed to load: … The requested module 'node:zlib'
#   does not provide an export named 'createZstdDecompress'
#   Error: … (@deepseek-ai/dsh-agent-loop): Promise.withResolvers is not a function
# Bumping the whole image to Node 22 would move Claude Code, OpenCode, Codex and
# the dashboard SPA build under it at the same time, so instead we ship a SECOND,
# side-by-side Node purely for `dsh` (installed under /opt/node22 below, never on
# PATH). Same digest-pinned-official-image supply chain as node-dist above.
FROM node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS node22-dist


# ── core-base ─────────────────────────────────────────────────────────────
FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS core-base

ENV DEBIAN_FRONTEND=noninteractive
# Ride out Ubuntu mirror blips: "Unable to connect to archive.ubuntu.com" failed
# the smoke build on main and on open PRs at once (2026-11-09). Every apt-get
# below picks this up, and the retries back off between attempts.
RUN echo 'Acquire::Retries "8";' > /etc/apt/apt.conf.d/80-retries

# `apt-get upgrade` patches base-image OS packages that ship with known CVEs
# (e.g. libgnutls30t64, libgcrypt20) and auto-picks-up future base CVE fixes on
# rebuild. See github.com/imran31415/kube-coder/issues/75.
# Only what the lean `core` target needs. The language SDKs and the C toolchain
# (openjdk-17-jdk, golang-go, build-essential, pkg-config, mysql-client) are
# added in full-base. `wget` is here because the ttyd install below uses it.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    ca-certificates curl gnupg git openssh-server sudo jq unzip zip less vim nano tmux \
    make wget \
    python3 python3-pip python3-venv \
    lsb-release \
    && rm -rf /var/lib/apt/lists/*

# Install Node.js 20.x from the digest-pinned official image (no apt repo)
# SUPPLY-CHAIN (finding 7, resolved; hardened again 2026-07-27): this started as
# `curl … setup_20.x | bash -` — a rolling, unchecksummable script piped straight
# into a root shell — and was replaced by NodeSource's keyring + `signed-by=`-
# pinned apt source, so packages were GPG-verified and nothing was piped to bash.
# That was sound, but it still put a third-party host in the critical path of
# every uncached build: on 2026-07-27 deb.nodesource.com began returning 403 for
# every request (GPG key, index, and packages alike), breaking CI's security-scan
# image build outright.
# We already pull the digest-pinned `node:20-bookworm-slim` for the SPA builder,
# so the runtime now takes its Node from that same pinned image (the `node-dist`
# stage above). One less third-party network dependency, and the bits are
# content-addressed by digest rather than trusted at fetch time. Only node + npm
# + corepack are copied — the official image's bundled yarn is skipped in favour
# of the pinned one installed below — and the /usr/local/bin symlinks are the
# same ones that image ships. Node's own runtime libs (libstdc++/libgcc) come
# from the Ubuntu base, which is newer than the bookworm it was built against.
# npm bundled with Node 20 (10.8.x) vendors old tar/minimatch/glob/cross-spawn
# that Trivy flags (HIGH). Upgrade the global npm first so it ships patched
# vendored deps (npm 11.x: tar>=7.5, minimatch>=10.2, glob>=13, cross-spawn
# dropped). Pinned for reproducible builds — bump NPM_VERSION + rebuild to
# update. See github.com/imran31415/kube-coder/issues/69.
# renovate: datasource=npm depName=npm
ARG NPM_VERSION=11.21.2
# Pin Yarn (classic) explicitly instead of installing floating `latest` — a
# supply-chain hardening from the July 2026 review (finding 7). npm verifies the
# package integrity/signature against the registry on install.
# renovate: datasource=npm depName=yarn
ARG YARN_VERSION=1.22.22
# Retry wrapper for the registry installs below (see the dashboard-builder
# stage above, and devlaptop/retry.sh).
COPY devlaptop/retry.sh /usr/local/bin/retry
COPY --from=node-dist /usr/local/bin/node /usr/local/bin/node
COPY --from=node-dist /usr/local/include/node /usr/local/include/node
COPY --from=node-dist /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
COPY --from=node-dist /usr/local/lib/node_modules/corepack /usr/local/lib/node_modules/corepack
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && ln -s ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
    && retry npm install -g npm@${NPM_VERSION} \
    && retry npm install -g yarn@${YARN_VERSION} \
    && node --version && npm --version && yarn --version

# Claude Code CLI (terminal assistant). Bring your own API key (or Bedrock/Vertex).
# https://docs.anthropic.com/en/docs/claude-code/setup
# Version is pinned for reproducible builds. To bump: update CLAUDE_CODE_VERSION,
# rebuild the image (`make push`), and roll out the new image tag via Helm.
# renovate: datasource=npm depName=@anthropic-ai/claude-code
ARG CLAUDE_CODE_VERSION=2.1.325
RUN retry npm install -g @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}

# Install ttyd for mobile-friendly terminal access.
# Pinned to a known-good version so transient 502s from GitHub's release CDN
# don't break the build (we hit them repeatedly while bumping to v1.7.1).
# To bump: update TTYD_VERSION, rebuild image.
# SUPPLY-CHAIN (finding 7, resolved): the v1.7.7 release publishes a SHA256SUMS
# asset covering every per-arch binary, so we download the binary to a temp file,
# fetch SHA256SUMS, and `sha256sum -c` the matching `ttyd.<arch>` line before
# installing it — fail-closed on mismatch. (SHA256SUMS uses the standard
# `<hash>  ttyd.<arch>` format, so we verify from a cwd holding the renamed-back
# file.)
# renovate: datasource=github-releases depName=tsl0922/ttyd
ARG TTYD_VERSION=1.7.7
RUN apt-get update && apt-get install -y wget \
    && ARCH=$(dpkg --print-architecture) \
    && if [ "$ARCH" = "amd64" ]; then TTYD_ARCH="x86_64"; elif [ "$ARCH" = "arm64" ]; then TTYD_ARCH="aarch64"; else TTYD_ARCH="$ARCH"; fi \
    && BASE="https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}" \
    && wget --tries=5 --waitretry=10 --retry-connrefused \
       --retry-on-http-error=429,500,502,503,504 \
       -O "/tmp/ttyd.${TTYD_ARCH}" "${BASE}/ttyd.${TTYD_ARCH}" \
    && wget --tries=5 --waitretry=10 --retry-connrefused \
       --retry-on-http-error=429,500,502,503,504 \
       -O /tmp/ttyd.SHA256SUMS "${BASE}/SHA256SUMS" \
    && (cd /tmp && grep " ttyd.${TTYD_ARCH}$" ttyd.SHA256SUMS | sha256sum -c -) \
    && install -m 0755 "/tmp/ttyd.${TTYD_ARCH}" /usr/local/bin/ttyd \
    && rm -f "/tmp/ttyd.${TTYD_ARCH}" /tmp/ttyd.SHA256SUMS \
    && rm -rf /var/lib/apt/lists/*

# Install ripwire — a deterministic code map for the agents in this workspace.
#
# Why it is baked in rather than left to the agent: its whole value is being
# reached for BEFORE reading files, and a tool an agent has to install first is
# a tool it grep-and-reads around instead. It is one static binary with no
# runtime deps, so the cost here is disk, not surface.
#
# The release tarball also ships `skills/` and `hooks/`; only the binary is
# taken. Workspace-level skills are the operator's business, and the ONE skill
# this repo wants — scoping a PR — lives in .claude/skills/kc-scope-pr, version
# controlled with the repo it describes.
#
# renovate: datasource=github-releases depName=redhat-et/ripwire
ARG RIPWIRE_VERSION=v0.6.10
# Checksum-verified against the vendor-published .sha256, same posture as
# docker-compose and kubectl above. The published .sha256 names the asset, so
# only the digest is taken from it and re-paired with the local path.
RUN ARCH=$(dpkg --print-architecture) \
    && if [ "$ARCH" = "amd64" ]; then RW_ARCH="x64"; elif [ "$ARCH" = "arm64" ]; then RW_ARCH="arm64"; else echo "ripwire: unsupported arch $ARCH" >&2; exit 1; fi \
    && RW_NUM="${RIPWIRE_VERSION#v}" \
    && RW_ASSET="ripwire-${RW_NUM}-linux-${RW_ARCH}.tar.gz" \
    && RW_BASE="https://github.com/redhat-et/ripwire/releases/download/${RIPWIRE_VERSION}" \
    && curl -fsSL "${RW_BASE}/${RW_ASSET}" -o "/tmp/${RW_ASSET}" \
    && curl -fsSL "${RW_BASE}/${RW_ASSET}.sha256" -o /tmp/ripwire.sha256 \
    && echo "$(cut -d' ' -f1 /tmp/ripwire.sha256)  /tmp/${RW_ASSET}" | sha256sum -c - \
    && tar -xzf "/tmp/${RW_ASSET}" -C /tmp \
    && install -m 0755 "/tmp/ripwire-${RW_NUM}-linux-${RW_ARCH}/ripwire" /usr/local/bin/ripwire \
    && rm -rf "/tmp/${RW_ASSET}" /tmp/ripwire.sha256 "/tmp/ripwire-${RW_NUM}-linux-${RW_ARCH}" \
    && ripwire --version

# Install herdr — a terminal multiplexer for coding agents (Apache-2.0,
# https://herdr.dev), so a user can run it in the workspace terminal from the
# web dashboard, the mobile app and the desktop app alike: all three open the
# same pod terminal, so shipping the binary here reaches them with no client
# change (#834). It is a single static binary with no runtime deps, and it only
# runs when a user types `herdr` — nothing starts it at boot. Its config and
# session state live on the PVC; start.sh links the ephemeral /home/ubuntu
# copies onto /home/dev so they survive a pod restart.
#
# The release ships bare per-arch binaries and no checksum file, so — like
# code-server above — the per-arch SHA-256 is pinned from GitHub's release API
# (`assets[].digest`) and the download is `sha256sum -c`'d before install. The
# digests are arch-specific and must move with HERDR_VERSION: Renovate's
# postUpgradeTask runs scripts/renovate/herdr-sha.mjs to re-pin them; run it by
# hand after a manual bump. `herdr update` cannot replace a root-owned binary,
# so the version a workspace runs is the one pinned here.
# renovate: datasource=github-releases depName=herdrdev/herdr
ARG HERDR_VERSION=v0.9.5
ARG HERDR_SHA256_AMD64=14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d
ARG HERDR_SHA256_ARM64=17d7536f2da50859523680ef279dffcac8e4a235f4e46fe8da6c2ec44141897c
RUN ARCH=$(dpkg --print-architecture) \
    && case "$ARCH" in \
         amd64) HERDR_ARCH=x86_64;  HERDR_SHA256="$HERDR_SHA256_AMD64" ;; \
         arm64) HERDR_ARCH=aarch64; HERDR_SHA256="$HERDR_SHA256_ARM64" ;; \
         *) echo "FATAL: no pinned herdr sha256 for arch $ARCH" >&2; exit 1 ;; \
       esac \
    && curl -fsSL "https://github.com/herdrdev/herdr/releases/download/${HERDR_VERSION}/herdr-linux-${HERDR_ARCH}" -o /tmp/herdr \
    && echo "${HERDR_SHA256}  /tmp/herdr" | sha256sum -c - \
    && install -m 0755 /tmp/herdr /usr/local/bin/herdr \
    && rm -f /tmp/herdr \
    && herdr --version | grep -qx "herdr ${HERDR_VERSION#v}" \
    && herdr --version

# Install GitHub CLI
RUN curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | gpg --dearmor -o /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | tee /etc/apt/sources.list.d/github-cli.list > /dev/null \
    && apt-get update \
    && apt-get install -y gh \
    && rm -rf /var/lib/apt/lists/*

# sqlite-vec loadable extension — enables vector search inside SQLite for the
# persistent-memory subsystem (Phase 2 activates this). Shipped as a single
# .so so the dashboard + MCP memory server can `conn.load_extension('vec0')`.
# SUPPLY-CHAIN (finding 7, resolved): the release publishes a checksums.txt
# covering every asset, so we stop streaming `curl | tar` and instead download
# the tarball to a temp file, look up its sha256 in checksums.txt, `sha256sum -c`
# it (fail-closed on mismatch), then extract. NB: sqlite-vec's checksums.txt uses
# a *reversed* `<filename> <hash>` layout (not the standard `<hash>  <filename>`),
# so we grep the asset line and take the second field.
# renovate: datasource=github-releases depName=asg017/sqlite-vec
ARG SQLITE_VEC_VERSION=0.1.9
RUN ARCH=$(dpkg --print-architecture) \
 && case "$ARCH" in amd64) VEC_ARCH=x86_64 ;; arm64) VEC_ARCH=aarch64 ;; *) VEC_ARCH=$ARCH ;; esac \
 && mkdir -p /usr/local/lib/sqlite-vec \
 && BASE="https://github.com/asg017/sqlite-vec/releases/download/v${SQLITE_VEC_VERSION}" \
 && ASSET="sqlite-vec-${SQLITE_VEC_VERSION}-loadable-linux-${VEC_ARCH}.tar.gz" \
 && curl -fsSL "${BASE}/${ASSET}" -o /tmp/sqlite-vec.tar.gz \
 && curl -fsSL "${BASE}/checksums.txt" -o /tmp/sqlite-vec.checksums \
 && EXPECTED=$(grep "^${ASSET} " /tmp/sqlite-vec.checksums | awk '{print $2}') \
 && test -n "$EXPECTED" \
 && echo "${EXPECTED}  /tmp/sqlite-vec.tar.gz" | sha256sum -c - \
 && tar -xzf /tmp/sqlite-vec.tar.gz -C /usr/local/lib/sqlite-vec/ \
 && rm -f /tmp/sqlite-vec.tar.gz /tmp/sqlite-vec.checksums \
 && ln -sf /usr/local/lib/sqlite-vec/vec0.so /usr/local/lib/vec0.so

# Python deps for memory-system embeddings (Voyage AI / OpenAI) and HTTP
# retries. Installed eagerly so Phase 2 activation needs only a value flip.
# --break-system-packages is required on Ubuntu 24.04 (PEP 668).
# Pins live in devlaptop/requirements.txt (single source of truth: the image
# installs from it and CI pip-audits it). Build context is the repo root.
COPY devlaptop/requirements.txt /tmp/requirements.txt
RUN pip3 install --break-system-packages --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

# Non-root dev user
RUN useradd -m -s /bin/bash dev && echo "dev ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers
# Also give the base image's ubuntu user passwordless sudo
RUN echo "ubuntu ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers
# Ensure shell always starts in /home/dev. Appending keeps the skel-copied
# .bashrc owned by dev.
RUN echo 'cd /home/dev' >> /home/dev/.bashrc

# ── app-src: the workspace's own files ─────────────────────────────────────
# Kept out of core-base/full-base on purpose: these change on nearly every PR,
# and a COPY inside a base stage would invalidate every heavy layer after it.
# Both targets take the result with two COPY lines at the very end. The files
# are architecture-independent, so this stage runs on the build platform.
FROM --platform=$BUILDPLATFORM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS app-src

# Next-generation dashboard SPA (Vite + Preact). Built in the
# dashboard-builder stage above; server.py serves it at /next during the
# migration and at / once Phase 6 cuts over.
COPY --from=dashboard-builder /web/dist /opt/dashboard-dist

# ── Workspace Python backend (server.py + memory/skills/adapters/gateway) ──
# Baked into the image at /opt/browser-src. This used to be embedded in the
# browser-config ConfigMap via {{ .Files.Get }}, but the sources (~1 MB) outgrew
# BOTH the 1 MiB ConfigMap object limit AND the 1 MiB Helm-release-Secret limit,
# which silently blocked every workspace `helm upgrade` (issue #430). start.sh
# seeds /tmp/browser + /home/dev/.claude-memory from here at boot. Consequence:
# backend changes now ship via an image rebuild (a release), not a config-only
# helm upgrade — every release already rebuilds the image, so this is fine.
COPY charts/workspace/*.py /opt/browser-src/
# The on-demand harness manifest (#1039) is data, so `*.py` does not cover it;
# harness_install.py reads it from its own directory.
COPY charts/workspace/harness_manifest.json /opt/browser-src/
COPY charts/workspace/memory /opt/browser-src/memory
COPY charts/workspace/skills /opt/browser-src/skills
COPY charts/workspace/adapters /opt/browser-src/adapters
# `*.py` above is top-level only, so every PACKAGE needs its own COPY. Missing
# one fails quietly rather than loudly: server.py guards these imports so a
# broken install degrades one surface instead of taking the dashboard down —
# which means a forgotten line here ships a workspace where /board simply is
# not there (#588).
COPY charts/workspace/boards /opt/browser-src/boards
# handlers/ is the exception to the "fails quietly" note above: server.py
# imports it unguarded because the route tables in it ARE the dispatch, so a
# missing line here fails loudly at startup rather than hiding a surface.
COPY charts/workspace/handlers /opt/browser-src/handlers
RUN find /opt/browser-src -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null; \
    find /opt/browser-src -name '*.pyc' -delete 2>/dev/null; true

# ── full-base: heavy toolchains + desktop on top of core-base ───────────────
FROM core-base AS full-base

# Language SDKs and the C toolchain. Not in core: together they are most of a
# gigabyte, and the dashboard, terminal and agents need none of them.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential pkg-config \
    openjdk-17-jdk \
    golang-go \
    apt-transport-https \
    mysql-client \
    && rm -rf /var/lib/apt/lists/*

# ── Agent CLIs beyond Claude Code ──
# Core ships Claude Code alone. Together these weigh ~2.8 GB (OpenCode ~0.8,
# Codex ~0.6, dsh + its Node 22 ~1.1, agy ~0.3, Ante ~0.1, plus LibreFang),
# which is more than core-base itself. The dashboard lists an assistant only when its CLI
# resolves (task_manager.available_assistants), so on core these drop out of
# the pickers rather than show as broken options.
# OpenCode CLI — alternative AI coding assistant. Selected per-workspace via
# the chart's `assistant.provider` value (defaults to claude). Supports
# OpenRouter directly and any OpenAI-compatible base URL (e.g. a self-hosted
# proxy on a Digital Ocean droplet) via on-disk config written at pod start.
# https://opencode.ai
# renovate: datasource=npm depName=opencode-ai
ARG OPENCODE_VERSION=1.19.5
RUN retry npm install -g opencode-ai@${OPENCODE_VERSION}

# Codex CLI — OpenAI's terminal-native coding agent. Surfaces in the dashboard
# as the `codex` assistant and drives the Hypervisor via `codex exec --json`.
# Auth is ChatGPT OAuth (no API key) — the user runs `codex login` once in the
# pod; credentials + sessions live under $CODEX_HOME (~/.codex), which start.sh
# persists on the PVC (same pattern as ~/.claude). npm-global install, so no
# PVC-binary symlink is needed (unlike agy/ante). https://github.com/openai/codex
# renovate: datasource=npm depName=@openai/codex
ARG CODEX_VERSION=0.169.0
RUN retry npm install -g @openai/codex@${CODEX_VERSION}

# DeepSeek Harness (`dsh`) — DeepSeek's own open-source agent harness, MIT and
# self-hostable (github.com/deepseek-ai/deepseek-harness). Surfaces in the
# dashboard as the `deepseek-harness` assistant and drives the Hypervisor over
# the harness's ACP (Agent Client Protocol) JSON-RPC stdio server, so it gets
# real streamed tool cards rather than the prose-only `--profile headless`
# output. Distinct from the existing `opencode-deepseek` entry, which is
# OpenCode's agent loop merely answered by a DeepSeek model; both coexist.
#
# TWO things make this install unlike the npm one-liners above:
#
#  1. NODE 22. The harness does not run on the image's Node 20 (see the
#     node22-dist stage for the exact import failures), so we copy a second
#     Node + npm into /opt/node22, install the CLI with THAT npm into its own
#     /opt/dsh prefix, and ship a wrapper on PATH that execs it under Node 22.
#     /opt/node22 is deliberately NOT on PATH: nothing else in the image should
#     silently change Node version. npm's own `dsh` bin shim is bypassed for the
#     same reason (its `#!/usr/bin/env node` would resolve to Node 20).
#
#  2. ONE package, not two. The ACP server lives in `@deepseek-ai/dsh-acp`, but
#     it is a Cordis plugin with no bin of its own: `dsh` depends on
#     `@deepseek-ai/dsh-acp-app`, which depends on `dsh-acp`, and `dsh --profile
#     acp` boots that bundle out of the dsh installation. Installing dsh-acp at
#     top level would add a second, unused copy.
#
#  3. npm OVERRIDES, so NOT `npm install -g`. dsh's own sub-packages pin three
#     dependencies EXACTLY at versions with open advisories (Trivy, 2026-11-07):
#       undici 8.11.2                  (dsh-http-proxy, dsh-web-fetch-http)
#                                      4 high + 4 medium, fixed in 8.12.2
#       fflate 0.8.2                   (libreoffice-kit, every published
#                                      version of it) 1 high, fixed in 0.8.3
#       @modelcontextprotocol/client 2.2.0  (dsh-mcp-client) 1 medium, fixed
#                                      in 2.3.0 (pulls core 2.3.x with it)
#     No published dsh moves them: 0.2.2-rc.1 (`latest`/`next`) and
#     0.2.2-alpha.3 still pin all three, and 0.2.2-rc.1 also needs Node >=24.9,
#     so a bump would have moved this Node to 24 for zero fixed alerts.
#     Overrides only apply at a project ROOT, never to `-g`, so /opt/dsh/lib is
#     installed as a tiny private project whose only dependency is dsh. The
#     `shallow` install strategy is exactly the global layout (dsh at top
#     level, its whole tree nested under dsh/node_modules), so every path, the
#     wrapper's included, is unchanged from the old `-g --prefix /opt/dsh`.
#     A plain rebuild and this one differ in exactly those four packages
#     (undici, fflate, MCP client + core); see VERSION PIN below for the
#     ACP check. When bumping DSH_VERSION, re-read the new version's own pins
#     (`npm view @deepseek-ai/dsh-http-proxy@<ver> dependencies` etc.) and
#     DROP every override it no longer needs: an override forces its version
#     even when dsh has moved past it, so a stale one is a silent downgrade.
#
# VERSION PIN — read before bumping. Every published version is a prerelease,
# and a dist-tag is no guarantee of an ACP server: 0.1.1-rc.2 was once `latest`
# and has no `acp` profile at all (0.1.2-rc.1 was the first that did). Pin an
# exact version, never a tag.
#
# 0.2.1-rc.5 (`latest` and `next` on 2026-10-31, #810) was verified under
# /opt/node22, driven by the real acp_bridge.py, with 0.1.2-rc.1 run the same
# way as a baseline; the two behaved identically on every method the bridge
# uses: `initialize` (protocolVersion 1, authMethods [], close/list/resume
# session capabilities), session/new with the curated MCP set, the `model`
# (grouped, JSON-encoded values) and `reasoning_effort` (off/low/high/max)
# config options, session/set_config_option, a real tool-using session/prompt
# (permission request auto-approved, `end_turn`), session/close, and
# session/resume, including resuming a 0.1.2-rc.1 session from a ~/.dsh that
# 0.1.2-rc.1 initialized (the PVC upgrade path). One difference to know: the
# `model` list is fetched from api.deepseek.com/models, so WITHOUT a
# DEEPSEEK_API_KEY only the deepseek-v4-flash default is offered; with a key
# both runtimes.DSH_MODELS (v4-flash, v4-pro) are.
#
# The overrides in (3) were verified the same way on 2026-11-07: this exact
# install (0.2.1-rc.5 + overrides, /opt/node22 v22.23.4, npm 11.21.2) against
# the shipping 0.2.1-rc.5, both driven by the real acp_bridge.py with a
# throwaway DSH_HOME. Identical on every method above (initialize result
# byte-identical; same model/reasoning_effort options and set_config_option
# results; real tool-using prompt `end_turn`; close; resume from a fresh
# process with history kept; no-key `-32603`), plus the two paths the
# overrides actually touch: an MCP `tools/call` through the curated memory
# server (MCP client 2.3.1) and a `web_fetch` tool call (undici 8.12.4's own
# Agent/fetch). Upgrade path: resuming a session that the shipping build
# created in its ~/.dsh worked, with history kept and profiles byte-identical.
# Not exercised: dsh-http-proxy's ProxyAgent, which only engages under a proxy
# policy this workspace does not set.
#
# Renovate tracks the marker below, but while the current version is unstable
# it only proposes newer prereleases of the SAME x.y.z (0.2.1-rc.N) or a stable
# release. Upstream starts a new x.y.z prerelease line every week or two, so
# expect to bump by hand. Any bump MUST repeat the check above, at minimum
# `dsh --profile acp` answering an ACP `initialize` and opening a session.
# renovate: datasource=npm depName=@deepseek-ai/dsh
ARG DSH_VERSION=0.2.1-rc.5
# Exact versions, see (3) above. Each is a stopgap that should disappear with a
# dsh bump. Renovate tracks them (non-major only) in the same group as dsh, so a
# newer fix is still proposed, and its PR notes say to drop any override the new
# dsh no longer needs and to repeat the ACP check.
# renovate: datasource=npm depName=undici
ARG DSH_OVERRIDE_UNDICI=8.12.4
# renovate: datasource=npm depName=fflate
ARG DSH_OVERRIDE_FFLATE=0.8.3
# renovate: datasource=npm depName=@modelcontextprotocol/client
ARG DSH_OVERRIDE_MCP_CLIENT=2.3.1
COPY --from=node22-dist /usr/local/bin/node /opt/node22/bin/node
COPY --from=node22-dist /usr/local/lib/node_modules/npm /opt/node22/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /opt/node22/bin/npm \
    && /opt/node22/bin/node --version \
    # This npm arrives verbatim from node:22-slim, so NPM_VERSION above never
    # reached it and Trivy saw TWO npm trees with two sets of CVEs. Pin it to
    # the same version as the main one so they cannot drift apart again.
    && PATH=/opt/node22/bin:$PATH retry npm install -g --prefix /opt/node22 npm@${NPM_VERSION} \
    && mkdir -p /opt/dsh/lib \
    && printf '{"private":true,"dependencies":{"@deepseek-ai/dsh":"%s"},"overrides":{"undici":"%s","fflate":"%s","@modelcontextprotocol/client":"%s"}}\n' \
         "${DSH_VERSION}" "${DSH_OVERRIDE_UNDICI}" "${DSH_OVERRIDE_FFLATE}" \
         "${DSH_OVERRIDE_MCP_CLIENT}" > /opt/dsh/lib/package.json \
    && PATH=/opt/node22/bin:$PATH retry npm install --prefix /opt/dsh/lib \
         --install-strategy=shallow --no-package-lock --no-audit --no-fund \
    && printf '%s\n' '#!/bin/sh' \
         'exec /opt/node22/bin/node /opt/dsh/lib/node_modules/@deepseek-ai/dsh/lib/bin.js "$@"' \
         > /usr/local/bin/dsh \
    && chmod 755 /usr/local/bin/dsh \
    && dsh --help >/dev/null

# Antigravity CLI (agy) — Google's terminal-native coding agent. Selected
# per-task in the dashboard (the `antigravity` assistant) and spawnable via the
# agent-orchestrator. Signs in with a Gemini API key or a Google account, both
# from Settings (#958). Same PVC-persistence pattern as Ante below: the binary
# lives at /opt/antigravity/agy and /usr/local/bin/agy is a *symlink* to the
# PVC-backed path /home/dev/.antigravity/bin/agy that start.sh seeds on boot.
# https://antigravity.google
# SUPPLY-CHAIN (finding 7, resolved in #958): the vendor's curl|bash installer
# is no longer run. It reads a per-platform release manifest
#   https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_<amd64|arm64>.json
# whose `url` is a versioned, build-numbered object on storage.googleapis.com
# and whose `sha512` is that object's digest. We pin both here and
# `sha512sum -c` the tarball before extracting the `antigravity` binary, so a
# changed or tampered artifact fails the build and nothing runs unverified.
# To bump: read `version`, `url` and `sha512` from both manifests, then update
# AGY_VERSION, AGY_BUILD (the number after the version in `url`) and both
# digests together. Not yet wired to Renovate: the path carries a build number
# the version alone does not give.
ARG AGY_VERSION=1.5.24
ARG AGY_BUILD=5270640559783936
ARG AGY_SHA512_AMD64=00366289579d1e30e65a8b98ffff59ede938f3c2faf0b216701e2c78f0e9b71406026a93fced86aec98746e52f4c509cf7f5a2a96831d0441de1f34da1e20fe4
ARG AGY_SHA512_ARM64=5349ccec3d7bafc36cbdd06237a190717c24df57288cbcc26636fec4b9d2f366ff7337cc1c64c50e028ad251de2a48e1b83baaa0682fba7921e5e3149936186c
RUN ARCH=$(dpkg --print-architecture) \
    && case "$ARCH" in \
         amd64) AGY_PLAT=linux-x64/cli_linux_x64; AGY_SHA512="$AGY_SHA512_AMD64" ;; \
         arm64) AGY_PLAT=linux-arm/cli_linux_arm64; AGY_SHA512="$AGY_SHA512_ARM64" ;; \
         *) echo "FATAL: no pinned agy build for arch $ARCH" >&2; exit 1 ;; \
       esac \
    && curl -fsSL "https://storage.googleapis.com/antigravity-public/antigravity-cli/${AGY_VERSION}-${AGY_BUILD}/${AGY_PLAT}.tar.gz" -o /tmp/agy.tar.gz \
    && echo "${AGY_SHA512}  /tmp/agy.tar.gz" | sha512sum -c - \
    && mkdir -p /opt/antigravity /tmp/agy-extract \
    && tar -xzf /tmp/agy.tar.gz -C /tmp/agy-extract antigravity \
    && install -m 0755 /tmp/agy-extract/antigravity /opt/antigravity/agy \
    && /opt/antigravity/agy --version | grep -qx "${AGY_VERSION}" \
    && rm -rf /tmp/agy.tar.gz /tmp/agy-extract \
    && ln -sfn /home/dev/.antigravity/bin/agy /usr/local/bin/agy

# Ante CLI — terminal-native AI coding agent from Antigma Labs.
# Distributed as a single self-contained binary. install.sh installs it to
# $HOME/.ante/bin (/root/.ante/bin in this root build stage). We keep the real
# binary at /opt/ante/ante and make /usr/local/bin/ante a *symlink* to the
# PVC-backed path /home/dev/.ante/bin/ante. start.sh seeds that PVC path from
# /opt/ante/ante on boot — this gives a writable, persistent binary location
# (the pod blocks runtime sudo, so we can't repoint /usr/local/bin at runtime),
# while the image stays the source of truth: bump ANTE_VERSION + rebuild to
# update. Pinned to a concrete release manifest (the `stable` channel floats)
# for reproducible builds. Ante ships no GitHub releases / OCI tag, so
# renovate.json defines `custom.ante` over its stable-channel manifest
# (https://download.ante.run/channels/stable/manifest.json, field `version`).
# https://docs.antigma.ai
# SUPPLY-CHAIN (finding 7, resolved): the previous `curl … install.sh | bash`
# piped the vendor installer into a root shell. Ante's pinned release manifest
# already publishes a per-artifact sha256, so we drop the pipe entirely: fetch
# the pinned manifest, read the tarball URL + sha256 for this arch, download the
# tarball, `sha256sum -c` it (fail-closed on mismatch), then extract the `ante`
# binary. Nothing is executed before it is verified. The manifest keys linux
# builds as linux-x86_64 / linux-arm64.
# renovate: datasource=custom.ante depName=ante versioning=loose
ARG ANTE_VERSION=v0.3.5
RUN ARCH=$(dpkg --print-architecture) \
    && case "$ARCH" in \
         amd64) ANTE_PLAT=linux-x86_64 ;; \
         arm64) ANTE_PLAT=linux-arm64 ;; \
         *) echo "FATAL: no ante build for arch $ARCH" >&2; exit 1 ;; \
       esac \
    && curl -fsSL "https://download.ante.run/releases/${ANTE_VERSION}/manifest.json" -o /tmp/ante-manifest.json \
    && ANTE_URL=$(jq -er ".binaries.\"${ANTE_PLAT}\".url" /tmp/ante-manifest.json) \
    && ANTE_SHA=$(jq -er ".binaries.\"${ANTE_PLAT}\".sha256" /tmp/ante-manifest.json) \
    && curl -fsSL "$ANTE_URL" -o /tmp/ante.tar.gz \
    && echo "${ANTE_SHA}  /tmp/ante.tar.gz" | sha256sum -c - \
    && mkdir -p /opt/ante /tmp/ante-extract \
    && tar -xzf /tmp/ante.tar.gz -C /tmp/ante-extract \
    && ANTE_BIN=$(find /tmp/ante-extract -type f -name ante | head -n1) \
    && test -n "$ANTE_BIN" \
    && install -m 0755 "$ANTE_BIN" /opt/ante/ante \
    && test -x /opt/ante/ante \
    && rm -rf /tmp/ante.tar.gz /tmp/ante-extract /tmp/ante-manifest.json \
    && ln -sfn /home/dev/.ante/bin/ante /usr/local/bin/ante

# LibreFang CLI — open-source agent OS (https://librefang.ai); surfaces in
# the dashboard/orchestrator as the `librefang` assistant. Same persistence
# pattern as Ante above: the real binary lives at /opt/librefang/librefang
# and /usr/local/bin/librefang is a *symlink* to the PVC-backed path
# /home/dev/.librefang/bin/librefang, which start.sh seeds from /opt on
# boot. ~/.librefang also holds LibreFang's own config/agents/sessions, so
# the one PVC symlink persists data + binary together.
#
# Pull the release tarball straight from GitHub Releases instead of piping
# librefang.ai/install.sh: that host 403s GitHub Actions runner IPs, which
# broke the CI image build (and cascaded into the Trivy SARIF upload). The
# GitHub release CDN is reachable from CI — same as ttyd below. Prefer the
# static musl build, fall back to glibc. The installer pulls this exact
# tarball (librefang/librefang releases); we just skip its WAF-gated front
# door. Bump LIBREFANG_VERSION (a release tag) + rebuild to update.
# SUPPLY-CHAIN (finding 7, resolved): the release now ships a per-asset
# `<tarball>.sha256` sidecar (and a cosign-signed SHA256SUMS) for every arch, so
# we fetch the sidecar alongside the tarball and `sha256sum -c` before unpacking
# — fail-closed on mismatch. We try the static musl build first (matching the old
# behaviour) and fall back to glibc, verifying whichever one we actually pulled
# against its own sidecar.
# renovate: datasource=github-releases depName=librefang/librefang
ARG LIBREFANG_VERSION=v2026.10.16
RUN ARCH=$(dpkg --print-architecture) \
    && case "$ARCH" in \
         amd64) LF_ARCH=x86_64 ;; \
         arm64) LF_ARCH=aarch64 ;; \
         *) LF_ARCH="$ARCH" ;; \
       esac \
    && BASE="https://github.com/librefang/librefang/releases/download/${LIBREFANG_VERSION}" \
    && mkdir -p /opt/librefang \
    && LF_OK= \
    && for FLAVOR in musl gnu; do \
         ASSET="librefang-${LF_ARCH}-unknown-linux-${FLAVOR}.tar.gz"; \
         if curl -fL --retry 5 --retry-delay 5 --retry-connrefused "${BASE}/${ASSET}" -o /tmp/librefang.tar.gz \
            && curl -fL --retry 5 --retry-delay 5 --retry-connrefused "${BASE}/${ASSET}.sha256" -o /tmp/librefang.sha256; then \
              if echo "$(awk '{print $1}' /tmp/librefang.sha256)  /tmp/librefang.tar.gz" | sha256sum -c -; then \
                LF_OK=1; break; \
              fi; \
         fi; \
       done \
    && [ -n "$LF_OK" ] \
    && tar -xzf /tmp/librefang.tar.gz -C /opt/librefang \
    && rm -f /tmp/librefang.tar.gz /tmp/librefang.sha256 \
    && chmod +x /opt/librefang/librefang* \
    && test -x /opt/librefang/librefang \
    && ln -sfn /home/dev/.librefang/bin/librefang /usr/local/bin/librefang

# Install Docker CLI and Docker Compose
RUN curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /usr/share/keyrings/docker-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/docker-archive-keyring.gpg] https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable" | tee /etc/apt/sources.list.d/docker.list > /dev/null \
    && apt-get update \
    && apt-get install -y docker-ce-cli docker-compose-plugin \
    && rm -rf /var/lib/apt/lists/*

# Install standalone docker-compose for compatibility.
# Pinned for reproducible builds — Renovate bumps COMPOSE_VERSION weekly
# (github-releases datasource: docker/compose). To bump manually: edit + rebuild.
# renovate: datasource=github-releases depName=docker/compose
ARG COMPOSE_VERSION=v5.7.1
# Checksum-verified against the vendor-published .sha256 before it is made
# executable (supply-chain hardening, July 2026 review, finding 7).
RUN ARCH=$(dpkg --print-architecture) \
    && if [ "$ARCH" = "amd64" ]; then COMPOSE_ARCH="x86_64"; elif [ "$ARCH" = "arm64" ]; then COMPOSE_ARCH="aarch64"; else COMPOSE_ARCH="$ARCH"; fi \
    && curl -fSL "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-${COMPOSE_ARCH}" -o /usr/local/bin/docker-compose \
    && curl -fsSL "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-${COMPOSE_ARCH}.sha256" -o /tmp/compose.sha256 \
    && echo "$(cut -d' ' -f1 /tmp/compose.sha256)  /usr/local/bin/docker-compose" | sha256sum -c - \
    && rm -f /tmp/compose.sha256 \
    && chmod +x /usr/local/bin/docker-compose

# Install kubectl — pinned version + checksum-verified (supply-chain hardening,
# July 2026 review, finding 7). Replaces the previous floating `stable.txt`
# fetch, which pulled whatever the mutable "stable" pointer happened to name at
# build time. The published per-arch kubectl.sha256 is fetched from the same
# release path and verified before install, so a corrupted/tampered binary fails
# the build (`sha256sum -c` exits non-zero). Bump KUBECTL_VERSION to update.
# renovate: datasource=github-releases depName=kubernetes/kubernetes
ARG KUBECTL_VERSION=v1.37.2
RUN ARCH=$(dpkg --print-architecture) \
  && curl -fsSLO "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${ARCH}/kubectl" \
  && curl -fsSL "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${ARCH}/kubectl.sha256" -o kubectl.sha256 \
  && echo "$(cat kubectl.sha256)  kubectl" | sha256sum -c - \
  && chmod +x kubectl \
  && mv kubectl /usr/local/bin/ \
  && rm -f kubectl.sha256

# code-server (VS Code in the browser, MIT-licensed)
# https://github.com/coder/code-server
# Pinned for reproducible builds. Bumped 4.125.0 -> 4.128.0 to ship patched
# vendored deps Trivy flagged: undici 7.24.4 -> 7.28.0 (HIGH) + tar 7.5.13 ->
# 7.5.16 (MEDIUM) + ws. Note: the deps bundled under lib/vscode/ (undici, ws,
# tar) track the upstream VS Code build code-server vendors and only move when
# code-server rebases onto a newer VS Code — so bumping code-server is the lever.
# SUPPLY-CHAIN (finding 7, resolved): the release ships no SHA256SUMS/.sha256
# asset, but GitHub's release API exposes a per-asset sha256 `digest` for each
# .deb. We pin that digest per arch below and `sha256sum -c` the download before
# apt installs it, so a tampered/MITM'd .deb fails the build. Because the digests
# are arch-specific, both must be bumped together with CODE_SERVER_VERSION — read
# the new values from
#   curl -fsSL https://api.github.com/repos/coder/code-server/releases/tags/v<VER> \
#     | jq -r '.assets[] | select(.name|endswith(".deb")) | "\(.name) \(.digest)"'
# Renovate bumps the version, and its postUpgradeTask
# (scripts/renovate/code-server-sha.mjs) re-pins both digests from the same API.
# renovate: datasource=github-releases depName=coder/code-server
ARG CODE_SERVER_VERSION=4.145.2
ARG CODE_SERVER_SHA256_AMD64=7eddbdeaab34380bde3ac3bbadce58fe2f5722c4877f331ea593ae797c2517e1
ARG CODE_SERVER_SHA256_ARM64=0fa9af7f602536b1e320a17d32bb1a85e4a924fdc09283898f1bea73d2a5c1e7
RUN ARCH=$(dpkg --print-architecture) \
  && case "$ARCH" in \
       amd64) CS_SHA256="$CODE_SERVER_SHA256_AMD64" ;; \
       arm64) CS_SHA256="$CODE_SERVER_SHA256_ARM64" ;; \
       *) echo "FATAL: no pinned code-server sha256 for arch $ARCH" >&2; exit 1 ;; \
     esac \
  && curl -fsSL "https://github.com/coder/code-server/releases/download/v${CODE_SERVER_VERSION}/code-server_${CODE_SERVER_VERSION}_${ARCH}.deb" -o /tmp/cs.deb \
  && echo "${CS_SHA256}  /tmp/cs.deb" | sha256sum -c - \
  && apt-get update && apt-get install -y /tmp/cs.deb && rm /tmp/cs.deb

# T3 Code (web UI and control plane for AI coding agents, MIT-licensed)
# https://github.com/pingdotgg/t3code
# Self-contained executable + bundled web client distributed per arch on GitHub
# Releases. Each tarball contains `t3` plus sibling `client/`, `lib/`,
# `node_modules/`, and `resource-monitor/` directories, so we unpack into /opt/t3
# and expose /usr/local/bin/t3 as a symlink. Both per-arch SHA-256 digests are
# pinned from GitHub's release API (`assets[].digest`) and re-pinned by
# Renovate's postUpgradeTask (scripts/renovate/t3-sha.mjs).
# renovate: datasource=github-releases depName=pingdotgg/t3code
ARG T3_VERSION=0.1.14
ARG T3_SHA256_AMD64=fa7dac81fc43fe23a0fca9aff1dfbbd3aee1c34de8081a5c3055246153ced0d2
ARG T3_SHA256_ARM64=33044030a98677fd09fc47eb2ad01eea166c53416be25fe46269c97fe27c82af
RUN ARCH=$(dpkg --print-architecture) \
  && case "$ARCH" in \
       amd64) T3_ARCH=x64; T3_SHA256="$T3_SHA256_AMD64" ;; \
       arm64) T3_ARCH=arm64; T3_SHA256="$T3_SHA256_ARM64" ;; \
       *) echo "FATAL: no pinned t3 sha256 for arch $ARCH" >&2; exit 1 ;; \
     esac \
  && curl -fsSL "https://github.com/pingdotgg/t3code/releases/download/v${T3_VERSION}/t3-${T3_VERSION}-linux-${T3_ARCH}.tar.gz" -o /tmp/t3.tar.gz \
  && echo "${T3_SHA256}  /tmp/t3.tar.gz" | sha256sum -c - \
  && mkdir -p /opt/t3 \
  && tar -xzf /tmp/t3.tar.gz -C /opt/t3 --strip-components=1 \
  && rm /tmp/t3.tar.gz \
  && ln -s /opt/t3/t3 /usr/local/bin/t3 \
  && test "$(t3 --version)" = "t3 v${T3_VERSION}"

# Install browser with noVNC for web access.
# `file` lets the post-download tarball check below work.
# fluxbox is the X11 window manager driving the VNC viewer (without it the
# remote desktop is just a black Xvfb canvas). The libgtk-3 / libdbus-glib /
# libxt / libwayland packages are runtime deps for modern Firefox — without
# them `firefox --version` fails with "libgtk-3.so.0: cannot open shared
# object file". This used to be supplied by the layered v1.x.x-browser-stealth
# image (browser-dockerfile/Dockerfile); folding it into the base avoids the
# two-image pattern.
RUN apt-get update && apt-get install -y \
    xvfb x11vnc novnc websockify wget file \
    fluxbox xterm xz-utils \
    x11-xserver-utils \
    libgtk-3-0 libdbus-glib-1-2 libxt6 libwayland-client0 \
    && rm -rf /var/lib/apt/lists/*

# Firefox pinned to an explicit release (the `firefox-latest` redirect floats).
# Renovate has no built-in Mozilla datasource, so renovate.json defines
# `custom.firefox` over https://product-details.mozilla.org/1.0/firefox_versions.json
# (LATEST_FIREFOX_VERSION).
# renovate: datasource=custom.firefox depName=firefox versioning=loose
ARG FIREFOX_VERSION=152.0.6
RUN wget -O /tmp/firefox.tar.xz "https://download-installer.cdn.mozilla.net/pub/firefox/releases/${FIREFOX_VERSION}/linux-x86_64/en-US/firefox-${FIREFOX_VERSION}.tar.xz" \
    && file /tmp/firefox.tar.xz \
    && tar -xf /tmp/firefox.tar.xz -C /opt/ \
    && ln -s /opt/firefox/firefox /usr/local/bin/firefox \
    && rm /tmp/firefox.tar.xz

# Create a simple script to start the browser service.
# Uses buildkit heredoc syntax (`RUN <<OUTER`) so the inner shell heredoc
# isn't mistaken for new Dockerfile instructions during parse.
RUN <<OUTER
mkdir -p /opt/browser
cat > /opt/browser/start-browser.sh <<'SCRIPT'
#!/bin/bash
# Start Xvfb
Xvfb :99 -screen 0 1280x720x24 &
export DISPLAY=:99
sleep 2

# Start x11vnc (no password for simplicity within the pod)
x11vnc -display :99 -nopw -listen localhost -xkb -ncache 10 -forever &
sleep 2

# Start Firefox
firefox &

# Start websockify to serve noVNC
websockify --web=/usr/share/novnc/ 6080 localhost:5900
SCRIPT
chmod +x /opt/browser/start-browser.sh
OUTER

# ── core: lean target (#1038) ───────────────────────────────────────────────
# Dashboard + terminal + Claude Code. No other agent CLIs, SDKs, code-server,
# T3 or browser desktop.
# KC_IMAGE_PROFILE is informational (docs, `env` in a terminal); start.sh and
# the dashboard decide what to run from which binaries are present, not
# from this label.
FROM core-base AS core
ENV KC_IMAGE_PROFILE=core
COPY --from=app-src /opt/dashboard-dist /opt/dashboard-dist
COPY --from=app-src /opt/browser-src /opt/browser-src
USER dev
WORKDIR /home/dev

# ── runtime: the full workspace image ─────────────────────────────────────
FROM full-base AS runtime
ENV KC_IMAGE_PROFILE=full
COPY --from=app-src /opt/dashboard-dist /opt/dashboard-dist
COPY --from=app-src /opt/browser-src /opt/browser-src
USER dev
WORKDIR /home/dev

# Note: docker builds use the mounted 'docker-build' wrapper that spawns a Kaniko Job.

# `full` is the name #1038 gives this target; `runtime` stays for existing
# `--target runtime` callers. Last stage = the default build target.
FROM runtime AS full
