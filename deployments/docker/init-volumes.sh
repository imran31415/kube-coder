#!/bin/sh
# Prepare the workspace volumes the way Kubernetes would (#1040).
#
# The chart runs the workspace as uid/gid 1000 (`runAsUser`/`fsGroup` in
# templates/deployment.yaml) on a PVC that starts EMPTY and is group-owned by
# 1000. A Docker named volume differs on both counts: it is root-owned, and on
# first mount Docker would copy the image's /home/dev into it (owned by the
# image's `dev` user, uid 1001) — so uid 1000 could not write its own home.
#
# Runs as root in the one-shot `init` service, before the workspace starts
# (which mounts the home volume with `nocopy`, so it starts empty like a PVC):
#   - /home/dev: owned by 1000:1000, as fsGroup would leave it.
#   - /repo (WORKSPACE_REPO): chowned only when it is still an empty named
#     volume. A bind-mounted checkout of yours is never touched.
set -eu

home="${1:-/home/dev}"
repo="${2:-/repo}"
uid=1000
gid=1000

if [ "$(stat -c %u:%g "$home")" != "$uid:$gid" ]; then
  chown "$uid:$gid" "$home"
fi
chmod 0755 "$home"

if [ -d "$repo" ] && [ -z "$(ls -A "$repo")" ] && [ "$(stat -c %u "$repo")" != "$uid" ]; then
  chown "$uid:$gid" "$repo"
fi
echo "init-volumes: $home and $repo ready for uid $uid"
