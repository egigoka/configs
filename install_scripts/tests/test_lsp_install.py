#!/usr/bin/env python3

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "install_scripts/install_lsp_servers.sh"


class LspInstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.home = self.dir / "home"
        self.bin = self.dir / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        self.trace = self.dir / "trace"
        self.env = dict(
            os.environ,
            HOME=str(self.home),
            PATH=f"{self.bin}:/usr/bin:/bin",
            SETUP_OS="Darwin",
            TEST_TRACE=str(self.trace),
        )

    def write_stub(self, name, body="#!/bin/sh\necho \"$0 $*\" >>\"$TEST_TRACE\"\nexit 0\n"):
        p = self.bin / name
        p.write_text(body)
        p.chmod(0o755)

    def test_skips_installed_binaries_and_installs_missing_claude_plugins(self):
        for tool in ("clangd", "gopls", "rust-analyzer", "lua-language-server", "kotlin-lsp", "bsl-language-server", "nil", "sourcekit-lsp"):
            self.write_stub(tool, "#!/bin/sh\nexit 0\n")
        self.write_stub("claude", '#!/bin/sh\necho "claude $*" >>"$TEST_TRACE"\nexit 0\n')
        plugins_file = self.home / ".claude/plugins/installed_plugins.json"
        plugins_file.parent.mkdir(parents=True)
        plugins_file.write_text(json.dumps({
            "plugins": {
                f"{p}@claude-plugins-official": []
                for p in ("swift-lsp", "clangd-lsp", "gopls-lsp", "pyright-lsp", "typescript-lsp", "rust-analyzer-lsp")
            }
        }))

        proc = subprocess.run(
            ["/bin/bash", "-c", f'''
source "{INSTALLER}" "{ROOT}"
install_latest_npm_packages() {{ echo "npm $*" >>"$TEST_TRACE"; }}
have_bin() {{ [ "$1" = npm ] && return 0; command -v "$1" >/dev/null 2>&1; }}
main
'''],
            env=self.env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = self.trace.read_text().splitlines()
        self.assertEqual(lines, [
            "npm cclsp typescript@6 typescript-language-server pyright bash-language-server fish-lsp",
            "claude plugin install kotlin-lsp@claude-plugins-official",
            "claude plugin install lua-lsp@claude-plugins-official",
        ])

        # All 8 plugins present must succeed under /bin/bash (Bash 3.2) with set -u.
        plugins_file.write_text(json.dumps({
            "plugins": {
                f"{p}@claude-plugins-official": []
                for p in ("swift-lsp", "clangd-lsp", "gopls-lsp", "pyright-lsp", "typescript-lsp", "rust-analyzer-lsp", "kotlin-lsp", "lua-lsp")
            }
        }))
        self.trace.unlink()
        proc2 = subprocess.run(
            ["/bin/bash", "-c", f'''
source "{INSTALLER}" "{ROOT}"
install_latest_npm_packages() {{ echo "npm $*" >>"$TEST_TRACE"; }}
have_bin() {{ [ "$1" = npm ] && return 0; command -v "$1" >/dev/null 2>&1; }}
main
'''],
            env=self.env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self.trace.read_text().splitlines(), [
            "npm cclsp typescript@6 typescript-language-server pyright bash-language-server fish-lsp",
        ])

    def test_kotlin_installer_supports_linux_tarball(self):
        archive_root = self.dir / "kt-src"
        bin_dir = archive_root / "kotlin-server-271.4960.0/bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "intellij-server").write_text("#!/bin/sh\necho 271.4960.0\n")
        (bin_dir / "intellij-server").chmod(0o755)
        tarball = self.dir / "kotlin.tar.gz"
        subprocess.run(["tar", "-czf", str(tarball), "-C", str(archive_root), "kotlin-server-271.4960.0"], check=True)

        env = dict(self.env, SETUP_OS="Linux")
        proc = subprocess.run(
            ["/bin/bash", "-c", f'''
source "{INSTALLER}" "{ROOT}"
ARCH=x86_64
github_release_tag() {{ echo "kotlin-lsp/v271.4960.0"; }}
download_file() {{ cp "{tarball}" "$2"; }}
install_kotlin_lsp
'''],
            env=env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = subprocess.run([str(self.home / ".local/bin/kotlin-lsp")], text=True, capture_output=True, check=True)
        self.assertEqual(out.stdout.strip(), "271.4960.0")

    def test_kotlin_link_becomes_wrapper_that_finds_android_sdk(self):
        server = self.home / ".local/share/kotlin-lsp/bin/intellij-server"
        server.parent.mkdir(parents=True)
        server.write_text('#!/bin/sh\necho "${ANDROID_HOME:-none} $*"\n')
        server.chmod(0o755)
        command = self.home / ".local/bin/kotlin-lsp"
        command.parent.mkdir(parents=True)
        command.symlink_to(server)
        proc = subprocess.run(
            ["/bin/bash", "-c", f'source "{INSTALLER}" "{ROOT}"\ninstall_kotlin_lsp\n'],
            env=self.env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(command.is_symlink())

        env = {k: v for k, v in self.env.items() if k not in ("ANDROID_HOME", "ANDROID_SDK_ROOT")}

        def run(**extra):
            return subprocess.run([str(command), "--stdio"], env=dict(env, **extra),
                                  text=True, capture_output=True, check=True).stdout.strip()

        self.assertEqual(run(), "none --stdio")
        sdk = self.home / "Library/Android/sdk"
        sdk.mkdir(parents=True)
        self.assertEqual(run(), f"{sdk} --stdio")
        self.assertEqual(run(ANDROID_HOME="/custom"), "/custom --stdio")
        self.assertEqual(run(ANDROID_SDK_ROOT="/custom"), "none --stdio")

    def test_bsl_installer_downloads_jar_and_writes_wrapper(self):
        fake_jar = self.dir / "fake-bsl.jar"
        fake_jar.write_bytes(b"PK\x03\x04fakejar")
        # Java 8 (< 21) must skip installation instead of creating a broken wrapper.
        self.write_stub("java", '#!/bin/sh\necho \'openjdk version "1.8.0_514"\' >&2\n')
        skip = subprocess.run(
            ["/bin/bash", "-c", f'''
source "{INSTALLER}" "{ROOT}"
github_release_tag() {{ echo "v1.0.7"; }}
download_file() {{ cp "{fake_jar}" "$2"; }}
install_bsl_lsp
'''],
            env=self.env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(skip.returncode, 0, skip.stderr)
        self.assertFalse((self.home / ".local/bin/bsl-language-server").exists())

        # Java 25 (>= 21) installs jar and executable wrapper.
        self.write_stub("java", '#!/bin/sh\n[ "${1:-}" = "-version" ] && { echo \'openjdk version "25.0.5.1"\' >&2; exit 0; }\necho "java $*"\n')
        proc = subprocess.run(
            ["/bin/bash", "-c", f'''
source "{INSTALLER}" "{ROOT}"
github_release_tag() {{ echo "v1.0.7"; }}
download_file() {{ cp "{fake_jar}" "$2"; }}
install_bsl_lsp
'''],
            env=self.env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        wrapper = self.home / ".local/bin/bsl-language-server"
        self.assertTrue(wrapper.is_file())
        out = subprocess.run([str(wrapper), "mcp"], env=self.env, text=True, capture_output=True, check=True)
        self.assertIn("bsl-language-server-exec.jar mcp", out.stdout)

    def test_lua_installer_writes_wrapper_not_symlink(self):
        archive_dir = self.dir / "lua-src"
        (archive_dir / "bin").mkdir(parents=True)
        (archive_dir / "bin/lua-language-server").write_text("#!/bin/sh\necho 3.19.4\n")
        (archive_dir / "bin/lua-language-server").chmod(0o755)
        tarball = self.dir / "lua.tar.gz"
        subprocess.run(["tar", "-czf", str(tarball), "-C", str(archive_dir), "."], check=True)

        proc = subprocess.run(
            ["/bin/bash", "-c", f'''
source "{INSTALLER}" "{ROOT}"
github_release_tag() {{ echo "3.19.4"; }}
download_file() {{ cp "{tarball}" "$2"; }}
install_lua_lsp
'''],
            env=self.env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        wrapper = self.home / ".local/bin/lua-language-server"
        self.assertTrue(wrapper.is_file())
        self.assertFalse(wrapper.is_symlink())
        out = subprocess.run([str(wrapper)], text=True, capture_output=True, check=True)
        self.assertEqual(out.stdout.strip(), "3.19.4")

    def test_cclsp_mcp_filters_missing_server_binaries(self):
        self.write_stub("present-lsp", "#!/bin/sh\nexit 0\n")
        self.write_stub("cclsp", '#!/bin/sh\ncat "$CCLSP_CONFIG_PATH"\n')
        cfg = self.dir / "cclsp.json"
        cfg.write_text(json.dumps({
            "servers": [
                {"extensions": ["ok"], "command": ["present-lsp"], "rootDir": "."},
                {"extensions": ["miss"], "command": ["nonexistent-lsp-xyz"], "rootDir": "."},
            ]
        }))
        env = dict(self.env, CCLSP_CONFIG_PATH=str(cfg), XDG_CACHE_HOME=str(self.dir / "cache"))
        proc = subprocess.run([str(ROOT / "scripts/cclsp-mcp")], env=env, text=True, capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        active = json.loads(proc.stdout)
        self.assertEqual([s["extensions"] for s in active["servers"]], [["ok"]])

        # Another PATH with the same servers must use the same file.
        env["PATH"] += f":{self.dir}"
        subprocess.run([str(ROOT / "scripts/cclsp-mcp")], env=env, capture_output=True, check=True, timeout=10)
        self.assertEqual(len(list((self.dir / "cache/cclsp").glob("active-*.json"))), 1)

    def test_cclsp_mcp_gives_kotlin_one_index_per_project(self):
        self.write_stub("kotlin-lsp", "#!/bin/sh\nexit 0\n")
        self.write_stub("cclsp", '#!/bin/sh\ncat "$CCLSP_CONFIG_PATH"\n')
        cfg = self.dir / "cclsp.json"
        cfg.write_text(json.dumps({"servers": [
            {"extensions": ["kt"], "command": ["kotlin-lsp", "--stdio"], "rootDir": "."},
        ]}))
        env = dict(self.env, CCLSP_CONFIG_PATH=str(cfg), XDG_CACHE_HOME=str(self.dir / "cache"))

        def index_dir(name):
            project = self.dir / name
            project.mkdir(exist_ok=True)
            proc = subprocess.run([str(ROOT / "scripts/cclsp-mcp")], cwd=project, env=env,
                                  text=True, capture_output=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)["servers"][0]["initializationOptions"]["indexDir"]

        one = index_dir("one")
        self.assertTrue(one.startswith(str(self.dir / "cache/cclsp/kotlin")), one)
        self.assertEqual(one, index_dir("one"))
        self.assertNotEqual(one, index_dir("two"))

    def test_rustup_proxy_without_the_component_gets_it(self):
        self.write_stub("rust-analyzer", "#!/bin/sh\necho 'error: Unknown binary' >&2\nexit 1\n")
        self.write_stub("rustup")
        proc = subprocess.run(
            ["/bin/bash", "-c", f'source "{INSTALLER}" "{ROOT}"\ninstall_rust_analyzer_lsp\n'],
            env=self.env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.trace.read_text().splitlines(), [f"{self.bin}/rustup component add rust-analyzer"])

    def test_alpine_uses_native_packages_for_clangd_rust_analyzer_and_lua(self):
        env = dict(self.env, SETUP_OS="Linux", ID="alpine")
        proc = subprocess.run(
            ["/bin/bash", "-c", f'''
source "{INSTALLER}" "{ROOT}"
SETUP_OS=Linux
ID=alpine
have_bin() {{ return 1; }}
github_release_tag() {{ echo unexpected-github-download >>"$TEST_TRACE"; return 99; }}
install_if_missing() {{ echo "pkg $*" >>"$TEST_TRACE"; }}
install_clangd_lsp
install_rust_analyzer_lsp
install_lua_lsp
'''],
            env=env, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.trace.read_text().splitlines(), [
            "pkg clang-extra-tools",
            "pkg rust-analyzer",
            "pkg lua-language-server",
        ])


if __name__ == "__main__":
    unittest.main()
