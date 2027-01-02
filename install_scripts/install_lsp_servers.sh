#!/usr/bin/env bash
# Install/update language servers used across ~/Developer and ~/configs plus cclsp MCP.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIGS_DIR=${1:-"$(cd "$SCRIPT_DIR/.." && pwd)"}
SETUP_OS=${SETUP_OS:-$(uname -s)}
ARCH=$(uname -m)

# shellcheck source=install_scripts/epm.sh
source "$SCRIPT_DIR/epm.sh"
# shellcheck source=install_scripts/github_release.sh
source "$SCRIPT_DIR/github_release.sh"
# shellcheck source=install_scripts/npm_packages.sh
source "$SCRIPT_DIR/npm_packages.sh"
# shellcheck source=install_scripts/setup/packages.sh
source "$SCRIPT_DIR/setup/packages.sh"

for dir in \
  "$HOME/.local/bin" \
  "$HOME/go/bin" \
  "$HOME/.cargo/bin" \
  "$HOME/.npm-global/bin" \
  "/opt/homebrew/opt/llvm/bin" \
  "/opt/homebrew/bin" \
  "/usr/local/bin"
do
  [ -d "$dir" ] && case ":$PATH:" in *":$dir:"*) ;; *) PATH="$PATH:$dir" ;; esac
done
export PATH
mkdir -p "$HOME/.local/bin" "$HOME/.local/share"

have_bin() {
  command -v "$1" >/dev/null 2>&1
}

is_alpine() {
  [ "$SETUP_OS" = Linux ] && { [ -f /etc/alpine-release ] || [ "${ID:-}" = alpine ]; }
}

download_file() {
  curl --fail --location --silent --show-error --connect-timeout 15 --max-time 180 "$1" -o "$2"
}

install_npm_lsps() {
  if ! have_bin npm; then
    printf 'npm not found; skipping npm LSP servers and cclsp\n' >&2
    return 0
  fi
  if ! [ -w "$(npm root -g 2>/dev/null || printf '/nonexistent')" ]; then
    npm config set prefix "$HOME/.local"
  fi
  # TypeScript 7 has no tsserver.js, which typescript-language-server needs.
  install_latest_npm_packages \
    cclsp \
    typescript@6 \
    typescript-language-server \
    pyright \
    bash-language-server \
    fish-lsp
}

install_clangd_lsp() {
  if have_bin clangd || { [ "$SETUP_OS" = Darwin ] && [ -x /opt/homebrew/opt/llvm/bin/clangd ]; }; then
    return 0
  fi
  case "$SETUP_OS" in
    Darwin) install_if_missing llvm ;;
    Linux)
      [ -f /etc/os-release ] && . /etc/os-release
      case "${ID:-}" in
        rocky) install_if_missing clang-tools-extra ;;
        alpine) install_if_missing clang-extra-tools ;;
        nixos|steamos) printf 'clangd is managed declaratively via nix/home.nix\n' ;;
        *) install_if_missing clangd ;;
      esac
      ;;
  esac
}

install_gopls_lsp() {
  if have_bin gopls || [ -x "$HOME/go/bin/gopls" ]; then
    return 0
  fi
  if have_bin go; then
    go install golang.org/x/tools/gopls@latest
  elif [ "$SETUP_OS" = Darwin ] || [ "${ID:-}" != nixos ]; then
    install_if_missing gopls || printf 'Warning: gopls not installed (install Go or gopls)\n' >&2
  fi
}

install_rust_analyzer_lsp() {
  if rust-analyzer --version >/dev/null 2>&1 || [ -x "$HOME/.local/bin/rust-analyzer" ]; then
    return 0
  fi
  # rustup has a rust-analyzer command that fails until the component is installed.
  if have_bin rust-analyzer && have_bin rustup && rustup component add rust-analyzer; then
    return 0
  fi
  if is_alpine; then
    install_if_missing rust-analyzer || printf 'Warning: rust-analyzer not installed\n' >&2
    return 0
  fi
  local target="" tag="" tmp=""
  case "$SETUP_OS:$ARCH" in
    Darwin:arm64) target="aarch64-apple-darwin" ;;
    Darwin:x86_64) target="x86_64-apple-darwin" ;;
    Linux:x86_64) target="x86_64-unknown-linux-gnu" ;;
    Linux:aarch64|Linux:arm64) target="aarch64-unknown-linux-gnu" ;;
  esac
  if [ -n "$target" ] && tag=$(github_release_tag rust-lang/rust-analyzer); then
    tmp=$(mktemp -d) || return 1
    if download_file "https://github.com/rust-lang/rust-analyzer/releases/download/${tag}/rust-analyzer-${target}.gz" "$tmp/ra.gz" &&
      gunzip -c "$tmp/ra.gz" > "$tmp/rust-analyzer"; then
      chmod +x "$tmp/rust-analyzer"
      mv "$tmp/rust-analyzer" "$HOME/.local/bin/rust-analyzer"
      rm -rf "$tmp"
      return 0
    fi
    rm -rf "$tmp"
  fi
  if have_bin rustup; then
    rustup component add rust-analyzer && return 0
  fi
  install_if_missing rust-analyzer || printf 'Warning: rust-analyzer not installed\n' >&2
}

install_lua_lsp() {
  if have_bin lua-language-server || [ -x "$HOME/.local/bin/lua-language-server" ]; then
    return 0
  fi
  if is_alpine; then
    install_if_missing lua-language-server || printf 'Warning: lua-language-server not installed\n' >&2
    return 0
  fi
  local platform="" tag="" tmp="" dest="$HOME/.local/share/lua-language-server"
  case "$SETUP_OS:$ARCH" in
    Darwin:arm64) platform="darwin-arm64" ;;
    Darwin:x86_64) platform="darwin-x64" ;;
    Linux:x86_64) platform="linux-x64" ;;
    Linux:aarch64|Linux:arm64) platform="linux-arm64" ;;
  esac
  if [ -n "$platform" ] && tag=$(github_release_tag LuaLS/lua-language-server); then
    tmp=$(mktemp -d) || return 1
    if download_file "https://github.com/LuaLS/lua-language-server/releases/download/${tag}/lua-language-server-${tag}-${platform}.tar.gz" "$tmp/lua.tar.gz" &&
      mkdir -p "$tmp/extract" && tar -xzf "$tmp/lua.tar.gz" -C "$tmp/extract" &&
      [ -x "$tmp/extract/bin/lua-language-server" ]; then
      rm -rf "$dest"
      mv "$tmp/extract" "$dest"
      rm -f "$HOME/.local/bin/lua-language-server"
      printf '#!/bin/sh\nexec "%s/bin/lua-language-server" "$@"\n' "$dest" > "$HOME/.local/bin/lua-language-server"
      chmod +x "$HOME/.local/bin/lua-language-server"
      rm -rf "$tmp"
      return 0
    fi
    rm -rf "$tmp"
  fi
  install_if_missing lua-language-server || printf 'Warning: lua-language-server not installed\n' >&2
}

write_kotlin_wrapper() {
  # Gradle cannot sync an Android project without an SDK path, and git worktrees
  # have no local.properties because it is ignored.
  rm -f "$HOME/.local/bin/kotlin-lsp"
  cat > "$HOME/.local/bin/kotlin-lsp" <<EOF
#!/bin/sh
if [ -z "\${ANDROID_HOME:-}\${ANDROID_SDK_ROOT:-}" ]; then
  for sdk in "\$HOME/Library/Android/sdk" "\$HOME/Android/Sdk"; do
    if [ -d "\$sdk" ]; then
      export ANDROID_HOME="\$sdk"
      break
    fi
  done
fi
exec "$1/bin/intellij-server" "\$@"
EOF
  chmod +x "$HOME/.local/bin/kotlin-lsp"
}

install_kotlin_lsp() {
  # Older installs linked the server directly, without the SDK lookup.
  if [ -L "$HOME/.local/bin/kotlin-lsp" ] && [ -x "$HOME/.local/share/kotlin-lsp/bin/intellij-server" ]; then
    write_kotlin_wrapper "$HOME/.local/share/kotlin-lsp"
  fi
  if have_bin kotlin-lsp || [ -x "$HOME/.local/bin/kotlin-lsp" ]; then
    return 0
  fi
  local tag="" ver="" suffix="" ext="" tmp="" dest="$HOME/.local/share/kotlin-lsp"
  case "$SETUP_OS:$ARCH" in
    Darwin:arm64) suffix="-aarch64"; ext="sit" ;;
    Darwin:x86_64) suffix=""; ext="sit" ;;
    Linux:aarch64|Linux:arm64) suffix="-aarch64"; ext="tar.gz" ;;
    Linux:x86_64) suffix=""; ext="tar.gz" ;;
    *) return 0 ;;
  esac
  if tag=$(github_release_tag Kotlin/kotlin-lsp); then
    ver=${tag#kotlin-lsp/v}
    tmp=$(mktemp -d) || return 1
    mkdir -p "$tmp/out"
    local url="https://download.jetbrains.com/language-server/kotlin-server/${ver}/kotlin-server-${ver}${suffix}.${ext}"
    if download_file "$url" "$tmp/kotlin.${ext}" &&
      { [ "$ext" = sit ] && unzip -q "$tmp/kotlin.${ext}" -d "$tmp/out" || tar -xzf "$tmp/kotlin.${ext}" -C "$tmp/out"; } &&
      [ -x "$tmp/out/kotlin-server-${ver}/bin/intellij-server" ]; then
      rm -rf "$dest"
      mv "$tmp/out/kotlin-server-${ver}" "$dest"
      write_kotlin_wrapper "$dest"
      rm -rf "$tmp"
      return 0
    fi
    rm -rf "$tmp"
  fi
  printf 'Warning: kotlin-lsp could not be installed automatically\n' >&2
}

java_major_version() {
  have_bin java || return 1
  local raw=""
  raw=$(java -version 2>&1 | sed -n 's/.*version "\([^"]*\)".*/\1/p' | head -n 1)
  case "$raw" in
    1.*) printf '%s\n' "${raw#1.}" | cut -d. -f1 ;;
    [0-9]*) printf '%s\n' "$raw" | cut -d. -f1 | cut -d- -f1 ;;
    *) return 1 ;;
  esac
}

install_bsl_lsp() {
  if have_bin bsl-language-server || [ -x "$HOME/.local/bin/bsl-language-server" ]; then
    return 0
  fi
  local java_ver=""
  java_ver=$(java_major_version 2>/dev/null || true)
  if ! [ -n "$java_ver" ] || ! [ "$java_ver" -ge 21 ] 2>/dev/null; then
    printf 'Java 21+ not found (got: %s); skipping bsl-language-server (1C BSL) install\n' "${java_ver:-none}" >&2
    return 0
  fi
  local tag="" ver="" dest="$HOME/.local/share/bsl-language-server"
  if tag=$(github_release_tag 1c-syntax/bsl-language-server); then
    ver=${tag#v}
    mkdir -p "$dest" || return 1
    local tmp="$dest/.bsl-language-server-exec.jar.tmp"
    if download_file "https://github.com/1c-syntax/bsl-language-server/releases/download/${tag}/bsl-language-server-${ver}-exec.jar" "$tmp"; then
      mv "$tmp" "$dest/bsl-language-server-exec.jar"
      rm -f "$HOME/.local/bin/bsl-language-server"
      printf '#!/bin/sh\nexec java -jar "%s/bsl-language-server-exec.jar" "$@"\n' "$dest" > "$HOME/.local/bin/bsl-language-server"
      chmod +x "$HOME/.local/bin/bsl-language-server"
      return 0
    fi
    rm -f "$tmp"
  fi
  printf 'Warning: bsl-language-server could not be installed automatically\n' >&2
}

install_nil_lsp() {
  if have_bin nil || [ -x "$HOME/.cargo/bin/nil" ]; then
    return 0
  fi
  if [ "$SETUP_OS" = Linux ]; then
    [ -f /etc/os-release ] && . /etc/os-release
    if [ "${ID:-}" = nixos ] || [ "${ID:-}" = steamos ]; then
      printf 'nil is managed declaratively via nix/home.nix\n'
      return 0
    fi
  fi
  if have_bin nix && have_bin cargo && have_bin git; then
    local tmp=""
    tmp=$(mktemp -d) || return 1
    if git clone --depth 1 https://github.com/oxalica/nil.git "$tmp/nil" &&
      cargo install --locked --path "$tmp/nil/crates/nil"; then
      rm -rf "$tmp"
      return 0
    fi
    rm -rf "$tmp"
    printf 'Warning: nil Nix LSP install failed\n' >&2
  fi
}

install_claude_lsp_plugins() {
  have_bin claude || return 0
  local plugins=(
    swift-lsp clangd-lsp gopls-lsp pyright-lsp
    typescript-lsp rust-analyzer-lsp kotlin-lsp lua-lsp
  )
  local missing=()
  if [ -f "$HOME/.claude/plugins/installed_plugins.json" ]; then
    local installed
    installed=$(python3 - "$HOME/.claude/plugins/installed_plugins.json" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    print(" ".join((data.get("plugins") or {}).keys()))
except (OSError, ValueError, AttributeError):
    pass
PY
    )
    local p
    for p in "${plugins[@]}"; do
      case " $installed " in
        *" ${p}@claude-plugins-official "*) ;;
        *) missing+=("$p") ;;
      esac
    done
  else
    missing=("${plugins[@]}")
  fi

  [ "${#missing[@]}" -gt 0 ] || return 0
  for p in "${missing[@]}"; do
    claude plugin install "${p}@claude-plugins-official" ||
      printf 'Warning: failed to install Claude plugin %s\n' "$p" >&2
  done
}

main() {
  install_npm_lsps || return
  install_clangd_lsp || true
  install_gopls_lsp || true
  install_rust_analyzer_lsp || true
  install_lua_lsp || true
  install_kotlin_lsp || true
  install_bsl_lsp || true
  install_nil_lsp || true
  if [ "$SETUP_OS" = Darwin ] && ! have_bin sourcekit-lsp; then
    printf 'sourcekit-lsp not found; install Xcode or Swift toolchain for Swift LSP\n' >&2
  fi
  install_claude_lsp_plugins || true
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
