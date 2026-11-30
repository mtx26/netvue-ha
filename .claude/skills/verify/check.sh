#!/usr/bin/env bash
# Local mirror of the CI checks (.github/workflows/ci.yml), selected by changed files.
#
# Usage: check.sh [quick|full] [--base <ref>]
#   quick (default)  areas touched by uncommitted changes, or by the branch since
#                    <ref> with --base; every area when nothing changed
#   full             every area, go test -race ./..., short fuzzing and the Go
#                    integration tests with the FFmpeg/MediaMTX found in PATH or tools/
# Only failing output is printed. Exit status 1 when a step failed.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)" || exit 2

mode=quick base=
while [ $# -gt 0 ]; do
  case $1 in
    quick | full) mode=$1 ;;
    --base) base=${2:?--base needs a git ref}; shift ;;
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
touched() { printf '%s\n' "$changed" | grep -Eq "$1"; }

if [ "$mode" = full ] || [ -z "$changed" ]; then
  everything=1 areas=" go ha card workflows deploy"
else
  everything=0 areas=
  touched '\.go$|^go\.(mod|sum)$' && areas+=" go"
  { touched '^tests/.*\.py$|^tests/requirements|^scripts/.*\.py$' ||
    printf '%s\n' "$changed" | grep '^custom_components/' | grep -vq '/frontend/'; } && areas+=" ha"
  touched '^custom_components/netvue_local/frontend/|^tests/frontend/' && areas+=" card"
  touched '^\.github/workflows/' && areas+=" workflows"
  touched '^deployment/|^Dockerfile$' && areas+=" deploy"
fi
has() { [[ $areas == *" $1"* ]]; }

results=() failed=0
step() { # step <name> <command...>: run quietly, print the output only on failure
  local name=$1 log start=$SECONDS skips
  shift
  log=$(mktemp)
  if "$@" >"$log" 2>&1; then
    skips=$(grep -cE -- '--- SKIP|[0-9]+ skipped' "$log")
    results+=("ok    $name ($((SECONDS - start))s)$([ "$skips" -gt 0 ] && echo " - skips reported, see output")")
    [ "$skips" -gt 0 ] && grep -E -- '--- SKIP|[0-9]+ skipped' "$log" | head -n 20
  else
    failed=1
    results+=("FAIL  $name ($((SECONDS - start))s)")
    echo "----- FAIL: $name"
    grep -Ev '^(ok |\? )' "$log" | tail -n 150
  fi
  rm -f "$log"
}

abs() { if command -v cygpath >/dev/null; then cygpath -m "$(realpath "$1")"; else realpath "$1"; fi; }
find_tool() { # PATH first, then tools/ (ignored by Git); Windows needs the .exe build
  local name=$1 found
  case $(uname -s) in MINGW* | MSYS* | CYGWIN*) name+=.exe ;; esac
  found=$(command -v "$name" 2>/dev/null || find tools -maxdepth 5 -type f -name "$name" 2>/dev/null | head -n 1)
  [ -n "$found" ] && abs "$found"
}
ha_python() { # first interpreter able to import Home Assistant and pytest
  local c
  for c in "${NETVUE_HA_PYTHON:-}" .venv*/Scripts/python.exe .venv*/bin/python .venv*/bin/python.exe python3 python; do
    [ -n "$c" ] && { [ -x "$c" ] || command -v "$c" >/dev/null 2>&1; } || continue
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

echo "== check.sh $mode - areas:${areas:- none} ($(printf '%s\n' "$changed" | sed '/^$/d' | wc -l) changed file(s))"

if has go; then
  if [ "$everything" = 1 ]; then go_files=$(git ls-files '*.go'); else
    go_files=$(printf '%s\n' "$changed" | grep '\.go$' | while read -r f; do [ -f "$f" ] && echo "$f"; done); fi
  # shellcheck disable=SC2086 # file and package lists are newline-separated paths without spaces
  [ -n "$go_files" ] && step gofmt gofmt_check $go_files
  step "go vet" go vet ./...
  step "go test" go test ./...
  if [ "$(go env CGO_ENABLED)" = 1 ] && command -v "$(go env CC)" >/dev/null; then
    if [ "$everything" = 1 ] || touched '^go\.(mod|sum)$'; then race_pkgs=./...; else
      race_pkgs=$(printf '%s\n' "$go_files" | xargs -r -n 1 dirname | sort -u | sed 's|^|./|'); fi
    # shellcheck disable=SC2086
    [ -n "$race_pkgs" ] && step "go test -race $(echo $race_pkgs)" go test -race $race_pkgs
  else
    results+=("skip  go test -race (cgo or C compiler unavailable)")
  fi
  if [ "$mode" = full ]; then
    step "fuzz 10000x per target" bash scripts/ci/fuzz.sh 10000x
    ffmpeg=$(find_tool ffmpeg) ffprobe=$(find_tool ffprobe) mediamtx=$(find_tool mediamtx)
    if [ -n "$ffmpeg" ] && [ -n "$ffprobe" ] && [ -n "$mediamtx" ]; then
      step "Go integration (FFmpeg, MediaMTX, E2E)" env NETVUE_REQUIRE_INTEGRATION=1 \
        NETVUE_TEST_FFMPEG="$ffmpeg" NETVUE_TEST_FFMPEG_FULL="$ffmpeg" \
        NETVUE_TEST_FFPROBE="$ffprobe" NETVUE_TEST_MEDIAMTX="$mediamtx" \
        go test -count=1 ./internal/manager ./internal/netvue ./tests/e2e
    else
      results+=("skip  Go integration (FFmpeg, FFprobe or MediaMTX not found)")
    fi
  fi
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
    results+=("FAIL  Python with homeassistant+pytest not found (set NETVUE_HA_PYTHON; see docs/testing.md)")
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
{ has go || has ha || has deploy; } &&
  echo "note  CI only: Docker image smoke test, Portainer stack render, HA<->Go E2E in Docker containers"
[ -z "$areas" ] && echo "nothing to check (documentation only)"
exit $failed
