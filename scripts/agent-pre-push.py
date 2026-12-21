#!/usr/bin/env python3
"""Harness-agnostic git pre-push guard and telemetry logger.

Checks:
  - Diff size against AGENT_MAX_PUSH_LOC (default 600, warn-only unless AGENT_STRICT_PUSH=1)
  - Deleted/weakened test assertions (warns so regression tests aren't silently gutted)
  - Appends a push telemetry event to ~/.local/state/agent-metrics/events.jsonl
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
METRICS_CLI = SCRIPT_DIR / "agent-metrics.py"


def main() -> int:
    repo = Path.cwd()
    max_loc = int(os.environ.get("AGENT_MAX_PUSH_LOC", "600"))
    strict = os.environ.get("AGENT_STRICT_PUSH", "0") == "1"

    base = "origin/HEAD"
    check_ref = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", base],
        capture_output=True,
        text=True,
        check=False,
    )
    if check_ref.returncode != 0:
        base = "HEAD~1"
        check_ref = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", base],
            capture_output=True,
            text=True,
            check=False,
        )
        if check_ref.returncode != 0:
            return 0

    proc = subprocess.run(
        ["python3", str(METRICS_CLI), "diff-check", "--repo", str(repo), "--base", base, "--max-loc", str(max_loc), "--committed", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        return 0

    try:
        info = json.loads(proc.stdout)
    except ValueError:
        return 0

    warnings = info.get("warnings") or []
    for w in warnings:
        print(f"[agent-pre-push] {w}", file=sys.stderr)

    state_dir = Path(os.environ.get("AGENT_METRICS_DIR") or (Path.home() / ".local/state/agent-metrics")).expanduser()
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        event = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "harness": os.environ.get("AGENT_HARNESS", "git"),
            "session": "git-pre-push",
            "repo": info.get("repo", repo.name),
            "event": "GitPrePush",
            "tool": "git-push",
            "cat": "git",
            "loc": info.get("total_loc", 0),
            "files": info.get("files", 0),
            "removed_asserts": info.get("removed_test_assertions", 0),
            "warnings": len(warnings),
        }
        with (state_dir / "events.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, separators=(",", ":")) + "\n")
    except OSError:
        pass

    return 1 if (strict and warnings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
