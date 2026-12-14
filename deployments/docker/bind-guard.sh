#!/bin/sh
# Refuse to expose an unauthenticated workspace beyond this machine (#1040).
#
# Mounted into the nginx image's /docker-entrypoint.d/, which runs it before
# nginx starts and aborts the container when it exits non-zero. The container
# cannot see which host address Docker published it on, so docker-compose.yml
# passes the same KC_BIND_ADDR it publishes with.
#
# The workspace behind this proxy has no login (see nginx.conf): anything that
# reaches the port gets a shell. Loopback only, unless the operator explicitly
# acknowledges that with KC_ALLOW_REMOTE=yes-i-understand-there-is-no-auth.
set -eu

addr="${KC_BIND_ADDR:-127.0.0.1}"
case "$addr" in
  127.*|localhost|::1|'[::1]')
    echo "kc-bind-guard: dashboard published on $addr (loopback only) — ok"
    exit 0
    ;;
esac

if [ "${KC_ALLOW_REMOTE:-}" = "yes-i-understand-there-is-no-auth" ]; then
  echo "kc-bind-guard: WARNING: publishing an UNAUTHENTICATED workspace on $addr" \
       "(KC_ALLOW_REMOTE set). Anyone who can reach it gets a shell." >&2
  exit 0
fi

cat >&2 <<EOF
kc-bind-guard: refusing to start: KC_BIND_ADDR=$addr is not a loopback address.

The Docker mode has no login — anyone who can reach the port gets a shell in
the workspace. Keep the default (127.0.0.1), or put your own authenticating
proxy in front and set KC_ALLOW_REMOTE=yes-i-understand-there-is-no-auth.
For a real multi-user deployment use the Helm chart (README: Option B).
EOF
exit 1
