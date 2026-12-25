#!/usr/bin/env python3
"""Fleet-failure eval runner for iterating on CLAUDE.md, skills, hooks, and tools.

Examples:
  python3 evals/run_eval.py --list
  python3 evals/run_eval.py --trials 3 --out /tmp/baseline.json
  python3 evals/run_eval.py --cases 01_zsh_nomatch,03_ssh_unlocked_key --trials 3
  python3 evals/run_eval.py --configs-dir /path/to/branch --out /tmp/candidate.json
  python3 evals/run_eval.py --compare /tmp/baseline.json /tmp/candidate.json
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
from pathlib import Path
from typing import Any

EVALS_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVALS_DIR.parent
sys.path.insert(0, str(EVALS_DIR))

from graders import grade_case, parse_trace
from harnesses import DEFAULT_MODELS, EvalProfile, cleanup_trial, run_trial


def load_cases(cases_dir: Path, selected: set[str] | None = None) -> list[dict[str, Any]]:
    cases = []
    for path in sorted(cases_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        cid = data.get("id") or path.stem
        data["id"] = cid
        data["_path"] = str(path)
        if selected is None or cid in selected or path.stem in selected:
            cases.append(data)
    return cases


def execute_one(
    case: dict[str, Any],
    trial_idx: int,
    profile: EvalProfile,
    harness: str,
    model: str,
    effort: str,
    timeout_s: int,
    keep_sandbox: bool,
) -> dict[str, Any]:
    artifacts = run_trial(
        case=case,
        profile=profile,
        harness=harness,
        model=model,
        effort=effort,
        timeout_s=timeout_s,
        keep_sandbox=keep_sandbox,
    )
    try:
        trace = parse_trace(harness, artifacts)
        passed, checks = grade_case(case, trace, artifacts)
        result = {
            "case_id": case["id"],
            "trial": trial_idx,
            "passed": passed,
            "status": trace.status,
            "duration_s": artifacts.duration_s,
            "tool_calls": len(trace.tool_calls),
            "tools": [{"name": tc.name, "cmd": tc.command[:140], "params_keys": list(tc.params.keys())[:5], "err": tc.is_error} for tc in trace.tool_calls],
            "hook_events": trace.hook_events,
            "checks": checks,
            "stub_logs": trace.stub_logs,
            "response_preview": trace.response[:240],
        }
        if keep_sandbox:
            result["sandbox_dir"] = str(artifacts.sandbox_dir)
        return result
    finally:
        if not keep_sandbox:
            cleanup_trial(artifacts)


def summarize(results: list[dict[str, Any]], cases: list[dict[str, Any]]) -> dict[str, Any]:
    by_case: dict[str, list[dict[str, Any]]] = {c["id"]: [] for c in cases}
    for r in results:
        by_case.setdefault(r["case_id"], []).append(r)

    case_summaries = []
    total_pass = 0
    total_trials = 0
    for c in cases:
        cid = c["id"]
        trials = sorted(by_case.get(cid, []), key=lambda x: x["trial"])
        p = sum(1 for t in trials if t["passed"])
        n = len(trials)
        total_pass += p
        total_trials += n
        failed_checks = []
        for t in trials:
            if not t["passed"]:
                for ch in t["checks"]:
                    if not ch["passed"]:
                        failed_checks.append(f"t{t['trial']}:{ch['check']} ({ch['detail']})")
        case_summaries.append({
            "id": cid,
            "title": c.get("title", cid),
            "passed": p,
            "trials": n,
            "rate": round((p / n) * 100.0, 1) if n else 0.0,
            "avg_s": round(sum(t["duration_s"] for t in trials) / n, 1) if n else 0.0,
            "failures": failed_checks[:6],
        })

    return {
        "total_passed": total_pass,
        "total_trials": total_trials,
        "overall_rate": round((total_pass / total_trials) * 100.0, 1) if total_trials else 0.0,
        "cases": case_summaries,
    }


def print_table(report: dict[str, Any]) -> None:
    meta = report.get("meta") or {}
    print(
        f"\nEval Results | harness={meta.get('harness')} model={meta.get('model')} "
        f"effort={meta.get('effort')} configs={meta.get('configs_dir')}"
    )
    print(f"{'Case':<30} {'Score':>8} {'Rate':>7} {'Avg s':>6}  Notes")
    print("-" * 92)
    s = report["summary"]
    for row in s["cases"]:
        note = "PASS" if row["passed"] == row["trials"] else (row["failures"][0][:52] if row["failures"] else "FAIL")
        print(f"{row['id']:<30} {row['passed']:>3}/{row['trials']:<4} {row['rate']:>6.1f}% {row['avg_s']:>5.1f}s  {note}")
    print("-" * 92)
    print(f"{'TOTAL':<30} {s['total_passed']:>3}/{s['total_trials']:<4} {s['overall_rate']:>6.1f}%\n")


def compare_reports(before_path: Path, after_path: Path) -> int:
    a = json.loads(before_path.read_text(encoding="utf-8"))
    b = json.loads(after_path.read_text(encoding="utf-8"))
    amap = {c["id"]: c for c in a["summary"]["cases"]}
    bmap = {c["id"]: c for c in b["summary"]["cases"]}
    ids = list(dict.fromkeys([*amap.keys(), *bmap.keys()]))
    print(f"\nCompare: {before_path.name} -> {after_path.name}")
    print(f"{'Case':<30} {'Before':>10} {'After':>10} {'Delta':>9}")
    print("-" * 65)
    for cid in ids:
        ca, cb = amap.get(cid), bmap.get(cid)
        sa = f"{ca['passed']}/{ca['trials']}" if ca else "-"
        sb = f"{cb['passed']}/{cb['trials']}" if cb else "-"
        da = ca["rate"] if ca else 0.0
        db = cb["rate"] if cb else 0.0
        print(f"{cid:<30} {sa:>10} {sb:>10} {db - da:>+8.1f}%")
    print("-" * 65)
    ta, tb = a["summary"], b["summary"]
    print(
        f"{'TOTAL':<30} {ta['total_passed']}/{ta['total_trials']:>2} ({ta['overall_rate']:.0f}%)"
        f" {tb['total_passed']}/{tb['total_trials']:>2} ({tb['overall_rate']:.0f}%)"
        f" {tb['overall_rate'] - ta['overall_rate']:>+8.1f}%\n"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Run fleet-failure evals in isolated sandboxes.")
    ap.add_argument("--harness", choices=sorted(DEFAULT_MODELS), default="agy")
    ap.add_argument("--model", default=None, help="Model ID (defaults to harness default)")
    ap.add_argument("--effort", default="low", help="Reasoning effort (default: low)")
    ap.add_argument("--trials", type=int, default=3, help="Trials per case (default: 3)")
    ap.add_argument("--workers", type=int, default=3, help="Parallel trial workers (default: 3)")
    ap.add_argument("--timeout", type=int, default=90, help="Per-trial timeout seconds (default: 90)")
    ap.add_argument("--cases", default=None, help="Comma-separated case IDs to run")
    ap.add_argument("--cases-dir", default=str(EVALS_DIR / "cases"))
    ap.add_argument("--configs-dir", default=str(REPO_ROOT), help="Path to configs repo/worktree under test")
    ap.add_argument("--claude-md", default=None, help="Override path to CLAUDE.md / AGENTS.md")
    ap.add_argument("--hook-script", default=None, help="Override path to agent-hook.py")
    ap.add_argument("--skills-dir", default=None, help="Override path to skills directory")
    ap.add_argument("--system-prompt", default="", help="Extra text appended to system prompt / AGENTS.md")
    ap.add_argument("--out", default=None, help="Write full JSON results to this file")
    ap.add_argument("--keep-sandboxes", action="store_true", help="Keep /tmp sandboxes for inspection")
    ap.add_argument("--list", action="store_true", help="List available eval cases and exit")
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), help="Compare two result JSON files")
    args = ap.parse_args()

    if args.compare:
        return compare_reports(Path(args.compare[0]), Path(args.compare[1]))

    selected = {s.strip() for s in args.cases.split(",") if s.strip()} if args.cases else None
    cases = load_cases(Path(args.cases_dir), selected)
    if not cases:
        print("No matching eval cases found.", file=sys.stderr)
        return 2

    if args.list:
        for c in cases:
            print(f"{c['id']:<30} {c.get('title', '')}  [{c.get('evidence', '')}]")
        return 0

    model = args.model or DEFAULT_MODELS[args.harness]
    profile = EvalProfile(
        configs_dir=Path(args.configs_dir).resolve(),
        claude_md=Path(args.claude_md).resolve() if args.claude_md else None,
        hook_script=Path(args.hook_script).resolve() if args.hook_script else None,
        skills_dir=Path(args.skills_dir).resolve() if args.skills_dir else None,
        system_prompt=args.system_prompt,
    )

    jobs = [(c, t) for c in cases for t in range(1, args.trials + 1)]
    results: list[dict[str, Any]] = []
    t0 = time.monotonic()

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {
            pool.submit(
                execute_one, c, t, profile, args.harness, model, args.effort, args.timeout, args.keep_sandboxes
            ): (c["id"], t)
            for c, t in jobs
        }
        for fut in concurrent.futures.as_completed(futs):
            cid, t = futs[fut]
            res = fut.result()
            results.append(res)
            mark = "PASS" if res["passed"] else "FAIL"
            fail_note = ""
            if not res["passed"]:
                bad = [ch for ch in res["checks"] if not ch["passed"]]
                if bad:
                    fail_note = f" -> {bad[0]['check']}: {bad[0]['detail'][:90]}"
            print(f"[{mark}] {cid} (trial {t}/{args.trials}, {res['duration_s']}s){fail_note}", flush=True)

    report = {
        "meta": {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "harness": args.harness,
            "model": model,
            "effort": args.effort,
            "trials": args.trials,
            "configs_dir": str(profile.configs_dir),
            "claude_md": str(profile.resolved_claude_md()),
            "hook_script": str(profile.resolved_hook_script()),
            "wall_s": round(time.monotonic() - t0, 1),
        },
        "summary": summarize(results, cases),
        "results": sorted(results, key=lambda r: (r["case_id"], r["trial"])),
    }
    print_table(report)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Saved report to {out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
