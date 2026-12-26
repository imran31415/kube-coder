# Your secrets

Your workspace has one Kubernetes Secret that belongs to you:
`ws-<user>-secrets`. Use it for values your own jobs and scripts need, such as
API tokens. You and your agents can create it, read it, change it and delete it
from the workspace terminal. No admin is involved, and nothing in kube-coder
reads or overwrites it.

It is the only Secret you can manage by hand. The workspace can still
**create** a Secret with another name, but cannot read or change it afterwards.
The admin's Secrets (GitHub App key, sign-in secrets) are out of reach on
purpose.

Your agents can read everything in it, so only store what you would trust them
with.

## Add or change a value

`$WORKSPACE_USER` is already set in the terminal. Create the Secret once:

```bash
kubectl create secret generic "ws-$WORKSPACE_USER-secrets"
```

Then set as many values as you like. This prompts for the value, so it stays out
of your shell history:

```bash
read -rs VALUE
printf '%s' "$VALUE" \
  | python3 -c 'import json,sys; print(json.dumps({"stringData": {"MY_API_TOKEN": sys.stdin.read()}}))' \
  | kubectl patch secret "ws-$WORKSPACE_USER-secrets" --type=merge --patch-file=/dev/stdin
unset VALUE
```

Only the key you name changes. To remove one:

```bash
kubectl patch secret "ws-$WORKSPACE_USER-secrets" --type=merge -p '{"data":{"MY_API_TOKEN":null}}'
```

To see which keys are there, without their values:

```bash
kubectl get secret "ws-$WORKSPACE_USER-secrets" -o json | jq '.data // {} | keys'
```

## Use it in a CronJob

Name the key in the container's `env`:

```yaml
env:
  - name: MY_API_TOKEN
    valueFrom:
      secretKeyRef:
        name: ws-<user>-secrets
        key: MY_API_TOKEN
```

If the job also **writes** a value back, for example a refreshed token, run it as
the workspace's account by adding `serviceAccountName: ws-<user>` to the pod
spec.

## Move from an older Secret

Older workspaces could read and change any Secret by name. If a job of yours
updates one, move it **before** the workspace is updated, while you can still
read the old one:

1. Create `ws-<user>-secrets` as above, then copy the values across:

   ```bash
   kubectl get secret OLD_NAME -o json | jq '{data: .data}' \
     | kubectl patch secret "ws-$WORKSPACE_USER-secrets" --type=merge --patch-file=/dev/stdin
   ```

2. Point every job that uses `OLD_NAME` at `ws-<user>-secrets`: `secretKeyRef`,
   `envFrom`, volumes, and any script that names it.
3. Run each job once and check that it worked.
4. Delete the old one while you still can: `kubectl delete secret OLD_NAME`.

Jobs that only read an old Secret through `secretKeyRef`, `envFrom` or a volume
keep working without a move. You just can't change its values any more.
