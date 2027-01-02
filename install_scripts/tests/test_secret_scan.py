#!/usr/bin/env python3
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/secret-scan.sh"
CORE_SETUP = ROOT / "install_scripts/setup/core.sh"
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

    def git(self, *args, cwd=None, ok=True, out=False, stdin=None):
        proc = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, input=stdin, text=True, capture_output=True, timeout=60)
        self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        return proc.stdout if out else proc.stderr

    def commit(self, text, *args, ok=True):
        (self.repo / "file.txt").write_text(text)
        self.git("add", "file.txt")
        return self.git("commit", "-q", "-m", "change", *args, ok=ok)

    def test_quota_out_scans_with_gitleaks(self):
        self.assertIn("Scanning with gitleaks", self.commit("clean\n"))
        self.assertNotIn("hint:", self.git("push", "-q", "origin", "main"))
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
        for url, error in ((str(self.dir / "remote.git"), "bad object"), (str(self.dir / "missing.git"), "Cannot read the refs")):
            proc = subprocess.run([SCRIPT, "pre-push", "origin", url], input=ref, cwd=self.repo, env=self.env, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn(error, proc.stderr)
        blob = self.git("rev-parse", "HEAD:file.txt", out=True).strip()
        (self.repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
        self.assertIn("unable to read", self.git("push", "-q", "origin", "main", ok=False))
        (self.bin / "git").symlink_to(shutil.which("git"))
        env = {**self.env, "PATH": f"{self.bin}:/usr/bin:/bin", "HOMEBREW_PREFIX": str(self.dir)}
        if not shutil.which("gitleaks", path=env["PATH"]):
            proc = subprocess.run([SCRIPT, "pre-commit"], cwd=self.repo, env=env, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("gitleaks is not installed", proc.stderr)

    def test_finds_the_scanners_when_path_is_minimal(self):
        local = self.dir / ".local/bin"
        local.mkdir(parents=True)
        (self.bin / "ggshield").rename(local / "ggshield")
        (local / "gitleaks").symlink_to(shutil.which("gitleaks"))
        (self.bin / "git").symlink_to(shutil.which("git"))
        self.env["PATH"] = f"{self.bin}:/usr/bin:/bin"
        self.assertIn("Scanning with gitleaks", self.commit("clean\n"))

    def test_secret_in_merge_commit_blocks(self):
        self.commit("clean\n")
        self.git("checkout", "-q", "-b", "side")
        self.git("commit", "-q", "--allow-empty", "-m", "side")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-commit", "side")
        self.commit(f"token = {FAKE_SECRET}\n", "--no-verify")
        self.assertIn("github-pat", self.git("push", "-q", "origin", "main", ok=False))
        self.assertIn("github-pat", self.git("-c", "log.diffMerges=off", "push", "-q", "origin", "main", ok=False))

    def test_stale_tracking_ref_does_not_hide_commits(self):
        self.commit("clean\n")
        self.git("push", "-q", "origin", "main")
        self.commit(f"token = {FAKE_SECRET}\n", "--no-verify")
        self.git("push", "-q", "--no-verify", "origin", "main")
        self.git("update-ref", "refs/heads/main", "main~1", cwd=self.dir / "remote.git")  # Rewound by another clone
        self.commit("clean again\n")
        self.assertIn("github-pat", self.git("push", "-q", "origin", "main", ok=False))

    def test_git_settings_do_not_hide_secrets(self):
        for i, (args, attributes) in enumerate((
            (["-c", "color.ui=always"], ""),
            (["-c", "color.diff=always"], ""),
            (["-c", "log.showRoot=false"], ""),
            (["-c", "format.pretty=oneline"], ""),
            (["-c", "diff.hide.textconv=echo hidden; true"], "file.txt diff=hide"),
            ([], "file.txt binary"),
        )):
            with self.subTest(args=args, attributes=attributes):
                self.git("checkout", "-q", "--orphan", f"new{i}")
                (self.repo / ".git/info/attributes").write_text(attributes + "\n")
                (self.repo / "file.txt").write_text(f"token = {FAKE_SECRET}\n")
                self.git("add", "file.txt")
                self.assertIn("github-pat", self.git(*args, "commit", "-q", "-m", "change", ok=False))
                self.git("commit", "-q", "-m", "change", "--no-verify")
                self.assertIn("github-pat", self.git(*args, "push", "-q", "origin", f"new{i}", ok=False))

    def test_git_environment_does_not_hide_secrets(self):
        (self.dir / "template/info").mkdir(parents=True)
        (self.dir / "template/info/attributes").write_text("* binary\n")
        (self.repo / ".gitattributes").write_text("* binary\n")
        self.git("add", ".gitattributes")
        tree = self.git("write-tree", out=True).strip()
        self.git("rm", "-q", "-f", ".gitattributes")
        clean_env = self.env
        for name, value in (("GIT_TEMPLATE_DIR", str(self.dir / "template")), ("GIT_ATTR_SOURCE", tree)):
            with self.subTest(name=name):
                self.env = {**clean_env, name: value}
                self.git("checkout", "-q", "--orphan", name)
                self.assertIn("github-pat", self.commit(f"token = {FAKE_SECRET}\n", ok=False))
                self.commit(f"token = {FAKE_SECRET}\n", "--no-verify")
                self.assertIn("github-pat", self.git("push", "-q", "origin", name, ok=False))

    def test_repository_gitleaks_config_is_used(self):
        (self.repo / ".gitleaks.toml").write_text("[extend]\nuseDefault = true\n[allowlist]\npaths = ['file.txt']\n")
        self.commit(f"token = {FAKE_SECRET}\n")
        self.git("push", "-q", "origin", "main")

    def test_many_commits_and_remote_refs(self):
        # The list of refs or commits is longer than 128 KiB, the Linux limit for one argument.
        self.commit("clean\n")
        self.git("push", "-q", "origin", "main")
        head = self.git("rev-parse", "HEAD", out=True).strip()
        refs = "".join(f"create refs/heads/b{i} {head}\n" for i in range(3500))
        self.git("update-ref", "--stdin", cwd=self.dir / "remote.git", stdin=refs)
        commits = "".join(
            f"commit refs/heads/main\ncommitter t <t@example.com> {1800000000 + i} +0000\ndata 1\nc\n"
            + (f"from {head}\n" if i == 0 else "")
            + f"M 644 inline n.txt\ndata <<E\n{FAKE_SECRET if i == 5 else i}\nE\n\n" for i in range(3500))
        self.git("fast-import", "--quiet", stdin=commits)
        self.assertIn("github-pat", self.git("push", "-q", "origin", "main", ok=False))

    def test_shallow_clone_can_push(self):
        self.commit("one\n")
        self.commit("two\n")
        self.git("push", "-q", "origin", "main")
        self.git("clone", "-q", "-b", "main", "--depth", "1", f"file://{self.dir}/remote.git", "shallow", cwd=self.dir)
        shutil.copytree(self.repo / ".git/hooks", self.dir / "shallow/.git/hooks", dirs_exist_ok=True)
        self.git("init", "-q", "--bare", "other.git", cwd=self.dir)
        self.git("config", "receive.shallowUpdate", "true", cwd=self.dir / "other.git")
        self.git("push", "-q", str(self.dir / "other.git"), "main", cwd=self.dir / "shallow")

    def test_rewritten_history_does_not_hide_commits(self):
        self.commit("clean\n")
        self.commit(f"token = {FAKE_SECRET}\n", "--no-verify")
        self.commit("clean again\n")
        head, first = self.git("rev-parse", "HEAD", "HEAD~2", out=True).split()
        self.git("replace", "--graft", head, first)
        self.assertIn("github-pat", self.git("push", "-q", "origin", "main", ok=False))
        self.git("replace", "-d", head)
        (self.repo / ".git/info/grafts").write_text(f"{head} {first}\n")
        self.assertIn("github-pat", self.git("push", "-q", "origin", "main", ok=False))

    def test_sha256_repository(self):
        shutil.copytree(self.repo / ".git/hooks", self.dir / "hooks")
        for name, args in (("repo", ["-b", "main"]), ("remote.git", ["--bare"])):
            shutil.rmtree(self.dir / name)
            self.git("init", "-q", "--object-format=sha256", *args, name, cwd=self.dir)
        shutil.copytree(self.dir / "hooks", self.repo / ".git/hooks", dirs_exist_ok=True)
        self.git("remote", "add", "origin", str(self.dir / "remote.git"))
        self.commit("clean\n")
        self.git("push", "-q", "origin", "main")
        self.assertIn("github-pat", self.commit(f"token = {FAKE_SECRET}\n", ok=False))
        self.commit(f"token = {FAKE_SECRET}\n", "--no-verify")
        self.assertIn("github-pat", self.git("push", "-q", "origin", "main", ok=False))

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
        # The first form is from ggshield 1.57, the second from 1.58.
        before = """#!/bin/sh
ggshield secret scan pre-push "$@"
    printf '%s' "$_ggshield_stdin" | ggshield secret scan pre-push "$@"
"""
        after = before.replace("ggshield secret scan", '"$HOME/.local/bin/secret-scan"')
        (hooks / "pre-push").write_text(before)
        self.git("config", "--global", "core.hooksPath", str(hooks))
        script = self.repo / "scripts/secret-scan.sh"
        script.parent.mkdir()
        script.write_text("")
        setup = f'source "{CORE_SETUP}"; source "{GIT_SETUP}"; CONFIGS_DIR="{self.repo}"; configure_git_defaults; configure_git_defaults'

        def configure():
            subprocess.run(["/bin/bash", "-c", setup], env=self.env, capture_output=True, timeout=30)

        link = self.dir / ".local/bin/secret-scan"
        link.parent.parent.write_text("")  # The link cannot be made, so the hooks must stay as they are.
        configure()
        self.assertEqual((hooks / "pre-push").read_text(), before)
        link.parent.parent.unlink()
        configure()  # The script is not executable, so the hooks must stay as they are.
        self.assertEqual((hooks / "pre-push").read_text(), before)
        script.chmod(0o755)
        configure()
        self.assertEqual((hooks / "pre-push").read_text(), after)
        self.assertTrue(link.samefile(script))


if __name__ == "__main__":
    unittest.main()
