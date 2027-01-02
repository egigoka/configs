#!/usr/bin/env bash

# Check the registry every run, but reinstall only changed or incomplete CLIs.
# "name@6" follows the newest release of that line instead of latest.
install_latest_npm_packages() {
  local root request package spec latest
  local pending=()
  root=$(npm root -g 2>/dev/null) || root=

  for request in "$@"; do
    package=$request
    spec=latest
    # A leading @ is a scope, not a version.
    case "$request" in
      ?*@*) package=${request%@*}; spec=${request##*@} ;;
    esac
    latest=
    if [ -n "$root" ] && [ -f "$root/$package/package.json" ]; then
      latest=$(npm view "$package@$spec" version 2>/dev/null) || latest=
      # A range prints one "name@1.2.3 '1.2.3'" line per match, newest last.
      latest=${latest##* }
      latest=${latest//\'/}
    fi
    if [ -n "$latest" ] && python3 - "$root/$package" "$latest" <<'PY'
import json
import os
import pathlib
import shutil
import sys

directory = pathlib.Path(sys.argv[1])
try:
    package = json.loads((directory / "package.json").read_text())
    if package["version"] != sys.argv[2]:
        sys.exit(1)
    binaries = package["bin"]
    if isinstance(binaries, str):
        binaries = {directory.name: binaries}
    if not isinstance(binaries, dict) or not binaries:
        sys.exit(1)
    for name, relative_path in binaries.items():
        target = directory / relative_path
        command = shutil.which(name)
        if not command or not os.access(target, os.X_OK) or not os.path.samefile(command, target):
            sys.exit(1)
except (OSError, ValueError, KeyError, TypeError):
    sys.exit(1)
PY
    then
      printf '%s %s is current, skipping installation\n' "$package" "$latest"
    else
      pending+=("$package@$spec")
    fi
  done

  if [ "${#pending[@]}" -gt 0 ]; then
    npm install --global "${pending[@]}"
  fi
}
