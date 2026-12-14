#!/usr/bin/env bash

# Antigravity CLI configuration, global rules, hooks, MCP servers, skills, and custom agents.

merge_antigravity_settings() {
  local template=$1 target=$2
  [ -f "$template" ] || return 1
  mkdir -p -- "$(dirname -- "$target")" || return

  python3 - "$template" "$target" <<'PY'
import json
import os
import stat
import sys
import tempfile

template_path, target_path = sys.argv[1], sys.argv[2]

with open(template_path, encoding="utf-8") as handle:
    managed = json.load(handle)

existing = {}
if os.path.exists(target_path):
    try:
        with open(target_path, encoding="utf-8") as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            existing = loaded
    except (OSError, ValueError):
        existing = {}

merged = dict(existing)
for key, value in managed.items():
    if key == "permissions" and isinstance(value, dict):
        current_perms = existing.get("permissions")
        perms = dict(current_perms) if isinstance(current_perms, dict) else {}
        for bucket in ("allow", "ask", "deny"):
            if bucket not in value:
                continue
            combined = []
            seen = set()
            existing_items = perms.get(bucket)
            if isinstance(existing_items, list):
                for item in existing_items:
                    if isinstance(item, str) and item not in seen:
                        seen.add(item)
                        combined.append(item)
            for item in value[bucket]:
                if isinstance(item, str) and item not in seen:
                    seen.add(item)
                    combined.append(item)
            perms[bucket] = combined
        merged["permissions"] = perms
    else:
        merged[key] = value

rendered = json.dumps(merged, indent=2, sort_keys=True) + "\n"
if os.path.isfile(target_path) and not os.path.islink(target_path):
    try:
        with open(target_path, encoding="utf-8") as handle:
            if handle.read() == rendered:
                os.chmod(target_path, 0o600)
                sys.exit(0)
    except OSError:
        pass

parent = os.path.dirname(target_path) or "."
fd, tmp_path = tempfile.mkstemp(prefix=".settings.", suffix=".tmp", dir=parent)
try:
    os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(rendered)
    os.replace(tmp_path, target_path)
except Exception:
    try:
        os.unlink(tmp_path)
    except OSError:
        pass
    raise
PY
}

configure_antigravity() {
  local os_name=${SETUP_OS:-$(uname -s)}
  local mcp_source="$CONFIGS_DIR/antigravity/mcp_config-other.json"
  local repo_entry entry_name
  local -a links=()

  if [ "$os_name" = Darwin ]; then
    mcp_source="$CONFIGS_DIR/antigravity/mcp_config-macos.json"
  fi

  install_link "$CONFIGS_DIR/claude/CLAUDE.md" "$HOME/.gemini/config/AGENTS.md" || return
  install_link "$mcp_source" "$HOME/.gemini/config/mcp_config.json" || return
  install_link "$CONFIGS_DIR/antigravity/hooks.json" "$HOME/.gemini/config/hooks.json" || return
  install_link "$CONFIGS_DIR/antigravity/hooks/antigravity-hook.py" "$HOME/.gemini/config/hooks/antigravity-hook.py" || return

  mkdir -p "$HOME/.gemini/config/skills" "$HOME/.gemini/config/agents" || return
  for repo_entry in "$CONFIGS_DIR"/claude/skills/*; do
    [ -e "$repo_entry" ] || continue
    entry_name=${repo_entry##*/}
    links+=("$repo_entry" "$HOME/.gemini/config/skills/$entry_name")
  done
  for repo_entry in "$CONFIGS_DIR"/claude/agents/*.md; do
    [ -e "$repo_entry" ] || continue
    entry_name=${repo_entry##*/}
    links+=("$repo_entry" "$HOME/.gemini/config/agents/$entry_name")
  done
  if [ "${#links[@]}" -gt 0 ]; then
    install_links "${links[@]}" || return
  fi

  for repo_entry in "$HOME/.gemini/config/skills/"* "$HOME/.gemini/config/agents/"*; do
    [ -L "$repo_entry" ] && [ ! -e "$repo_entry" ] && rm -- "$repo_entry"
  done

  merge_antigravity_settings \
    "$CONFIGS_DIR/antigravity/settings.json" \
    "$HOME/.gemini/antigravity-cli/settings.json"
}
