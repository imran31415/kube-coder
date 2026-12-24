"""The one Kubernetes Secret that holds every scheduled trigger's fire token.

A cron or page-watch CronJob authenticates back into the workspace with a
bearer token, which it reads from a Secret through `secretKeyRef` (the kubelet
resolves it, so the token never sits in the CronJob spec, an argv or a URL).

Each trigger used to get its own Secret, named after its CronJob
(`cron-<user>-<id>`, `pw-<user>-<id>`). Those names are made at runtime, and an
RBAC rule cannot be scoped to a name prefix, so the workspace ServiceAccount had
to hold get/patch/delete on every Secret in its namespace. That included the
GitHub App private key, which #558 had moved out of the `ide` container so
nothing there could read it.

So all the tokens now live in one Secret with a fixed name,
`ws-<user>-trigger-tokens`, one data key per trigger (the key is the CronJob
name). The chart's Role grants get and patch on that one name
(templates/serviceaccount.yaml), and `create`, which Kubernetes cannot scope to
a name, makes the Secret the first time it is needed. `kubectl patch` sends a
GET before the PATCH, which is why the Role needs `get` as well.

The token travels on stdin (`--patch-file=/dev/stdin`, `create -f -`), never on
the command line, where any process in the container could read it from
/proc/<pid>/cmdline.
"""
import base64
import json
import subprocess

#: Label on the shared Secret. Deliberately not `kube-coder-cron` or
#: `kube-coder-page-watch`: those label the old per-trigger Secrets, which an
#: operator can delete by label once the workspace has migrated
#: (SECURITY.md), and that cleanup must not catch this one.
APP_LABEL = 'kube-coder-trigger-tokens'


def secret_name(user):
    """Must match the resourceNames in templates/serviceaccount.yaml."""
    return f'ws-{user}-trigger-tokens'


def _patch(name, ns, patch):
    return subprocess.run(
        ['kubectl', 'patch', 'secret', name, '-n', ns,
         '--type=merge', '--patch-file=/dev/stdin'],
        input=json.dumps(patch), capture_output=True, text=True, timeout=30,
    )


def _not_found(r):
    return '(NotFound)' in (r.stderr or '')


def put(user, ns, key, token):
    """Store `token` under `key`, making the Secret if it does not exist yet.

    A JSON merge patch touches only `key`, so two triggers saved at the same
    moment cannot overwrite each other's tokens. Raises RuntimeError on
    failure, as the `_apply_k8s` callers expect.
    """
    name = secret_name(user)
    b64 = base64.b64encode(token.encode('utf-8')).decode('ascii')
    r = _patch(name, ns, {'data': {key: b64}})
    if r.returncode == 0:
        return
    if not _not_found(r):
        raise RuntimeError(r.stderr.strip() or 'kubectl patch failed')
    manifest = {
        'apiVersion': 'v1',
        'kind': 'Secret',
        'metadata': {'name': name, 'namespace': ns,
                     'labels': {'app': APP_LABEL, 'workspace-user': user}},
        'type': 'Opaque',
        'data': {key: b64},
    }
    r = subprocess.run(
        ['kubectl', 'create', '-f', '-'],
        input=json.dumps(manifest), capture_output=True, text=True, timeout=30,
    )
    if r.returncode == 0:
        return
    if '(AlreadyExists)' in (r.stderr or ''):
        # Another save created it between our patch and our create.
        r = _patch(name, ns, {'data': {key: b64}})
        if r.returncode == 0:
            return
    raise RuntimeError(r.stderr.strip() or 'kubectl create failed')


def drop(user, ns, key):
    """Remove `key` from the Secret. Best effort, like the CronJob delete it
    accompanies: a Secret that is already gone has nothing to remove."""
    # In a JSON merge patch, null deletes the key.
    _patch(secret_name(user), ns, {'data': {key: None}})
