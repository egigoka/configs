#!/usr/bin/env bash

# easy packet management
case "$(uname -s)" in
  Linux)
    if [ -f /etc/os-release ]; then
      . /etc/os-release
      case "$ID" in
        rocky)
          updateall() { sudo dnf clean all && sudo dnf makecache && sudo dnf upgrade -y; }
          install() { sudo dnf install -y "$@"; }
          uninstall() { sudo dnf remove -y "$@"; }
          ;;
        arch)
          updateall() { sudo pacman -Syu; sudo pacman -Sc; }
          install() { sudo pacman -S --needed --noconfirm "$@"; }
          uninstall() { sudo pacman -Rns "$@"; }
          updatemirrors() { cp /etc/pacman.d/mirrorlist /etc/pacman.d/mirrorlist.bak; sudo reflector --latest 20 --protocol https --sort rate --save /etc/pacman.d/mirrorlist; sudo pacman -Syy; }
          ;;
        debian|ubuntu|droidian)
          updateall() { sudo apt update && sudo apt upgrade && sudo apt dist-upgrade; }
          install() { sudo apt install -y "$@"; }
          uninstall() { sudo apt -y remove "$@"; }
          ;;
        opensuse-tumbleweed|opensuse-leap)
          if [[ $UID != 0 && $EUID != 0 ]]; then
            _zypper() { sudo zypper "$@"; }
          else
            _zypper() { zypper "$@"; }
          fi
          updateall() { _zypper refresh && _zypper dup; }
          install() { _zypper -n install "$@"; }
          uninstall() { _zypper -n remove "$@"; }
          ;;
        alpine)
          if [ "$(id -u)" -ne 0 ]; then
            _apk() { sudo apk "$@"; }
          else
            _apk() { apk "$@"; }
          fi
          updateall() { _apk upgrade --available; }
          install() { _apk add "$@"; }
          uninstall() { _apk del "$@"; }
          ;;
        nixos)
          updateall() { echo "Use NixOS configuration to manage packages"; }
          install() { echo "  $*"; }
          uninstall() { echo "Use NixOS configuration to manage packages"; }
          ;;
        steamos)
          # SteamOS root is read-only/immutable and wiped on OS updates, so pacman
          # is unusable for persistent packages. Use Nix instead. Declarative
          # packages live in configs/nix (home-manager); these are a fallback for
          # ad-hoc imperative installs.
          updateall() { nix profile upgrade --all; }
          install() { for p in "$@"; do nix profile install "nixpkgs#$p"; done; }
          uninstall() { nix profile remove "$@"; }
          ;;
        *)
          updateall() { echo "Unknown Linux distribution"; }
          install() { echo "Unknown Linux distribution"; }
          uninstall() { echo "Unknown Linux distribution"; }
          ;;
      esac
    else
      updateall() { echo "Unknown Linux distribution"; }
      install() { echo "Unknown Linux distribution"; }
      uninstall() { echo "Unknown Linux distribution"; }
    fi
    ;;
  Darwin)
    updateall() { brew update; brew upgrade --greedy; brew cleanup --prune=all; }
    install() { brew install "$@"; }
    uninstall() { brew remove "$@"; }
    ;;
  *)
    updateall() { echo "Unknown operating system"; }
    install() { echo "Unknown operating system"; }
    uninstall() { echo "Unknown operating system"; }
    ;;
esac
