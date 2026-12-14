#!/usr/bin/env bash
# Tests for scripts/local-apple.sh + the Makefile's LOCAL_DRIVER routing (#879).
#
# Apple's `container` only exists on macOS 26 / Apple silicon, so CI can never
# run the real thing. What CAN be pinned offline, by shimming container /
# kubectl / curl on PATH and recording every call:
#   * the cluster is created with the name the Makefile's --context uses, the
#     laptop sizing, and --shared-image-store (no registry otherwise);
#   * every kubectl call names that context — never the current one;
#   * an existing-but-dead cluster fails loudly instead of being re-created
#     (re-create = losing the workspace PVC);
#   * LOCAL_CNI=calico hands `cluster create` a manifest whose IP pool is moved
#     off 192.168.0.0/16, and a failed download aborts before create;
#   * the apple driver deploys with pullPolicy Always (IfNotPresent would keep
#     a stale :local image) while the minikube path is unchanged.
#
# Run:  bash scripts/local_apple_test.sh
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
SCRIPT="$HERE/local-apple.sh"
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2:-}"; }

T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
SHIMS="$T/bin"; mkdir -p "$SHIMS"
export KC_LOG="$T/calls.log"

# container: `cluster list -q` prints $KC_CLUSTERS; `system status` honors
# KC_SYSTEM_DOWN; `cluster create --name X` makes context X exist (as the real
# one does) unless KC_CREATE_NO_CONTEXT; everything is logged.
cat > "$SHIMS/container" <<'SHIM'
#!/usr/bin/env bash
echo "container $*" >> "$KC_LOG"
case "$*" in
  "system status"*) [ -z "${KC_SYSTEM_DOWN:-}" ]; exit ;;
  "cluster list -q"*) [ -n "${KC_CLUSTERS:-}" ] && printf '%s\n' $KC_CLUSTERS; exit 0 ;;
  "cluster create "*)
    [ -n "${KC_CREATE_NO_CONTEXT:-}" ] || { n=""; while [ $# -gt 0 ]; do [ "$1" = "--name" ] && n="$2"; shift; done; echo "$n" >> "$KC_CTX_FILE"; echo "$n" > "$KC_CUR_FILE"; } ;;
  "build "*) echo "cwd=$PWD" >> "$KC_LOG" ;;
esac
exit 0
SHIM
# kubectl: `config get-contexts -o name` prints $KC_CONTEXTS + created ones;
# `config current-context` / `use-context` track $KC_CUR_FILE; `get nodes`
# honors KC_API_DOWN; storageclass / metrics-server args come from
# KC_DEFAULT_SC / KC_MS_ARGS.
cat > "$SHIMS/kubectl" <<'SHIM'
#!/usr/bin/env bash
echo "kubectl $*" >> "$KC_LOG"
case "$*" in
  "config get-contexts -o name") printf '%s\n' ${KC_CONTEXTS:-}; cat "$KC_CTX_FILE" 2>/dev/null ;;
  "config current-context") cat "$KC_CUR_FILE" ;;
  "config use-context "*) echo "$3" > "$KC_CUR_FILE" ;;
  *"get nodes"*) [ -z "${KC_API_DOWN:-}" ]; exit ;;
  *"get storageclass"*) [ -n "${KC_DEFAULT_SC:-}" ] && echo true; echo ;;
  *"get deployment metrics-server"*) echo "${KC_MS_ARGS:-[\"--secure-port=10250\"]}" ;;
esac
exit 0
SHIM
# curl: serves a calico.yaml with the upstream commented-out pool stanza.
cat > "$SHIMS/curl" <<'SHIM'
#!/usr/bin/env bash
echo "curl $*" >> "$KC_LOG"
[ -z "${KC_CURL_FAIL:-}" ] || exit 22
out=""; while [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done
cat > "$out" <<'YAML'
            - name: CALICO_NETWORKING_BACKEND
              value: "bird"
            # - name: CALICO_IPV4POOL_CIDR
            #   value: "192.168.0.0/16"
YAML
SHIM
chmod +x "$SHIMS"/*

export KC_CTX_FILE="$T/ctx" KC_CUR_FILE="$T/cur"
run() {  # run <subcommand> [VAR=val ...] — fresh log, cache and kubeconfig each time
  : > "$KC_LOG"; : > "$KC_CTX_FILE"; echo "do-remote" > "$KC_CUR_FILE"
  local sub="$1"; shift
  env PATH="$SHIMS:$PATH" LOCAL_APPLE_CACHE="$T/cache.$RANDOM" \
      KC_CLUSTERS="" KC_CONTEXTS="do-remote" "$@" bash "$SCRIPT" "$sub" > "$T/out" 2>&1
}
has()  { grep -qF -- "$1" "$KC_LOG"; }

echo "== up: fresh cluster"
if run up; then ok "exits 0"; else bad "exits 0" "$(cat "$T/out")"; fi
has "container cluster create --name kube-coder --cpus 4 --memory 6g --shared-image-store" \
  && ok "creates kube-coder (4 CPU / 6g) with --shared-image-store" || bad "create args" "$(grep create "$KC_LOG")"
grep 'cluster create' "$KC_LOG" | grep -q -- '--cni' && bad "no --cni by default" || ok "no --cni by default"
stray="$(grep '^kubectl ' "$KC_LOG" | grep -v '^kubectl config ' | grep -v -- '--context kube-coder' || true)"
[ -z "$stray" ] && ok "every cluster kubectl call names --context kube-coder" || bad "kubectl without context" "$stray"
has "deploy/static/provider/kind/deploy.yaml" && ok "applies ingress-nginx kind manifest" || bad "ingress-nginx"
has "--kubelet-insecure-tls" && ok "metrics-server gets --kubelet-insecure-tls" || bad "metrics-server patch"
grep -q 'IGNORES NetworkPolicy' "$T/out" && ok "warns kindnet ignores NetworkPolicy" || bad "kindnet warning"
[ "$(cat "$KC_CUR_FILE")" = "do-remote" ] && has "kubectl config use-context do-remote" \
  && ok "restores the previous current context after create" || bad "current context restore" "$(cat "$KC_CUR_FILE")"
has "local-path-provisioner/v0.0.31/deploy/local-path-storage.yaml" && has "patch storageclass local-path" \
  && ok "no default StorageClass -> installs local-path as default" || bad "storageclass install" "$(grep -i storage "$KC_LOG")"

echo "== up: re-run on a set-up cluster (default StorageClass, metrics flag present)"
run up KC_CLUSTERS="kube-coder" KC_CONTEXTS="kube-coder" KC_DEFAULT_SC=1 KC_MS_ARGS='["--kubelet-insecure-tls"]' \
  && ok "exits 0" || bad "exits 0" "$(cat "$T/out")"
has "patch deployment metrics-server" && bad "does not re-add --kubelet-insecure-tls" || ok "does not re-add --kubelet-insecure-tls"
has "local-path-storage.yaml" && bad "leaves an existing default StorageClass alone" || ok "leaves an existing default StorageClass alone"

echo "== up: a context of that name already exists but no cluster (e.g. minikube's)"
run up KC_CONTEXTS="do-remote kube-coder" && bad "fails" || ok "fails"
has "cluster create" && bad "does not create" || ok "does not create"
grep -q 'already exists' "$T/out" && ok "explains the name clash" || bad "clash message" "$(cat "$T/out")"

echo "== up: existing, healthy cluster"
run up KC_CLUSTERS="other kube-coder" KC_CONTEXTS="kube-coder" && ok "exits 0" || bad "exits 0" "$(cat "$T/out")"
has "cluster create" && bad "does not re-create" || ok "does not re-create"

echo "== up: existing cluster whose API is down (after system stop / reboot)"
run up KC_CLUSTERS="kube-coder" KC_CONTEXTS="kube-coder" KC_API_DOWN=1 && bad "fails" || ok "fails"
has "cluster create" && bad "never re-creates it (would lose the PVC)" || ok "never re-creates it (would lose the PVC)"
has " apply " && bad "applies nothing" || ok "applies nothing"
grep -q 'BACKUP_RESTORE' "$T/out" && ok "points at the backup doc" || bad "backup hint" "$(cat "$T/out")"

echo "== up: context missing after create"
run up KC_CREATE_NO_CONTEXT=1 && bad "fails" || ok "fails"
has " apply " && bad "applies nothing to an unknown context" || ok "applies nothing to an unknown context"

echo "== up: LOCAL_CNI=calico"
run up LOCAL_CNI=calico && ok "exits 0" || bad "exits 0" "$(cat "$T/out")"
cni="$(grep 'cluster create' "$KC_LOG" | sed -n 's/.*--cni \([^ ]*\).*/\1/p')"
if [ -n "$cni" ] && [ -f "$cni" ]; then
  ok "passes --cni <manifest>"
  grep -q '^            - name: CALICO_IPV4POOL_CIDR' "$cni" && grep -q '^              value: "10.244.0.0/16"' "$cni" \
    && ok "pool CIDR enabled at 10.244.0.0/16" || bad "pool CIDR" "$(cat "$cni")"
  grep -q '192.168.0.0/16' "$cni" && bad "192.168.0.0/16 gone" || ok "192.168.0.0/16 gone"
else bad "passes --cni <manifest>" "$(grep create "$KC_LOG")"; fi
grep -q 'IGNORES NetworkPolicy' "$T/out" && bad "no kindnet warning with calico" || ok "no kindnet warning with calico"

echo "== up: calico download fails"
run up LOCAL_CNI=calico KC_CURL_FAIL=1 && bad "fails" || ok "fails"
has "cluster create" && bad "does not create a cluster without the CNI" || ok "does not create a cluster without the CNI"

echo "== up: LOCAL_CNI=<missing path>"
run up LOCAL_CNI="$T/nope.yaml" && bad "fails" || ok "fails"
has "cluster create" && bad "does not create" || ok "does not create"

echo "== preflight"
run up KC_SYSTEM_DOWN=1 && bad "fails when container system is stopped" || ok "fails when container system is stopped"
grep -q 'container system start' "$T/out" && ok "says how to start it" || bad "start hint"
mkdir -p "$T/nocontainer"; for b in bash env grep sed cat dirname mkdir; do ln -sf "$(command -v $b)" "$T/nocontainer/$b"; done
: > "$KC_LOG"
env PATH="$T/nocontainer" bash "$SCRIPT" up > "$T/out" 2>&1 && bad "fails without container" || ok "fails without container"
grep -q 'apple/container/releases' "$T/out" && ok "points at the installer" || bad "install hint" "$(cat "$T/out")"

echo "== build / keeper-build / down-cluster"
run build && has "container build --cpus 4 --memory 6g -t kube-coder:local -f " && has "cwd=$ROOT" \
  && ok "build: sized container build of kube-coder:local from repo root" || bad "build" "$(cat "$KC_LOG")$(cat "$T/out")"
first="$(grep -n 'container build' "$KC_LOG" | head -1)"; last="$(grep 'container build' "$KC_LOG" | tail -1)"
echo "$first" | grep -q -- '-t kube-coder-part1:local' && echo "$last" | grep -q -- '-t kube-coder:local' \
  && ok "build: devlaptop is split into chained builds, final tag last" || bad "split order" "$(grep 'container build' "$KC_LOG")"
for f in $(grep 'container build' "$KC_LOG" | sed -n 's/.* -f \([^ ]*\) .*/\1/p'); do
  [ "$(wc -c < "$f")" -le 12288 ] || bad "build: Dockerfile $f under 12288 bytes" "$(wc -c < "$f")"
done; ok "build: every Dockerfile sent is <= 12288 bytes"
run build LOCAL_BUILD_CPUS=8 LOCAL_BUILD_MEMORY=12g && has "container build --cpus 8 --memory 12g" \
  && ok "build: LOCAL_BUILD_CPUS/MEMORY size the builder" || bad "build sizing" "$(grep 'container build' "$KC_LOG")"
# The chunks must rebuild the same image: every stage of the target's FROM
# chain (core-base -> full-base -> runtime -> full), each instruction once and
# in order, with the ARGs a chunk uses declared in it and every COPY --from
# pointing at a stage in the chunk or a part built earlier.
if command -v python3 >/dev/null; then
  py="$(python3 - "$ROOT" "$T/split" <<'PY' 2>&1
import re, subprocess, sys
root, out = sys.argv[1], sys.argv[2]
sys.path.insert(0, root + "/scripts")
import apple_dockerfile_split as s
_, ins = s.parse(open(root + "/devlaptop/Dockerfile").read())
st = [x for x in s.stages_of(ins) if x["from"]]
by = {x["name"]: x for x in st if x["name"]}
chain, cur = [], by["full"]
while True:
    chain.insert(0, cur)
    if cur["base"] not in by: break
    cur = by[cur["base"]]
want = [b for x in chain for b in x["body"]]
plan = subprocess.check_output([sys.executable, root + "/scripts/apple_dockerfile_split.py",
    "-f", root + "/devlaptop/Dockerfile", "--target", "full", "-t", "kube-coder:local", "-o", out], text=True).split()
tags, files = plan[0::2], plan[1::2]
got = []
for i, f in enumerate(files):
    sst = [x for x in s.stages_of(s.parse(open(f).read())[1]) if x["from"]]
    names = {x["name"] for x in sst if x["name"]}
    body = sst[-1]["body"]
    assert i == 0 or sst[-1]["base"] == tags[i - 1], "part %d is not FROM part %d" % (i + 1, i)
    for b in body:
        for r in re.findall(r"--from=(\S+)", b):
            assert r in names or r in tags[:i], "part %d COPY --from=%s is neither a stage in it nor an earlier part" % (i + 1, r)
    seen_args = set()
    for b in body:
        m = re.match(r"ARG (\w+)", b)
        if m and m.group(1) in seen_args: continue
        if m: seen_args.add(m.group(1))
        got.append(b)
def norm(b): return re.sub(r"--from=\S+", "--from=X", b)
# carried ARG re-declarations appear in later parts; drop repeats of an ARG line within one original stage
dedup, last = [], None
for b in got:
    dedup.append(b)
want_n = [norm(b) for b in want]
got_n = []
seen = set()
for b in dedup:
    if b.startswith("ARG ") and b in seen and b in want: continue
    seen.add(b); got_n.append(norm(b))
assert got_n == want_n, "chain instructions differ after split (%d vs %d)" % (len(got_n), len(want_n))
assert len(files) >= 2 and tags[-1] == "kube-coder:local"
print("ok")
PY
)"
  [ "$py" = ok ] && ok "split: parts rebuild the full FROM chain exactly (ARGs + --from carried)" || bad "split equivalence" "$py"
  # Synthetic: force 3+ chunks so an ARG from chunk 1 is used later, and a
  # heredoc + continuation + comments go through the parser.
  mkdir -p "$T/syn"
  cat > "$T/syn/Dockerfile" <<'DF'
# syntax=docker/dockerfile:1
FROM alpine AS web
RUN echo build > /out
# a comment
FROM alpine AS final
ARG TOOL_VERSION=1.2.3
RUN echo "padding padding padding padding padding padding padding padding" \
    # comment inside a continuation
    && echo more
RUN <<EOF
echo "# not a comment, heredoc body"
echo $TOOL_VERSION
EOF
RUN echo "padding padding padding padding padding padding padding padding"
COPY --from=web /out /out
RUN echo "uses ${TOOL_VERSION} late"
DF
  syn="$(python3 "$ROOT/scripts/apple_dockerfile_split.py" -f "$T/syn/Dockerfile" -t ex:local -o "$T/syn/out" --max-bytes 200 2>&1)"
  n="$(printf '%s\n' "$syn" | grep -c .)"
  last="$(printf '%s\n' "$syn" | tail -1 | cut -d' ' -f2)"
  [ "$n" -ge 3 ] && ok "split: small --max-bytes forces $n chunks" || bad "split: chunk count" "$syn"
  grep -q '^ARG TOOL_VERSION=1.2.3$' "$last" && ok "split: an ARG from chunk 1 is re-declared where it is used" || bad "split: ARG carry" "$(cat "$last")"
  cf="$(grep -l '^COPY --from=web' "$T/syn/out"/Dockerfile.*)"
  [ -n "$cf" ] && grep -q '^FROM alpine AS web$' "$cf" && ok "split: the chunk with COPY --from=web includes stage web" || bad "split: --from stage" "$cf"
  others="$(grep -L '^COPY --from=web' "$T/syn/out"/Dockerfile.* | xargs grep -l 'AS web' || true)"
  [ -z "$others" ] && ok "split: stage web only where it is needed" || bad "split: stray stage" "$others"
  grep -q "^FROM ex-part$((n - 1)):local AS final$" "$last" && ok "split: chunks chain FROM the previous part" || bad "split: chain" "$(cat "$last")"
  printf '%s\n' "$syn" | tail -1 | grep -q '^ex:local ' && ok "split: final chunk carries the requested tag" || bad "split: final tag" "$syn"
  all="$(cat "$T/syn/out"/Dockerfile.*)"
  echo "$all" | grep -q 'not a comment, heredoc body' && ok "split: heredoc bodies kept verbatim" || bad "split: heredoc" "$all"
  echo "$all" | grep -q 'comment inside a continuation\|^# a comment' && bad "split: comments dropped" "$all" || ok "split: comments dropped"
fi
run build LOCAL_IMAGE_TARGET=core && [ "$(grep -c 'container build' "$KC_LOG")" -lt "$(run build >/dev/null; grep -c 'container build' "$KC_LOG")" ] \
  && ok "build: LOCAL_IMAGE_TARGET=core builds the shorter core chain" || bad "core target" "$(cat "$KC_LOG")"
# Synthetic chain: a later stage COPYs --from an earlier stage of its own
# FROM chain; that must point at the part already built, not redefine it.
cat > "$T/chain.Dockerfile" <<'DF'
FROM alpine AS base
RUN echo base > /b
FROM base AS mid
RUN echo mid > /m
FROM mid AS top
COPY --from=base /b /b2
DF
ch="$(python3 "$ROOT/scripts/apple_dockerfile_split.py" -f "$T/chain.Dockerfile" -t ch:local -o "$T/chain" 2>&1)"
chl="$(printf '%s\n' "$ch" | tail -1 | cut -d' ' -f2)"
[ "$(printf '%s\n' "$ch" | grep -c .)" = 3 ] && grep -q '^FROM ch-part2:local AS top$' "$chl" \
  && grep -q '^COPY --from=ch-part1:local /b /b2$' "$chl" && ! grep -q 'AS base' "$chl" \
  && ok "split: chain stages build in order; COPY --from a built chain stage uses its tag" || bad "chain split" "$ch $(cat "$chl" 2>/dev/null)"
run build LOCAL_APPLE_MIN_FREE_GB=999999 && grep -q 'WARNING: only .* GB free' "$T/out" \
  && ok "build: warns when the Mac is short on disk" || bad "disk warning" "$(cat "$T/out")"
run build LOCAL_APPLE_MIN_FREE_GB=0 && ! grep -q 'GB free' "$T/out" \
  && ok "build: no disk warning with enough space" || bad "spurious disk warning" "$(cat "$T/out")"
run keeper-build && has "container build --cpus 4 --memory 6g -t kube-coder-keeper:local -f " \
  && [ "$(grep -c 'container build' "$KC_LOG")" = 1 ] \
  && ok "keeper-build: one build (small Dockerfile)" || bad "keeper-build" "$(cat "$KC_LOG")"
run down-cluster && has "container cluster delete --name kube-coder" \
  && ok "down-cluster deletes kube-coder" || bad "down-cluster" "$(cat "$KC_LOG")"
run bogus && bad "unknown subcommand fails" || ok "unknown subcommand fails"

echo "== Makefile routing"
if command -v make >/dev/null; then
  mk() { make -s -C "$ROOT" -n "$@" 2>&1; }
  a="$(mk local-deploy LOCAL_DRIVER=apple KEEPER=1)"
  echo "$a" | grep -q -- '--set image.pullPolicy=Always' && echo "$a" | grep -q -- 'keeper.imagePullPolicy=Always' \
    && ok "apple deploy: pullPolicy Always (workspace + keeper)" || bad "apple pull policy" "$a"
  m="$(mk local-deploy KEEPER=1)"
  echo "$m" | grep -q 'image.pullPolicy' && bad "minikube deploy: no pullPolicy override" "$m" || ok "minikube deploy: no pullPolicy override"
  echo "$m" | grep -q -- 'keeper.imagePullPolicy=Never' && ok "minikube keeper stays Never" || bad "minikube keeper" "$m"
  for t in local-up:up local-build:build keeper-build-local:keeper-build; do
    r="$(mk "${t%%:*}" LOCAL_DRIVER=apple)"
    echo "$r" | grep -q "scripts/local-apple.sh ${t##*:}" \
      && ok "apple ${t%%:*} -> local-apple.sh ${t##*:}" || bad "apple ${t%%:*}"
  done
  # Capture before grepping: on macOS `make | grep -q` SIGPIPEs make once grep
  # matches, and pipefail turns that into a failure.
  d="$(mk local-up)"
  echo "$d" | grep -q 'minikube start' && ok "default driver is still minikube" || bad "default driver" "$d"
  echo "$d" | grep -q 'minikube start -p kube-coder ' && ok "minikube keeps profile kube-coder" || bad "minikube profile" "$d"
  ap="$(mk local-up LOCAL_DRIVER=apple)"
  echo "$ap" | grep -q 'LOCAL_PROFILE=kube-coder-apple ' && ok "apple defaults to its own profile (kube-coder-apple)" || bad "apple profile" "$ap"
  li="$(mk local-info LOCAL_DRIVER=apple)"
  echo "$li" | grep -q 'make local-forward LOCAL_DRIVER=apple' && ok "apple local-info tells you to pass LOCAL_DRIVER=apple" || bad "local-info hint" "$li"
  li="$(mk local-info)"
  echo "$li" | grep -q 'make local-forward"' && ok "minikube local-info hint unchanged" || bad "minikube local-info" "$li"
  r="$(mk local-build LOCAL_DRIVER=apple LOCAL_IMAGE_TARGET=core)"
  echo "$r" | grep -q 'LOCAL_IMAGE_TARGET=core ' && ok "LOCAL_IMAGE_TARGET reaches the apple build" || bad "target passthrough" "$r"
  ap="$(mk local-up LOCAL_DRIVER=apple LOCAL_PROFILE=mine)"
  echo "$ap" | grep -q 'LOCAL_PROFILE=mine ' && ok "LOCAL_PROFILE override reaches the script" || bad "profile override" "$ap"
  r="$(mk local-down LOCAL_DRIVER=apple DELETE=1)"
  echo "$r" | grep -q 'local-apple.sh down-cluster' && ok "apple local-down DELETE=1" || bad "apple local-down"
  # Captured first: make exits 2 here by design, which pipefail would report.
  e="$(mk local-up LOCAL_DRIVER=bogus)"
  echo "$e" | grep -q "LOCAL_DRIVER must be" && ok "rejects unknown LOCAL_DRIVER" || bad "LOCAL_DRIVER validation"
else
  echo "  skip (no make)"
fi

echo ""
echo "local-apple: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
