#!/usr/bin/env bash
# Secret scan for git hooks. Runs ggshield. When GitGuardian has no API quota left, runs gitleaks instead.
# Usage: secret-scan.sh pre-commit|pre-push [git hook arguments]
set -uo pipefail

# Cron jobs and services start git with a short PATH.
PATH="$PATH:$HOME/.local/bin:${HOMEBREW_PREFIX:-/opt/homebrew}/bin"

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

# List the commits to scan.
if [ "$hook" = pre-commit ]; then
  # Put the staged files in a commit that no branch has.
  parent=$(git rev-parse --quiet --verify HEAD)
  commits=$(git write-tree) && commits=$(git commit-tree "$commits" ${parent:+-p "$parent"} -m staged)
else
  # Skip only commits that the remote has now. Local tracking refs can be out of date.
  if ! known=$(git ls-remote --heads --tags "$2" | cut -f1 | git cat-file --batch-check='%(objectname) %(objecttype)'); then
    echo "secret-scan: Cannot read the refs of the remote. Nothing was scanned." >&2
    exit 1
  fi
  pushed=$(awk '$2 ~ /[^0]/ { print $2 }' <<<"$refs") # A deleted ref has only zeros.
  [ -z "$pushed" ] && exit 0
  # Git pushes the real history, so ignore `git replace` and grafts.
  commits=$({ printf '%s\n' "$pushed"; awk '$2 == "commit" { print "^" $1 }' <<<"$known"; } |
    GIT_GRAFT_FILE=/dev/null git -c advice.graftFileDeprecated=false --no-replace-objects rev-list --stdin)
fi || { echo "secret-scan: Cannot list the commits. Nothing was scanned." >&2; exit 1; }

# gitleaks reads the output of `git log`, and git settings or attributes can hide changes from that output.
# Thus gitleaks gets an empty repository that has no settings and reads the objects of this one.
clean=$(mktemp -d) || exit 1
trap 'rm -rf "$clean"' EXIT
objects=$(cd "$(git rev-parse --git-path objects)" && pwd) || exit 1
shallow=$(git rev-parse --git-path shallow)
format=$(git rev-parse --show-object-format)
unset "${!GIT_@}" # Every variable that starts with GIT_
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1
git init -q --bare --template= -b main --object-format="$format" "$clean" && git -C "$clean" config core.attributesFile /dev/null || exit 1
[ ! -f "$shallow" ] || cp "$shallow" "$clean/shallow" || exit 1
[ ! -f .gitleaks.toml ] || export GITLEAKS_CONFIG="${GITLEAKS_CONFIG:-$PWD/.gitleaks.toml}"

result=0
# Linux permits 128 KiB for one argument, which is about 3000 commits.
batches=$(xargs -n 1000 <<<"$commits") || exit 1
while read -r batch; do
  [ -z "$batch" ] && continue
  # -m shows the changes in merge commits too.
  report=$(GIT_DIR=$clean GIT_OBJECT_DIRECTORY=$objects gitleaks git --no-banner --redact --verbose \
    --log-opts="-m --no-walk=unsorted $batch" "$clean" 2>&1 </dev/null) || result=1
  printf '%s\n' "$report" >&2
  # When git fails, gitleaks logs an error but still exits 0 with "no leaks found".
  [[ "$report" == *ERR* ]] && result=1
done <<<"$batches"
exit "$result"
