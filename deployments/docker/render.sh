#!/bin/sh
# Render the workspace chart's ConfigMaps into plain files (#1040).
#
# Runs in the compose `render` service (alpine/helm image: helm + busybox sh +
# awk, no PyYAML). A Kubernetes pod gets its boot script and helper files as
# ConfigMap volumes; Docker has no ConfigMaps, so this produces the same files
# from the same chart and the workspace container mounts them at the same
# paths:
#
#   templates/workspace-entrypoint-configmap.yaml -> $OUT/workspace-entrypoint/start.sh
#   templates/terminal-entry-configmap.yaml       -> $OUT/terminal-scripts/*.sh
#   templates/browser-html-configmap.yaml         -> $OUT/browser-html/index.html
#   templates/claude-configmap.yaml               -> $OUT/claude-config/CLAUDE.md
#
# Usage: render.sh [CHART_DIR] [VALUES_FILE] [OUT_DIR]
# Env:   KC_CODE_SERVER, KC_BROWSER, KC_T3 (true|false, default true)
set -eu

chart="${1:-/src/charts/workspace}"
values="${2:-/src/deployments/docker/values.yaml}"
out="${3:-/render}"

# helm wants writable cache/config dirs; the image's HOME may not be.
export HELM_CACHE_HOME="${TMPDIR:-/tmp}/helm-cache"
export HELM_CONFIG_HOME="${TMPDIR:-/tmp}/helm-config"
export HELM_DATA_HOME="${TMPDIR:-/tmp}/helm-data"

for flag in "${KC_CODE_SERVER:-true}" "${KC_BROWSER:-true}" "${KC_T3:-true}"; do
  case "$flag" in
    true|false) ;;
    *) echo "render: KC_CODE_SERVER/KC_BROWSER/KC_T3 must be true or false (got '$flag')" >&2; exit 2 ;;
  esac
done

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
stage="$tmp/out"

# render TEMPLATE DEST_SUBDIR MODE
render() {
  rendered="$tmp/$(basename "$1")"
  helm template try "$chart" -f "$values" \
    --set "codeServer.enabled=${KC_CODE_SERVER:-true}" \
    --set "browser.enabled=${KC_BROWSER:-true}" \
    --set "t3.enabled=${KC_T3:-true}" \
    --show-only "templates/$1" >"$rendered"
  mkdir -p "$stage/$2"
  # Every `  <key>: |` (or `|-`) under data: becomes one file; its body is the
  # block's lines with the 4-space indent removed, up to the next key. Blank
  # lines are buffered until another indented content line arrives (YAML `|`
  # clip / `|-` strip chomping), so trailing blank lines emitted by newer helm
  # versions do not leak into the rendered files.
  awk -v dir="$stage/$2" '
    function finish() {
      if (file != "") {
        if (has_content && !strip) printf "\n" > file
        close(file)
        file = ""
      }
      blanks = 0
      has_content = 0
      strip = 0
    }
    /^data:/ { finish(); indata = 1; next }
    /^---/ { finish(); indata = 0; next }
    indata && /^  [A-Za-z0-9_.-]+: *\|-? *$/ {
      finish()
      key = $1; sub(/:$/, "", key)
      strip = ($0 ~ /\|- *$/)
      file = dir "/" key
      printf "" > file
      next
    }
    indata && file != "" {
      if ($0 ~ /^    ./) {
        if (has_content) printf "\n" > file
        for (i = 0; i < blanks; i++) printf "\n" > file
        blanks = 0
        printf "%s", substr($0, 5) > file
        has_content = 1
        next
      }
      if ($0 ~ /^[[:space:]]*$/) { blanks++; next }
      finish()
    }
    END { finish() }
  ' "$rendered"
  if [ -z "$(ls -A "$stage/$2")" ]; then
    echo "render: no data keys extracted from templates/$1" >&2
    exit 1
  fi
  chmod "$3" "$stage/$2"/*
}

render workspace-entrypoint-configmap.yaml workspace-entrypoint 0555
render terminal-entry-configmap.yaml       terminal-scripts     0555
render browser-html-configmap.yaml         browser-html         0644
render claude-configmap.yaml               claude-config        0444

[ -s "$stage/workspace-entrypoint/start.sh" ] || { echo "render: start.sh is empty" >&2; exit 1; }
[ -s "$stage/terminal-scripts/terminal-entry.sh" ] || { echo "render: terminal-entry.sh is empty" >&2; exit 1; }

# Replace the previous render in place. The directories themselves stay (they
# are the workspace container's mount points), only their contents change.
mkdir -p "$out"
for d in workspace-entrypoint terminal-scripts browser-html claude-config; do
  mkdir -p "$out/$d"
  find "$out/$d" -mindepth 1 -delete
  cp -p "$stage/$d"/* "$out/$d/"
  chmod 0755 "$out/$d"
done
echo "render: wrote $(find "$out" -type f | wc -l | tr -d ' ') files to $out" \
  "(codeServer=${KC_CODE_SERVER:-true} browser=${KC_BROWSER:-true} t3=${KC_T3:-true})"
