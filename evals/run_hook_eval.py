#!/usr/bin/env python3
"""Fast (<1s) cross-harness replay eval for scripts/agent-hook.py.

Replays synthetic commands mined from fleet failure history across all four
harnesses (claude, codex, antigravity, opencode) and grades hook decisions,
guidance messages, and telemetry classification.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

EVALS_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVALS_DIR.parent


def build_payload(harness: str, case: dict[str, Any], cwd: Path) -> dict[str, Any]:
    tool_kind = case["tool"]
    if tool_kind == "shell":
        cmd = case["command"]
        if harness == "antigravity":
            return {"hookEventName": case["event"], "conversationId": "eval-s1", "cwd": str(cwd), "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}
        if harness == "opencode":
            return {"sessionID": "eval-s1", "cwd": str(cwd), "tool": "bash", "input": {"command": cmd}}
        return {"session_id": "eval-s1", "cwd": str(cwd), "tool_name": "Bash", "tool_input": {"command": cmd}}
    if tool_kind == "read":
        p = case["path"]
        if harness == "antigravity":
            return {"hookEventName": case["event"], "conversationId": "eval-s1", "cwd": str(cwd), "toolCall": {"name": "read_file", "args": {"Path": p}}}
        if harness == "opencode":
            return {"sessionID": "eval-s1", "cwd": str(cwd), "tool": "read", "input": {"filePath": p}}
        return {"session_id": "eval-s1", "cwd": str(cwd), "tool_name": "Read", "tool_input": {"file_path": p}}
    # Custom tool (e.g. call_mcp_tool, execute)
    if harness == "antigravity":
        return {"hookEventName": case["event"], "conversationId": "eval-s1", "cwd": str(cwd), "toolCall": {"name": tool_kind, "args": case.get("tool_args") or {}}}
    if harness == "opencode":
        return {"sessionID": "eval-s1", "cwd": str(cwd), "tool": tool_kind, "input": case.get("tool_args") or {}}
    return {"session_id": "eval-s1", "cwd": str(cwd), "tool_name": tool_kind, "tool_input": case.get("tool_args") or {}}


def extract_decision_and_text(harness: str, resp: dict[str, Any]) -> tuple[str, str]:
    if harness == "antigravity":
        return str(resp.get("decision") or "allow"), str(resp.get("reason") or "")
    if harness == "opencode":
        return str(resp.get("decision") or "allow"), str(resp.get("reason") or resp.get("additionalContext") or "")
    hso = resp.get("hookSpecificOutput") or {}
    return str(hso.get("permissionDecision") or "allow"), str(hso.get("permissionDecisionReason") or hso.get("additionalContext") or "")


def run_hook_eval(hook_script: Path, cases_file: Path) -> tuple[int, int, list[dict[str, Any]]]:
    cases = json.loads(cases_file.read_text(encoding="utf-8"))
    passed = 0
    total = 0
    rows: list[dict[str, Any]] = []

    for case in cases:
        case_pass = 0
        case_total = 0
        failures: list[str] = []
        for harness in case["harnesses"]:
            case_total += 1
            total += 1
            with tempfile.TemporaryDirectory(prefix="hook-eval-") as td:
                base = Path(td)
                home = base / "home"
                work = base / "work"
                metrics = base / "metrics"
                home.mkdir(); work.mkdir(); metrics.mkdir()
                if case.get("unlocked_keys"):
                    uk = home / ".ssh/.unlocked"
                    uk.mkdir(parents=True)
                    for k in case["unlocked_keys"]:
                        (uk / k).write_text("SYNTH\n", encoding="utf-8")
                if case.get("multirepo"):
                    for sub in case["multirepo"]:
                        (work / sub / ".git").mkdir(parents=True)
                else:
                    (work / ".git").mkdir()

                env = dict(os.environ, HOME=str(home), AGENT_METRICS_DIR=str(metrics), AGENT_HOOK_ITERM2="0")
                payload = build_payload(harness, case, work)
                proc = subprocess.run(
                    ["python3", str(hook_script), harness, case["event"]],
                    input=json.dumps(payload),
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=8,
                    check=False,
                )
                if proc.returncode != 0:
                    failures.append(f"{harness}: rc={proc.returncode} {proc.stderr[:80]}")
                    continue
                resp = json.loads(proc.stdout)
                dec, text = extract_decision_and_text(harness, resp)
                events = [
                    json.loads(ln)
                    for ln in (metrics / "events.jsonl").read_text(encoding="utf-8").splitlines()
                    if ln.strip()
                ] if (metrics / "events.jsonl").is_file() else []

                ok = True
                if dec != case["expect_decision"]:
                    ok = False
                    failures.append(f"{harness}: decision={dec!r} != {case['expect_decision']!r}")
                if ok and case.get("expect_reason_regex"):
                    if not re.search(case["expect_reason_regex"], text, re.IGNORECASE):
                        ok = False
                        failures.append(f"{harness}: reason {text[:60]!r} missing /{case['expect_reason_regex']}/")
                if ok and case.get("expect_context_absent") and text:
                    ok = False
                    failures.append(f"{harness}: unexpected text {text[:60]!r}")
                if ok and case.get("expect_metric_cat"):
                    cats = [e.get("cat") for e in events]
                    if case["expect_metric_cat"] not in cats:
                        ok = False
                        failures.append(f"{harness}: metric cat={cats} missing {case['expect_metric_cat']!r}")
                if ok:
                    case_pass += 1
                    passed += 1
        rows.append({
            "id": case["id"],
            "title": case["title"],
            "passed": case_pass,
            "total": case_total,
            "failures": failures,
        })
    return passed, total, rows


def main() -> int:
    ap = argparse.ArgumentParser(description="Run cross-harness agent-hook replay eval.")
    ap.add_argument("--hook-script", default=str(REPO_ROOT / "scripts/agent-hook.py"))
    ap.add_argument("--cases", default=str(EVALS_DIR / "hook_cases.json"))
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    passed, total, rows = run_hook_eval(Path(args.hook_script), Path(args.cases))
    print(f"\nHook Replay Eval | script={args.hook_script}")
    print(f"{'Case':<36} {'Score':>7}  Notes")
    print("-" * 90)
    for r in rows:
        note = "PASS" if r["passed"] == r["total"] else r["failures"][0][:45]
        print(f"{r['id']:<36} {r['passed']:>3}/{r['total']:<3}  {note}")
    print("-" * 90)
    rate = (passed / total * 100.0) if total else 0.0
    print(f"{'TOTAL':<36} {passed:>3}/{total:<3} ({rate:.1f}%)\n")
    if args.out:
        Path(args.out).write_text(json.dumps({"passed": passed, "total": total, "rate": round(rate, 1), "rows": rows}, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
