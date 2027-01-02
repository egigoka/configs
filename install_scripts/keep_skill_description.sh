#!/usr/bin/env bash
# Usage: keep_skill_description.sh INSTALLED_SKILL_MD NEW_SKILL_MD
# Put the installed description into the new file. Ours are shorter, and every session loads them.

set -eu

description=$(grep -m1 '^description: ' "$1" 2>/dev/null) || exit 0
DESCRIPTION="$description" awk '
  !done && /^description: / { print ENVIRON["DESCRIPTION"]; done = 1; next }
  { print }
' "$2" > "$2.new"
mv "$2.new" "$2"
