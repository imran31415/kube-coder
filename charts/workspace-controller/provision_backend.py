"""Bridge the signup state machine to the existing GitOps/Job implementation."""
import json
import logging
import re
import subprocess
import time
from signup_errors import SignupError
from observability_logging import event

BUILD_MODES = ('kaniko', 'buildkit')
CERTIFICATE_LOG_SECONDS = 60
_DNS_LABEL = re.compile(r'[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?')
_QUANTITY = re.compile(r'([0-9]+(?:\.[0-9]+)?)(m|k|M|G|T|Ki|Mi|Gi|Ti)?')
_SCALE = {None: 1, 'm': 1e-3, 'k': 1e3, 'M': 1e6, 'G': 1e9, 'T': 1e12,
          'Ki': 2 ** 10, 'Mi': 2 ** 20, 'Gi': 2 ** 30, 'Ti': 2 ** 40}
# Helm signup.workspace sizing: env name -> (path in the workspace values).
SIZING = (('SIGNUP_WORKSPACE_CPU_REQUEST', 'requests', 'cpu'),
          ('SIGNUP_WORKSPACE_MEMORY_REQUEST', 'requests', 'memory'),
          ('SIGNUP_WORKSPACE_CPU_LIMIT', 'limits', 'cpu'),
          ('SIGNUP_WORKSPACE_MEMORY_LIMIT', 'limits', 'memory'))


def _quantity(name, value):
    """A Kubernetes quantity as a number, for comparing requests with limits."""
    match = _QUANTITY.fullmatch(value)
    if not match:
        raise ValueError(f'{name} must be a Kubernetes quantity, e.g. 1Gi or 500m')
    return float(match[1]) * _SCALE[match[2]]


def _sizing(env):
    """The workspace's pvcSize and resources from Helm, or {} to keep the
    renderer's defaults (when the chart predates these settings)."""
    pvc = (env.get('SIGNUP_WORKSPACE_PVC_SIZE') or '').strip()
    values = {name: (env.get(name) or '').strip() for name, _, _ in SIZING}
    if not pvc and not any(values.values()):
        return {}
    for name, value in (('SIGNUP_WORKSPACE_PVC_SIZE', pvc), *values.items()):
        _quantity(name, value)
    for kind in ('cpu', 'memory'):
        request, limit = (next(n for n, part, k in SIZING if part == p and k == kind) for p in ('requests', 'limits'))
        if _quantity(request, values[request]) > _quantity(limit, values[limit]):
            raise ValueError(f'{request} may not exceed {limit}')
    resources = {'requests': {}, 'limits': {}}
    for name, part, kind in SIZING:
        resources[part][kind] = values[name]
    return {'pvcSize': pvc, 'resources': resources}


def workspace_options(env):
    """Helm `signup.workspace` for Dex-pipeline workspaces (#963). Raises
    ValueError naming the bad setting; the controller refuses to start."""
    mode = (env.get('SIGNUP_WORKSPACE_BUILD_MODE') or 'kaniko').strip()
    runtime = (env.get('SIGNUP_WORKSPACE_RUNTIME_CLASS') or '').strip()
    keeper = (env.get('SIGNUP_WORKSPACE_KEEPER_IMAGE') or '').strip()
    if mode not in BUILD_MODES:
        raise ValueError('SIGNUP_WORKSPACE_BUILD_MODE must be kaniko or buildkit')
    if runtime and not _DNS_LABEL.fullmatch(runtime):
        raise ValueError('SIGNUP_WORKSPACE_RUNTIME_CLASS must be a RuntimeClass name')
    if mode == 'buildkit' and not runtime:
        raise ValueError('SIGNUP_WORKSPACE_BUILD_MODE=buildkit needs SIGNUP_WORKSPACE_RUNTIME_CLASS')
    if any(ch.isspace() or ch in '"\\' for ch in keeper):
        raise ValueError('SIGNUP_WORKSPACE_KEEPER_IMAGE must be an image reference')
    return {'buildMode': mode, 'runtimeClassName': runtime, 'keeperImage': keeper, **_sizing(env)}


class Backend:
    def __init__(self, controller, issuer, shared_tls, workspace=None):
        """`workspace` is workspace_options(): rendered into every workspace
        this pipeline creates. None keeps the renderer's legacy output."""
        self.c, self.issuer, self.shared_tls, self.workspace = controller, issuer, shared_tls, workspace
        self._certificate_logged = {}   # certificate name -> when it was last logged as waiting

    def lookup(self, login):
        if not self.valid_slug(login):
            raise SignupError('invalid_request')
        try:
            return self.c._github_api('GET', '/users/' + login, token=self.c.GITOPS_TOKEN)
        except self.c.GithubError as exc:
            # An unknown login is the caller's typo; anything else is GitHub or
            # the token, which only the log can tell apart.
            if exc.status == 404:
                raise SignupError('github_user_not_found') from None
            event('controller', 'signup_github_failed', logging.WARNING, login=login, upstream_status=exc.status)
            raise SignupError('github_unavailable') from None

    def valid_slug(self, slug):
        return bool(self.c._GH_LOGIN_RE.fullmatch(slug))

    def resource(self, kind, name, namespace):
        # Kubernetes --ignore-not-found distinguishes absence from RBAC/network
        # failures. The legacy workspace_exists helper does not; never use it.
        proc = subprocess.run(['kubectl', 'get', kind, name, '-n', namespace,
            '--ignore-not-found', '-o', 'json'], capture_output=True, text=True, timeout=15)
        if proc.returncode:
            event('controller', 'signup_resource_failed', resource=kind, resource_name=name,
                  namespace=namespace, return_code=proc.returncode)
            raise SignupError('state_unavailable')
        return json.loads(proc.stdout) if proc.stdout.strip() else None

    def absent(self, slug):
        for ns in (self.c.ns_for_user(slug), self.c.NAMESPACE):
            # RBAC is checked before resource existence. A new tenant namespace
            # has no RoleBinding yet, so first use the namespace discovery grant.
            if self.resource('namespace', ns, self.c.NAMESPACE) is None:
                continue
            if self.resource('deployment', self.c.WORKSPACE_PREFIX + slug, ns):
                return False
        return True

    def occupied(self, slug):
        if not self.absent(slug):
            return True
        path = f'/repos/{self.c._gitops_owner_repo()}/contents/users-private/{slug}/values.yaml?ref={self.c.GITOPS_BRANCH}'
        try:
            self.c._github_api('GET', path, token=self.c.GITOPS_TOKEN)
            return True
        except self.c.GithubError as exc:
            if exc.status == 404:
                return False
            raise SignupError('state_unavailable') from None

    def deleted(self, slug):
        return (self.resource('namespace', self.c.ns_for_user(slug), self.c.NAMESPACE) is None
                and self.absent(slug))

    def publish(self, record, client_id, credentials):
        opts = {'login': record['login'], 'slug': record['slug'],
                'host': record['slug'] + '.' + self.c.WORKSPACE_DOMAIN,
                'ownerGithubId': record['owner'], 'oidcIssuer': self.issuer,
                'sharedTls': self.shared_tls, 'migrate': record.get('migrate', False)}
        if self.workspace:
            opts['workspace'] = self.workspace
            # Size from Helm (signup.workspace); absent keeps the defaults.
            opts.update({k: self.workspace[k] for k in ('pvcSize', 'resources') if k in self.workspace})
        # Each retry re-clones the branch, incorporating unrelated remote commits.
        for attempt in range(3):
            try:
                return self.c.gitops_publish(opts, client_id, credentials['client-secret'], credentials['cookie-secret'])
            except (self.c.ProvisionError, subprocess.TimeoutExpired) as exc:
                event('controller', 'signup_gitops_retry', operation_id=record['operationId'],
                      attempt=attempt + 1, exception_type=type(exc).__name__)
                if attempt == 2:
                    raise SignupError('gitops_failed') from None

    def validate_migration(self, slug):
        # Keep migration explicit and restricted to the same standard host.
        # Custom hostnames need an operator-reviewed GitOps migration instead.
        try:
            workspace = self.c.find_workspace(slug)
        except (LookupError, ValueError):
            raise SignupError('owner_conflict') from None
        expected = f'https://{slug}.{self.c.WORKSPACE_DOMAIN}'
        if (not workspace or workspace.get('url', '').rstrip('/') != expected
                or workspace.get('namespace') != self.c.ns_for_user(slug)):
            raise SignupError('owner_conflict')

    @staticmethod
    def job_name(record):
        return 'signup-' + record['operationId'] + '-' + str(record['attempt'])

    def job(self, record):
        return self.resource('job', self.job_name(record), self.c.NAMESPACE)

    def deploy(self, record):
        existing = self.job(record)
        if existing:
            if existing['metadata'].get('labels', {}).get('signup-operation') != record['operationId']:
                raise SignupError('identity_conflict')
            return
        manifest = self.c.build_job_manifest(record['slug'])
        manifest['metadata']['name'] = self.job_name(record)
        manifest['metadata']['labels']['signup-operation'] = record['operationId']
        manifest['spec']['template']['spec']['containers'][0]['env'].append(
            {'name': 'GITOPS_COMMIT', 'value': record['gitCommit']})
        # Keep Job evidence until cleanup; the worker may restart after >1 hour.
        manifest['spec'].pop('ttlSecondsAfterFinished', None)
        try:
            self.c._kubectl_apply(manifest)
        except self.c.KubectlError as exc:
            # The API's answer (an admission policy denial, a quota) is the only
            # clue to why setup never started. The manifest carries the GitOps
            # token, so the reason is redacted before it is logged.
            event('controller', 'signup_job_apply_failed', logging.WARNING,
                  operation_id=record['operationId'], reason=self.c._redact(exc.stderr or str(exc))[:500])
            raise SignupError('deploy_failed') from None

    def job_failed(self, record):
        job = self.job(record)
        return bool(job and any(c.get('type') == 'Failed' and c.get('status') == 'True'
            for c in job.get('status', {}).get('conditions', [])))

    def pending(self, record):
        """None when the workspace is ready to open, otherwise the first thing
        still missing: 'job', 'workspace', 'oauth2-proxy' or 'certificate'.
        Raises deploy_failed when the deploy Job is gone or failed, and
        state_unavailable when Kubernetes can't be asked."""
        job = self.job(record)
        if not job:
            raise SignupError('deploy_failed')
        if self.job_failed(record):
            raise SignupError('deploy_failed')
        if not job.get('status', {}).get('succeeded'):
            return 'job'
        ns = self.c.ns_for_user(record['slug'])
        for name, waiting in ((self.c.WORKSPACE_PREFIX + record['slug'], 'workspace'),
                              ('oauth2-proxy-' + record['slug'], 'oauth2-proxy')):
            deployment = self.resource('deployment', name, ns)
            if not deployment:
                return waiting
            status = deployment.get('status', {})
            desired = deployment.get('spec', {}).get('replicas', 1)
            if (desired < 1 or status.get('observedGeneration', 0) < deployment['metadata'].get('generation', 1)
                    or status.get('availableReplicas', 0) < desired
                    or status.get('updatedReplicas', 0) < desired):
                return waiting
        if not self.shared_tls and not self.certificate_ready(record['slug'], ns):
            # Without this the first visit can hit a browser "not private"
            # warning while cert-manager is still issuing the certificate.
            return 'certificate'
        return None

    def certificate_ready(self, slug, namespace):
        name = self.c.workspace_tls_secret(slug)
        certificate = self.resource('certificates.cert-manager.io', name, namespace)
        conditions = (certificate or {}).get('status', {}).get('conditions', [])
        ready = next((c for c in conditions if c.get('type') == 'Ready'), {})
        if ready.get('status') == 'True':
            return True
        # Missing or not yet Ready is normal for a minute or two; the reason
        # (e.g. a rate limit) is what explains a setup stuck on this step.
        # Once a minute per certificate: readiness is checked every few seconds.
        now = time.monotonic()
        if now - self._certificate_logged.get(name, -CERTIFICATE_LOG_SECONDS) >= CERTIFICATE_LOG_SECONDS:
            self._certificate_logged[name] = now
            event('controller', 'signup_certificate_waiting', certificate=name, namespace=namespace,
                  found=certificate is not None, reason=ready.get('reason'))
        return False
