# Dex signup and workspace authentication

Dex provisioning and public signup are opt-in. Existing workspaces keep GitHub
authentication until an administrator explicitly migrates them. Public signup
allows authentication by any GitHub user, but workspace creation is restricted
to the signup allowlist: the IDs an admin adds in the console's **Signup
access** page, plus the read-only seed in `signup.allowedGithubIds`. An empty
list permits no public creation. Automatic approval and a waitlist can open it
further; both are off by default (see "Automatic approval, the waitlist and
the block list").

## Components and boundaries

- `charts/dex`: GitHub-only Dex v2.44.0, two replicas, Kubernetes CRD storage,
  private mutually authenticated gRPC, and public HTTPS OIDC endpoints. Helm
  installs the CRDs; the running Dex service account has only namespaced access.
- Existing controller admin listener: port 8080, existing admin authentication.
- Signup listener: port 8082, a separate proxy and host. It has no admin routes.
- State namespace: owner/slug ConfigMaps, the `signup-allowlist` ConfigMap,
  immutable credential Secrets, and a Lease coordinating reconciliation across
  controller replicas. Only the controller gets access. Include this namespace
  and Dex storage in backups: the console's allowlist entries live only here.
- One confidential Dex client per GitHub numeric ID, with one exact callback.
  Each workspace proxy compares `federated_claims.user_id` against its owner ID.
  This configuration requires the GitHub-only Dex connector shipped here; do not
  add another connector with an overlapping user-ID namespace.

Numeric ownership survives GitHub username changes. The assigned workspace
hostname does not change automatically. Existing slugs remain reserved after
deletion, preventing username recycling from transferring saved configuration.
The creation allowlist controls provisioning, not revocation of existing access.

## One-time setup

These steps require infrastructure and real GitHub credentials. For a concrete
run-through with the Makefile targets, see
[Walkthrough: per-host certificates with the Makefile](#walkthrough-per-host-certificates-with-the-makefile).
Do not enable public signup before validation.

1. Choose a workspace domain and separate Dex and signup hosts. Provision DNS,
   ingress-nginx and a NetworkPolicy-enforcing CNI. Keep the existing admin host.
2. Create one GitHub **OAuth App** for Dex. Its callback is
   `https://<dex-host>/callback` when the issuer has no path prefix. Workspace
   callbacks are registered with Dex automatically, not with GitHub.
3. In the Dex namespace, create the GitHub credential Secret (`client-id`,
   `client-secret`) and signup client Secret (`client-secret`). In the controller
   namespace, create the signup proxy Secret (`client-id=kube-coder-signup`,
   matching `client-secret`, random 32-byte/base64 `cookie-secret`, and a random
   `csrf-secret` of at least 32 characters). Never commit real credentials here.
4. Issue a gRPC server certificate with a SAN matching the service DNS name used
   in `dex.grpcAddress`, and a controller client certificate with clientAuth EKU.
   Dex's gRPC Secret contains its server `tls.crt`/`tls.key` and client CA
   `ca.crt`. The controller Secret contains its client `tls.crt`/`tls.key` and
   server CA `ca.crt`. Plan certificate renewal and restart the controller after
   rotation so its gRPC channel reloads credentials.
5. Deploy `charts/dex` into a dedicated namespace using its values file. Set
   issuer, host, credential Secret names, signup host and TLS configuration.
   Both replicas share Kubernetes storage; do not use SQLite in production.
6. Build/release the updated controller image (it adds `grpcio` and `protobuf`)
   and provisioner image (it checks out the published GitOps commit),
   and pin `provision.chart.ref` to the release/commit containing the OIDC chart.
   Keep the provisioner image pinned by digest. Upgrade image and chart together.
7. Run `make controller-web` before deploying the controller chart. The web build
   copies its single-file output into `web-dist/index.html`, which Helm packages
   into the mounted ConfigMap. Signup refuses to start with a placeholder or old
   bundle. Configure the controller overlay below, initially with signup disabled:

```yaml
dex:
  enabled: true
  issuerUrl: https://auth.workspaces.example.com
  grpcAddress: dex.dex.svc.cluster.local:5557
  clientTlsSecretName: dex-controller-client
  stateNamespace: kube-coder-signup
signup:
  enabled: false
  host: signup.workspaces.example.com
  allowedGithubIds: ["123456"] # numeric IDs as strings, never usernames
  existingSecretName: workspace-signup
  sharedCertificate: true
```

Existing `provision` configuration remains required: private GitOps repository,
push token, workspace domain, pinned chart ref and provisioner image. Secrets
continue to be published into that private repository following the existing
workflow. Protect repository access and backups accordingly.

Validate a workspace through the admin console, including a non-owner login,
before setting `signup.enabled: true`.

## Walkthrough: per-host certificates with the Makefile

A worked version of the steps above for a cluster that already has
ingress-nginx, cert-manager with an HTTP-01 `ClusterIssuer`, and wildcard DNS
(`*.<domain>` → ingress) but **no wildcard certificate**. Each host gets its own
cert-manager certificate. Values live in the private GitOps checkout
(`make users-sync` → `.users/`); secrets never go into either repo.

1. **GitHub OAuth App for Dex** (a classic OAuth App, `Ov…` client id; GitHub
   has no API for these, so create it by hand). Homepage `https://<dex-host>`,
   callback `https://<dex-host>/callback`. Store it without echoing it anywhere:

   ```sh
   kubectl -n dex create secret generic dex-github \
     --from-literal=client-id=<Ov…> --from-literal=client-secret=<secret>
   ```

2. **gRPC mutual TLS:** `make dex-mtls`. This applies
   `deployments/dex-grpc-mtls.yaml`: a private CA `ClusterIssuer`
   (`kube-coder-dex-ca`) issuing `dex/dex-grpc` (server) and
   `<controller-ns>/dex-controller-client` (client). Edit the namespaces/issuer
   in that file first if yours differ from the chart defaults.

3. **Dex signup client secret** (random, generated in-cluster):

   ```sh
   kubectl -n dex create secret generic dex-signup-client \
     --from-literal=client-secret="$(openssl rand -base64 32)"
   ```

4. **Dex values** at `users-private/_dex/values.yaml` in the GitOps repo:

   ```yaml
   issuer: https://auth.<domain>
   host: auth.<domain>
   githubSecretName: dex-github
   grpcTlsSecretName: dex-grpc
   signup:
     host: signup.<domain>
     secretName: dex-signup-client
   controllerNamespace: coder
   tls:
     secretName: dex-tls
     clusterIssuer: letsencrypt-production   # per-host cert via cert-manager
   ```

   Then `make deploy-dex`. Check:
   `curl https://auth.<domain>/.well-known/openid-configuration` returns the
   issuer, and `/auth/github?...` redirects to `github.com/login/oauth/authorize`.

5. **Controller in Dex mode, signup off.** In
   `users-private/_controller/values.yaml` add the `dex:` block from step 7
   above (`grpcAddress: dex.dex.svc.cluster.local:5557`,
   `clientTlsSecretName: dex-controller-client`) and pin `provision.image` to
   the release's provisioner image **by digest**. Then
   `make ship-controller-config`. `/api/provision/config` now reports
   `"authMode": "dex"`, and console-created workspaces use Dex: the workspace
   slug is the GitHub login, there is **one workspace per GitHub ID**, and the
   slug stays reserved to that ID after deletion.

6. **Validate one workspace** from the console: owner login works, and a
   different GitHub account gets 403.

7. **Turn on the signup page.** Create the signup proxy secret, reusing the Dex
   signup client secret so the two always match:

   ```sh
   kubectl -n coder create secret generic workspace-signup \
     --from-literal=client-id=kube-coder-signup \
     --from-literal=client-secret="$(kubectl -n dex get secret dex-signup-client -o jsonpath='{.data.client-secret}' | base64 -d)" \
     --from-literal=cookie-secret="$(openssl rand -base64 32 | tr -d '\n' | tr '+/' '-_')" \
     --from-literal=csrf-secret="$(openssl rand -hex 32)"
   ```

   and set:

   ```yaml
   signup:
     enabled: true
     host: signup.<domain>
     allowedGithubIds: []          # see "Managing the signup allowlist"
     existingSecretName: workspace-signup
     tlsSecretName: workspace-signup-tls
     clusterIssuer: letsencrypt-production
   ```

   `make ship-controller-config`. With an empty list the page is live and
   anyone can sign in, but nobody can create a workspace, which is a safe way
   to preview it. From here on, add people in the console (next section); no
   further redeploy is needed.

## Managing the signup allowlist

The allowlist controls who may **create** a workspace through public signup.
Anyone with a GitHub account can sign in to the signup page; only allowed
people see a working **Create workspace** button.

### In the console (day to day)

Open the admin console and choose **Signup access** (shown when public signup
is on). It is served only on the admin listener, behind the existing admin
sign-in; the signup host has no route to it.

- **Add:** type a GitHub username and **Look up**. Check the account it found
  (avatar, name, numeric ID), add an optional note, then **Allow**. The
  console stores the numeric ID, never the username, and the person can create
  a workspace within a few seconds: no Helm upgrade, no controller restart.
  Organizations and bots are refused.
- **Remove:** **Remove** on their row, then confirm. New creation is blocked at
  once on every controller replica. An existing workspace keeps working for its
  owner; delete it from its page (or `make delete-user USER=<slug>`) if access
  must end. The slug stays reserved to that GitHub ID.
- **Copy signup link** gives you `https://signup.<domain>` to send them. They
  get `<login>.<domain>`.

The effective allowlist is the console entries **plus** the Helm seed below.
Each controller replica caches it for up to 5 seconds; creating a workspace
always reads it fresh. Entries are kept in the `signup-allowlist` ConfigMap in
the state namespace, so include that namespace in backups.

Admins can add up to `signup.allowlist.maxEntries` people (default 1000; Helm
IDs don't count):

```yaml
signup:
  allowlist:
    maxEntries: 1000
```

Whatever that says, the list stops short of Kubernetes' 1 MiB ConfigMap limit:
roughly 8,000 entries with short notes, 2,700 with full-length (200-character)
notes, fewer when notes use non-Latin scripts.

Every add and remove is logged with the admin who did it:
`signup_allowlist_added` / `signup_allowlist_removed` with `github_id`,
`login` and `actor`. `kubecoder_signup_allowlist_entries{source}` (on the
controller metrics port) reports the list size per source.

### Helm seed (break-glass)

`signup.allowedGithubIds` still works and is merged with the console entries.
Use it to bootstrap, or when the console is unreachable. These entries show in
the console as **Helm** and are read-only there.

- Entries are **numeric GitHub IDs as quoted strings**, never usernames. IDs
  survive username changes, so a recycled username cannot inherit an
  allowlisted slot. The chart fails to render on a non-numeric entry.
- Look one up with `gh api users/<login> --jq .id`.

```sh
make users-sync
# edit .users/users-private/_controller/values.yaml → signup.allowedGithubIds
cd .users && git add users-private/_controller/values.yaml \
  && git commit -m "signup: allow <login>" && git push && cd ..
make ship-controller-config
```

## Automatic approval, the waitlist and the block list

All three are off by default. With them off, signup behaves exactly as above:
the allowlist only.

```yaml
signup:
  autoApprove:
    enabled: false          # requires signup.sharedCertificate: true
    minAccountAgeDays: 30   # 0–3650; 0 turns the check off
    seats: 0                # 1–100000 when enabled
  waitlist:
    enabled: false
    maxEntries: 2000        # 1–5000
  supportUrl: ""            # empty or https://…; "Contact support" on refusals, "Ask for access" when invite-only
```

### Who gets in

The controller decides on every visit, in this order:

1. **Blocked:** can't create a workspace or join the waitlist.
2. **On the allowlist** (console or Helm): can create. Uses no seat, has no cap.
3. **Automatic approval on and already has a workspace** that isn't deleted:
   keeps access, so retry and status keep working.
4. **Both off:** allowlist only.
5. **Automatic approval on, account younger than `minAccountAgeDays`:** "too
   new", with the UTC day it opens. With `0`, GitHub isn't asked.
6. **Waitlist on, automatic approval off:** the person joins the line; an admin
   lets people in from the console.
7. **Automatic approval on:** free seats go to the first people in line, in
   order; with nobody waiting, a newcomer takes one directly. Otherwise they
   can join the waitlist (if on) or see "We're at capacity".

- **Seats:** every signup workspace that isn't deleted holds one: ready,
  setting up, failed, and workspaces an admin created in Dex mode. Deleting a
  workspace frees its seat.
- **The cap is soft:** creates in the same second or two can both pass, so the
  count can go over by the number of simultaneous creates. One after another,
  it is exact.
- **No background job:** a freed seat goes to the first person in line on
  their next visit; an open waiting page re-checks about once a minute. Each
  replica caches seat counts and lists for up to 5 seconds; creating always
  reads fresh.
- **Fail closed:** if the state namespace or GitHub can't be read, nobody new
  is let in. The page shows a short message with a way to try again.
- **Shared certificate required:** Let's Encrypt issues about 50 certificates
  per domain per week, so the chart refuses `autoApprove` without
  `signup.sharedCertificate: true` (see "Wildcard TLS").

### In the console

- The top of **Signup access** shows the rules and seats in use. They are set
  in Helm; the console only shows them.
- **Waitlist**, in queue order. **Seat held** means a free seat is theirs and
  they can create now. **Let in** adds them to the allowlist (note "From the
  waitlist") and takes them out of the line. **Remove** takes them out; they
  can rejoin at the back.
- **Block:** look the account up, then **Block**, with an optional note.
  Blocked people can't create a workspace or join the waitlist. An existing
  workspace keeps working; delete it from its page if access must end.
  **Unblock** from the Blocked list or the lookup.
- The `signup-waitlist` (up to `signup.waitlist.maxEntries`) and
  `signup-blocklist` (up to 1000) ConfigMaps sit next to `signup-allowlist` in
  the state namespace. Include them in backups.

### What people see

| State | Signup page |
|---|---|
| Can create | **Create workspace**; "It's your turn" when the seat came from the line |
| Can join | "We're at capacity", **Join the waitlist** |
| In line | "You're #N in line"; updates itself while open, and says to come back (nothing is sent when a seat frees) |
| Full, waitlist off | "We're at capacity", **Check again** |
| Too new | "You can sign up from <date>" |
| Blocked | One line, and **Contact support** when `supportUrl` is set |
| Allowlist only | "Signup is invite-only right now", **Check again**, and **Ask for access** when `supportUrl` is set |
| Setting up | Elapsed time and the usual time (median of the last 20 setups, from 3) |

### Events

| Event | Meaning |
|---|---|
| `signup_admitted` | A create passed: `github_id`, `via` (`allowlist`, `seat`, `record`, `admin`), `seats_used`, `seats_limit` |
| `signup_waitlist_added` / `signup_waitlist_removed` | Joined or left the line; `reason` is `admin`, `admitted` or `created` |
| `signup_blocklist_added` / `signup_blocklist_removed` | Block or unblock, with `actor` |
| `signup_waitlist_cleanup_failed` | WARNING. A let-in or create couldn't remove the waitlist entry. Harmless: the line skips them |
| `signup_account_age_invalid` | WARNING. GitHub returned no usable `created_at`; the person is refused until it does |
| `signup_blocked`, `account_too_new`, `signup_waitlisted`, `signup_full`, `waitlist_full` | A refused create or join, with `error_id` |
| `signup_step_failed` | WARNING. One setup step failed unexpectedly (`operation_id`, `stage`, `exception_type`); the other setups in the same pass carry on |
| `signup_job_apply_failed` | WARNING. Kubernetes refused the deploy Job; `reason` is the API's answer (an admission policy denial, say), with the GitOps token removed |

## Workspace settings for signup

```yaml
signup:
  workspace:
    buildMode: kaniko       # kaniko | buildkit (buildkit needs runtimeClassName)
    runtimeClassName: ""    # an existing RuntimeClass, e.g. kata
    keeperImage: ""         # ghcr.io/imran31415/kube-coder/keeper:<version>
    pvcSize: 20Gi           # each workspace's home volume
    resources:              # requests may not exceed limits
      requests: {cpu: 250m, memory: 1Gi}
      limits: {cpu: "2", memory: 4Gi}
provision:
  workspaceImageRepository: registry.digitalocean.com/resourceloop/coder
  clusterIssuer: letsencrypt-production   # unused with a shared certificate
```

These apply to every workspace created through the Dex pipeline: public signup
and admin creation in Dex mode. Workspaces from the GitHub-App flow render
exactly as before.

- `buildMode`: `kaniko`, the default, is the recommended mode for public
  signup. `buildkit` is accepted only with a `runtimeClassName`.
- `runtimeClassName`: sets the workspace pod's RuntimeClass. It must exist in
  the cluster.
- `keeperImage`: when set, signup workspaces sleep when idle and wake on the
  next visit. Empty leaves them always on.
- Images are pulled `IfNotPresent` (release tags are never re-pushed), so a
  restart or wake doesn't depend on the registry.
- `pvcSize` and `resources` size every signup workspace. They are what a seat
  costs (see "Capacity" below).
- `provision.workspaceImageRepository` is where workspace images come from
  (tag `devlaptop-<release>`) and the default push destination for builds
  inside a workspace; `provision.clusterIssuer` issues each workspace's own
  certificate. Both apply to every provisioned workspace, console-created ones
  included, and default to the values used before they existed.

Readiness also waits for the workspace's cert-manager Certificate unless the
certificate is shared; the controller's ClusterRole includes `get` on
`certificates.cert-manager.io` for this. A timeout's `readiness_timeout` event
names what it was waiting for in `waiting_for` (`job`, `workspace`,
`oauth2-proxy` or `certificate`), and `signup_certificate_waiting` is logged at
most once a minute while it waits.

The controller refuses to start, and Helm refuses to render, on an invalid
value, each with a message naming the setting.

## Capacity

- **Workspaces per node** is the limit that matters: about the node's
  allocatable memory divided by `signup.workspace.resources.requests.memory`
  (1Gi by default), minus what system pods use. Size `signup.autoApprove.seats`
  to what the nodes can hold, or let the cluster autoscaler add nodes.
- **Setup throughput.** One controller replica at a time (a Lease) runs the
  setup worker. Every 3 seconds it advances up to 10 setups one step each,
  oldest first, and re-checks up to 10 ready workspaces, within a 30-second
  budget. A spike of 25 signups finishes its controller steps in about 10
  passes; the deploy Jobs then run in parallel.
- **Requests.** Every controller replica serves the signup page; scale with
  `controller.replicas` (2–20) and the sign-in proxy with
  `signup.proxy.replicas` (2–50) and `signup.proxy.resources`. An open waiting
  page asks once a minute, only while it is visible.
- **GitHub API.** The account-age rule asks GitHub once per account and
  replica (cached), using the GitOps token's 5,000 requests an hour.

## Troubleshooting

- **Dex pods CrashLoopBackOff with `cannot create temp file:
  /tmp/dex.config.yaml-…: read-only file system`**: the chart predates the
  `/tmp` emptyDir (#896). Upgrade the chart and `make deploy-dex`.
- **A provisioning stage sits for ~10 minutes, then advances**: the reconcile
  Lease was not released (fixed in #897; the API server requires MicroTime
  with six fractional digits). If a stale lease is held by a controller pod
  that no longer exists, clear it:
  `kubectl -n kube-coder-signup delete lease signup-reconcile`. Inspect
  progress with `kubectl -n kube-coder-signup get cm owner-<github-id>
  -o jsonpath='{.data.record}'`.
- **Clicking Create twice** is harmless: creation is idempotent per GitHub ID
  and returns the same operation.
- **Signup access says "Couldn't reach the signup list storage"**: the
  controller cannot read or write the `signup-allowlist` ConfigMap. The logs
  show `signup_state_failed` with the Kubernetes status (403 means the
  `signup-state` Role or RoleBinding is missing). Inspect the list with
  `kubectl -n kube-coder-signup get cm signup-allowlist -o jsonpath='{.data.record}'`.
  A hand-edited, malformed record is refused (`signup_allowlist_invalid`)
  rather than overwritten; fix or delete the ConfigMap.
- **Signup access says "The list is full"**: the console list reached
  `signup.allowlist.maxEntries`. Remove people, or raise the value and run
  `make ship-controller-config`. If the logs show `signup_allowlist_too_large`
  instead, the ConfigMap is near Kubernetes' 1 MiB limit: raising
  `maxEntries` won't help; remove people or shorten notes.
- **An error in the console shows "Ref …"**: that is the `error_id`; grep the
  controller logs for it to find the matching event.
- **People wait in line although no one seems to be using a seat**: failed and
  stuck setups hold seats too. Delete the workspaces you don't need, or raise
  `signup.autoApprove.seats`.
- **A real person is told their account is too new**: lower
  `minAccountAgeDays`, or add them to the allowlist, which skips the check.
- **Setup stops at "Checking readiness" with `waiting_for: certificate`**:
  cert-manager hasn't issued the workspace's certificate. Check
  `kubectl -n ws-<slug> describe certificate`; Let's Encrypt rate limits are
  the usual cause. Use the shared wildcard certificate.
- **`make ship-controller-config` reports "rollout timed out"** right after a
  release: usually the first pull of the multi-GB devlaptop image on a node.
  Check `kubectl -n coder get pods`; it typically finishes a minute later.
- **Controller cannot reach Dex**: from a controller pod, a gRPC `GetVersion`
  with the `/dex-client` certs must succeed and a call without a client
  certificate must fail. After cert-manager renews either leaf certificate,
  restart Dex and the controller so they reload it.

## Wildcard TLS

Use `deployments/dex-wildcard-certificate.yaml` as an example, replacing the domain
and DNS-01 ClusterIssuer. Configure ingress-nginx's default SSL certificate as
`ingress-nginx/workspaces-wildcard`. Set the workspace, signup and Dex
`sharedCertificate` switches only once that certificate is ready.

Shared mode omits per-ingress `secretName` and certificate issuance annotations
(`tls.clusterIssuer` on Dex and `signup.clusterIssuer` on the controller are ignored).
The private key remains in the ingress namespace, with no tenant copies.
All hosts must be covered by the certificate; a wildcard covers only one label.
Legacy per-host certificates remain supported. DNS-provider setup, actual
issuance and renewal validation require the deployment owner's infrastructure.

## HTTP contracts

| Endpoint | Authorization and behavior |
|---|---|
| `GET /api/signup/config` | Public; enabled display state only |
| `GET /api/signup/me` | Verified proxy identity; access state, eligibility, CSRF token, own operation, typical setup time, support link |
| `POST /api/signup/waitlist` | Same origin and CSRF; empty JSON body; joins the line when the rules allow; idempotent; returns the access state |
| `POST /api/signup/workspace` | Allowed by the access rules, same origin, session-bound CSRF; empty JSON body; returns existing/new operation with 202 |
| `GET /api/signup/status` | Own persisted progress only |
| `POST /api/signup/retry` | Allowed by the access rules, and CSRF; resumes retryable work with 202 |
| `DELETE /api/provision/<slug>/identity` | Existing admin boundary; requires workspace absence |

Signup rejects caller-supplied owner, host, image, resource settings or OAuth
credentials. The trusted signup proxy overwrites identity headers and maps the
verified federated user ID to `X-Forwarded-Groups`. NetworkPolicy isolates port
8082. Keep that proxy's public route allowlist limited to the landing page and
public configuration endpoint. OAuth login and logout use `/oauth2/*`.

Admin `/api/provision/config` exposes `authMode`. Dex-mode creation accepts
`{user}` or an explicit `{user, migrate: true}` migration. Legacy creation keeps
its existing credential-based request. Migration is not a public signup action.

## Recovery, deletion and migration

Provisioning stages are persisted before proceeding to the next stage. Client
IDs, credentials and Job names are reused after lost responses. Git publishing
re-clones on conflict; the worker serializes its external effects under a Lease.
A crashed worker's lease expires after ten minutes. The UI shows progress and
safe errors rather than automatically replaying a timed-out mutation.

`make delete-user` keeps its existing destructive confirmation. After cluster
teardown, it invokes `scripts/cleanup-dex-identity.py`. Set `KC_CONTROLLER_URL`
(e.g. `https://<controller-host>/bearer`) and `KC_CONTROLLER_ADMIN_TOKEN` for
immediate controller-mediated cleanup. Without them, the worker observes
namespace absence twice, at least a minute apart, before removing a completed
managed workspace's Dex client. Kubernetes errors never count as absence.
Failed/incomplete provisions require admin investigation; they are not
automatically deleted. Client deletion alone does not revoke an already-issued
proxy cookie; teardown removes the proxy too.

### Non-browser admin API (`/bearer/api/*`, #1024)

When `controller.adminToken.enabled: true`, the controller starts a dedicated
bearer-only listener (default port `8083`) and exposes `/bearer/api/*` on
`controller.host` (rewritten to `/api/*` via `ingress-admin-api.yaml`). Browser
traffic on `/` and `/api/*` remains behind `oauth2-proxy` -> port `8080`.

- **Security boundary:** port `8083` ignores all proxy identity headers
  (`X-Forwarded-*`, `X-Auth-Request-*`, `Remote-User`), rejects
  `CONTROLLER_DEV_TOKEN`, refuses browser-only routes such as
  `/api/admin/token`, and serves only `/api/*` + health probes. Port `8080`
  remains locked by `NetworkPolicy` to `workspace-controller-oauth2` only.
- **Clients:** copy the bearer host (`https://<controller-host>/bearer`) and
  token from the console's **Mobile access** card for the mobile app,
  `scripts/cleanup-dex-identity.py`, or external waitlist automation
  (`GET /bearer/api/allowlist/lookup?login=<login>` and
  `POST /bearer/api/allowlist`).

To migrate an existing standard-host workspace, verify its owner with the
administrator and first move any shared-namespace workspace to its own
`ws-<slug>` namespace using the existing namespace migration guide. Then use
the admin Dex migration action. It creates
`secrets/zz-dex.yaml` as a final values overlay; existing resources, custom
settings and old credentials remain intact. The new cookie key forces login.
Review any custom overlay that sorts after `zz-dex.yaml` before migration.
Check owner access and non-owner 403 before retiring the old OAuth App.

Rollback: remove the Dex overlay from the private GitOps repo, redeploy the
previous configuration and verify login. Keep signup disabled during rollback.
Do not remove retained ownership records to give the same hostname to another
GitHub ID. Custom-host migrations require an operator-reviewed configuration.

## Diagnostics and tests

Backend JSON logs include request/error IDs, operation ID, stage, duration and
safe stack locations. Tokens, OAuth codes and raw upstream error bodies are not
logged. Existing controller metrics include bounded `signup_<stage>` operation
outcomes. Use the UI's support reference to find the corresponding log event.

```sh
python -m unittest discover -s charts/workspace-controller/tests -p '*_test.py'
yarn --cwd charts/workspace-controller/web build
yarn --cwd charts/workspace-controller/web test
helm lint charts/dex -f charts/dex/tests/test-values.yaml
```

The container authentication suite uses the real pinned Dex/proxy images and
local fixture identities. Its HTTP/password configuration is test-only:

```sh
docker compose -p kc-dex-test -f charts/workspace-controller/tests/integration/compose.yaml up -d
node charts/workspace/web/scripts/dex-auth-e2e.mjs
docker compose -p kc-dex-test -f charts/workspace-controller/tests/integration/compose.yaml down
```

Install the existing workspace web dependencies and Playwright Chromium first.
The test checks owner access, non-owner 403, refresh, isolation between workspace
cookies, and that denied HTTP/upgrade requests do not reach the upstream.

For the mTLS management test, run `tests/integration/generate_certs.py` with
Python (requires OpenSSL), then add `-f tests/integration/compose-grpc.yaml` to
the compose command above, using paths relative to `charts/workspace-controller`.
Run `tests/integration/dex_management.py` in an isolated environment containing
the pinned `grpcio` and `protobuf` versions from `devlaptop/requirements.txt`.
The generated two-day certificates stay in the ignored `.certs` directory.
This checks creation, replay, conflict protection, deletion and rejection of
callers without client certificates.

For the full signup browser flow, build the controller web app, start
`charts/workspace-controller/tests/integration/signup_fixture.py`, and run
`node charts/workspace/web/scripts/signup-e2e.mjs` and
`node charts/workspace/web/scripts/allowlist-e2e.mjs`. This uses the actual UI,
HTTP handler and provisioning state machine with fixture infrastructure. CI
runs both browser suites and the mTLS test.

Real GitHub login, actual Kubernetes provisioning/HA/network-policy enforcement,
and production DNS/TLS issuance and renewal are separate release checks. They
remain deferred until the required accounts and infrastructure are available.
