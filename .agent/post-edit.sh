#!/usr/bin/env bash
# Fast per-file post-edit validation for ~/configs (runs via agent-hook PostToolUse).
# Validates Python, JSON, TOML, Shell, and JS syntax in <100ms per file.
set -uo pipefail

EXIT_CODE=0

for file in "$@"; do
  [ -f "$file" ] || continue
  ext="${file##*.}"

  case "$ext" in
    py)
      if ! python3 -m py_compile "$file" 2>&1; then
        echo "SYNTAX: Python syntax error in $file — fix before continuing." >&2
        EXIT_CODE=1
      fi
      ;;
    json)
      if ! python3 -m json.tool "$file" >/dev/null 2>&1; then
        python3 -m json.tool "$file" >/dev/null 2>&1 || python3 -c "import json,sys; json.load(open(sys.argv[1]))" "$file" 2>&1
        echo "SYNTAX: Invalid JSON in $file — fix before continuing." >&2
        EXIT_CODE=1
      fi
      ;;
    toml)
      if ! python3 -c "import tomllib,sys; tomllib.load(open(sys.argv[1],'rb'))" "$file" 2>&1; then
        echo "SYNTAX: Invalid TOML in $file — fix before continuing." >&2
        EXIT_CODE=1
      fi
      ;;
    sh|bash)
      if ! bash -n "$file" 2>&1; then
        echo "SYNTAX: Shell syntax error in $file — fix before continuing." >&2
        EXIT_CODE=1
      fi
      ;;
    js|mjs|cjs)
      if command -v node >/dev/null 2>&1; then
        if ! node --check "$file" 2>&1; then
          echo "SYNTAX: JS syntax error in $file — fix before continuing." >&2
          EXIT_CODE=1
        fi
      fi
      ;;
  esac
done

exit "$EXIT_CODE"
