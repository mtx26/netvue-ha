#!/usr/bin/env bash
# Local mirror of the fast CI checks (.github/workflows/ci.yml), selected by changed files.
#
# Usage: check.sh [quick|full] [--base <ref>]
#   quick (default)  areas touched by uncommitted changes, or by the branch since
#                    <ref> with --base; every area when nothing changed
#   full             every area, go test -race ./... and short fuzzing
# Go integration tests (FFmpeg/MediaMTX, E2E) run in CI only: on Windows they fail
# for environment reasons. Only failing output is printed. Exit status 1 when a
# step failed, 2 on usage error.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)" || exit 2

mode=quick base=
while [ $# -gt 0 ]; do
  case $1 in
    quick | full) mode=$1 ;;
    --base) [ $# -ge 2 ] || { echo "--base needs a git ref" >&2; exit 2; }; base=$2; shift ;;
    *) echo "usage: check.sh [quick|full] [--base <ref>]" >&2; exit 2 ;;
  esac
  shift
done

if [ -n "$base" ]; then
  changed=$(git diff --name-only "$(git merge-base "$base" HEAD)" 2>/dev/null) || exit 2
else
  changed=$(git diff --name-only HEAD 2>/dev/null)
fi
changed=$(printf '%s\n%s\n' "$changed" "$(git ls-files --others --exclude-standard)" | sed '/^$/d' | sort -u)
touched() { grep -Eq "$1" <<<"$changed"; }

if [ "$mode" = full ] || [ -z "$changed" ]; then
  everything=1 areas=" go ha card workflows deploy"
else
  everything=0 areas=
  touched '\.go$|^go\.(mod|sum)$|/testdata/|^scripts/ci/' && areas+=" go"
  ha_files=$(grep '^custom_components/' <<<"$changed" | grep -v '/frontend/')
  { [ -n "$ha_files" ] || touched '^tests/.*\.py$|^tests/requirements|^scripts/.*\.py$'; } && areas+=" ha"
  touched '^custom_components/netvue_local/frontend/|^tests/frontend/' && areas+=" card"
  touched '^\.github/workflows/' && areas+=" workflows"
  touched '^deployment/|^Dockerfile$|^\.dockerignore$|^tests/test_portainer_config\.py$' && areas+=" deploy"
fi
has() { [[ $areas == *" $1"* ]]; }

results=() failed=0
skip_pattern='--- SKIP|[1-9][0-9]* skipped|# skipped [1-9]'
step() { # step <name> <command...>: run quietly, print the output only on failure
  local name=$1 log start=$SECONDS
  shift
  log=$(mktemp)
  if "$@" >"$log" 2>&1; then
    if grep -Eq -- "$skip_pattern" "$log"; then
      results+=("ok    $name ($((SECONDS - start))s) - skipped tests, see above")
      grep -E -- "$skip_pattern" "$log" | head -n 20
    else
      results+=("ok    $name ($((SECONDS - start))s)")
    fi
  else
    failed=1
    results+=("FAIL  $name ($((SECONDS - start))s)")
    echo "----- FAIL: $name"
    grep -Ev '^(ok |\? )' "$log" | tail -n 150
  fi
  rm -f "$log"
}

ha_python() { # NETVUE_HA_PYTHON when set, else the first interpreter importing Home Assistant and pytest
  local c candidates=(.venv*/Scripts/python.exe .venv*/bin/python .venv*/bin/python.exe python3 python)
  [ -n "${NETVUE_HA_PYTHON:-}" ] && candidates=("$NETVUE_HA_PYTHON")
  for c in "${candidates[@]}"; do
    { [ -x "$c" ] || command -v "$c" >/dev/null 2>&1; } || continue
    "$c" -c 'import homeassistant, pytest' >/dev/null 2>&1 && { echo "$c"; return 0; }
  done
  return 1
}
gofmt_check() { # CRLF-tolerant: core.autocrlf checkouts are not a formatting error
  local f bad=0
  for f in "$@"; do
    [ -n "$(tr -d '\r' <"$f" | gofmt -l 2>&1)" ] && { echo "not gofmt-formatted: $f"; bad=1; }
  done
  return $bad
}

echo "== check.sh $mode - areas:${areas:- none} ($(sed '/^$/d' <<<"$changed" | wc -l) changed file(s))"

if has go; then
  if [ "$everything" = 1 ]; then go_files=$(git ls-files '*.go'); else
    go_files=$(grep '\.go$' <<<"$changed" | while read -r f; do [ -f "$f" ] && echo "$f"; done); fi
  # shellcheck disable=SC2086 # file and package lists are newline-separated paths without spaces
  [ -n "$go_files" ] && step gofmt gofmt_check $go_files
  step "go vet" go vet ./...
  step "go test" go test ./...
  if [ "$(go env CGO_ENABLED)" = 1 ] && command -v "$(go env CC)" >/dev/null; then
    if [ "$everything" = 1 ] || touched '^go\.(mod|sum)$' || [ -z "$go_files" ]; then race_pkgs=./...; else
      race_pkgs=$(xargs -r -n 1 dirname <<<"$go_files" | sort -u | sed 's|^|./|'); fi
    # shellcheck disable=SC2086
    step "go test -race $(echo $race_pkgs)" go test -race $race_pkgs
  else
    results+=("skip  go test -race (cgo or C compiler unavailable)")
  fi
  [ "$mode" = full ] && step "fuzz 10000x per target" bash scripts/ci/fuzz.sh 10000x
fi

if has ha || has deploy; then
  if py=$(ha_python); then
    if has ha; then
      if command -v ruff >/dev/null; then ruff=(ruff); else ruff=("$py" -m ruff); fi
      step ruff "${ruff[@]}" check --select E4,E7,E9,F --target-version py313 custom_components/netvue_local tests scripts
      # Optional pytest-xdist; more workers make the timing-sensitive HA tests flaky on Windows.
      xdist=()
      "$py" -c 'import xdist' >/dev/null 2>&1 && xdist=(-n 4)
      step "pytest HA${xdist[*]:+ (${xdist[*]})}" "$py" -m pytest -q --show-capture=no --disable-warnings "${xdist[@]}" tests/ha \
        tests/test_home_assistant_integration.py tests/test_home_assistant_webrtc.py tests/test_ha_go_e2e_synthetic.py
    fi
    has deploy && step "Portainer/MediaMTX config" "$py" -m pytest -q tests/test_portainer_config.py
  else
    failed=1
    results+=("FAIL  no Python with homeassistant+pytest (NETVUE_HA_PYTHON=${NETVUE_HA_PYTHON:-unset}; see docs/testing.md)")
  fi
fi

has card && step "card (node --test)" node --test tests/frontend/*.test.mjs

if has workflows; then
  if command -v actionlint >/dev/null; then step actionlint actionlint .github/workflows/*.yml
  else step actionlint go run github.com/rhysd/actionlint/cmd/actionlint@v1.7.7 .github/workflows/*.yml; fi
fi

echo "== summary"
[ ${#results[@]} -gt 0 ] && printf '%s\n' "${results[@]}"
touched '^ai-service/' && echo "note  ai-service/ has no CI tests; its unit tests need onnxruntime (ai-service/requirements.txt)"
has go && echo "note  Go integration tests (FFmpeg, MediaMTX, E2E) skip locally and run in CI"
{ has go || has ha || has deploy; } &&
  echo "note  CI only: Docker image smoke test, Portainer stack render, HA<->Go E2E in Docker containers"
[ -z "$areas" ] && echo "no CI-checked area touched"
exit $failed
