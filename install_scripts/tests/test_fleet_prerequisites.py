#!/usr/bin/env python3
import os
import pathlib
import subprocess
import tempfile
import unittest

MODULE = pathlib.Path(__file__).resolve().parents[1] / "setup/packages.sh"


class FleetPrerequisiteTests(unittest.TestCase):
    def run_shell(self, script):
        with tempfile.TemporaryDirectory() as directory:
            return subprocess.run(
                ["/bin/bash", "-c", f'source "{MODULE}"\n' + script],
                env=dict(os.environ, TMPDIR=directory, HOME=directory),
                text=True, capture_output=True, timeout=5,
            )

    def test_cua_dependencies_use_distribution_package_names(self):
        result = self.run_shell("""
            install_if_missing() { printf '%s: %s\\n' "$ID" "$*"; }
            SETUP_OS=Linux
            for ID in debian arch opensuse-tumbleweed rocky; do
                install_cua_runtime_packages || exit
            done
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "debian: libxi6 libxkbcommon0",
            "arch: libxi libxkbcommon",
            "opensuse-tumbleweed: libXi6 libxkbcommon0",
            "rocky: libXi libxkbcommon",
        ])

    def test_cua_dependency_install_failure_propagates(self):
        result = self.run_shell("""
            SETUP_OS=Linux ID=debian
            install_if_missing() { return 27; }
            install_cua_runtime_packages
        """)
        self.assertEqual(result.returncode, 27)

    def test_bat_gets_its_usual_name_where_the_package_ships_batcat(self):
        core = MODULE.parent / "core.sh"
        result = self.run_shell(f'''
            source "{core}"
            command() {{
                # Hide a bat that the test machine has itself.
                if [ "$*" = "-v bat" ]; then [ -x "$HOME/.local/bin/bat" ]; return; fi
                if [ "$*" = "-v batcat" ]; then echo "$HOME/batcat"; return; fi
                builtin command "$@"
            }}
            install_if_missing() {{
                echo "install $*"
                printf '#!/bin/sh\\necho real-bat\\n' >"$HOME/batcat"
                chmod +x "$HOME/batcat"
            }}
            install_bat && "$HOME/.local/bin/bat" && install_bat
        ''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["install bat", "real-bat"])

    def test_starship_download_failure_does_not_run_partial_script(self):
        result = self.run_shell("""
            ID=rocky
            command() {
                if [ "$*" = "-v starship" ]; then return 1; fi
                builtin command "$@"
            }
            install_if_missing() { echo unexpected-package-install; return 91; }
            curl() {
                printf 'echo partial-script-ran\\n' >"${@: -1}"
                return 42
            }
            install_starship
            result=$?
            test -z "$(find "$TMPDIR" -maxdepth 1 -type f)" || exit 90
            exit "$result"
        """)
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_starship_installer_failure_propagates_and_cleans_up(self):
        result = self.run_shell("""
            ID=rocky
            command() {
                if [ "$*" = "-v starship" ]; then return 1; fi
                builtin command "$@"
            }
            curl() {
                printf 'printf "args: %%s\\\\n" "$*"\\nexit 23\\n' >"${@: -1}"
            }
            install_starship
            result=$?
            test -z "$(find "$TMPDIR" -maxdepth 1 -type f)" || exit 90
            exit "$result"
        """)
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertIn("--yes --bin-dir", result.stdout)

    def test_wireguard_accepts_passwordless_sudo_without_validation(self):
        network = MODULE.parent / "steamos/network.sh"
        result = self.run_shell(f'''
            source "{network}"
            CONFIGS_DIR="$HOME"
            sudo() {{
                printf 'sudo %s\\n' "$*"
                [ "$*" = '-n true' ]
            }}
            setup_steamos_wireguard
        ''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("private key not on this machine", result.stderr)
        self.assertIn("sudo -n true", result.stdout)
        self.assertNotIn("sudo -v", result.stdout)

    def test_wireguard_falls_back_to_sudo_validation(self):
        network = MODULE.parent / "steamos/network.sh"
        result = self.run_shell(f'''
            source "{network}"
            CONFIGS_DIR="$HOME"
            sudo() {{
                printf 'sudo %s\\n' "$*"
                [ "$*" = '-v' ]
            }}
            setup_steamos_wireguard
        ''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("private key not on this machine", result.stderr)
        self.assertIn("sudo -v", result.stdout)

    def test_alpine_standard_prerequisites_restore_fish_plugins_and_use_github_cli(self):
        platform_standard = MODULE.parent / "platform-standard.sh"
        core = MODULE.parent / "core.sh"
        result = self.run_shell(f'''
            source "{core}"
            source "{platform_standard}"
            SETUP_OS=Linux ID=alpine USER=root
            CONFIGS_DIR="$HOME/configs"
            mkdir -p "$CONFIGS_DIR/fish" "$CONFIGS_DIR/zsh/ZSH_CUSTOM/dircolors-solarized" "$HOME/.local/bin"
            printf 'jorgebucaran/fisher\\n' >"$CONFIGS_DIR/fish/fish_plugins"
            printf '#!/bin/sh\\nexit 0\\n' >"$CONFIGS_DIR/zsh/ZSH_CUSTOM/install_themes_plugins.sh"
            printf '#!/bin/sh\\nexit 0\\n' >"$HOME/.local/bin/vf"
            chmod +x "$HOME/.local/bin/vf"
            git -C "$CONFIGS_DIR" init -q
            git -C "$CONFIGS_DIR" config user.email test@example.com
            git -C "$CONFIGS_DIR" config user.name Test
            git -C "$CONFIGS_DIR" add fish/fish_plugins
            git -C "$CONFIGS_DIR" commit -q -m init
            # Simulate a prior failed fisher run that removed fish/fish_plugins.
            rm -f "$CONFIGS_DIR/fish/fish_plugins"
            uname() {{ echo Linux; }}
            getent() {{ echo 'root:x:0:0:root:/root:/usr/bin/fish'; }}
            command() {{
                if [ "$*" = "-v fish" ]; then echo /usr/bin/fish; return 0; fi
                if [ "$*" = "-v gh" ]; then return 1; fi
                if [ "$1" = "-v" ]; then return 0; fi
                builtin command "$@"
            }}
            fish() {{
                printf 'fish %s\\n' "$*" >>"$HOME/trace"
                return 0
            }}
            install_if_missing() {{
                printf 'install %s\\n' "$*" >>"$HOME/trace"
                return 0
            }}
            install_starship() {{ return 0; }}
            install_cua_runtime_packages() {{ return 0; }}
            uv() {{ return 0; }}
            setup_standard_prerequisites || exit
            test -f "$CONFIGS_DIR/fish/fish_plugins" || exit 91
            cat "$HOME/trace"
        ''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fisher install jorgebucaran/fisher", result.stdout)
        self.assertIn("install github-cli", result.stdout)
        self.assertNotIn("install gh\n", result.stdout)

    def test_failed_fisher_restores_fish_plugins_before_returning(self):
        platform_standard = MODULE.parent / "platform-standard.sh"
        core = MODULE.parent / "core.sh"
        result = self.run_shell(f'''
            source "{core}"
            source "{platform_standard}"
            SETUP_OS=Linux ID=alpine USER=root
            CONFIGS_DIR="$HOME/configs"
            mkdir -p "$CONFIGS_DIR/fish" "$CONFIGS_DIR/zsh/ZSH_CUSTOM/dircolors-solarized"
            printf 'jorgebucaran/fisher\\n' >"$CONFIGS_DIR/fish/fish_plugins"
            printf '#!/bin/sh\\nexit 0\\n' >"$CONFIGS_DIR/zsh/ZSH_CUSTOM/install_themes_plugins.sh"
            git -C "$CONFIGS_DIR" init -q
            git -C "$CONFIGS_DIR" config user.email test@example.com
            git -C "$CONFIGS_DIR" config user.name Test
            git -C "$CONFIGS_DIR" add fish/fish_plugins
            git -C "$CONFIGS_DIR" commit -q -m init
            uname() {{ echo Linux; }}
            getent() {{ echo 'root:x:0:0:root:/root:/usr/bin/fish'; }}
            command() {{
                if [ "$*" = "-v fish" ]; then echo /usr/bin/fish; return 0; fi
                if [ "$1" = "-v" ]; then return 0; fi
                builtin command "$@"
            }}
            fish() {{
                case "$*" in
                    *fisher*)
                        rm -f "$CONFIGS_DIR/fish/fish_plugins"
                        return 19
                        ;;
                esac
                return 0
            }}
            setup_standard_prerequisites
            status=$?
            test "$status" -eq 19 || exit 91
            test -f "$CONFIGS_DIR/fish/fish_plugins" || exit 92
        ''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_cua_driver_skips_on_alpine(self):
        opencode = MODULE.parent / "agents/opencode.sh"
        result = self.run_shell(f'''
            source "{opencode}"
            SETUP_OS=Linux ID=alpine
            CONFIGS_DIR="$HOME"
            bash() {{ echo unexpected-cua-install; return 99; }}
            install_cua_driver
        ''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no musl/Alpine release", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_unsupported_arch_skips_incompatible_agent_tools(self):
        scripts_dir = MODULE.parents[1]
        opencode = MODULE.parent / "agents/opencode.sh"
        result = self.run_shell(f'''
            mkdir -p "$HOME/bin"
            cat >"$HOME/bin/uname" <<'EOF'
#!/bin/sh
case "$1" in
  -s) echo Linux ;;
  -m) echo i686 ;;
  *) echo Linux ;;
esac
EOF
            chmod +x "$HOME/bin/uname"
            PATH="$HOME/bin:$PATH"

            # Direct scripts skip cleanly on i686.
            bash "{scripts_dir}/install_opencode.sh" || exit 11
            PATH="$HOME/bin:/usr/bin:/bin" bash "{scripts_dir}/install_opencode_plugins.sh" || exit 12

            # Functions in packages.sh and opencode.sh skip cleanly on i686 Alpine.
            source "{opencode}"
            SETUP_OS=Linux ID=alpine CONFIGS_DIR="{scripts_dir.parent}"
            command() {{
                if [ "$*" = "-v uv" ]; then return 0; fi
                builtin command "$@"
            }}
            uv() {{ echo unexpected-uv; return 91; }}
            npm() {{ echo unexpected-npm; return 92; }}
            git() {{ echo unexpected-git; return 93; }}
            bash() {{ echo unexpected-bash; return 94; }}
            install_latest_npm_packages() {{ return 0; }}
            install_macos_android_tools() {{ return 0; }}
            install_macos_mobile_mcp_tools() {{ return 0; }}

            configure_graphify_agent || exit 13
            install_opencode_codex_auth_fork || exit 14
            install_usage || exit 15
            ID=debian install_cua_driver || exit 16
            # install_opencode_tools delegates to install_opencode.sh, then skips @kilocode/cli.
            bash() {{ command bash "$@"; }}
            install_opencode_tools || exit 17
        ''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("OpenCode has no release for Linux/i686; skipping", result.stderr)
        self.assertIn("bun has no release for Linux/i686; skipping", result.stderr)
        self.assertIn("Graphify has no prebuilt runtime for Linux/i686; skipping", result.stderr)
        self.assertIn("skipping opencode-codex-auth", result.stderr)
        self.assertIn("usage has no musl wheels for Linux/i686; skipping", result.stderr)
        self.assertIn("cua-driver has no release for Linux/i686; skipping", result.stderr)
        self.assertIn("@kilocode/cli has no release for Linux/i686; skipping", result.stderr)

    def test_update_rea_skips_when_node_too_old_on_alpine_or_unsupported_arch(self):
        update_rea = MODULE.parents[1] / "update_rea.sh"
        result = self.run_shell(f'''
            mkdir -p "$HOME/bin"
            cat >"$HOME/bin/uname" <<'EOF'
#!/bin/sh
case "$1" in
  -s) echo Linux ;;
  -m) echo i686 ;;
  *) echo Linux ;;
esac
EOF
            cat >"$HOME/bin/node" <<'EOF'
#!/bin/sh
echo v20.0.0
EOF
            chmod +x "$HOME/bin/uname" "$HOME/bin/node"
            PATH="$HOME/bin:/usr/bin:/bin" ID=alpine bash "{update_rea}" "{MODULE.parents[2]}"
        ''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipping rea", result.stderr)


if __name__ == "__main__":
    unittest.main()
