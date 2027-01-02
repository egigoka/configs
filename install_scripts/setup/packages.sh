#!/usr/bin/env bash

# Package discovery and cross-platform package preparation.

pkg_installed() {
  local pkg=$1
  case "${SETUP_OS:-$(uname -s)}" in
    Linux)
      if [ -f /etc/os-release ]; then
        . /etc/os-release
        case "$ID" in
          rocky) rpm -q "$pkg" >/dev/null 2>&1 || command -v "$pkg" >/dev/null 2>&1 ;;
          arch) pacman -Qi "$pkg" >/dev/null 2>&1 ;;
          debian|ubuntu|droidian) dpkg -s "$pkg" >/dev/null 2>&1 ;;
          opensuse-tumbleweed|opensuse-leap) rpm -q "$pkg" >/dev/null 2>&1 ;;
          alpine) apk info -e "$pkg" >/dev/null 2>&1 ;;
          nixos)
            grep -q -F "$pkg" /etc/nixos/configuration.nix /etc/nixos/packages.nix 2>/dev/null
            ;;
          *) return 1 ;;
        esac
      else
        return 1
      fi
      ;;
    Darwin)
      if [ "${SETUP_BREW_CACHE_READY:-0}" -eq 0 ]; then
        local formulae casks
        if formulae=$(brew list --formula -1 2>/dev/null) && casks=$(brew list --cask -1 2>/dev/null); then
          SETUP_BREW_PACKAGES="$formulae"$'\n'"$casks"
          SETUP_BREW_CACHE_READY=1
        else
          brew list --formula "$pkg" >/dev/null 2>&1 || brew list --cask "$pkg" >/dev/null 2>&1
          return
        fi
      fi
      case $'\n'"$SETUP_BREW_PACKAGES"$'\n' in
        *$'\n'"$pkg"$'\n'*) return 0 ;;
      esac
      # Inventory names omit aliases such as python3 and nodejs. Resolve cache
      # misses through Homebrew, including packages installed by other tools.
      if brew list --formula "$pkg" >/dev/null 2>&1 || brew list --cask "$pkg" >/dev/null 2>&1; then
        SETUP_BREW_PACKAGES+=$'\n'"$pkg"
        return 0
      fi
      return 1
      ;;
    *)
      return 1
      ;;
  esac
}

install_if_missing() {
  local pkg
  for pkg in "$@"; do
    if pkg_installed "$pkg"; then
      echo "$pkg already installed, skipping"
    else
      install "$pkg" || return
      if [ "${SETUP_BREW_CACHE_READY:-0}" -eq 1 ]; then
        SETUP_BREW_PACKAGES+=$'\n'"$pkg"
      fi
    fi
  done
}

install_bat() {
  command -v bat >/dev/null 2>&1 && return 0
  install_if_missing bat || return
  # Debian and Ubuntu name the command batcat.
  command -v bat >/dev/null 2>&1 || ! command -v batcat >/dev/null 2>&1 ||
    install_link "$(command -v batcat)" "$HOME/.local/bin/bat"
}

install_starship() {
  command -v starship >/dev/null 2>&1 && return 0
  if [ "${ID:-}" != rocky ]; then
    install_if_missing starship
    return
  fi

  # Rocky's default repositories do not ship Starship. Use its official installer.
  local installer result
  installer=$(mktemp) || return
  if curl --fail --location --silent --show-error --connect-timeout 15 --max-time 120 \
    https://raw.githubusercontent.com/starship/starship/master/install/install.sh -o "$installer"; then
    mkdir -p "$HOME/.local/bin" && sh "$installer" --yes --bin-dir "$HOME/.local/bin"
    result=$?
  else
    result=$?
  fi
  rm -f "$installer"
  return "$result"
}

install_cua_runtime_packages() {
  [ "${SETUP_OS:-}" = Linux ] || return 0
  # The upstream binary links XInput and xkbcommon even on headless hosts.
  case "${ID:-}" in
    debian|ubuntu|droidian) install_if_missing libxi6 libxkbcommon0 ;;
    arch) install_if_missing libxi libxkbcommon ;;
    opensuse-*) install_if_missing libXi6 libxkbcommon0 ;;
    rocky) install_if_missing libXi libxkbcommon ;;
    alpine) install_if_missing libxi libxkbcommon ;;
  esac
}

# if no package
install_autojump() {
  local previous_dir=$PWD
  local previous_shell=$SHELL

  git clone --depth 1 https://github.com/wting/autojump.git "$CONFIGS_DIR/autojump" || return
  cd "$CONFIGS_DIR/autojump" || return
  export SHELL=/bin/zsh
  python3 "$CONFIGS_DIR/autojump/install.py"
  rm -rf "$CONFIGS_DIR/autojump"
  cd "$previous_dir" || return
  export SHELL=$previous_shell
}

install_virtualfish() {
  if ! command -v vf >/dev/null 2>&1; then
    uv tool install virtualfish
  fi

  if command -v vf >/dev/null 2>&1; then
    vf install
  elif [ -x "$HOME/.local/bin/vf" ]; then
    "$HOME/.local/bin/vf" install
  else
    echo "vf not found; skipping virtualfish setup" >&2
  fi
}

install_usage() {
  if ! command -v uv >/dev/null 2>&1; then
    echo "uv not found; skipping usage install" >&2
    return 0
  fi
  if [ "${SETUP_OS:-$(uname -s)}" = Linux ] && { [ -f /etc/alpine-release ] || [ "${ID:-}" = alpine ]; }; then
    case "$(uname -m)" in
      x86_64|amd64|aarch64|arm64|armv7l) ;;
      *)
        printf 'usage has no musl wheels for Linux/%s; skipping\n' "$(uname -m)" >&2
        return 0
        ;;
    esac
  fi

  uv tool install --force --refresh "git+https://github.com/egigoka/usage.git@main"
}

install_command_line_tools() {
  xcode-select -p >/dev/null 2>&1 && return 0

  # softwareupdate lists the tools only while this marker file exists.
  local marker=/tmp/.com.apple.dt.CommandLineTools.installondemand.in-progress label
  touch "$marker" || return
  label=$(softwareupdate -l 2>/dev/null | sed -n 's/^.*Label: \(Command Line Tools.*\)$/\1/p' | sort -V | tail -1)
  [ -z "$label" ] || sudo softwareupdate -i "$label"
  rm -f "$marker"
  xcode-select -p >/dev/null 2>&1 && return 0
  printf 'Command Line Tools are missing. Run: xcode-select --install\n' >&2
  return 1
}

find_homebrew() {
  local path
  if command -v brew 2>/dev/null; then
    return 0
  fi
  for path in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    if [ -x "$path" ]; then
      printf '%s\n' "$path"
      return 0
    fi
  done
  return 1
}

install_homebrew() {
  local brew_path installer result shellenv
  brew_path=$(find_homebrew)
  if [ -z "$brew_path" ]; then
    installer=$(mktemp) || return
    curl --fail --location --silent --show-error --connect-timeout 15 --max-time 120 \
      https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh -o "$installer" && \
      /bin/bash "$installer"
    result=$?
    rm -f "$installer"
    [ "$result" -eq 0 ] || return "$result"
    brew_path=$(find_homebrew)
  fi
  [ -n "$brew_path" ] || return 1
  shellenv=$("$brew_path" shellenv bash) || return
  eval "$shellenv"
}

# Skip apps installed outside Homebrew: their casks refuse to overwrite them.
install_macos_casks() {
  local apps_dir="${MACOS_APPLICATIONS_DIR:-/Applications}" status=0
  [ -d "$apps_dir/Karabiner-Elements.app" ] || install_if_missing karabiner-elements || status=1
  [ -d "$apps_dir/Ting.app" ] || install_if_missing egigoka/cask-notinbrew/ting || status=1
  return "$status"
}

prepare_host_packages() {
  case "$SETUP_OS" in
    Linux)
      if [ ! -f /etc/os-release ]; then
        printf 'Cannot identify this Linux distribution\n' >&2
        return 1
      fi

      # shellcheck source=/etc/os-release
      . /etc/os-release
      case "$ID" in
        rocky|arch|debian|ubuntu|droidian|opensuse-tumbleweed|opensuse-leap|nixos|steamos)
          ;;
        alpine)
          install_if_missing git || return
          install_if_missing shadow || return # chsh
          install_if_missing ncurses || return # tput in omz
          install_if_missing tar || return # GNU tar, BusyBox tar lacks zstd
          install_if_missing zstd || return
          install_if_missing curl || return # fisher and release installers
          install_if_missing unzip || return # uosc and bun installers
          ;;
        *)
          printf 'Unsupported Linux distribution: %s\n' "$ID" >&2
          return 1
          ;;
      esac
      ;;
    Darwin)
      install_command_line_tools || return
      install_homebrew || return
      install_macos_casks || printf 'Some macOS apps were not installed\n' >&2
      ;;
    *)
      printf 'Unsupported OS: %s\n' "$SETUP_OS" >&2
      return 1
      ;;
  esac

  return 0
}
