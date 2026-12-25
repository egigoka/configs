#!/usr/bin/env python3
"""fleet-run against a fake ssh that runs host commands in a local HOME."""
import os
import pathlib
import signal
import subprocess
import tempfile
import time
import unittest

FLEET_RUN = pathlib.Path(__file__).resolve().parents[2] / "opencode-macos/skills/fleet/scripts/fleet-run"

FAKE_SSH = r"""#!/bin/bash
known=" $FAKE_KNOWN "; dead=" $FAKE_DEAD "
if [ "$1" = -G ]; then
  case "$known" in *" $2 "*) echo "hostname 10.0.0.1" ;; *) echo "hostname $2" ;; esac
  echo "identityfile ~/.ssh/id_ed25519_box"; exit
fi
while [ "${1#-}" != "$1" ]; do shift 2; done
alias=$1; shift
echo "$alias" >> "$HOME/ssh.log"
case "$dead" in *" $alias "*) echo "No route to host" >&2; exit 255 ;; esac
cd "$HOME" && exec sh -c "$*"
"""

FAKE_GH = r"""#!/bin/bash
printf '%s\n' "$@" > "$HOME/gh.log"
"""


class FleetRunTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = pathlib.Path(directory.name)
        self.key = self.home / ".ssh/.unlocked/id_ed25519_box"
        self.key.parent.mkdir(parents=True)
        self.key.touch()
        tools = self.home / "bin"
        tools.mkdir()
        for name, text in (("ssh", FAKE_SSH), ("gh", FAKE_GH)):
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.home), PATH=f"{tools}:{os.environ['PATH']}",
                        FAKE_KNOWN="box boxt", FAKE_DEAD="", GIT_CONFIG_GLOBAL="/dev/null")
        self.repo = self.home / "work"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("remote", "add", "origin", "https://github.com/me/demo.git")
        (self.repo / "file").write_text("committed\n")
        self.git("add", "file")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")
        self.sha = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def command(self, *args):
        return ["python3", str(FLEET_RUN), *args]

    def run_fleet(self, *args, **env):
        return subprocess.run(self.command(*args), cwd=self.repo, env={**self.env, **env},
                              capture_output=True, text=True, timeout=30)

    def routes(self):
        return list(dict.fromkeys((self.home / "ssh.log").read_text().split()))

    def test_direct_route_wins_and_committed_code_runs(self):
        (self.repo / "file").write_text("edited\n")
        result = self.run_fleet("box", "--name", "unit", "--", "cat file")
        self.assertEqual((result.returncode, result.stdout), (0, "committed\n"), result.stderr)
        self.assertIn("uncommitted edits are not included", result.stderr)
        self.assertEqual(self.routes(), ["box"])
        status = (self.home / "gh.log").read_text()
        for expected in (f"repos/me/demo/statuses/{self.sha}", "state=success", "context=fleet/unit"):
            self.assertIn(expected, status)
        self.assertNotIn("box", status)
        self.assertEqual(list((self.home / "fleet/.jobs").iterdir()), [])

    def test_tailscale_is_used_only_after_the_direct_route_fails(self):
        result = self.run_fleet("box", "--no-status", "--", "true", FAKE_DEAD="box")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.routes(), ["box", "boxt"])
        self.assertFalse((self.home / "gh.log").exists())

    def test_no_route_reports_unreachable_without_a_status(self):
        result = self.run_fleet("box", "--", "true", FAKE_DEAD="box boxt")
        self.assertEqual(result.returncode, 69)
        self.assertIn("Debug Tailscale", result.stderr)
        self.assertFalse((self.home / "gh.log").exists())

    def test_locked_key_and_unknown_host_are_bad_input(self):
        self.assertEqual(self.run_fleet("other", "--", "true").returncode, 2)
        self.key.unlink()
        result = self.run_fleet("box", "--", "true")
        self.assertEqual(result.returncode, 2)
        self.assertIn("locked", result.stderr)

    def test_command_failure_is_a_failure_status(self):
        for code, reported in ((7, 7), (75, 1), (255, 1)):
            with self.subTest(code=code):
                result = self.run_fleet("box", "--", f"exit {code}")
                self.assertEqual(result.returncode, reported, result.stderr)
                self.assertIn("state=failure", (self.home / "gh.log").read_text())

    def test_killed_client_stops_the_job_and_frees_the_host(self):
        marker = self.home / "started"
        client = subprocess.Popen(self.command("box", "--no-status", "--", f"echo $$ > {marker}; sleep 60"),
                                  cwd=self.repo, env=self.env, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 20
        while not (marker.exists() and marker.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        client.send_signal(signal.SIGTERM)
        client.wait(timeout=20)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)
        self.assertEqual(self.run_fleet("box", "--no-status", "--", "true").returncode, 0)

    def test_second_job_waits_for_the_first(self):
        log = self.home / "order"
        jobs = [subprocess.Popen(self.command("box", "--no-status", "--",
                                              f"echo start >> {log}; sleep 0.5; echo end >> {log}"),
                                 cwd=self.repo, env=self.env, stderr=subprocess.DEVNULL) for _ in range(2)]
        self.assertEqual([job.wait(timeout=30) for job in jobs], [0, 0])
        self.assertEqual(log.read_text().split(), ["start", "end"] * 2)

    def test_killed_queued_job_exits_promptly_and_never_runs(self):
        started = self.home / "first_started"
        ran = self.home / "second_ran"
        first = subprocess.Popen(self.command("box", "--no-status", "--",
                                              f"touch {started}; sleep 4"),
                                 cwd=self.repo, env=self.env, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 20
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        second = subprocess.Popen(self.command("box", "--no-status", "--", f"touch {ran}"),
                                  cwd=self.repo, env=self.env, stderr=subprocess.PIPE, text=True)
        line = ""
        while "waiting for" not in line and time.monotonic() < deadline:
            line = second.stderr.readline()
            if not line:
                break
        self.assertIn("waiting for", line)
        second.send_signal(signal.SIGTERM)
        t0 = time.monotonic()
        second.wait(timeout=3)
        second.stderr.close()
        self.assertLess(time.monotonic() - t0, 2.5)
        self.assertEqual(first.wait(timeout=20), 0)
        self.assertFalse(ran.exists())
        self.assertEqual(list((self.home / "fleet/.jobs").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
