#!/usr/bin/env python3
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/secret-scan.sh"
GIT_SETUP = ROOT / "install_scripts/setup/user/git.sh"
QUOTA_OUT = "echo 'Error: Could not perform the requested action: no more API calls available.' >&2; exit 128"
FAKE_SECRET = "gh" + "p_" + "x7Kq2mV9sLw4Rt8Yb3Nc6Zd1Hf5Jg0PaQeUi"  # Joined here so that scanners skip this file


@unittest.skipUnless(shutil.which("gitleaks"), "gitleaks is not installed")
class SecretScanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.env = {**os.environ, "HOME": tmp.name, "GIT_CONFIG_GLOBAL": str(self.dir / "gitconfig"),
                    "PATH": f"{self.bin}:{os.environ['PATH']}"}
        self.ggshield(QUOTA_OUT)
        self.git("config", "--global", "user.name", "t", cwd=self.dir)
        self.git("config", "--global", "user.email", "t@example.com", cwd=self.dir)
        self.repo = self.dir / "repo"
        self.git("init", "-q", "--bare", "remote.git", cwd=self.dir)
        self.git("init", "-q", "-b", "main", "repo", cwd=self.dir)
        self.git("remote", "add", "origin", str(self.dir / "remote.git"))
        for hook in ("pre-commit", "pre-push"):
            path = self.repo / ".git/hooks" / hook
            path.write_text(f'#!/bin/sh\n"{SCRIPT}" {hook} "$@"\n')
            path.chmod(0o755)

    def ggshield(self, body):
        (self.bin / "ggshield").write_text(f"#!/bin/sh\ncat >/dev/null\n{body}\n")
        (self.bin / "ggshield").chmod(0o755)

    def git(self, *args, cwd=None, ok=True):
        proc = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        return proc.stderr

    def commit(self, text, *args, ok=True):
        (self.repo / "file.txt").write_text(text)
        self.git("add", "file.txt")
        return self.git("commit", "-q", "-m", "change", *args, ok=ok)

    def test_quota_out_scans_with_gitleaks(self):
        self.assertIn("Scanning with gitleaks", self.commit("clean\n"))
        self.git("push", "-q", "origin", "main")
        self.assertNotIn(FAKE_SECRET, self.commit(f"token = {FAKE_SECRET}\n", ok=False))
        self.commit(f"token = {FAKE_SECRET}\n", "--no-verify")
        self.assertIn("github-pat", self.git("push", "-q", "origin", "main", ok=False))
        # Commits that the remote already has are not scanned again. Deleting a branch scans nothing.
        self.git("push", "-q", "--no-verify", "origin", "main")
        self.git("push", "-q", "origin", "main:again")
        self.git("push", "-q", str(self.dir / "remote.git"), "main:by-url")
        self.git("push", "-q", "origin", ":again")

    def test_scan_that_cannot_run_blocks(self):
        self.commit("clean\n")
        ref = "refs/heads/main " + "1" * 40 + " refs/heads/main " + "0" * 40 + "\n"
        proc = subprocess.run([SCRIPT, "pre-push", "origin", "url"], input=ref, cwd=self.repo, env=self.env, text=True, capture_output=True)
        self.assertNotEqual(proc.returncode, 0, proc.stderr)
        (self.bin / "git").symlink_to(shutil.which("git"))
        env = {**self.env, "PATH": f"{self.bin}:/usr/bin:/bin"}
        if not shutil.which("gitleaks", path=env["PATH"]):
            proc = subprocess.run([SCRIPT, "pre-commit"], cwd=self.repo, env=env, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("gitleaks is not installed", proc.stderr)

    def test_ggshield_result_wins_when_it_can_scan(self):
        self.ggshield("echo 'found a secret' >&2; exit 1")
        self.assertIn("found a secret", self.commit("clean\n", ok=False))
        self.ggshield("echo 'Error: network is down' >&2; exit 128")
        self.commit("clean\n", ok=False)
        self.ggshield("exit 0")
        self.assertNotIn("gitleaks", self.commit("clean\n"))

    def test_setup_routes_global_ggshield_hooks_through_secret_scan(self):
        hooks = self.dir / "App Support/ggshield/git-hooks"
        hooks.mkdir(parents=True)
        (hooks / "pre-push").write_text('#!/bin/sh\nggshield secret scan pre-push "$@"\n')
        self.git("config", "--global", "core.hooksPath", str(hooks))
        setup = f'set -e; source "{GIT_SETUP}"; CONFIGS_DIR="{self.repo}"; configure_git_defaults; configure_git_defaults'
        subprocess.run(["/bin/bash", "-c", setup], env=self.env, check=True, timeout=30)
        self.assertEqual((hooks / "pre-push").read_text(), '#!/bin/sh\n"$HOME/.local/bin/secret-scan" pre-push "$@"\n')


if __name__ == "__main__":
    unittest.main()
