#!/usr/bin/env bash

configure_git_defaults() {
  git config --global user.name egigoka
  git config --global user.email egigoka@gmail.com
  git config --global pull.rebase true
  git -C "$CONFIGS_DIR" config core.hooksPath hooks
  git -C "$CONFIGS_DIR" config filter.codex-projects.clean hooks/filter-codex-projects

  # Global hooks from `ggshield install -m global`: scan through secret-scan, which has the gitleaks fallback.
  local hooks_dir hook
  install_link "$CONFIGS_DIR/scripts/secret-scan.sh" "$HOME/.local/bin/secret-scan" || return
  [ -x "$HOME/.local/bin/secret-scan" ] || { echo "$HOME/.local/bin/secret-scan is not executable." >&2; return 1; }
  hooks_dir=$(git config --global core.hooksPath || true)
  if [[ "$hooks_dir" == */ggshield/git-hooks ]]; then
    for hook in "$hooks_dir/pre-commit" "$hooks_dir/pre-push"; do
      [ ! -f "$hook" ] || perl -pi -e 's{(^|\|)(\s*)ggshield secret scan (?=pre-)}{$1$2"\$HOME/.local/bin/secret-scan" }' "$hook"
    done
  fi
}
