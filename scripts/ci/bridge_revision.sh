#!/usr/bin/env bash
# The bridge's revision rises with every new version of its code (non-test Go
# files under cmd/ and internal/), and Home Assistant asks for that revision: an
# older bridge gets the repair "Netvue bridge outdated".
#
# Usage: bridge_revision.sh [--fix] [<base commit>]
#   Compares the working tree with the base commit; without one (or an all-zero
#   one), only checks that both revisions are equal. --fix raises both revisions
#   by one instead of failing, in the working tree and the index: the
#   pre-commit hook (.githooks) does it once per version, against origin/main.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

fix=0
[[ ${1:-} == --fix ]] && { fix=1; shift; }
go_file=internal/manager/http.go go_line='const revision = '
ha_file=custom_components/netvue_local/bridge_api.py ha_line='BRIDGE_REVISION = '
# \r: Windows checkouts with core.autocrlf.
revision_in() { sed -nE "s/^$1([0-9]+)\r?$/\1/p"; }
set_revision() { # <file> <line prefix> <number>: working tree and index
  local file=$1 expr="s/^($2)[0-9]+/\1$3/" mode blob
  sed -i -E "$expr" "$file"
  mode=$(git ls-files --stage -- "$file" | cut -d' ' -f1)
  blob=$(git show ":$file" | sed -E "$expr" | git hash-object -w --stdin)
  git update-index --cacheinfo "$mode,$blob,$file"
}

bridge=$(revision_in "$go_line" <"$go_file")
wanted=$(revision_in "$ha_line" <"$ha_file")
if [[ -z $bridge || -z $wanted ]]; then
  echo "::error::no revision found in $go_file or $ha_file"
  exit 1
fi
if [[ $wanted != "$bridge" ]]; then
  echo "::error file=$ha_file::BRIDGE_REVISION ($wanted) must equal the bridge's revision ($bridge) in $go_file"
  exit 1
fi

base=${1:-}
if [[ -z ${base//0/} ]]; then
  echo "Bridge revision $bridge (no base commit to compare with)"
  exit 0
fi
git cat-file -e "$base^{commit}" 2>/dev/null || {
  echo "::error::base commit $base not found (a full clone is needed)"
  exit 1
}
previous=$(git show "$base:$go_file" 2>/dev/null | revision_in "$go_line" || true)
changed=$({
  git diff --name-only "$base" -- cmd internal
  git ls-files --others --exclude-standard -- cmd internal
} | grep -E '\.go$' | grep -Ev '_test\.go$|/netvuetest/' || true)
if [[ -n $changed ]] && ((bridge <= ${previous:-0})); then
  if ((fix)); then
    next=$((${previous:-0} + 1))
    set_revision "$go_file" "$go_line" "$next"
    set_revision "$ha_file" "$ha_line" "$next"
    echo "Bridge code changed: revision raised to $next ($go_file, $ha_file)"
    exit 0
  fi
  echo "::error file=$go_file::The bridge's code changed: raise its revision ($bridge) in $go_file, and BRIDGE_REVISION in $ha_file to the same number (the pre-commit hook does it: git config core.hooksPath .githooks)"
  printf '%s\n' "$changed"
  exit 1
fi
echo "Bridge revision $bridge (${previous:-none} at ${base:0:12})"
