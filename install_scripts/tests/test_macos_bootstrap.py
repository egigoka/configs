#!/usr/bin/env python3
import os
import pathlib
import subprocess
import tempfile
import unittest

MODULE = pathlib.Path(__file__).resolve().parents[1] / "setup/packages.sh"
STUBS = """
    SETUP_OS=Darwin
    touch() { :; }
    sudo() { echo "sudo $*"; }
    curl() { echo "curl"; printf 'echo homebrew-installer\\n' >"${@: -1}"; }
    softwareupdate() { printf '* Label: Command Line Tools for Xcode %s\\n' 26.6-26.6 26.10-26.10; }
    install_macos_casks() { echo casks; }
"""


class MacosBootstrapTests(unittest.TestCase):
    def run_shell(self, script):
        with tempfile.TemporaryDirectory() as directory:
            return subprocess.run(
                ["/bin/bash", "-c", f'source "{MODULE}"\n{STUBS}\n{script}'],
                env=dict(os.environ, TMPDIR=directory, HOME=directory),
                text=True, capture_output=True, timeout=5,
            )

    def test_missing_tools_and_homebrew_are_installed_in_order(self):
        result = self.run_shell("""
            printf '#!/bin/bash\\necho "export BREW_READY=1"\\n' >"$HOME/brew"; chmod +x "$HOME/brew"
            xcode-select() { [ -f "$HOME/tools" ]; }
            sudo() { echo "sudo $*"; : >"$HOME/tools"; }
            find_homebrew() { [ ! -f "$HOME/looked" ] || echo "$HOME/brew"; : >"$HOME/looked"; }
            prepare_host_packages && echo "ready=$BREW_READY"
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "sudo softwareupdate -i Command Line Tools for Xcode 26.10-26.10",
            "curl", "homebrew-installer", "casks", "ready=1",
        ])

    def test_existing_tools_and_homebrew_are_kept(self):
        result = self.run_shell("""
            xcode-select() { return 0; }
            find_homebrew() { echo true; }
            prepare_host_packages
        """)
        self.assertEqual((result.returncode, result.stdout), (0, "casks\n"), result.stderr)

    def test_missing_tools_stop_setup(self):
        result = self.run_shell("""
            xcode-select() { return 2; }
            prepare_host_packages
        """)
        self.assertEqual(result.returncode, 1)
        self.assertIn("xcode-select --install", result.stderr)
        self.assertNotIn("curl", result.stdout)

    def test_failed_homebrew_download_runs_nothing(self):
        result = self.run_shell("""
            xcode-select() { return 0; }
            find_homebrew() { :; }
            curl() { printf 'echo partial\\n' >"${@: -1}"; return 42; }
            prepare_host_packages
        """)
        self.assertEqual((result.returncode, result.stdout), (42, ""))

    def test_cask_failure_does_not_stop_setup(self):
        result = self.run_shell("""
            xcode-select() { return 0; }
            find_homebrew() { echo true; }
            install_macos_casks() { return 1; }
            prepare_host_packages
        """)
        self.assertEqual(result.returncode, 0)
        self.assertIn("Some macOS apps were not installed", result.stderr)

    def test_brew_shellenv_failure_propagates(self):
        result = self.run_shell("""
            printf '#!/bin/bash\\nexit 7\\n' >"$HOME/brew"; chmod +x "$HOME/brew"
            xcode-select() { return 0; }
            find_homebrew() { echo "$HOME/brew"; }
            prepare_host_packages
        """)
        self.assertEqual(result.returncode, 7)
        self.assertNotIn("casks", result.stdout)

    def test_karabiner_failure_still_attempts_ting(self):
        result = self.run_shell(f"""
            source "{MODULE}"
            MACOS_APPLICATIONS_DIR="$HOME/Apps"
            install_if_missing() {{ echo "install:$1"; [ "$1" != "karabiner-elements" ]; }}
            install_macos_casks
        """)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.splitlines(), [
            "install:karabiner-elements",
            "install:egigoka/cask-notinbrew/ting",
        ])


if __name__ == "__main__":
    unittest.main()
