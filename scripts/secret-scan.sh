#!/usr/bin/env bash
# Secret scan for git hooks. Runs ggshield. When GitGuardian has no API quota left, runs gitleaks instead.
# Usage: secret-scan.sh pre-commit|pre-push [git hook arguments]
set -uo pipefail

hook=$1
shift
refs=""
[ "$hook" = pre-push ] && refs=$(cat)

output=$(printf '%s' "${refs:+$refs$'\n'}" | ggshield secret scan "$hook" "$@" 2>&1)
status=$?
# ggshield exits 1 when it finds a secret, and 128 when it cannot scan.
if [ "$status" -ne 128 ] || [[ "$output" != *"no more API calls available"* ]]; then
  [ -n "$output" ] && printf '%s\n' "$output" >&2
  exit "$status"
fi
if ! command -v gitleaks >/dev/null 2>&1; then
  echo "secret-scan: GitGuardian has no API quota left and gitleaks is not installed. Nothing was scanned." >&2
  exit 1
fi
echo "secret-scan: GitGuardian has no API quota left. Scanning with gitleaks." >&2

scan() { gitleaks git --no-banner --redact --verbose "$@" . </dev/null >&2; }

if [ "$hook" = pre-commit ]; then
  scan --pre-commit --staged
  exit
fi

# Scan commits that this remote does not have. For a push to a URL, skip commits that any remote has.
known="--remotes"
git config "remote.$1.url" >/dev/null && known="--remotes=$1"
result=0
while read -r _ local_sha _; do
  [[ "$local_sha" =~ ^0*$ ]] && continue # Deleted ref
  # gitleaks reports "no leaks" when git fails, so check the range first.
  commits=$(git rev-list "$local_sha" --not "$known") || result=1
  [ -z "$commits" ] || scan --log-opts="$local_sha --not $known" || result=1
done <<<"$refs"
exit "$result"
