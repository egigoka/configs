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

# gitleaks reads the output of git, so color codes would hide every commit from it.
export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=color.ui GIT_CONFIG_VALUE_0=false GIT_CONFIG_KEY_1=color.diff GIT_CONFIG_VALUE_1=false

scan() {
  local report status
  report=$(gitleaks git --no-banner --redact --verbose "$@" . 2>&1 </dev/null)
  status=$?
  printf '%s\n' "$report" >&2
  # When git fails, gitleaks logs an error but still exits 0 with "no leaks found".
  [ "$status" -eq 0 ] && [[ "$report" != *ERR* ]]
}

if [ "$hook" = pre-commit ]; then
  scan --pre-commit --staged
  exit
fi

# Skip only commits that the remote has now. Local tracking refs can be out of date.
if ! known=$(git ls-remote --heads --tags "$2" | cut -f1 | git cat-file --batch-check='%(objectname) %(objecttype)'); then
  echo "secret-scan: Cannot read the refs of the remote. Nothing was scanned." >&2
  exit 1
fi
known=$(awk '$2 == "commit" { printf " %s", $1 }' <<<"$known")
result=0
while read -r _ local_sha _; do
  [[ "$local_sha" =~ ^0*$ ]] && continue # Deleted ref
  # -m shows the changes in merge commits too.
  scan --log-opts="-m $local_sha${known:+ --not$known}" || result=1
done <<<"$refs"
exit "$result"
