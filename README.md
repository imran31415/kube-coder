
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Helm](https://img.shields.io/badge/Helm-3.0%2B-blue?logo=helm)](https://helm.sh)
[![Kubernetes](https://img.shields.io/badge/Kubernetes-1.19%2B-326CE5?logo=kubernetes&logoColor=white)](https://kubernetes.io)
[![CI](https://github.com/imran31415/kube-coder/actions/workflows/ci.yml/badge.svg)](https://github.com/imran31415/kube-coder/actions/workflows/ci.yml)
[![Test Coverage](https://img.shields.io/badge/coverage-60%25-yellow)](https://github.com/imran31415/kube-coder)
[![Benchmark: 79.4%](https://img.shields.io/badge/aider--polyglot-79.4%25%20(claude)-brightgreen)](https://github.com/imran31415/kubecoder-bench)

---

<img width="100%" alt="kube-coder Builds — two agents running, each with live output in the list, and the selected one's Claude Code session open beside it" src="docs/screenshots/readme/hero-builds.png" />

<h1>kube-coder</h1>

**One Helm chart turns a Kubernetes cluster into a fleet of AI-native cloud dev workspaces.**

[KubeCoder.com](https://kubecoder.com/) · [Docs & public demo](https://demo-public.dev.scalebase.io/docs) · [Benchmark](https://github.com/imran31415/kubecoder-bench) · [r/kubecoder](https://www.reddit.com/r/kubecoder/)

---

## Quick start

### Try it in Docker (no Kubernetes)

```bash
git clone https://github.com/imran31415/kube-coder && cd kube-coder
docker compose up        # then open http://127.0.0.1:6080
```

That's the whole setup: no minikube, Helm, kubectl, registry or login. You get the dashboard, Chat, Builds, the tmux/ttyd terminal and the MCP servers, with `/home/dev` on a Docker volume that survives restarts. Add an `ANTHROPIC_API_KEY` (or other provider key) to a `.env` file, or sign in from **Settings**, to run agents. The workspace boots in about 10 seconds; the very first `up` also builds the image, which takes several minutes once. It is reachable on `127.0.0.1` only and has no login — see [docs/try-in-docker.md](docs/try-in-docker.md).

### Run it for real

kube-coder runs two ways on Kubernetes — pick the one that fits:

| | **Local (minikube)** | **Cloud / multi-tenant** |
|---|---|---|
| Best for | dev against the real chart, offline | real deployments, teams |
| Needs | Docker + minikube | a cluster, registry, DNS, GitHub OAuth |
| Auth | http basic (`admin`/`admin`) | GitHub OAuth2 (or basic) |
| TLS | none (plain HTTP, localhost) | cert-manager + Let's Encrypt |
| Guide | [Option A](#option-a--local-minikube) + [docs/local-development.md](docs/local-development.md) | [Option B](#option-b--cloud--multi-tenant) + [docs/NEW_USER_PROVISIONING.md](docs/NEW_USER_PROVISIONING.md) |

> **📖 Follow-along walkthroughs:**
> - [Getting started on a MacBook with minikube](docs/getting-started-minikube-macos.md) — clean laptop → local dashboard
> - [Apple silicon without Docker Desktop](docs/getting-started-apple-container-macos.md) — experimental `make local LOCAL_DRIVER=apple` on Apple's `container` (macOS 26)
> - [Deploying on Kubernetes (multi-tenant, OAuth + TLS)](docs/deploy-on-kubernetes.md) — cluster → per-user workspace

### Option A — Local (minikube)

Run the whole stack on a local single-node cluster — no cloud account, registry, DNS, or TLS.

**Prerequisites:** Docker, minikube, kubectl, helm (`brew install minikube kubectl helm` on macOS).

```bash
make local          # start minikube, build the image, deploy, and print access info
```

**Then reach the dashboard:**

```bash
echo '127.0.0.1  kube-coder.local' | sudo tee -a /etc/hosts   # one time
make local-forward                                            # keep running in a terminal
# open http://kube-coder.local:8080/   →   basic auth: admin / admin
```

`make local` wraps steps that each run on their own (`local-up`, `local-build`, `local-secret`, `local-deploy`, `local-info`, `local-down`). Everything targets the minikube context explicitly, so it never touches a remote cluster. Full guide: [docs/local-development.md](docs/local-development.md).

### Option B — Cloud / multi-tenant

**Prerequisites:** Kubernetes 1.19+, Helm 3.0+, an nginx-ingress controller, **wildcard DNS** (`*.<your-domain>` → the ingress IP), a GitHub OAuth App for the controller console, a private GitHub repo as the GitOps config store, and a `regcred` image-pull secret.

```bash
DOMAIN=<your-domain> make doctor  # preflight: check ALL of the above at once (read-only)
make deploy-base                  # base infra: nginx-ingress, oauth2-proxy, cert-manager
make ship-controller-config       # the admin console (workspace-controller)
```

Run `make doctor` **first**. It's a read-only preflight that verifies every prerequisite above — kubectl/helm versions, the ingress controller and its external IP, cert-manager plus a ClusterIssuer, that `*.<your-domain>` actually resolves **to your ingress IP** (the failure that otherwise only surfaces as a dead workspace later), the `regcred` secret, and GitOps-repo reachability — reporting all failures at once with a fix for each. Pass `DOMAIN=<your-domain>` to include the wildcard-DNS check (skipped otherwise).

Next: finish the one-time console setup and onboard your first user — see [Running a fleet](#running-a-fleet).

---

## The idea

Give every developer — or every AI agent — a real computer in the cloud, and make spinning one up a two-minute, self-service action.

Each **kube-coder workspace** is an isolated pod with a persistent home directory and everything a developer needs, reachable from any browser behind your own GitHub login:

- **VS Code** in the browser (`code-server`)
- a **persistent tmux terminal** that keeps running when you close the tab
- an **in-pod Chrome** you can watch over VNC (for previewing web apps, or letting an agent drive a browser)
- a **dashboard** that ties it together — plus **Chat** that operates the pod *for* you, with an **AI CTO** mode that keeps track of your projects
- **pluggable coding agents** — Claude Code, Codex, Antigravity (Gemini), Ante, OpenCode — that you can spawn, message, and fan out in parallel

Because it's just Kubernetes underneath, a single chart deploys as many of these as your cluster can hold — each with its own namespace, ingress, TLS certificate, persistent volume, and OAuth allowlist. Onboarding a new teammate is a form in the admin console; their workspace resolves and issues its own TLS on first request.

> **The short version:** it's a self-hosted, multi-tenant, AI-first replacement for "here's a laptop, spend two days setting it up." The environment survives restarts, an in-flight agent keeps working after you disconnect, and you can drive the whole thing from your phone.

### Your laptop is a thin client

The agent doesn't run on your machine. It runs on a pod in a cluster **you** operate — so the repo, the `.env`, the build cache and the model API calls all stay inside your perimeter. Close the lid mid-build and it keeps going.

![How a kube-coder session actually runs](docs/diagrams/sequence.png)

---

## Proven on real tasks

kube-coder isn't a demo — the agents inside it solve real problems, and there's a public benchmark to show it.

[**kubecoder-bench**](https://github.com/imran31415/kubecoder-bench) runs coding agents against the [Aider polyglot](https://github.com/Aider-AI/polyglot-benchmark) (Exercism) suite, **scored against hidden tests** — a pass means the agent genuinely solved the task, not that it memorized the answer. Every task runs in its own isolated kube-coder workspace, fanned out across parallel workers.

| Backend | Python split (34 tasks) | Notes |
|---|---|---|
| **Oracle** (reference solutions) | **34 / 34** | validates the harness end-to-end |
| **Claude Code** | **27 / 34 — 79.4%** | single attempt, **no retries**; **~5.3× faster** via parallel workspaces |
| **Ante** (DeepSeek/OpenRouter) | runnable ✓ | agent-agnostic — swap one flag |

The 79.4% is a *conservative floor*: public leaderboards allow multiple attempts, this run allows one. The point isn't a headline number — it's that **the same infrastructure this repo ships parallelizes real agent work across isolated environments and validates it honestly.**

```bash
git clone https://github.com/imran31415/kubecoder-bench && cd kubecoder-bench
./setup.sh
python3 harness/bench.py --lang python --backend claude --workers 6
```

---

## See it

A workspace home you drive from one composer, every agent in one queue, and a chat that operates the pod for you:

<img width="100%" alt="Desktop home — ask-anything composer with the Mission Control strip and a dock of shortcuts" src="docs/screenshots/readme/desktop-home.png" />
<p align="center"><sub><b>Home</b> — ask anything or start a build in one line; the Mission Control strip keeps running, waiting and finished agents one glance away, and a permission prompt can be answered right there</sub></p>

<img width="100%" alt="Mission Control — every agent across builds, chats and sub-agents in one board" src="docs/screenshots/readme/mission-control.png" />
<p align="center"><sub><b>Mission Control</b> — every agent across builds, chats and sub-agents in one queue: waiting on you, running, needs review, done — with test and PR evidence on finished cards</sub></p>

<img width="100%" alt="kube-coder Chat — the agent started a dev server and is showing the live app inline, with the project brief beside it" src="docs/screenshots/readme/chat-app-preview.png" />
<p align="center"><sub><b>Live app in the chat</b> — the agent starts a dev server and shows the running app right in the conversation</sub></p>

<img width="100%" alt="Chat in CTO mode, with the project brief open beside it" src="docs/screenshots/readme/chat-cto-brief.png" />
<p align="center"><sub><b>One chat surface</b> — Workspace, CTO and Board chats in one list grouped by project, a Mode picker beside Agent and Folder, and the project brief (north star, decisions, live tasks) as a pane of any chat filed into a project</sub></p>

### More surfaces

<table>
  <tr>
    <td width="50%" valign="top">
      <img width="100%" alt="Fullstack Python app in split-pane with terminal" src="https://github.com/user-attachments/assets/c48d004e-a97b-4107-8035-dcf36c1d9186" />
      <br/><sub><b>Fullstack Python</b> — split-pane editor with live terminal</sub>
    </td>
    <td width="50%" valign="top">
      <img width="100%" alt="Fullstack Go app in split-pane with Claude" src="https://github.com/user-attachments/assets/9901202e-a11b-4013-ab94-32745d2bc8f5" />
      <br/><sub><b>Fullstack Go</b> — split-pane editor with Claude Code</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img width="100%" alt="LibreFang agent running alongside its UI dashboard" src="https://github.com/user-attachments/assets/8b30e4ab-aeeb-486b-87c3-16c912c966cf" />
      <br/><sub><b>Agent + app side by side</b> — an agent working next to its live UI</sub>
    </td>
    <td width="50%" valign="top">
      <img width="100%" alt="Builds — every session with live output inline, and the selected Build's Claude Code session" src="docs/screenshots/readme/builds.png" />
      <br/><sub><b>Builds</b> — every agent session with live output inline; open one for its terminal, preview, changes and follow-ups</sub>
    </td>
  </tr>
</table>

▶️ **Videos:** [new-user provisioning](#videos) · [product demo](#videos) · [marketing](#videos)

---

## Appearance & design

The dashboard has two **skins**. New browsers and devices open in **Retro**, an original mid-90s desktop-software look: gray beveled windows on a teal desk, solid navy title bars and selections, raised gray push buttons, original pixel-art icons and system fonts. **Slate** is the flat, modern look, with a dark and a light theme. Retro has a single palette, so there is no light or dark Retro. Pick a skin in **Settings → Appearance**, or with *Toggle retro skin* in the command palette (<kbd>⌘K</kbd>). The choice is saved per browser or device.

The same screens below use the same mock workspace in the same state. Only the look changes.

<table>
  <tr>
    <th width="16%"></th>
    <th width="28%">Retro <sub>(default)</sub></th>
    <th width="28%">Slate, dark</th>
    <th width="28%">Slate, light</th>
  </tr>
  <tr>
    <td><sub><b>Home</b><br/>composer and the Mission Control strip</sub></td>
    <td><img width="100%" alt="Home in the Retro skin" src="docs/screenshots/readme/appearance/home-retro.png" /></td>
    <td><img width="100%" alt="Home in the Slate skin, dark theme" src="docs/screenshots/readme/appearance/home-slate-dark.png" /></td>
    <td><img width="100%" alt="Home in the Slate skin, light theme" src="docs/screenshots/readme/appearance/home-slate-light.png" /></td>
  </tr>
  <tr>
    <td><sub><b>Builds</b><br/>a session open beside the list</sub></td>
    <td><img width="100%" alt="Builds with a Claude Code session open, Retro skin" src="docs/screenshots/readme/appearance/builds-retro.png" /></td>
    <td><img width="100%" alt="Builds with a Claude Code session open, Slate dark" src="docs/screenshots/readme/appearance/builds-slate-dark.png" /></td>
    <td><img width="100%" alt="Builds with a Claude Code session open, Slate light" src="docs/screenshots/readme/appearance/builds-slate-light.png" /></td>
  </tr>
  <tr>
    <td><sub><b>Chat</b><br/>tool calls and a table answer</sub></td>
    <td><img width="100%" alt="Chat thread in the Retro skin" src="docs/screenshots/readme/appearance/chat-retro.png" /></td>
    <td><img width="100%" alt="Chat thread in the Slate skin, dark theme" src="docs/screenshots/readme/appearance/chat-slate-dark.png" /></td>
    <td><img width="100%" alt="Chat thread in the Slate skin, light theme" src="docs/screenshots/readme/appearance/chat-slate-light.png" /></td>
  </tr>
  <tr>
    <td><sub><b>Mission Control</b><br/>every agent in one queue</sub></td>
    <td><img width="100%" alt="Mission Control board in the Retro skin" src="docs/screenshots/readme/appearance/mission-retro.png" /></td>
    <td><img width="100%" alt="Mission Control board in the Slate skin, dark theme" src="docs/screenshots/readme/appearance/mission-slate-dark.png" /></td>
    <td><img width="100%" alt="Mission Control board in the Slate skin, light theme" src="docs/screenshots/readme/appearance/mission-slate-light.png" /></td>
  </tr>
  <tr>
    <td><sub><b>Settings → Appearance</b><br/>skin, theme and density</sub></td>
    <td><img width="100%" alt="Settings Appearance with Retro selected and the theme buttons disabled" src="docs/screenshots/readme/appearance/settings-retro.png" /></td>
    <td><img width="100%" alt="Settings Appearance with Slate and the dark theme selected" src="docs/screenshots/readme/appearance/settings-slate-dark.png" /></td>
    <td><img width="100%" alt="Settings Appearance with Slate and the light theme selected" src="docs/screenshots/readme/appearance/settings-slate-light.png" /></td>
  </tr>
  <tr>
    <td><sub><b>On a phone</b><br/>Mission Control at 390×844</sub></td>
    <td align="center"><img width="80%" alt="Mission Control on a phone in the Retro skin" src="docs/screenshots/readme/appearance/phone-mission-retro.png" /></td>
    <td align="center"><img width="80%" alt="Mission Control on a phone in the Slate skin, dark theme" src="docs/screenshots/readme/appearance/phone-mission-slate-dark.png" /></td>
    <td align="center"><img width="80%" alt="Mission Control on a phone in the Slate skin, light theme" src="docs/screenshots/readme/appearance/phone-mission-slate-light.png" /></td>
  </tr>
</table>

<sub>Desktop shots are 1440×900 and the phone row is 390×844. Regenerate them with [`charts/workspace/web/scripts/shoot-appearance.mjs`](charts/workspace/web/scripts/shoot-appearance.mjs); see [docs/screenshots/readme/README.md](docs/screenshots/readme/README.md).</sub>

### Design principles

- **Retro is the default, and a saved choice wins.** A browser or device with no saved skin starts on Retro. Anyone who picked Slate stays on it, because Slate keeps its old stored id `default` ([`store/ui.ts`](charts/workspace/web/src/store/ui.ts), [`mobile/src/skin.ts`](mobile/src/skin.ts)). Retro uses system fonts, so it loads no web font ([`index.html`](charts/workspace/web/index.html)). The first frame is already in the right skin, because a small script in `index.html` sets it before the app loads.
- **One set of tokens, two skins.** Components use semantic CSS tokens such as `--bg`, `--text` and `--accent` from [`tokens.css`](charts/workspace/web/src/styles/tokens.css). Slate dark, Slate light and Retro each set those same tokens, so all three looks share one set of components. Retro's extra chrome (bevels, title bars, tabs) is in [`retro.css`](charts/workspace/web/src/styles/retro.css), and every rule there is scoped to `:root[data-skin="retro"]`. Skin and theme are separate settings ([#1119](https://github.com/imran31415/kube-coder/issues/1119)), because the topbar, the More sheet and the command palette all treat theme as a light/dark switch. Tests keep this honest: [`tokens.test.ts`](charts/workspace/web/src/styles/tokens.test.ts) checks the block order and that Retro rules stay scoped, and [`rawColors.test.ts`](charts/workspace/web/src/styles/rawColors.test.ts) fails on any new hard-coded hex colour outside `tokens.css`.
- **Dense, with a Compact option.** The Builds list shows each session's last lines of output inline, so you can see what an agent is doing without opening it. **Settings → Appearance → Density → Compact** tightens rows and the rail, clamps long text and hides those inline previews ([`tasks.css`](charts/workspace/web/src/routes/tasks/tasks.css)). In Retro, body text stays at 14px or more even in Compact ([`retro.css`](charts/workspace/web/src/styles/retro.css)).
- **Plain words on screen.** Labels describe what happened, not the internals. The memories panel says *Given at start*, *Looked up* and *Saved*, and a test fails if words like `inject` or `recall` appear on screen ([`MemoriesUsed.test.tsx`](charts/workspace/web/src/components/MemoriesUsed.test.tsx)). A webhook that started nothing says why in a sentence ([`store/triggers.ts`](charts/workspace/web/src/store/triggers.ts)).
- **Built for phones too.** Under 720px wide the rail turns into a bottom nav ([`BottomNav.css`](charts/workspace/web/src/components/BottomNav.css)). On touch screens, buttons and inputs are at least 44px tall ([`Button.css`](charts/workspace/web/src/components/primitives/Button.css), [`Input.css`](charts/workspace/web/src/components/primitives/Input.css)). Layouts respect the phone's safe areas (notch and home bar). [`shoot-skins.mjs`](charts/workspace/web/scripts/shoot-skins.mjs) fails if any screen overflows sideways, or if any Retro phone topbar or bottom-nav control is shorter than 44px.
- **Accessibility.** Each Retro text and background pair is tested to meet WCAG AA contrast of at least 4.5:1, and borders at least 3:1 ([`contrast.test.ts`](charts/workspace/web/src/styles/contrast.test.ts)). With *reduce motion* set in the OS, the motion tokens drop to zero and a global rule stops animations ([`globals.css`](charts/workspace/web/src/styles/globals.css)). Controls show a visible `:focus-visible` outline in both skins.
- **The same skins in every app.** The [mobile app](#mobile-app-ios--android) offers Retro (the default) and Slate. Its Retro palette is copied from the dashboard's, so the two match. Its Slate is dark only, and changing skin reloads the app. The [desktop app](#desktop-app-macos-windows--linux) packages the mobile app's web build, so it has the same two skins. The palettes are kept in sync by hand: `tokens.css`, [`mobile/src/theme.ts`](mobile/src/theme.ts) and [`mobile/src/retro.ts`](mobile/src/retro.ts) each say to change them together.

**Adding or changing a skin.** On the web:

1. Add the id to `Skin` and to the `loadPrefs` check in [`store/ui.ts`](charts/workspace/web/src/store/ui.ts).
2. Add the id to the script that runs before the first frame in [`index.html`](charts/workspace/web/index.html).
3. Add a `:root[data-skin="…"]` token block after the theme blocks in [`tokens.css`](charts/workspace/web/src/styles/tokens.css).
4. Put any structural rules in a sheet scoped like [`retro.css`](charts/workspace/web/src/styles/retro.css).
5. Add it to the Skin control in [`routes/settings/index.tsx`](charts/workspace/web/src/routes/settings/index.tsx).
6. Update the light/dark switches in [`Topbar.tsx`](charts/workspace/web/src/components/Topbar.tsx), [`CommandPalette.tsx`](charts/workspace/web/src/components/CommandPalette.tsx) and [`routes/more/index.tsx`](charts/workspace/web/src/routes/more/index.tsx).
7. Extend the token, contrast and raw-colour tests.

On mobile and desktop:

1. Add the id to `Skin`, `SKINS` and `parseSkin` in [`mobile/src/skin.ts`](mobile/src/skin.ts). The picker in [`AppearanceCard.tsx`](mobile/src/components/AppearanceCard.tsx) lists `SKINS`.
2. Add a palette file like [`mobile/src/retro.ts`](mobile/src/retro.ts).
3. Apply it in `applySkin` in [`mobile/src/theme.ts`](mobile/src/theme.ts), and check the colour-scheme override in [`mobile/src/Boot.tsx`](mobile/src/Boot.tsx).

---

## Chat — talk to your workspace, and it acts

<img width="100%" alt="Chat calling get_metrics and list_tasks, then summarizing the active agents in a table" src="docs/screenshots/readme/chat-tools.png" />

**Chat** is the feature that makes a kube-coder pod feel alive — internally the *Hypervisor*, which is the name you'll see in the code and specs. You talk to the workspace in plain language and it *does the thing*:

> *"How many tasks are running and what's my CPU?"* · *"Spin up a build to run the tests."* · *"Remember that I deploy with `make ship`."* · *"Pin port 3000 to Apps."*

Under the hood it's not a screen-scraped terminal — each thread is a **structured agent session**. Your chosen CLI (Claude, Codex, Ante, …) runs headless over pipes, and a canonical event stream renders clean prose plus expandable tool cards. It's wired to three MCP servers so it can genuinely operate the pod:

- **dashboard** — read metrics/tasks/health, create & message builds, pin apps, manage memory
- **memory** — persistent facts about you and your projects
- **agent-orchestrator** — spawn and coordinate sub-agents

Destructive actions (`kill_task`, `delete_memory`) ask for confirmation right in the chat. It's fully mobile, works with whichever assistant you pick, and survives pod restarts (the Claude adapter `--resume`s its session). See [`docs/hypervisor-spec.md`](docs/hypervisor-spec.md) for the architecture.

---

## AI CTO & Feed — someone minding the whole thing

Chat operates the pod. The **AI CTO** works a level up: it holds a picture of your *projects*. It isn't a separate page — it's a **mode of Chat**. Start a new chat with **Mode: CTO** and it opens with your CTO's preamble; the mode is fixed at creation, and every chat carries a badge saying which it is.

Projects are discovered automatically — no forms. Each carries its own north star, decision log, goals and memory namespace, and the CTO answers from a live **brief** (running builds, recent activity, open threads) rather than from whatever happens to be in context. Ask it what to work on next and it argues from the actual state of the repo.

That brief is a pane of Chat, shown for **any** chat filed into a project — CTO mode or not. Beside it sit the dev container card and a "set as project default" for the agent, model and effort every chat in that project starts with.

The **Feed** (`/feed`) is the single stream of what changed and what needs you: build outcomes, decisions recorded, trigger fires, plus anything an agent judged worth surfacing. Anything in it can be handed straight to the CTO with **"Discuss with CTO"** — which opens a CTO chat filed into that item's project, with the context already said.

Both are on the phone app too. (`/cto` still resolves, as a redirect into Chat with CTO mode pre-selected.)

---

## Bring your own environment — `devcontainer.json`

If a repo already carries a `.devcontainer/devcontainer.json` — because it came from Codespaces, Coder, Ona or DevPod — kube-coder reads it. Forwarded ports land on the **Apps** page with their labels, VS Code extensions and settings reach code-server, `containerEnv`/`remoteEnv` reach the agents you dispatch, and the lifecycle commands are shown to you *verbatim* so you can run them with one click. Moving a project across stops being "rebuild your environment by hand" and becomes "point it at the repo."

It interprets the file inside the workspace pod rather than building a container, so `features`, `image`, `build` and `dockerComposeFile` **cannot** be honoured — the pod runs as UID 1000 with no privilege escalation and there is no Docker daemon. Those come back named, with the reason and a remedy, instead of being silently dropped: a workspace that *looks* configured and isn't is the worst outcome for something whose whole job is migration.

Nothing from a cloned repo ever runs on discovery. Consent is pinned to the file's hash, so if `devcontainer.json` changes between the dialog and your click the server refuses rather than running text you never read. See [`docs/devcontainer.md`](docs/devcontainer.md).

---

## Build sessions & parallel agents

A **build session** is an interactive Claude / Codex / Ante / OpenCode tmux session inside the pod. Start one from the dashboard, the phone app, or the API; it survives restarts, and its output is mirrored to a log you can tail from anywhere.

The **New build** flow is deliberately minimal — pick an assistant + working directory, get a memorable name (`funny-kitty-37`), and land straight in a live terminal. No prompt box to fill out first; type your first prompt in the REPL, like you would locally.

**Parallelism is the point.** The built-in **agent-orchestrator** MCP lets any session spawn sub-agents — across *different* harnesses — to fan work out and collect results:

```
spawn_agent("Refactor module A", assistant="ante")     → task_1
spawn_agent("Write tests for module C", assistant="claude") → task_2
wait_for_agent(task_1); wait_for_agent(task_2)         → synthesize
```

Guardrails (max spawn depth, max concurrent agents) keep a runaway loop from fork-bombing the pod.

### API

```bash
# POST /api/claude/tasks  (oauth2 headers OR Authorization: Bearer <token>)
curl -s https://<user>.dev.example.com/oauth/api/claude/tasks \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "review this PR", "assistant": "claude"}'
```

| Endpoint | Purpose |
|---|---|
| `POST /api/claude/tasks` | Create a build (prompt optional) |
| `GET  /api/claude/tasks` | List sessions |
| `GET  /api/claude/tasks/{id}` | Detail |
| `GET  /api/claude/tasks/{id}/output` | Tail the tmux pane |
| `GET  /api/claude/tasks/{id}/stream` | SSE live stream |
| `POST /api/claude/tasks/{id}/message` | Send a follow-up prompt |
| `DELETE /api/claude/tasks/{id}` | Kill the tmux session |

Full reference: [`docs/claude-task-api.md`](docs/claude-task-api.md). There's also a `/remote-task` skill to dispatch a prompt from a lighter workspace to a stronger one and stream the result back.

---

## What's in a workspace

Every workspace exposes the same set of surfaces, all behind a single GitHub OAuth login:

| Surface | What it is | Access URL |
|---|---|---|
| **Dashboard SPA** | Vite + Preact app: Desktop, Hypervisor, Build, Memory, Triggers, Apps, Skills, Files, Settings | `/` |
| **Hypervisor** | Chat that reports live state and acts on the pod | `/` → Hypervisor |
| **Terminal** | ttyd-attached tmux, reachable from any browser | `/oauth/terminal/` |
| **VS Code** | `code-server` rooted at `/home/dev` | `/oauth/vscode/?folder=/home/dev` |
| **In-pod browser** | Chrome on a virtual X display, viewed via noVNC | `/oauth/vnc-direct/vnc.html` |
| **Metrics + health** | Live CPU / Mem / Disk + service health | `/oauth/metrics`, `/oauth/health` |
| **Assistants** | Claude Code, Codex, Antigravity (Gemini 4 Neon), Ante, OpenCode (LibreFang opt-in); each user picks their default in Settings | per-session |

### The dashboard

The dashboard at `/` is a single Preact app:

- **Desktop** — your workspace home: a centered ask-anything / start-a-build composer, a Mission Control strip of recent agents, and a dock of pinned shortcuts.
- **Mission Control** — every agent across builds, chats, and sub-agents on one board: waiting on you, running, and done. It opens from **Factory**, as the page's "Workspace overview" view.
- **Build** — live + past agent sessions on the left, a detail pane on the right with **Terminal**, **Preview** (split ttyd ┃ noVNC), **Send message** (chat mirror of the tmux pane, with image paste), **Info**, and **Subagents** tabs.
- **Memory** — persistent, SQLite-backed memory with history + relations, mirrored over MCP.
- **Triggers** — webhooks + cron jobs that spawn builds on a schedule or an inbound POST.
- **Apps** — pin a running port (e.g. `:3000`) to preview your app inside the dashboard.
- **Skills** — browse and sync `SKILL.md` files across every harness in the pod.
- **Files** — read the PVC, upload files, make directories.
- **Settings** — appearance (Retro or Slate skin), GitHub identity, subscription logins, browser/VNC controls, and real-time metrics with alerts.

A persistent top bar shows live CPU/mem/disk and one-click VS Code + New-terminal buttons. **It's fully responsive** — below 720px the rail collapses to a bottom nav, the detail pane becomes a swipeable sheet, and the layout re-flows for touch.

---

## Persistent memory

Every workspace has a SQLite-backed memory store — facts about you, your projects, and your conventions — reachable three ways:

- **Dashboard → Memory** (CRUD with history + relations)
- **MCP server** auto-spawned for every agent (read + write from inside the assistant)
- **REST** at `/api/memory`

Agents read it on demand; optional pre-injection (`KC_MEMORY_PREINJECT=1`, off by default) prefixes a new build's prompt with the most relevant records. It's how the Hypervisor "remembers that I deploy with `make ship`" and how a fresh session already knows your setup. Deep dive: [`docs/persistent-memory.md`](docs/persistent-memory.md).

---

## Triggers — webhooks, crons, completion hooks

Three ways to start a build without clicking **New build**:

1. **Completion hooks** — fire a webhook when an agent finishes (status, output URL, summary).
2. **Webhooks** — accept inbound POSTs and turn the body into a build prompt via a template.
3. **Crons** — UNIX cron expressions that POST to a webhook on a schedule.

All three live under **Triggers**, and what-fired-what is tracked in the memory store.

---

## Chat over WhatsApp

Drive your workspace agent from WhatsApp. The gateway is **opt-in** and
**bring-your-own-credentials** — connect your own Twilio (or Meta) app from
**Settings → Messaging / WhatsApp**, paste the webhook URL into the provider
console, tap **Link WhatsApp**, and text the pairing code once. After that you
just chat: messages drive a Hypervisor turn and replies come back to your phone,
with keyword commands (`new chat`, `stop`, `unlink`, `workspaces`, `@ws`) and a
fail-closed signature check on every inbound. The same card is in the mobile app.

Full guide: [`docs/whatsapp-gateway.md`](docs/whatsapp-gateway.md).

---

## Pluggable AI assistants

Every session — and every orchestrator sub-agent — picks its assistant at create-time, so you can mix them freely in one workspace. Keys live in `users-private/<name>/secrets/assistant.yaml` (gitignored); the public defaults are empty, so it ships Claude-only out of the box, and users can add their own provider keys self-service from **Settings**.

Assistant, model and **reasoning effort** (`low → max`, translated to each CLI's native knob) can be set per turn, or saved as a **per-project default** so the CTO dispatches work with the right one without being told.

| Assistant | Backend | Configure with |
|---|---|---|
| **Claude Code** (default) | Anthropic API key or subscription login | `claude.apiKey`, or `make shell USER=<name>` → `claude` to log in once |
| **Codex** | OpenAI's terminal agent; ChatGPT OAuth (no API key) | `codex login` once in the pod |
| **Antigravity** | Google's `agy` CLI; defaults to the first Gemini model your account offers (Neon when available), with an effort choice | **Settings → Provider API keys**: a Gemini API key or **Sign in with Google** |
| **Ante** | Antigma's terminal agent; defaults to **DeepSeek v3.2 via OpenRouter** | `assistant.openrouter.apiKey` (CLI pre-installed) |
| **OpenCode → OpenRouter** | any OpenRouter model | `assistant.openrouter.apiKey` + `model` |
| **OpenCode → DeepSeek** | DeepSeek native API | `assistant.deepseek.apiKey` |
| **LibreFang** | open-source agent OS; reuses set provider keys. **Opt-in** — off unless enabled | `assistant.librefang.enabled: true` (then `assistant.librefang.agent`) |

### A "Claude-like" agent without an Anthropic key — Ante + DeepSeek

Pair the [**Ante**](https://ante.run/) CLI — pre-installed in every workspace — with **DeepSeek** and you get a Claude-Code-style experience: autonomous multi-step edits, shell/file tools, and the **same MCP memory + orchestrator servers** Claude uses, at a fraction of the cost. Set `OPENROUTER_API_KEY` and Ante defaults to `deepseek/deepseek-v3.2` (~$0.23 / $0.34 per 1M in/out tokens) — cheap enough to be the default background sub-agent in the orchestrator.

---

## Mobile app (iOS & Android)

<img width="100%" alt="kube-coder mobile app in the Retro skin — Home, Chat, a live Build session, and the skin picker in Settings" src="docs/screenshots/readme/mobile-app.png" />

Beyond the responsive web dashboard, kube-coder ships a native **Expo / React Native app** ([`mobile/`](mobile/)) to drive your workspace from your phone: list / create / message / kill agent sessions, tail their **color terminal output** with a control-key bar (Shift-Tab, Esc, arrows, Ctrl-C, Paste), chat with the **Hypervisor**, attach photos to a follow-up, search memory, and watch live metrics — all over the workspace's Bearer-token API. It points at **any** kube-coder host: a cloud workspace, or a local minikube one via `make mobile-forward`.

```bash
cd mobile && npm install
npm run ios          # iOS Simulator   (or: npm run android / npm run web)
```

Enter your **workspace host** + **API token** (copy both from **Settings → Mobile app**) on the first screen. Store builds use EAS — no Mac needed:

```bash
make mobile-build         # EAS cloud build (iOS .ipa + Android .aab)
make mobile-screenshots   # regenerate App Store / Play Store screenshots
```

Full walkthrough: [`mobile/README.md`](mobile/README.md).

## Desktop app (macOS, Windows & Linux)

A low-footprint **Tauri 2** client ([`desktop/`](desktop/)) that sits in the dock or tray all day: it shows what needs you, raises **native notifications** for waiting Feed items (Board reviews, Builds waiting for input, threads), badges the dock with the Needs-you count and opens `kubecoder://` links straight into a review or a Build. Its UI is the mobile app's web build with a wide sidebar layout, so phone and desktop share one client; the Rust core holds the workspace's live event stream, keeps the API token in the OS keychain and lets a sleeping workspace stay asleep. Like the phone app, it runs nothing locally.

```bash
cd desktop && npm ci && npx tauri build
```

Architecture, security model, per-OS builds and the memory measurement: [`desktop/README.md`](desktop/README.md).

---

## Running a fleet

Once [Option B](#option-b--cloud--multi-tenant) is deployed, two things make self-service onboarding work; you set them once:

- **Wildcard DNS** — point `*.<your-domain>` at your ingress IP. Every workspace lives at `<github-login>.<your-domain>`, so a new user's host resolves the moment they're created, and **cert-manager + Let's Encrypt** issues its TLS cert on first request.
- **The console's GitHub OAuth App + admin allowlist** — gates the dashboard at `controller.<your-domain>`; only allowlisted logins may administer workspaces. One-time config: [docs/PROVISIONING.md](docs/PROVISIONING.md).

#### Onboard a user — the 2-minute dashboard flow

> **Scenario.** Dana (`@dana-codes`) joins Monday morning and needs a full cloud workspace before standup.

1. **Open the console** at `https://controller.<your-domain>` → **New workspace**.
2. **Look up the user** — type `dana-codes`, hit **Look up**. The controller confirms it's a real GitHub account and shows the host: `dana-codes.<your-domain>`.
3. **Create a GitHub OAuth App** — the one manual step (GitHub has no API for it). The form shows the exact Homepage + callback URLs.
   > ⚠️ It must be an **OAuth App** (Client ID starts with `Ov…`), *not* a GitHub App (`Iv…`), which silently 404s the login.
4. **Paste & create** — drop the Client ID + Secret into the form → **Create workspace**. The controller commits Dana's config to your GitOps repo and launches a provisioner Job; the page streams the rollout: *Starting → Deploying → **Workspace ready***.
5. **Hand it off** — send Dana `https://dana-codes.<your-domain>`. She signs in with her own GitHub account (she, and only she, is on the allowlist) and lands in VS Code, a terminal, and Claude Code. Elapsed time: a couple minutes, most of it the image pull.

#### Manage a user — limits, updates, lifecycle

<img width="100%" alt="Admin console — every workspace with its state, isolation and version, plus cluster health" src="docs/screenshots/readme/console-workspaces.png" />
<p>
  <img width="62%" alt="Admin console — editing a workspace's CPU and memory limits" src="docs/screenshots/readme/console-edit-limits.png" />
  <img width="30%" alt="Admin console on a phone" src="docs/screenshots/readme/console-mobile.png" />
</p>

All per-workspace, in the same console:

- **Right-size resources** — **Edit limits** → set CPU / memory. Applying patches the live pod **and** commits the new limits to GitOps, so it's durable across redeploys. Live usage + estimated monthly cost sit right above the control.
- **Keep them current** — each workspace shows its release and an **update** action; users can also self-update from their own dashboard.
- **Pause to save spend** — **Stop** scales the pod to zero (PVC preserved); **Start** brings it back unchanged.

#### Automation / break-glass: the CLI

The same workspaces are fully operable from the Makefile — for scripting, CI, or when the console is down. Config lives in the GitOps repo; `make users-sync` checks it out locally so CLI and console share one source of truth:

```bash
make users-sync                   # pull the GitOps config store into .users/
make new-user      USER=<name>    # scaffold a workspace (prints the OAuth-App checklist)
make deploy        USER=<name>    # helm upgrade --install
make logs|shell|test USER=<name>  # operate a running workspace
make stop|start    USER=<name>    # scale to zero / back
make backup-user   USER=<name>    # archive the home volume (QUIESCE=1 for a consistent copy)
make restore-user  USER=<name> ARCHIVE=<path|s3://…>
```

Full CLI walkthrough: [docs/NEW_USER_PROVISIONING.md](docs/NEW_USER_PROVISIONING.md).

The home volume is the only state a workspace can't rebuild — project checkouts, `~/.credentials`, the memory DB. The chart stops `helm uninstall` from deleting it; a backup is what covers storage failure, node loss and a stray `kubectl delete pvc`. The archive contains live SSH keys, so where it lands matters: [docs/BACKUP_RESTORE.md](docs/BACKUP_RESTORE.md) covers the sinks, the encryption story and the restore drill.

---

## Architecture

![kube-coder workspace topology](docs/diagrams/topology.png)

A per-user PVC mounted at `/home/dev` survives pod restarts; the tmux sessions attached to it survive too, so an in-flight agent build keeps running even after you close the tab. `oauth2-proxy` injects `X-Auth-Request-User` on every `/oauth/*` route; each workspace's proxy is pinned to exactly one GitHub login.

### Isolation & security posture

Each workspace is a tenant boundary, not a folder:

- **Its own namespace** (`ws-<user>`) with a dedicated ServiceAccount, ResourceQuota and LimitRange — scoped so a workspace can read nothing outside itself.
- **NetworkPolicy both ways** — ingress only from `ingress-nginx`; egress denied to the cloud metadata endpoint and to other tenants' pods, while normal internet (GitHub, npm, registries, model providers) stays open.
- **No signing keys in the agent's container** — the GitHub App private key lives in its own sidecar, which hands the `ide` container only an hourly token.
- **Secrets by name only** — through the Kubernetes API, a workspace can read just two Secrets: its own trigger tokens, and `ws-<user>-secrets`, which [belongs to the user](docs/in-app/your-secrets.md).
- **No privileged container by default** — image builds run as one-shot Kaniko Jobs. A Docker-in-Docker sidecar is an explicit opt-in (`build.mode: buildkit`).
- **Agent-readable instruction files are scanned** for hidden-text prompt injection (zero-width and Unicode-tag characters in `CLAUDE.md`, `.cursorrules`, …) — the technique used by the 2026 TrapDoor supply-chain campaign.
- **Provisioning is opt-in and constrained** — a ValidatingAdmissionPolicy pins the shape of the privileged Job, and chart refs must be immutable.

Full policy, reporting process and hardening defaults: [`SECURITY.md`](SECURITY.md) · [`docs/SUPPLY_CHAIN.md`](docs/SUPPLY_CHAIN.md).

### Repository layout

```
charts/
├── base-infrastructure/   # ingress, oauth2-proxy, cert-manager
└── workspace/             # per-user workspace chart
    ├── server.py          # API + dashboard backend (tmux, memory, metrics, hypervisor)
    ├── hypervisor_session.py  # structured agent-session runner + per-CLI adapters
    ├── mcp_dashboard.py   # dashboard MCP server (read/act on the pod)
    └── web/               # Vite + Preact SPA (the dashboard at /)
        ├── src/routes/    # desktop, feed, hypervisor (Chat — the AI CTO is a mode of it), mission, tasks, memory, triggers, apps, files, docs, skills, walkie, settings
        ├── src/store/     # signals: tasks, ui, metrics, router
        └── scripts/shoot.mjs   # playwright screenshots
deployments/               # public sample per-user values.yaml + secrets
users-private/             # gitignored; controller bootstrap config
mobile/                    # native Expo / React Native app (iOS + Android, EAS builds)
devlaptop/Dockerfile       # the workspace image (SPA baked into /opt/dashboard-dist)
Makefile                   # all common commands (`make help`)
```

---

## Pre-installed stack

| Component | Version |
|---|---|
| Node.js | 20 LTS |
| `code-server` (VS Code) | v4.x |
| Claude Code CLI | 2.1.174 |
| Codex CLI | 0.144.3 |
| OpenCode CLI | 1.17.4 |
| Ante CLI | stable channel |
| LibreFang (opt-in) | 2026.x beta |
| ttyd | 1.7.7 |
| tmux, yarn, gh, jq, ripgrep, fzf | latest from Ubuntu |

Bump versions in `devlaptop/Dockerfile` and run `make push` to rebuild.

---

## Common commands

```bash
# Docker image
make build / make push / make clean

# Per-user lifecycle
make deploy   USER=<name>         # helm upgrade --install
make ship     USER=<name>         # build + push + roll the pod
make rollback USER=<name>         # helm rollback
make logs|shell|test USER=<name>  # operate a running workspace

# Dashboard SPA
make dashboard-web                # type-check + vite build → web/dist
make dashboard-web-test           # vitest unit tests

# Tests across the repo
make test-all-units               # SPA (vitest) + server.py (unittest)
make coverage                     # HTML coverage reports

# Cluster status
make status                       # helm + pod status
```

`make help` (or just `make`) lists everything with one-line descriptions.

---

## Testing & code quality

| Component | Coverage | Framework |
|---|---|---|
| **Frontend (Dashboard)** | 41.6% | Vitest + @testing-library |
| **Backend (Python API)** | 74% | unittest + coverage.py |
| **Overall** | 60% | statement-weighted average |

```bash
make test-all-units    # SPA + Python unit tests (run before every PR)
make coverage          # HTML reports → web/coverage/ and htmlcov/
```

All tests run automatically on GitHub Actions.

---

## Development

```bash
# Run the SPA locally against a built dist with auth bypassed
make dashboard-web
DASHBOARD_DIST_DIR=$(pwd)/charts/workspace/web/dist \
  python3 charts/workspace/web/dev_server.py
# → http://127.0.0.1:7070
```

Pull requests welcome — please run `make test-all-units` and keep coverage healthy before opening a PR. Contribution guide: [CONTRIBUTING.md](CONTRIBUTING.md).

---

## Acknowledgments

kube-coder stands on excellent open source:

- **[Kubernetes](https://kubernetes.io)** + **[Helm](https://helm.sh)** — orchestration & deployment
- **[NGINX Ingress](https://kubernetes.github.io/ingress-nginx/)** + **[oauth2-proxy](https://github.com/oauth2-proxy/oauth2-proxy)** — routing & auth
- **[VS Code / code-server](https://github.com/coder/code-server)**, **[tmux](https://github.com/tmux/tmux)**, **[ttyd](https://github.com/tsl0922/ttyd)**, **[noVNC](https://novnc.com/)** + **[Xvfb](https://www.x.org/)** — the dev surfaces
- **[Claude Code](https://code.anthropic.com/)**, **[Codex](https://github.com/openai/codex)**, **[OpenCode](https://opencode.ai/)**, **[Ante](https://ante.run/)** — the coding agents
- **[Preact](https://preactjs.com/)** + **[Vite](https://vitejs.dev/)** + **[Playwright](https://playwright.dev/)** — the dashboard & its screenshots

---

## Videos

| | |
|---|---|
| **New-user provisioning** | https://github.com/user-attachments/assets/d9e6c19c-28ab-4f5e-963a-08b1d0a7085a |
| **Marketing** | https://github.com/user-attachments/assets/1e4d1bd5-ec9c-4f4e-88ba-7c2b79593a4c |
| **Demo** | https://github.com/user-attachments/assets/f5821e5c-a834-4db2-a34d-2d405c3daef2 |








---

## Contact

Interested in a demo, an enterprise deployment, or a custom integration?
**scalebaseio@gmail.com** · [KubeCoder.com](https://kubecoder.com/) · [r/kubecoder](https://www.reddit.com/r/kubecoder/)

## License

MIT — see [LICENSE](LICENSE).
