"""CronManager: scheduled trigger manager, moved out of server.py."""
from observability_logging import legacy_log
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time

import trigger_token_secret
from task_manager import ClaudeTaskManager


#: What server.py hands over in bind().
_FROM_SERVER = ('PageWatchManager', 'TriggerBoardRuns', 'TriggerRunsManager',
                'WebhookManager', '_push_triggers_to_keeper')

PageWatchManager = TriggerBoardRuns = TriggerRunsManager = None
WebhookManager = _push_triggers_to_keeper = None


def bind(module):
    """Copy the `_FROM_SERVER` names from server.py's module object."""
    g = globals()
    for name in _FROM_SERVER:
        g[name] = getattr(module, name)


class CronManager:
    """Scheduled triggers backed by Kubernetes CronJob objects.

    Each cron has TWO pieces of state:
      * Local config JSON at /home/dev/.claude-triggers/crons/<id>.json
        (prompt_template, payload, response_url, fire_token, …)
      * A Kubernetes CronJob named cron-<user>-<id>, plus the bearer it uses
        to call back, stored under the key cron-<user>-<id> in the workspace's
        one shared token Secret (trigger_token_secret.py explains why it is
        shared rather than one Secret per trigger).

    Why CronJob rather than an in-pod scheduler thread:
      * Native suspend/resume via `spec.suspend`
      * Native run-history via successful/failedJobsHistoryLimit
      * `kubectl get cronjobs -n coder` lists everything
      * Schedule fires even if the IDE pod is briefly down (the CronJob's
        curl will retry per the Job's backoffLimit)

    The CronJob's container is just curlimages/curl POSTing to the workspace
    service. The IDE pod is the actual executor; the CronJob is the timer.
    """

    CRONS_DIR = '/home/dev/.claude-triggers/crons'
    NAMESPACE_FILE = '/var/run/secrets/kubernetes.io/serviceaccount/namespace'
    _ID_RE = re.compile(r'^[a-z0-9-]{1,40}$')  # tighter than webhooks because used in k8s names
    # Cron schedule: 5 space-separated fields restricted to characters that
    # appear in real cron expressions (digits, *, /, -, ,). Restricting the
    # character class — vs. \S+ — closes off YAML injection via quote chars,
    # since the schedule is interpolated into the kubectl-apply manifest.
    _CRON_FIELD = r'[0-9*/,-]+'
    _SCHEDULE_RE = re.compile(
        r'^@(yearly|annually|monthly|weekly|daily|hourly)$|'
        r'^' + r'\s+'.join([_CRON_FIELD] * 5) + r'$')
    # IANA timezone names: letters, digits, _, /, +, -. Same anti-injection
    # reasoning as the schedule above.
    _TIMEZONE_RE = re.compile(r'^[A-Za-z0-9_/+\-]{1,64}$')

    @staticmethod
    def ensure_dir():
        os.makedirs(CronManager.CRONS_DIR, mode=0o700, exist_ok=True)

    @staticmethod
    def _config_path(cron_id):
        return os.path.join(CronManager.CRONS_DIR, f'{cron_id}.json')

    @staticmethod
    def valid_id(cron_id):
        return bool(cron_id) and bool(CronManager._ID_RE.match(cron_id))

    @staticmethod
    def detect_user():
        """Workspace username. Prefer the authoritative WORKSPACE_USER env (set
        by the chart from user.name); otherwise parse the pod hostname. A
        Deployment names pods ws-<user>-<replicaset-hash>-<pod-suffix> (TWO hash
        segments) — strip both — falling back to the single-suffix form used by
        bare pods / the kaniko wrapper."""
        u = os.environ.get('WORKSPACE_USER', '').strip()
        if u:
            return u
        host = os.uname().nodename
        for pat in (r'^ws-([a-z0-9-]+?)-[a-z0-9]+-[a-z0-9]+$',
                    r'^ws-([a-z0-9-]+?)-[a-z0-9]+$'):
            m = re.match(pat, host)
            if m:
                return m.group(1)
        return 'unknown'

    @staticmethod
    def detect_namespace():
        try:
            with open(CronManager.NAMESPACE_FILE) as f:
                return f.read().strip()
        except OSError:
            return os.environ.get('POD_NAMESPACE', 'coder')

    @staticmethod
    def k8s_object_name(cron_id):
        """Stable name for the CronJob, and its key in the token Secret.
        Length-limited because k8s caps object names at 253 but Job names
        get a suffix appended at trigger time (~63 chars practical max)."""
        user = CronManager.detect_user()
        return f'cron-{user}-{cron_id}'[:50]

    # Annotation recording which receiver URL a CronJob was written against
    # (#728 step 4b). It is what reconcile_internal_url() compares, so a
    # workspace that gains or loses a keeper re-points its existing CronJobs
    # instead of leaving them curling an address that no longer answers.
    INTERNAL_URL_ANNOTATION = 'kube-coder.dev/internal-url'
    # Which Secret the CronJob reads its token from. A CronJob without it
    # predates the shared token Secret and still points at its own per-trigger
    # Secret, which the workspace can no longer read or update; the boot
    # reconcile moves it over, so the operator can delete the old ones.
    TOKEN_SECRET_ANNOTATION = 'kube-coder.dev/token-secret'

    @staticmethod
    def internal_url():
        """Where a CronJob pod should send its fire.

        Normally the workspace's own in-cluster Service. With the always-on
        keeper in front (#728 step 4b) the chart points this at the keeper
        instead, so a fire that lands while the workspace is asleep is queued
        and replayed rather than dying on an nginx 503 — see
        docs/always-on-keeper.md. cluster.local is the safe default for a
        cluster that has not overridden the suffix.
        """
        user = CronManager.detect_user()
        ns = CronManager.detect_namespace()
        return os.environ.get(
            'WORKSPACE_INTERNAL_URL',
            f'http://ws-{user}.{ns}.svc.cluster.local:6080',
        )

    @staticmethod
    def _cronjob_annotation(name, ns, key):
        """One annotation off a CronJob, or None when it cannot be read.

        Bracket-quoted jsonpath because the key contains dots and a slash, and
        the dotted form would read `kube-coder.dev/internal-url` as four nested
        fields. None means "no CronJob there, or no cluster to ask" — which is
        deliberately different from the empty string, "a CronJob with no such
        annotation", because only the second is something to repair.
        """
        r = subprocess.run(
            ['kubectl', 'get', 'cronjob', name, '-n', ns,
             '-o', "jsonpath={.metadata.annotations['" + key + "']}"],
            capture_output=True, text=True, timeout=15)
        if r.returncode != 0:
            return None
        return r.stdout.strip()

    @staticmethod
    def reconcile_internal_url():
        """Re-apply any CronJob whose receiver URL is out of date (#728 4b),
        or that still reads its token from a per-trigger Secret.

        Turning the keeper on changes where a cron fire has to go, and the
        CronJobs already on the cluster have the old address baked into their
        curl command. Nothing else would ever rewrite them: a CronJob is
        re-applied only when someone edits that trigger, so a workspace whose
        crons all predate the keeper would go on firing straight at a workspace
        that is asleep — the exact failure this step exists to fix.

        Compares the annotation rather than the command line, re-applies only on
        a mismatch, and counts a missing annotation as a mismatch, so CronJobs
        written before this existed self-heal exactly once and then stop costing
        anything. The token-Secret annotation works the same way, and moves
        every pre-existing CronJob onto the shared token Secret on the first
        boot that has it. Needs no new RBAC: the workspace already holds get and
        patch on cronjobs, and get/patch on the shared Secret
        (serviceaccount.yaml).

        Never raises. A boot step that cannot reach kubectl must not stop the
        server from starting.
        """
        if not CronManager.schedules_enabled():
            return 0
        want = CronManager.internal_url()
        want_secret = trigger_token_secret.secret_name(CronManager.detect_user())
        ns = CronManager.detect_namespace()
        fixed = checked = 0
        for mgr in (CronManager, PageWatchManager):
            if mgr is CronManager:
                views, load = CronManager.list_crons(), CronManager.get_cron
            else:
                views, load = (PageWatchManager.list_page_watches(),
                               PageWatchManager.get_page_watch)
            for view in views:
                cid = view.get('id')
                if not cid:
                    continue
                checked += 1
                name = mgr.k8s_object_name(cid)
                got = CronManager._cronjob_annotation(
                    name, ns, CronManager.INTERNAL_URL_ANNOTATION)
                if got is None:
                    continue
                if got == want and CronManager._cronjob_annotation(
                        name, ns, CronManager.TOKEN_SECRET_ANNOTATION) == want_secret:
                    continue
                cfg = load(cid, include_secrets=True)
                if cfg is None or not cfg.get('fire_token'):
                    continue
                try:
                    mgr._apply_k8s(cfg)
                    fixed += 1
                except Exception as e:
                    legacy_log('workspace', f'[cron-reconcile] {name}: {e}', file=sys.stderr)
        if fixed:
            legacy_log('workspace', f'[cron-reconcile] re-applied {fixed} of {checked} scheduled '
                  f'trigger(s) against {want} and Secret {want_secret}')
        return fixed

    @staticmethod
    def list_crons():
        CronManager.ensure_dir()
        out = []
        try:
            entries = sorted(os.listdir(CronManager.CRONS_DIR))
        except OSError:
            return out
        for name in entries:
            if not name.endswith('.json'):
                continue
            try:
                with open(os.path.join(CronManager.CRONS_DIR, name)) as f:
                    cfg = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue
            out.append(CronManager._public_view(cfg))
        return out

    @staticmethod
    def get_cron(cron_id, include_secrets=False):
        if not CronManager.valid_id(cron_id):
            return None
        try:
            with open(CronManager._config_path(cron_id)) as f:
                cfg = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None
        return cfg if include_secrets else CronManager._public_view(cfg)

    @staticmethod
    def _public_view(cfg):
        view = dict(cfg)
        for k in ('fire_token', 'response_secret'):
            if view.get(k):
                view[k + '_set'] = True
                view.pop(k)
        return view

    #: Shown when the chart withheld the CronJob grant (#1115).
    SCHEDULES_DISABLED = ('scheduled triggers are turned off for this workspace '
                          '(rbac.scheduledTriggers=false in its Helm values), so it '
                          'has no permission to create CronJobs or Jobs for them')

    @staticmethod
    def schedules_enabled():
        """False when the chart rendered rbac.scheduledTriggers=false (#1115).

        The workspace ServiceAccount then holds no cronjobs grant, so every
        kubectl call below would come back Forbidden. Refusing up front gives a
        clear reason instead, and keeps a trigger from being saved with no timer
        behind it. Unset means on: the chart default, and the only state a
        workspace on an older chart can be in.
        """
        return os.environ.get('KC_SCHEDULED_TRIGGERS', '1') != '0'

    @staticmethod
    def create_or_update(data, existing_id=None):
        if not CronManager.schedules_enabled():
            return None, CronManager.SCHEDULES_DISABLED
        CronManager.ensure_dir()
        cron_id = existing_id or data.get('id', '')
        if not CronManager.valid_id(cron_id):
            return None, 'invalid id (1-40 chars, [a-z0-9-])'

        schedule = (data.get('schedule') or '').strip()
        if not CronManager._SCHEDULE_RE.match(schedule):
            return None, 'invalid schedule (5-field cron or @daily/@hourly/etc)'

        timezone = (data.get('timezone') or 'UTC').strip()
        if not CronManager._TIMEZONE_RE.match(timezone):
            return None, 'invalid timezone (IANA name like UTC or America/Los_Angeles)'

        # What a fire does (#709 part 2): a Build (the default) or a Board run.
        action, err = TriggerBoardRuns.validate_action(data)
        if err:
            return None, err
        board_run = None
        if action == 'board_run':
            board_run, err = TriggerBoardRuns.validate_board_run(data.get('board_run'))
            if err:
                return None, err

        prompt_template = (data.get('prompt_template') or '').strip()
        if action == 'build' and not prompt_template:
            return None, 'prompt_template is required'

        mode = data.get('interpolate_mode', 'attach')
        if mode not in ('attach', 'interpolate'):
            return None, "interpolate_mode must be 'attach' or 'interpolate'"

        payload = data.get('payload')
        if payload is not None and not isinstance(payload, (dict, list)):
            return None, 'payload must be a JSON object or array'

        response_url = data.get('response_url')
        if response_url and not ClaudeTaskManager._is_safe_response_url(response_url):
            return None, 'response_url must be http(s)'

        cfg = {
            'id': cron_id,
            'action': action,
            'schedule': schedule,
            'prompt_template': prompt_template,
            'workdir': data.get('workdir') or '/home/dev',
            'payload': payload if payload is not None else {},
            'interpolate_mode': mode,
            'timezone': timezone,
            'suspended': bool(data.get('suspended', False)),
            'created_at': time.time(),
        }
        if board_run:
            cfg['board_run'] = board_run
        if data.get('response_url'):
            cfg['response_url'] = data['response_url']
        if data.get('response_secret'):
            cfg['response_secret'] = data['response_secret']

        # Preserve created_at + fire_token across update
        prior = None
        if existing_id:
            prior = CronManager.get_cron(existing_id, include_secrets=True) or {}
            if prior.get('created_at'):
                cfg['created_at'] = prior['created_at']
            if prior.get('fire_token'):
                cfg['fire_token'] = prior['fire_token']

        # Mint the fire_token on first create; the CronJob pod uses it to auth
        # back into the workspace service.
        if not cfg.get('fire_token'):
            cfg['fire_token'] = secrets.token_urlsafe(32)

        # Persist local config
        path = CronManager._config_path(cron_id)
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(cfg, f, indent=2)
        os.chmod(tmp, 0o600)
        os.rename(tmp, path)
        # Before the kubectl apply below, which can fail and leave the config
        # in place: the trigger exists from here on, so the keeper should know
        # its id even if the CronJob did not get created.
        _push_triggers_to_keeper()

        # Apply (or re-apply) the K8s CronJob + Secret. If this fails, the
        # local config still lives — the user can re-apply by editing.
        try:
            CronManager._apply_k8s(cfg)
        except Exception as e:
            return cfg, f'config saved but kubectl apply failed: {e}'

        return cfg, None

    @staticmethod
    def delete(cron_id):
        if not CronManager.valid_id(cron_id):
            return False
        # Best-effort: tear down k8s objects even if local config is gone
        name = CronManager.k8s_object_name(cron_id)
        ns = CronManager.detect_namespace()
        subprocess.run(
            ['kubectl', 'delete', 'cronjob', name, '-n', ns, '--ignore-not-found'],
            capture_output=True, text=True, timeout=30,
        )
        trigger_token_secret.drop(CronManager.detect_user(), ns, name)
        TriggerRunsManager.delete('cron', cron_id)   # see WebhookManager.delete
        try:
            os.remove(CronManager._config_path(cron_id))
            _push_triggers_to_keeper()
            return True
        except FileNotFoundError:
            # Still report success if we cleaned up k8s objects above
            return False

    @staticmethod
    def set_suspended(cron_id, suspended):
        cfg = CronManager.get_cron(cron_id, include_secrets=True)
        if cfg is None:
            return None
        cfg['suspended'] = bool(suspended)
        path = CronManager._config_path(cron_id)
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(cfg, f, indent=2)
        os.chmod(tmp, 0o600)
        os.rename(tmp, path)

        # Patch the CronJob's spec.suspend in place — cheaper than full re-apply.
        name = CronManager.k8s_object_name(cron_id)
        ns = CronManager.detect_namespace()
        patch = json.dumps({'spec': {'suspend': bool(suspended)}})
        subprocess.run(
            ['kubectl', 'patch', 'cronjob', name, '-n', ns, '--type=merge', '-p', patch],
            capture_output=True, text=True, timeout=30,
        )
        return cfg

    @staticmethod
    def rotate_token(cron_id):
        """Mint a fresh fire_token and write it to the trigger-token Secret.

        The CronJob references the Secret by name, so the next pod that
        spawns reads the new token. In-flight jobs that were already pulled
        from the API will fail their next call (intended — that's the
        rotation point). Returns (cfg, new_token) or (None, None) if the
        cron doesn't exist or the k8s apply failed (in which case the
        on-disk config is restored to the previous token to keep parity
        with the k8s Secret)."""
        cfg = CronManager.get_cron(cron_id, include_secrets=True)
        if cfg is None:
            return None, None
        # Remember the previous token so we can revert the on-disk config
        # if the k8s apply fails — without this the file would have the
        # new token while the Secret still has the old, and legitimate
        # CronJob fires would reject until the next successful rotation.
        old_token = cfg.get('fire_token')
        old_rotated_at = cfg.get('fire_token_rotated_at')
        new_token = secrets.token_urlsafe(32)
        cfg['fire_token'] = new_token
        cfg['fire_token_rotated_at'] = time.time()

        path = CronManager._config_path(cron_id)

        def _write_atomic(data):
            tmp = path + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(data, f, indent=2)
            os.chmod(tmp, 0o600)
            os.rename(tmp, path)

        _write_atomic(cfg)

        try:
            CronManager._apply_k8s(cfg)
        except Exception as e:
            # Revert the on-disk config so the local file and the k8s Secret
            # agree on the same (old) token.
            cfg['fire_token'] = old_token
            if old_rotated_at is None:
                cfg.pop('fire_token_rotated_at', None)
            else:
                cfg['fire_token_rotated_at'] = old_rotated_at
            try:
                _write_atomic(cfg)
            except Exception as rollback_err:
                legacy_log('workspace',
                    f'[cron] rotate-token ROLLBACK FAILED for {cron_id}: {rollback_err}; '
                    f'disk has new token but k8s Secret still has the old one',
                    file=sys.stderr,
                )
            legacy_log('workspace', f'[cron] rotate-token kubectl apply failed for {cron_id}: {e}', file=sys.stderr)
            return None, None
        return cfg, new_token

    @staticmethod
    def run_now(cron_id):
        """Create a one-shot Job from the cron's CronJob — same effect as if
        the schedule had just fired."""
        if not CronManager.valid_id(cron_id):
            return False, 'invalid id'
        if not CronManager.schedules_enabled():
            return False, CronManager.SCHEDULES_DISABLED
        name = CronManager.k8s_object_name(cron_id)
        ns = CronManager.detect_namespace()
        # Suffix with timestamp so repeated 'run now' clicks don't collide
        job_name = f"{name}-manual-{int(time.time())}"[:50]
        r = subprocess.run(
            ['kubectl', 'create', 'job', job_name,
             '--from', f'cronjob/{name}', '-n', ns],
            capture_output=True, text=True, timeout=30,
        )
        if r.returncode != 0:
            return False, r.stderr.strip() or 'kubectl create failed'
        return True, job_name

    @staticmethod
    def kubectl_status(cron_id):
        """Return k8s-side state for a cron: suspended flag, last-schedule-time,
        next-schedule-time. Returns {} if the CronJob isn't found or kubectl
        isn't available — never raises, so the dashboard stays usable."""
        if not CronManager.valid_id(cron_id):
            return {}
        name = CronManager.k8s_object_name(cron_id)
        ns = CronManager.detect_namespace()
        r = subprocess.run(
            ['kubectl', 'get', 'cronjob', name, '-n', ns, '-o', 'json'],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0:
            return {}
        try:
            obj = json.loads(r.stdout)
        except json.JSONDecodeError:
            return {}
        spec = obj.get('spec', {}) or {}
        status = obj.get('status', {}) or {}
        return {
            'k8s_suspended': bool(spec.get('suspend', False)),
            'k8s_schedule': spec.get('schedule'),
            'k8s_last_schedule_time': status.get('lastScheduleTime'),
            'k8s_active': len(status.get('active', []) or []),
        }

    @staticmethod
    def render_prompt(cfg):
        """Cron's payload field plays the role of the inbound payload for
        webhooks — same rendering pipeline."""
        return WebhookManager.render_prompt(cfg, cfg.get('payload') or {})

    @staticmethod
    def _apply_k8s(cfg):
        """Store the token, then kubectl apply -f - the CronJob. Raises on
        failure. Re-applies are safe (server-side merge semantics).

        The fire_token goes into the shared token Secret under this CronJob's
        name, and is mounted from there as an env var into the curl pod. We
        intentionally do NOT pass the token via command-line args (would leak
        in `ps`) or via the URL (would leak in nginx access logs). It is
        stored first so the CronJob never references a key that is not there."""
        name = CronManager.k8s_object_name(cfg['id'])
        ns = CronManager.detect_namespace()
        user = CronManager.detect_user()
        token_secret = trigger_token_secret.secret_name(user)
        trigger_token_secret.put(user, ns, name, cfg['fire_token'])

        # The receiver URL: the workspace's own Service, or the keeper when one
        # stands in front of it (#728 step 4b). Recorded as an annotation as
        # well as baked into the command, so reconcile_internal_url() can tell
        # at boot whether this CronJob still points at the right place.
        internal_url = CronManager.internal_url()

        manifest = f"""
apiVersion: batch/v1
kind: CronJob
metadata:
  name: {name}
  namespace: {ns}
  annotations:
    {CronManager.INTERNAL_URL_ANNOTATION}: {internal_url}
    {CronManager.TOKEN_SECRET_ANNOTATION}: {token_secret}
  labels:
    app: kube-coder-cron
    workspace-user: {user}
    cron-id: {cfg['id']}
spec:
  schedule: "{cfg['schedule']}"
  timeZone: "{cfg.get('timezone', 'UTC')}"
  suspend: {str(cfg.get('suspended', False)).lower()}
  successfulJobsHistoryLimit: 3
  failedJobsHistoryLimit: 3
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      backoffLimit: 2
      ttlSecondsAfterFinished: 3600
      template:
        metadata:
          labels:
            app: kube-coder-cron
            workspace-user: {user}
            cron-id: {cfg['id']}
        spec:
          restartPolicy: Never
          containers:
          - name: trigger
            image: curlimages/curl:8.10.1
            command: ["/bin/sh", "-c"]
            args:
            - 'curl -fsS --max-time 30 -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d "{{}}" "{internal_url}/api/triggers/cron-fire/{cfg['id']}"'
            env:
            - name: TOKEN
              valueFrom:
                secretKeyRef:
                  name: {token_secret}
                  key: {name}
"""
        r = subprocess.run(
            ['kubectl', 'apply', '-f', '-'],
            input=manifest, capture_output=True, text=True, timeout=30,
        )
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip() or 'kubectl apply failed')

    @staticmethod
    def verify_fire_token(cron_id, provided):
        """Constant-time compare an inbound bearer token against the cron's
        fire_token. False on any mismatch or unknown id."""
        cfg = CronManager.get_cron(cron_id, include_secrets=True)
        if cfg is None:
            return False, None
        expected = cfg.get('fire_token') or ''
        if not provided or not expected:
            return False, None
        try:
            ok = hmac.compare_digest(expected, provided)
        except (TypeError, ValueError):
            ok = False
        return ok, cfg

