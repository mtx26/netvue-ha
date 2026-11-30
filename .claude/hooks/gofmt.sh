#!/usr/bin/env bash
# PostToolUse (Edit|Write): gofmt the edited Go file. A syntax error is sent
# back to Claude (exit 2) so it is fixed immediately; other files are ignored.
py=$(command -v python3 || command -v python) || exit 0
file=$("$py" -c 'import json, sys; print(json.load(sys.stdin).get("tool_input", {}).get("file_path", ""))' 2>/dev/null) || exit 0
case $file in *.go) ;; *) exit 0 ;; esac
[ -f "$file" ] || exit 0
if ! out=$(gofmt -w "$file" 2>&1); then
  echo "gofmt: $out" >&2
  exit 2
fi
