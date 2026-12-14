#!/usr/bin/env bash
# Syntax-check the RENDERED workspace boot script (#1001).
#
# charts/workspace/start.sh is a Helm template, not plain bash: it ships via
# `{{ tpl (.Files.Get "start.sh") . | indent 4 }}` in
# templates/workspace-entrypoint-configmap.yaml and carries `{{- if … }}`
# directives, so `bash -n charts/workspace/start.sh` can never pass. A bash
# syntax error in the rendered script breaks every pod's boot, and
# `helm template` alone only validates the template and the YAML.
#
# This renders the entrypoint configmap for two value sets, so both sides of
# the conditionals get parsed, pulls `data["start.sh"]` back out and runs
# `bash -n` on it. Exits non-zero, naming the value set, on any failure.
#
# Usage: bash scripts/check-start-sh.sh [CHART_DIR]   (default charts/workspace)
# Needs helm on PATH. No PyYAML: the block scalar is extracted with awk.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
chart="${1:-$repo_root/charts/workspace}"
values="$chart/tests/test-values.yaml"
template="templates/workspace-entrypoint-configmap.yaml"

command -v helm >/dev/null 2>&1 || { echo "check-start-sh: helm not found on PATH" >&2; exit 2; }
[ -f "$values" ] || { echo "check-start-sh: missing $values" >&2; exit 2; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# name|extra helm args
value_sets=(
  "chart defaults|"
  "codeServer+t3 disabled|--set codeServer.enabled=false --set t3.enabled=false"
  "browser disabled|--set browser.enabled=false"
)

failed=0
for entry in "${value_sets[@]}"; do
  name="${entry%%|*}"
  # shellcheck disable=SC2206  # word-split the flag string on purpose
  extra=(${entry#*|})
  slug="$(printf '%s' "$name" | tr -c 'A-Za-z0-9' '_')"
  rendered="$tmp/$slug.yaml"
  script="$tmp/$slug.sh"

  if ! helm template test-ws "$chart" -f "$values" ${extra[@]+"${extra[@]}"} \
      --show-only "$template" >"$rendered" 2>"$tmp/$slug.err"; then
    echo "FAIL [$name]: helm template failed:" >&2
    cat "$tmp/$slug.err" >&2
    failed=1
    continue
  fi

  # `  start.sh: |` then every line indented 4 until the next key (indent <4).
  awk '
    /^  start\.sh: \|/ { inblock = 1; next }
    inblock {
      if ($0 ~ /^    / ) { print substr($0, 5); next }
      if ($0 ~ /^[[:space:]]*$/) { print ""; next }
      exit
    }
  ' "$rendered" >"$script"

  if [ ! -s "$script" ]; then
    echo "FAIL [$name]: no data[\"start.sh\"] in the rendered $template" >&2
    failed=1
    continue
  fi

  lines="$(wc -l <"$script" | tr -d ' ')"
  if bash -n "$script" 2>"$tmp/$slug.bash.err"; then
    echo "ok   [$name]: rendered start.sh ($lines lines) passes bash -n"
  else
    echo "FAIL [$name]: rendered start.sh ($lines lines) fails bash -n:" >&2
    sed "s|$script|start.sh (rendered: $name)|g" "$tmp/$slug.bash.err" >&2
    failed=1
  fi
done

exit "$failed"
