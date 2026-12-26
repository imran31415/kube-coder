# Security policy

## Reporting a vulnerability

If you believe you've found a security vulnerability in kube-coder, please
**do not file a public GitHub issue**. Instead, email a description of the
issue to:

**security@imranresearch.dev** (or open a private security advisory at
https://github.com/imran31415/kube-coder/security/advisories/new)

We aim to acknowledge receipt within 72 hours and follow up with a fix or
disposition within two weeks for routine issues. For severe issues that
expose user data or allow tenant escape we will move faster.

Please include:

- A description of the issue and its impact (what an attacker can do).
- Reproduction steps or proof-of-concept against a fresh `make new-user` deploy.
- Affected commit / chart version.
- Any suggested mitigation.

## Scope

kube-coder ships infrastructure that provisions per-user Kubernetes
workspaces. The security boundaries we care about:

- **Authentication** — the OAuth2 / basic-auth gates on the dashboard,
  the Bearer-token auth on the Claude task API, and the public-readonly
  demo mode (`ingress.auth.type=none` + `readOnly: true`).
- **Multi-tenant isolation** — one workspace pod must not be able to
  read, modify, or impersonate another tenant's data. The shared `coder`
  namespace + per-workspace ServiceAccount model is the current trust
  boundary; per-workspace namespaces are the long-term hardening target.
- **Code execution & SSRF surfaces** — the Claude task API spawns
  shell sessions; the completion-hook posts arbitrary URLs; the file
  upload accepts binary bodies. All three are explicit attack surfaces.
- **Secret exposure** — the operator's GitHub App private key, OAuth2
  client secret, registry pull secret, and SSH authorized_keys all live
  in Kubernetes Secrets in the workspace's namespace. The pod gets them
  through the kubelet (`secretKeyRef` and Secret volumes), never through
  the Kubernetes API.
  - The workspace ServiceAccount, which the `ide` container runs as, can
    reach exactly two Secrets by name. It can `get` and `patch`
    `ws-<user>-trigger-tokens`, which holds the scheduled triggers' fire
    tokens, and it can `get`, `update`, `patch` and `delete`
    `ws-<user>-secrets`, which belongs to the user (see
    `docs/in-app/your-secrets.md`). Never put an operator credential in
    either: the agent can read both. It can also `create`
    Secrets, because Kubernetes cannot scope a create by name; a create
    cannot read, change or delete an existing Secret. It cannot read the
    GitHub App key or any other operator-provisioned Secret through the
    API, whatever name the operator gave it (`github.app.existingSecretName`
    included), and the chart refuses to render if an operator Secret is
    given either name. Treat any change that widens the Secret
    rule in `templates/serviceaccount.yaml` as a regression of #558.
  - That covers the API read path only. Creating a Job or CronJob creates
    a pod, and a pod can mount any Secret in its namespace. Gating those
    grants on the features that need them is #1115; a workspace that must
    not reach its operator Secrets at all needs them off, or admission
    control that limits which Secrets a pod may mount.
  - Workspaces from before this change kept each trigger's token in its own
    Secret, labelled `app=kube-coder-cron` or `app=kube-coder-page-watch`.
    The first boot of the new image moves every trigger onto the shared
    Secret, and the workspace can no longer delete the old ones. Once that
    boot has finished, an operator can remove them with
    `kubectl -n ws-<user> delete secret -l 'app in (kube-coder-cron,kube-coder-page-watch)'`.
  - The GitHub App private key is mounted **only** on the
    `github-app-token` sidecar, never on the `ide` container where the
    agent runs (issue #558). Everything in `ide` — including every
    process the agent spawns, which inherits its environment — sees only
    the installation token, which expires in an hour. Treat any change
    that puts a long-lived credential back into the `ide` environment as
    a regression: an agent can be induced to read its own environment by
    an injected instruction file or a package lifecycle hook.

Out of scope:

- Self-DoS via the user filling their own PVC, fork-bombing their own
  shell, or exhausting their own resource quota.
- Issues that require an attacker to already have a shell on the
  workspace pod *and* a different tenant's namespace+secret name. Per-
  workspace namespaces are the planned fix; in the meantime cross-
  tenant reads via known names are a documented limitation.

## Hardening defaults

The repo ships secure defaults; deployments that flip these on take
responsibility for the corresponding risk:

| Setting | Default | Loosening means |
|---|---|---|
| `readOnly` | `false` (writable) | Set with `auth.type=none` only — server.py refuses otherwise. |
| `ingress.auth.type` | `basic` | `none` exposes the dashboard to the internet (requires `readOnly: true`). |
| `build.mode` | `kaniko` (chart, `make new-user` scaffold and controller provisioning alike) | `buildkit` adds a privileged DinD sidecar (container-escape surface). Opt in explicitly, per workspace. |
| `rbac.kanikoBuilds` | `true` | The workspace ServiceAccount may create Jobs, i.e. pods. See *Workspace Jobs and CronJobs*. `false` drops the grant and `docker-build`. |
| `rbac.scheduledTriggers` | `true` | The workspace ServiceAccount may create CronJobs (and Jobs from them). `false` drops the grant; the dashboard then refuses schedules and page watches. |
| `networkPolicy.egress.enabled` | `true` (restricted) | `false` lets anything running in the pod reach the cloud metadata endpoint (`169.254.169.254`, which serves node bootstrap credentials) and other tenants' pod IPs. Set the denied ranges to your cluster's pod/service CIDRs rather than disabling. |
| `ALLOW_INTERNAL_HOOKS` | `false` | Setting `true` lets task completion-hooks POST to RFC1918 / metadata IPs. |
| `TRUSTED_PROXY` | `true` | Set `false` for any deploy where the ingress doesn't strip client-supplied auth headers. |

See `charts/workspace/values.yaml` for full annotations.

## Workspace Jobs and CronJobs

Each workspace's ServiceAccount (`ws-<user>`) is bound to a Role in its own
namespace (`charts/workspace/templates/serviceaccount.yaml`). Two of that
Role's grants exist for features, and each renders only while its feature is
on (#1115):

| Grant | Needed by | Value |
|---|---|---|
| `jobs`: create, get, list, watch, delete | `docker-build`: one Kaniko Job per image build | `rbac.kanikoBuilds` |
| `cronjobs`: create, get, list, watch, update, patch, delete; `jobs`: create | Scheduled triggers and page watches; a trigger's "Run now" | `rbac.scheduledTriggers` |

**Either grant lets the user create pods.** A Job or CronJob carries a full
pod template, and the Role doesn't constrain it. Anyone with a shell in the
workspace can use either grant: the user, an agent, or code a prompt injection
reached. They can start a pod in the workspace namespace with any image, any
ServiceAccount in that namespace, and any pod spec the cluster's admission
control accepts. Without admission control, that includes `privileged: true`,
`hostPath`, `hostNetwork` and `hostPID`, which means node access. The namespace
boundary still holds for the Kubernetes API, because the Role is bound in one
namespace only. It doesn't hold for the node or the network.

To keep one tenant contained on a shared cluster:

- **Turn off grants you don't use.** In `build.mode: buildkit`,
  `docker build` doesn't need `rbac.kanikoBuilds`. A workspace with no
  schedules doesn't need `rbac.scheduledTriggers`. With both off, the Role
  keeps only its Secret and pod-read rules.
- **Enforce Pod Security Admission on every workspace namespace.** This is
  the control that decides what those pods may ask for. For `kaniko` mode,
  enforce `baseline`. It refuses privileged, host-namespace, `hostPath` and
  added-capability pods. It still admits everything the chart runs, including
  Kaniko and the ssh-server sidecar, which run as root but ask for nothing
  `baseline` forbids. `restricted` is too strict for both.

  ```sh
  kubectl label namespace ws-<user> \
    pod-security.kubernetes.io/enforce=baseline \
    pod-security.kubernetes.io/warn=restricted --overwrite
  ```

  `make deploy` and the controller don't set these labels, so the operator
  has to. A `buildkit` workspace can't run under `baseline`, because its own
  pod has the privileged DinD sidecar. Give it `privileged` only together with
  a sandboxed `runtimeClassName` (Kata, see below), and use `warn`/`audit`
  labels so you can still see what gets admitted. A policy engine (Kyverno,
  Gatekeeper, ValidatingAdmissionPolicy) can go further, for example by
  pinning `image` to the Kaniko digest for Jobs.
- **Restrict egress for the whole namespace, not just the workspace pod.**
  The chart's egress policy (`networkPolicy.egress`) selects only the
  `ws-<user>` pod. Kaniko build pods, scheduled-trigger pods and any other pod
  started through these grants aren't selected. That means a Dockerfile `RUN`
  step can reach the cloud metadata endpoint (`169.254.169.254`) and other
  tenants' pods. Pod labels can't close that gap: a user who can create pods
  chooses their labels. Use a namespace-wide policy instead, either a
  NetworkPolicy with an empty `podSelector` in each `ws-*` namespace or a
  cluster-wide one keyed on the `kube-coder.dev/managed=true` namespace label.
  It should deny the same ranges as `networkPolicy.egress.deniedCIDRs`. It
  should still allow DNS, the image registries your builds pull from and push
  to, and the workspace Service inside the namespace, which scheduled-trigger
  pods call.

**Not done yet: a separate identity.** Job and CronJob creation could move off
the workspace ServiceAccount, for example to a build or scheduling broker that
accepts only fixed Kaniko and trigger templates. That would take pod creation
away from code in the workspace altogether. Until that exists, the controls
above are what keep the grants contained.

## Optional: sandboxed container runtimes (gVisor / Kata)

The table above lists defaults you can loosen. `runtimeClassName` is the
opposite — a default you can tighten, for operators who have already invested in
sandboxed nodes:

```yaml
runtimeClassName: gvisor        # or kata-containers, or any RuntimeClass name
```

A container normally shares the host's kernel, and the isolation is namespaces
and cgroups. gVisor intercepts syscalls in a user-space kernel; Kata runs the pod
in a lightweight VM. Either bounds what a compromised agent reaches. Empty (the
default) omits the field entirely and keeps today's behaviour exactly.

**Prerequisite, and what happens without it.** The cluster must *already* have
nodes running that runtime **and** a matching `RuntimeClass` object. Naming one
that does not exist makes the workspace pod **unschedulable** — it sits `Pending`
and the workspace never starts. kube-coder does not install runtimes or create
RuntimeClass objects; whether your cloud offers such node pools is a question for
your provider.

**`build.mode: buildkit` and gVisor do not mix.** That mode adds a
`privileged: true` DinD sidecar, and gVisor does not support privileged
containers, so builds fail — at build time rather than at schedule time, which
makes it awkward to diagnose. Kata is VM-backed and does not have this
limitation. The default `kaniko` mode has no DinD sidecar and is unaffected.
`runtimeClassName` is pod-level, so there is no way to sandbox the agent
container and leave the build sidecar on the default runtime.

**What this does not do.** It does not make kube-coder secure-by-default against
a hostile agent, and it does nothing for prompt injection. It also does not
separate a workspace's human from its agents: every agent in a pod shares the
same kernel boundary regardless of which runtime that pod uses.
