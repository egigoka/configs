#!/usr/bin/env python3
"""Metrics, git-outcome analyzer, diff guard, and pipeline benchmark tracker."""

from __future__ import annotations

import argparse
import collections
import contextlib
import datetime
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
from pathlib import Path

# T3 provider instances that serve each model family. Antigravity is left out: it is not paid for.
FAMILY_PROVIDERS = {"gpt": ("codex", "opencode"), "claude": ("claudeAgent",)}
# Messages T3 showed when a provider had no quota or no paid plan. Add a new wording here when a provider changes it.
QUOTA_ERROR_RE = re.compile(
    r"hit your usage limit|usage limit reached|accounts are cooling down"
    r"|Claude API rate limit reached|can.t use your Claude subscription",
    re.IGNORECASE,
)
FIXUP_SUBJECT_RE = re.compile(r"\b(fix|fixup|revert|hotfix|regression|oops)\b", re.IGNORECASE)
TEST_FILE_RE = re.compile(r"(test|spec)", re.IGNORECASE)
ASSERT_LINE_RE = re.compile(
    r"(?:\b(?:assert|expect|require)\b|\b(?:t\.(?:Error|Fatal)\w*|XCTAssert\w*|self\.assert\w*)|#(?:expect|require)\b)"
)


def net_removed_assertions(diff_text: str) -> int:
    """Assertions removed minus assertions added, per file, floored at zero.
    Changing an expected value (version bumps) is -1/+1 and nets to zero."""
    total = 0
    removed = added = 0
    for line in diff_text.splitlines() + ["diff --git end"]:
        if line.startswith("diff --git "):
            total += max(0, removed - added)
            removed = added = 0
        elif line.startswith("-") and not line.startswith("---") and ASSERT_LINE_RE.search(line):
            removed += 1
        elif line.startswith("+") and not line.startswith("+++") and ASSERT_LINE_RE.search(line):
            added += 1
    return total


def state_root() -> Path:
    custom = os.environ.get("AGENT_METRICS_DIR")
    if custom:
        return Path(custom).expanduser()
    return Path.home() / ".local/state/agent-metrics"


def events_path() -> Path:
    custom = os.environ.get("AGENT_METRICS_FILE")
    if custom:
        return Path(custom).expanduser()
    return state_root() / "events.jsonl"


def benchmarks_path() -> Path:
    return state_root() / "benchmarks.jsonl"


def load_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except ValueError:
            continue
    return rows


def parse_ts(raw: str) -> datetime.datetime | None:
    try:
        return datetime.datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def summarize_events(rows: list[dict]) -> dict:
    by_harness: dict[str, dict] = {}
    for r in rows:
        h = r.get("harness", "unknown")
        bucket = by_harness.setdefault(
            h,
            {
                "sessions": set(),
                "pre_calls": 0,
                "grep": 0,
                "symbol_grep": 0,
                "lsp": 0,
                "lsp_errors": 0,
                "edit": 0,
                "read": 0,
                "shell": 0,
                "delegate": 0,
                "nudges": 0,
                "post_edit_runs": 0,
                "post_edit_fails": 0,
                "post_edit_ms": [],
                "secret_denies": 0,
                "wait_denies": 0,
                "pushes": 0,
                "push_warnings": 0,
                "push_removed_asserts": 0,
                "hints": {},
            },
        )
        if r.get("session"):
            bucket["sessions"].add(r["session"])
        ev = r.get("event")
        cat = r.get("cat")
        if ev == "GitPrePush":
            bucket["pushes"] += 1
            bucket["push_warnings"] += int(r.get("warnings") or 0)
            bucket["push_removed_asserts"] += int(r.get("removed_asserts") or 0)
            continue
        if ev in ("SessionStart", "PreToolUse"):
            for hint in r.get("hints") or ():
                if isinstance(hint, str) and hint:
                    bucket["hints"][hint] = bucket["hints"].get(hint, 0) + 1
        if ev == "PreToolUse":
            bucket["pre_calls"] += 1
            if cat in bucket:
                bucket[cat] += 1
            if cat == "grep" and r.get("grep_kind") == "symbol":
                bucket["symbol_grep"] += 1
            if r.get("nudge") == "lsp":
                bucket["nudges"] += 1
            if r.get("decision") == "deny":
                if r.get("deny_kind", "secret") == "secret":
                    bucket["secret_denies"] += 1
                elif r.get("deny_kind") == "wait":
                    bucket["wait_denies"] += 1
        elif ev in ("PostToolUse", "PostToolUseFailure"):
            if r.get("lsp_error"):
                bucket["lsp_errors"] += 1
            if ev == "PostToolUse" and "post_edit_ok" in r:
                bucket["post_edit_runs"] += 1
                if not r["post_edit_ok"]:
                    bucket["post_edit_fails"] += 1
                bucket["post_edit_ms"].append(int(r.get("post_edit_ms", 0)))

    summary = {}
    for h, b in sorted(by_harness.items()):
        total_search = b["grep"] + b["lsp"]
        lsp_pct = round(100.0 * b["lsp"] / total_search, 1) if total_search else 0.0
        sym_search = b["symbol_grep"] + b["lsp"]
        sym_lsp_pct = round(100.0 * b["lsp"] / sym_search, 1) if sym_search else None
        avg_ms = round(statistics.mean(b["post_edit_ms"]), 1) if b["post_edit_ms"] else 0.0
        summary[h] = {
            "sessions": len(b["sessions"]),
            "tool_calls": b["pre_calls"],
            "grep": b["grep"],
            "symbol_grep": b["symbol_grep"],
            "lsp": b["lsp"],
            "lsp_errors": b["lsp_errors"],
            "lsp_share_pct": lsp_pct,
            "symbol_lsp_share_pct": sym_lsp_pct,
            "nudges": b["nudges"],
            "post_edit_runs": b["post_edit_runs"],
            "post_edit_fails": b["post_edit_fails"],
            "post_edit_avg_ms": avg_ms,
            "secret_denies": b["secret_denies"],
            "wait_denies": b["wait_denies"],
            "pushes": b["pushes"],
            "push_warnings": b["push_warnings"],
            "push_removed_asserts": b["push_removed_asserts"],
            "hints": dict(sorted(b["hints"].items())),
            "delegations": b["delegate"],
        }
    return summary


def fetch_default_branch(repo: Path) -> tuple[str, str]:
    """Fetch the remote default branch and return its ref, plus a warning if that did
    not work. Local checkouts lag behind merged PRs. Repos without a remote use HEAD."""
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True, check=False,
                              timeout=60, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))

    remotes = git("remote").stdout.split()
    if not remotes:
        return "HEAD", ""
    remote = "origin" if "origin" in remotes else remotes[0]
    error = ""
    try:
        # A remote can change its default branch. `set-head --auto` asks it which one is current.
        for args in (("fetch", "--quiet", remote), ("remote", "set-head", remote, "--auto")):
            proc = git(*args)
            if proc.returncode:
                error = proc.stderr.strip()
                break
    except subprocess.TimeoutExpired:
        error = "timed out"
    ref = git("symbolic-ref", "--quiet", "--short", f"refs/remotes/{remote}/HEAD").stdout.strip()
    if not ref:
        return "HEAD", f"no default branch found on {remote}, read local HEAD: {error}"
    return ref, f"could not refresh {ref}, commits may be missing: {error}" if error else ""


def summarize_git(repo: Path, days: int, now: int) -> dict:
    period = days * 86400
    window = 48 * 3600
    mature = now - window
    ref, warning = fetch_default_branch(repo)
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "log",
            f"--since=@{mature - 2 * period}",
            f"--until=@{now}",
            "--no-merges",
            "--format=COMMIT\t%H\t%ct\t%s",
            "--numstat",
            ref,
            "--",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return {"error": proc.stderr.strip()}

    commits = []
    cur = None
    for line in proc.stdout.splitlines():
        if line.startswith("COMMIT\t"):
            _, sha, ts, subject = line.split("\t", 3)
            cur = {"sha": sha, "ts": int(ts), "subject": subject, "added": 0, "deleted": 0, "files": set()}
            commits.append(cur)
        elif cur is not None and "\t" in line:
            parts = line.split("\t", 2)
            if len(parts) == 3:
                a, d, fname = parts
                if a.isdigit():
                    cur["added"] += int(a)
                if d.isdigit():
                    cur["deleted"] += int(d)
                cur["files"].add(fname)

    # Recent fixes count as evidence even while their own observation window is open.
    next_fix = {}
    for c in sorted(commits, key=lambda c: c["ts"], reverse=True):
        c["followup"] = any(f in next_fix and next_fix[f] <= c["ts"] + window for f in c["files"])
        if FIXUP_SUBJECT_RE.search(c["subject"]):
            next_fix.update(dict.fromkeys(c["files"], c["ts"]))

    def outcomes(end: int) -> dict:
        eligible = [c for c in commits if end - period < c["ts"] <= end]
        count = sum(c["followup"] for c in eligible)
        return {
            "fixup_48h_count": count,
            "fixup_48h_eligible": len(eligible),
            "fixup_48h_pct": round(100 * count / len(eligible), 1) if eligible else None,
        }

    locs = [c["added"] + c["deleted"] for c in commits if c["ts"] > now - period]
    return {
        "repo": repo_display_name(repo),
        "ref": ref,
        "warning": warning,
        "commits": len(locs),
        "median_loc": round(statistics.median(locs), 1) if locs else 0.0,
        "p90_loc": sorted(locs)[(9 * len(locs) + 9) // 10 - 1] if locs else 0,
        "fixup_48h_pending": sum(c["ts"] > mature for c in commits),
        **outcomes(mature),
        "previous": outcomes(mature - period),
    }


def repo_display_name(path: Path) -> str:
    """Main repo name, so linked worktrees (apple-fix-*) report as their repo (apple)."""
    proc = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        text=True, capture_output=True, check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        common = Path(proc.stdout.strip())
        return (common.parent if common.name == ".git" else common).name
    return path.name


def resolve_diff_base(repo: Path, base: str) -> str:
    """Fork point of HEAD and base. Diffing against base itself counts newer
    base-side commits as removed lines (false TEST_ASSERT_REMOVED on diverged branches)."""
    proc = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "HEAD", base],
        text=True, capture_output=True, check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else base


def cmd_diff_check(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    base = resolve_diff_base(repo, args.base)
    target = ["HEAD"] if args.committed else []
    stat = subprocess.run(
        ["git", "-C", str(repo), "diff", "--numstat", base, *target],
        text=True,
        capture_output=True,
        check=False,
    )
    if stat.returncode != 0:
        print(f"diff-check error: {stat.stderr.strip()}", file=sys.stderr)
        return 2

    added = deleted = files = 0
    touched_tests: list[str] = []
    for line in stat.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        files += 1
        a, d, fname = parts
        if a.isdigit():
            added += int(a)
        if d.isdigit():
            deleted += int(d)
        if TEST_FILE_RE.search(fname):
            touched_tests.append(fname)

    total_loc = added + deleted
    warnings: list[str] = []
    if args.max_loc and total_loc > args.max_loc:
        warnings.append(f"DIFF_BLOAT: {total_loc} LOC (+{added}/-{deleted}) across {files} files exceeds budget {args.max_loc}")

    removed_asserts = 0
    if touched_tests:
        diff = subprocess.run(
            ["git", "-C", str(repo), "diff", "-U0", base, *target, "--", *touched_tests],
            text=True,
            capture_output=True,
            check=False,
        )
        removed_asserts = net_removed_assertions(diff.stdout)
        if removed_asserts > 0:
            warnings.append(
                f"TEST_ASSERT_REMOVED: net {removed_asserts} assertion line(s) removed in {len(touched_tests)} test file(s) — verify no regression test was weakened"
            )

    result = {
        "repo": repo_display_name(repo),
        "base": base,
        "files": files,
        "added": added,
        "deleted": deleted,
        "total_loc": total_loc,
        "removed_test_assertions": removed_asserts,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"{repo.name}: +{added}/-{deleted} ({total_loc} LOC, {files} files)")
        for w in warnings:
            print(f"  WARN: {w}")
    return 1 if (warnings and args.strict) else 0


def cmd_install_git_hook(args: argparse.Namespace) -> int:
    hook_bin = Path.home() / ".local/bin/agent-pre-push"
    if not hook_bin.exists():
        hook_bin = Path(__file__).resolve().parent / "agent-pre-push.py"
    installed = 0
    for raw in args.repos:
        repo = Path(raw).expanduser().resolve()
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
            text=True,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            print(f"skip (not a git repo): {repo}", file=sys.stderr)
            continue
        common = Path(proc.stdout.strip())
        if not common.is_absolute():
            common = (repo / common).resolve()
        hooks_dir = common / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        target = hooks_dir / "pre-push"
        marker = "# managed-by: agent-metrics install-git-hook"
        if target.exists() and not target.is_symlink():
            body = target.read_text(encoding="utf-8", errors="replace")
            if marker not in body and "agent-pre-push" not in body:
                print(f"skip (existing custom pre-push): {target}", file=sys.stderr)
                continue
        script = f"#!/bin/sh\n{marker}\nexec {hook_bin} \"$@\"\n"
        target.write_text(script, encoding="utf-8")
        target.chmod(0o755)
        installed += 1
        print(f"installed: {target}")
    return 0 if installed or not args.repos else 1


def parse_skill_frontmatter(skill_md: Path) -> tuple[str, str, bool]:
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    name = skill_md.parent.name
    desc = ""
    disabled = False
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            fm = parts[1]
            m_name = re.search(r"^name:\s*(.+)$", fm, re.MULTILINE)
            if m_name:
                name = m_name.group(1).strip().strip("\"'")
            m_desc = re.search(r"^description:\s*(.+)$", fm, re.MULTILINE)
            if m_desc:
                desc = m_desc.group(1).strip().strip("\"'")
            if re.search(r"^disable-model-invocation:\s*true\b", fm, re.MULTILINE):
                disabled = True
    return name, desc, disabled


def cmd_prune_audit(args: argparse.Namespace) -> int:
    skills_dir = Path(args.skills_dir).expanduser().resolve()
    if not skills_dir.is_dir():
        print(f"skills dir not found: {skills_dir}", file=sys.stderr)
        return 2

    skills = []
    for entry in sorted(skills_dir.iterdir()):
        md = entry / "SKILL.md"
        if md.is_file():
            name, desc, disabled = parse_skill_frontmatter(md)
            size_bytes = md.stat().st_size
            skills.append({
                "dir": entry.name,
                "name": name,
                "desc_chars": len(desc),
                "file_bytes": size_bytes,
                "disabled": disabled,
            })

    events = load_jsonl(events_path())
    skill_hits: collections.Counter[str] = collections.Counter()
    for r in events:
        if r.get("tool", "").lower() == "skill":
            skill_hits[r.get("file", "")] += 1

    active_skills = [s for s in skills if not s["disabled"]]
    total_meta_chars = sum(len(s["name"]) + s["desc_chars"] + 20 for s in active_skills)
    est_prompt_tokens = round(total_meta_chars / 4)

    # Group by prefix family to surface overlapping clusters (e.g. caveman-*, swiftui-*, principle-*).
    families: dict[str, list[str]] = collections.defaultdict(list)
    for s in skills:
        prefix = s["dir"].split("-", 1)[0]
        families[prefix].append(s["dir"])
    clusters = {k: v for k, v in sorted(families.items()) if len(v) >= 3}

    if args.json:
        print(json.dumps({
            "total_skills": len(skills),
            "model_visible_skills": len(active_skills),
            "disabled_model_invocation": len(skills) - len(active_skills),
            "est_system_prompt_tokens": est_prompt_tokens,
            "clusters": clusters,
            "skills": skills,
        }, indent=2))
        return 0

    print(f"# Skill Harness Audit ({skills_dir})")
    print(f"- Total skills: **{len(skills)}** ({len(active_skills)} injected into model prompts, {len(skills) - len(active_skills)} manual-only)")
    print(f"- Estimated system-prompt metadata overhead per turn: **~{est_prompt_tokens} tokens** ({total_meta_chars} chars)")
    if clusters:
        print("\n## Overlapping Clusters (3+ skills sharing prefix — subtraction candidates)")
        for prefix, names in clusters.items():
            print(f"- `{prefix}-*` ({len(names)}): {', '.join(names)}")
    largest = sorted(skills, key=lambda s: -s["file_bytes"])[:8]
    print("\n## Largest SKILL.md Files")
    for s in largest:
        flag = " [manual-only]" if s["disabled"] else ""
        print(f"- `{s['dir']}`: {s['file_bytes']} bytes (desc {s['desc_chars']} chars){flag}")
    return 0


def cmd_log_bench(args: argparse.Namespace) -> int:
    return append_benchmark(json.loads(args.json))


def model_family(model: str) -> str:
    return model.rsplit("/", 1)[-1].split("-", 1)[0].lower()


def cmd_log_review(args: argparse.Namespace) -> int:
    family = model_family(args.author)
    quota_errors = {}
    if family == model_family(args.reviewer):
        quota_errors = {p: text.strip() for p, _, text in (e.partition("=") for e in args.quota_error)}
        missing = [p for f, providers in FAMILY_PROVIDERS.items() if f != family
                   for p in providers if not QUOTA_ERROR_RE.search(quota_errors.get(p, ""))]
        if missing:
            print(f"Author and reviewer are both {family}. A same-family review counts only when other quota is out. "
                  f"Pass --quota-error PROVIDER=\"<exact quota error>\" for: {', '.join(missing)}. "
                  "No error means quota is left: run the cross-family review.", file=sys.stderr)
            return 2
    repo = Path(args.repo).expanduser().resolve()
    reasons = [r.strip() for r in args.reject]
    if len(args.fix_commit) + len(reasons) != args.raised or not all(reasons):
        print("Each raised blocker needs one --fix-commit SHA or one --reject reason. "
              "Repeat the SHA when one commit fixes several blockers.", file=sys.stderr)
        return 2
    commits = []
    for sha in args.fix_commit:
        proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "--end-of-options", f"{sha}^{{commit}}"],
                              text=True, capture_output=True, check=False)
        if proc.returncode != 0:
            print(f"--fix-commit {sha} is not a commit in {repo}", file=sys.stderr)
            return 2
        commits.append(proc.stdout.strip())
    return append_benchmark({
        "kind": "review", "repo": repo_display_name(repo),
        "author": args.author, "reviewer": args.reviewer, "cold_read": args.cold_read,
        "blockers_raised": args.raised, "blockers_actionable": len(commits),
        "fix_commits": commits, "rejections": reasons, "quota_errors": quota_errors,
        "exp": os.environ.get("AGENT_EXPERIMENT_TAG"),
    })


def append_benchmark(data: dict) -> int:
    data.setdefault("ts", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    path = benchmarks_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(data, separators=(",", ":")) + "\n")
    print(f"Logged benchmark row to {path}")
    return 0


def summarize_reviews(rows: list[dict]) -> dict:
    reviews = {}
    for r in rows:
        if r.get("kind") != "review":
            continue
        reviewer = r.get("reviewer")
        raised, fixed = r.get("blockers_raised"), r.get("blockers_actionable")
        if not (isinstance(reviewer, str) and reviewer and r.get("cold_read") in ("match", "drift")
                and type(raised) is int and type(fixed) is int and 0 <= fixed <= raised):
            continue
        stats = reviews.setdefault(reviewer, {"runs": 0, "drift": 0, "raised": 0, "fixed": 0, "unproven": 0, "same_family": 0})
        stats["runs"] += 1
        stats["drift"] += r["cold_read"] == "drift"
        stats["raised"] += raised
        stats["fixed"] += fixed
        stats["same_family"] += model_family(r.get("author") or "") == model_family(reviewer)
        stats["unproven"] += 0 if "fix_commits" in r else fixed  # rows from before --fix-commit
    for s in reviews.values():
        s["actionable_pct"] = round(100 * s["fixed"] / s["raised"], 1) if s["raised"] else None
    return reviews


def rate(pct: float | None, hits: int, total: int) -> str:
    return f"{pct}% ({hits}/{total})" if total else "n/a (no sample)"


def cmd_report(args: argparse.Namespace) -> int:
    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(days=args.days)
    repo = Path(args.repo).expanduser().resolve() if args.repo else None
    name = args.repo_name or (repo_display_name(repo) if repo else None)

    def selected(path: Path) -> list[dict]:
        return [
            r for r in load_jsonl(path)
            if (not name or r.get("repo") == name)
            and (not args.experiment or r.get("exp") == args.experiment)
            and (ts := parse_ts(r.get("ts"))) is not None and cutoff < ts <= now
        ]

    event_summary = summarize_events(selected(events_path()))
    rows = selected(benchmarks_path())
    reviews = summarize_reviews(rows)
    benches = [b for b in rows if b.get("kind") != "review"]
    git_summary = summarize_git(repo, args.days, int(now.timestamp())) if repo else None

    if args.json:
        print(json.dumps({"events": event_summary, "git": git_summary, "benchmarks": benches, "reviews": reviews}, indent=2))
        return 0

    print(f"# Agent Loop Metrics (last {args.days}d, {name or 'all repos'})")
    if event_summary:
        print("\n## Hook Telemetry by Harness")
        print("| Harness | Sessions | Calls | Grep (sym) | LSP/Graph (err) | LSP % | Nudges | Post-Edit Runs | Inline Catches | Avg ms |")
        print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for h, s in event_summary.items():
            if h == "git" and s["tool_calls"] == 0 and s["pushes"] > 0:
                continue
            share = f"{s['lsp_share_pct']}%" if s["grep"] + s["lsp"] else "n/a"
            if s["symbol_lsp_share_pct"] is not None:
                share = f"{s['symbol_lsp_share_pct']}% sym"
            latency = s["post_edit_avg_ms"] if s["post_edit_runs"] else "n/a"
            grep_col = f"{s['grep']} ({s['symbol_grep']})" if s["symbol_grep"] else str(s["grep"])
            lsp_col = f"{s['lsp']} ({s['lsp_errors']})" if s["lsp_errors"] else str(s["lsp"])
            print(
                f"| {h} | {s['sessions']} | {s['tool_calls']} | {grep_col} | {lsp_col} | "
                f"{share} | {s['nudges']} | {s['post_edit_runs']} | "
                f"{s['post_edit_fails']} | {latency} |"
            )
        for h, s in event_summary.items():
            if s["pushes"]:
                print(
                    f"- {h} pre-push: {s['pushes']} pushes "
                    f"({s['push_warnings']} warnings, {s['push_removed_asserts']} removed test asserts)"
                )
            if s["nudges"] and not s["lsp"]:
                print(f"- {h}: {s['nudges']} LSP tips, 0 LSP calls. Delete the tip if this repeats next week.")
            if s.get("hints"):
                parts = ", ".join(f"{k}={v}" for k, v in s["hints"].items())
                print(f"- {h} guards: {parts}")
    else:
        print("\nNo hook events recorded for this selection.")

    if git_summary and "error" in git_summary:
        print(f"Git outcomes unavailable: {git_summary['error']}", file=sys.stderr)
    elif git_summary:
        if git_summary["warning"]:
            print(f"WARNING: {git_summary['warning']}")
        print(
            f"\n## Git Outcomes ({git_summary['repo']}, {git_summary['ref']})\n"
            f"- Commits: {git_summary['commits']} | Median LOC: {git_summary['median_loc']} | "
            f"p90 LOC: {git_summary['p90_loc']}\n"
            f"- Same-file fix/revert within 48h (proxy, {git_summary['fixup_48h_pending']} pending)"
        )
        for label, s in [(f"{args.days}d ending 48h ago", git_summary), (f"Previous {args.days}d", git_summary["previous"])]:
            print(f"  - {label}: " + rate(s["fixup_48h_pct"], s["fixup_48h_count"], s["fixup_48h_eligible"]))

    print("\n## Recorded reviews")
    if not reviews:
        print("No review outcomes recorded for this selection.")
    for reviewer, s in sorted(reviews.items()):
        fixed = rate(s["actionable_pct"], s["fixed"], s["raised"])
        if s["fixed"] * 100 < 40 * s["raised"]:
            fixed += " (below 40%)"
        if s["unproven"]:
            fixed += f" ({s['unproven']} self-reported, no fix commit)"
        label = "review" if s["runs"] == 1 else "reviews"
        print(f"- {reviewer}: {s['runs']} {label} | blockers fixed/raised: {fixed} | Cold Read drift: {s['drift']}/{s['runs']} | same-family: {s['same_family']}")

    if benches:
        print("\n## Pipeline Benchmarks")
        print("| Pipeline | Model | Task | Wall s | LOC | Tests | Size Viol | Complexity Δ | Cold Read | Blockers (Act/Tot) |")
        print("| --- | --- | --- | ---: | ---: | --- | ---: | --- | --- | --- |")
        for b in benches[-20:]:
            act = b.get("blockers_actionable", 0)
            tot = b.get("blockers_raised", 0)
            print(
                f"| {b.get('pipeline','')} | {b.get('model','')} | {b.get('task','')} | "
                f"{b.get('wall_s','')} | {b.get('loc','')} | {b.get('tests','')} | "
                f"{b.get('size_violations','')} | {b.get('complexity_delta','')} | "
                f"{b.get('cold_read','')} | {act}/{tot} |"
            )
    return 0


# Tools whose duration is the user's or another agent's time, not tool latency.
WAIT_TOOLS = re.compile(r"^(?:AskUserQuestion|ExitPlanMode|Agent|Task|Workflow|question|subagent)$|wait|request_secret|request_user_input|delegate_task")
CODE_CMD_RE = re.compile(r"""\b(?:cmd|command)["']?\s*:\s*(`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""", re.DOTALL)
ERROR_LINE_RE = re.compile(r"error|fail|fatal|denied|not found|no such|cannot|unable|timed out|traceback|invalid", re.IGNORECASE)
CODEX_EXIT_RE = re.compile(r"^Process exited with code (\d+)", re.MULTILINE)
# Matches only values it fully understands. Any other value (backslash, nested quote) stops the prefix,
# so the group shows the variable name and never a piece of the value.
SHELL_WORD = r"""(?:'[^'\\]*'|"(?:[^"$`\\]|\$(?!\())*"|\$\(\([^()]*\)\)|\$\([^()]*\)|[^\s;&|<>()'"`\\])*"""
SHELL_PREFIX_RE = re.compile(rf"\s*(?:(?:cd\s+{SHELL_WORD}\s*(?:&&|;|\n)|\w+={SHELL_WORD}(?:\s*(?:&&|;|\n)|\s))\s*)+")
JS_COMMANDS = "add build ci exec install publish remove run test update"
# Exact pairs. Any other second word can be an argument, so it stays hidden.
SUBCOMMANDS = {program: frozenset(names.split()) for program, names in {
    "adb": "devices install logcat pull push shell uninstall",
    "brew": "bundle cleanup info install list outdated search uninstall update upgrade",
    "bun": JS_COMMANDS,
    "cargo": "add bench build check clean clippy fetch fmt install run test update",
    "docker": "build compose exec images inspect logs ps pull push rm run start stop",
    "gh": "api auth issue pr release repo run search workflow",
    "git": "add am apply bisect blame branch checkout cherry-pick clean clone commit config describe diff fetch for-each-ref "
           "grep init log ls-files ls-remote ls-tree merge merge-base mv pull push rebase remote reset restore rev-list rev-parse "
           "revert rm show show-ref stash status submodule switch tag worktree",
    "go": "build clean env fmt generate get install list mod run test tool version vet",
    "kubectl": "apply delete describe exec get logs rollout",
    "launchctl": "bootout bootstrap kickstart list load print unload",
    "npm": JS_COMMANDS, "pnpm": JS_COMMANDS, "yarn": JS_COMMANDS,
    "pip": "download freeze install list show uninstall",
    "swift": "build format package run test",
    "systemctl": "daemon-reload disable enable reload restart start status stop",
    "uv": "add build lock pip python remove run sync tool venv",
    "xcrun": "devicectl notarytool simctl stapler swift xcodebuild xcresulttool xctrace",
}.items()}


def as_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text") or "") if isinstance(c, dict) else str(c) for c in content)
    return "" if content is None else json.dumps(content, ensure_ascii=False)


def iso_seconds(raw: object) -> float | None:
    try:
        return datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def iter_jsonl(path: Path):
    """Stream rows with their line numbers. Transcripts can be hundreds of megabytes."""
    with path.open(encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, 1):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield number, row


def recent_transcripts(root: Path, cutoff: float) -> list[Path]:
    return [p for p in sorted(root.rglob("*.jsonl")) if p.stat().st_mtime >= cutoff]


def claude_calls(root: Path, cutoff: float):
    for path in recent_transcripts(root, cutoff):
        pending: dict[str, dict] = {}
        for number, row in iter_jsonl(path):
            message = row.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            for part in content if isinstance(content, list) else []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "tool_use":
                    args = part.get("input") if isinstance(part.get("input"), dict) else {}
                    pending[part.get("id")] = {
                        "id": part.get("id"), "harness": "claude", "session": path.stem,
                        "cwd": row.get("cwd") or "", "start": iso_seconds(row.get("timestamp")),
                        "tool": part.get("name") or "", "cmd": str(args.get("command") or ""), "ref": f"{path}:{number}",
                    }
                elif part.get("type") == "tool_result" and (call := pending.pop(part.get("tool_use_id"), None)):
                    yield dict(call, end=iso_seconds(row.get("timestamp")), failed=bool(part.get("is_error")),
                               output=as_text(part.get("content")))


def failed_command(result: object) -> dict | None:
    """First failed {"exit_code": 1, "output": "..."} in a script result, alone or inside lists and wrappers."""
    if isinstance(result, list):
        return next((found for item in result if (found := failed_command(item))), None)
    if not isinstance(result, dict):
        return None
    if isinstance(result.get("exit_code"), int) and "output" in result:
        return result if result["exit_code"] else None
    return failed_command(result.get("value")) or failed_command(result.get("result"))


def codex_result(content: object) -> tuple[bool, str]:
    """Failure state and the text that explains it. Command output can quote other exit codes."""
    text = as_text(content)
    header = re.split(r"^Output:", text, maxsplit=1, flags=re.MULTILINE)[0]
    if text.startswith("Script failed"):
        return True, text
    if status := CODEX_EXIT_RE.search(header):
        return int(status.group(1)) != 0, text
    # A script that completed can still hold failed commands.
    for part in content if isinstance(content, list) else [content]:
        body = as_text([part])
        for candidate in (body, *body.splitlines()):
            try:
                failed = failed_command(json.loads(candidate))
            except ValueError:
                continue
            if failed:
                return True, as_text(failed["output"])
    return False, text


def codex_calls(root: Path, cutoff: float):
    for path in recent_transcripts(root / "sessions", cutoff) + recent_transcripts(root / "archived_sessions", cutoff):
        pending: dict[str, dict] = {}
        cwd = ""
        for number, row in iter_jsonl(path):
            item = row.get("payload")
            if not isinstance(item, dict):
                continue
            cwd = item.get("cwd") or cwd
            kind = item.get("type")
            if kind in ("function_call", "custom_tool_call"):
                pending[item.get("call_id")] = {
                    "id": item.get("call_id"), "harness": "codex", "session": path.stem, "cwd": cwd,
                    "start": iso_seconds(row.get("timestamp")), "tool": item.get("name") or "",
                    "cmd": code_command(str(item.get("input") or item.get("arguments") or "")), "ref": f"{path}:{number}",
                }
            elif kind in ("function_call_output", "custom_tool_call_output") and (call := pending.pop(item.get("call_id"), None)):
                failed, output = codex_result(item.get("output"))
                yield dict(call, end=iso_seconds(row.get("timestamp")), failed=failed, output=output)


def opencode_calls(root: Path, cutoff: float):
    for path in sorted(root.glob("opencode*.db")):
        try:
            with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
                rows = db.execute(
                    "SELECT p.session_id, p.message_id, p.ordinal, p.data, s.directory FROM session_part p"
                    " JOIN session_v2 s ON s.id = p.session_id WHERE p.type = 'tool' AND p.time_created >= ?",
                    (cutoff * 1000,),
                ).fetchall()
        except sqlite3.Error as error:
            # Databases from before the session_part table have no rows this reader understands.
            print(f"agent-metrics: skipped {path}: {error}", file=sys.stderr)
            continue
        for session, message, ordinal, data, cwd in rows:
            part = json.loads(data)
            state, clock = part.get("state") or {}, part.get("time") or {}
            args = state.get("input") if isinstance(state.get("input"), dict) else {}
            nested = [c for c in (state.get("metadata") or {}).get("toolCalls") or [] if isinstance(c, dict)]
            start, end = clock.get("ran") or clock.get("created"), clock.get("completed")
            yield {
                "id": part.get("id"), "harness": "opencode", "session": session, "cwd": cwd or "",
                "tool": part.get("name") or "", "cmd": str(args.get("command") or "") or code_command(str(args.get("code") or "")),
                "start": start / 1000 if start else None, "end": end / 1000 if end else None,
                "failed": state.get("status") == "error" or any(c.get("status") == "error" for c in nested),
                "output": as_text(state.get("content")) or as_text(state.get("error")),
                "ref": f"{path}#{session}/{message}/{ordinal}",
            }


def code_command(code: str) -> str:
    match = CODE_CMD_RE.search(code)
    if not match:
        return ""
    escapes = {"n": "\n", "t": "\t", "r": "\r", "\n": ""}
    return re.sub(r"\\(u[0-9a-fA-F]{4}|.)", lambda m: chr(int(m[1][1:], 16)) if len(m[1]) > 1 else escapes.get(m[1], m[1]),
                  match.group(1)[1:-1], flags=re.DOTALL)


def command_group(tool: str, cmd: str) -> str:
    """Program and subcommand only. Arguments can hold secrets and split the groups."""
    prefix = SHELL_PREFIX_RE.match(cmd)
    cmd = cmd[prefix.end():] if prefix else cmd
    words = cmd.strip().split("\n")[0].split()
    if not words:
        return tool
    if re.match(r"(?:for|until|while)\b", cmd) and re.search(r"\bsleep\b", cmd):
        return f"{tool}: sleep loop"
    program = re.match(r"[\w./+~-]+(?=$|[=<>|;&])", words[0])
    head = program.group().rsplit("/", 1)[-1] if program else ""
    if program and program.group() == words[0] and len(words) > 1 and words[1] in SUBCOMMANDS.get(head, ()):
        head += " " + words[1]
    return f"{tool}: {head}" if head else tool


def error_signature(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    lines = [line for line in lines if not re.match(r"(?:Exit code \d+|Script (?:failed|completed|error:)|Wall time|Output:)", line)] or lines
    # A Python traceback names its exception on the last unindented line.
    trace = next((i for i, line in enumerate(lines) if line.startswith("Traceback ")), None)
    if trace is not None:
        lines = [line for line in lines[trace + 1:] if re.match(r"[\w.]+(?:Error|Exception|Exit|Interrupt|Expired)\b", line)] or lines
    line = next((line for line in lines if ERROR_LINE_RE.search(line)), lines[0] if lines else "(no output)")
    line = re.sub(r"""(['"`])(?:~|\.{1,2})?/[^'"`]*\1""", r"\1<path>\1", line)
    # Directory names can hold spaces. An unquoted file name ends at its first space.
    line = re.sub(r"(?:~|\.{1,2})?(?:/[\w.@+-]+(?: [\w.@+-]+)*(?=/))+/[\w.@+-]*", "<path>", line)
    line = re.sub(r"\b[0-9a-f]{7,}(?:-[0-9a-f]+)*\b", "<id>", line)
    return re.sub(r"\d+", "N", line)[:160]


def summarize_history(calls: list[dict], top: int) -> dict:
    harnesses: dict[str, dict] = {}
    slow: dict[str, list[dict]] = collections.defaultdict(list)
    errors: dict[tuple[str, str], list[dict]] = collections.defaultdict(list)
    for call in calls:
        group = command_group(call["tool"], call["cmd"])
        bucket = harnesses.setdefault(call["harness"], {"transcripts": set(), "calls": 0, "failed": 0, "tool_hours": 0.0})
        bucket["transcripts"].add(call["session"])
        bucket["calls"] += 1
        if call["failed"]:
            bucket["failed"] += 1
            errors[group, error_signature(call["output"])].append(call)
        if call["start"] and call["end"] and not WAIT_TOOLS.search(call["tool"]):
            call["seconds"] = max(0.0, call["end"] - call["start"])
            bucket["tool_hours"] += call["seconds"] / 3600
            slow[group].append(call)
    slow_rows = []
    for group, rows in sorted(slow.items(), key=lambda item: -sum(r["seconds"] for r in item[1]))[:top]:
        seconds = [r["seconds"] for r in rows]
        slowest = max(rows, key=lambda r: r["seconds"])
        slow_rows.append({"group": group, "calls": len(rows), "total_min": round(sum(seconds) / 60, 1),
                          "median_s": round(statistics.median(seconds), 1), "max_s": round(slowest["seconds"], 1), "ref": slowest["ref"]})
    error_rows = [{"group": group, "error": signature, "calls": len(rows), "transcripts": len({r["session"] for r in rows}), "ref": rows[-1]["ref"]}
                  for (group, signature), rows in errors.items() if len(rows) > 1]
    return {
        "harnesses": {h: dict(b, transcripts=len(b["transcripts"]), tool_hours=round(b["tool_hours"], 1)) for h, b in harnesses.items()},
        "slow": slow_rows,
        "repeated_errors": sorted(error_rows, key=lambda r: (-r["transcripts"], -r["calls"]))[:top],
    }


def cmd_history(args: argparse.Namespace) -> int:
    cutoff = datetime.datetime.now().timestamp() - args.days * 86400
    home = Path.home()
    sources = (
        claude_calls(Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "projects", cutoff),
        codex_calls(Path(os.environ.get("CODEX_HOME") or home / ".codex"), cutoff),
        opencode_calls(Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "opencode", cutoff),
    )
    # A resumed session copies earlier calls into its new transcript.
    unique = {(c["harness"], c["id"]): c for source in sources for c in source if (c["start"] or 0) >= cutoff}
    calls = [c for c in unique.values() if not args.repo or args.repo in c["cwd"]]
    data = summarize_history(calls, args.top)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print(f"# Agent history (last {args.days}d{', ' + args.repo if args.repo else ''})\n")
    for name, row in sorted(data["harnesses"].items()):
        print(f"- {name}: {row['transcripts']} transcripts, {row['calls']} calls, {row['failed']} failed, {row['tool_hours']} tool hours")
    print("\n## Slowest by total time (includes permission prompts)")
    for row in data["slow"]:
        print(f"- {row['total_min']} min | {row['calls']}x | median {row['median_s']}s | max {row['max_s']}s | {row['group']} | {row['ref']}")
    print("\n## Repeated errors (tool output, can hold secrets)")
    for row in data["repeated_errors"]:
        print(f"- {row['transcripts']} transcripts | {row['calls']}x | {row['group']} | {row['error']} | {row['ref']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="agent-metrics")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rep = sub.add_parser("report", help="Print telemetry, git outcomes, and benchmark scorecard")
    p_rep.add_argument("--days", type=int, default=7)
    p_rep.add_argument("--repo", help="Git repo root. Filters telemetry and benchmarks by basename")
    p_rep.add_argument("--repo-name", help="Override telemetry and benchmark repo basename")
    p_rep.add_argument("--experiment", help="Filter telemetry/benchmarks by experiment tag")
    p_rep.add_argument("--json", action="store_true")
    p_rep.set_defaults(func=cmd_report)

    p_diff = sub.add_parser("diff-check", help="Check diff size budget and removed test assertions")
    p_diff.add_argument("--repo", default=".")
    p_diff.add_argument("--base", default="HEAD")
    p_diff.add_argument("--max-loc", type=int, default=500)
    p_diff.add_argument("--strict", action="store_true")
    p_diff.add_argument("--json", action="store_true")
    p_diff.add_argument("--committed", action="store_true", help="Compare commits only (HEAD), ignoring the working tree")
    p_diff.set_defaults(func=cmd_diff_check)

    p_bench = sub.add_parser("log-bench", help="Append a pipeline benchmark row")
    p_bench.add_argument("--json", required=True)
    p_bench.set_defaults(func=cmd_log_bench)

    p_review = sub.add_parser("log-review", help="Record one completed review and Cold Read")
    p_review.add_argument("--repo", default=".", help="Git repo root")
    p_review.add_argument("--author", required=True, help="Model that wrote the change")
    p_review.add_argument("--reviewer", required=True)
    p_review.add_argument("--quota-error", action="append", default=[], metavar="PROVIDER=ERROR",
                          help="Exact quota error from this review round. Required per other-family provider when author and reviewer share a family")
    p_review.add_argument("--cold-read", choices=("match", "drift"), required=True)
    p_review.add_argument("--raised", type=int, required=True)
    p_review.add_argument("--fix-commit", action="append", default=[], metavar="SHA", help="Commit that fixed one blocker. Repeatable")
    p_review.add_argument("--reject", action="append", default=[], metavar="REASON", help="Why one blocker was wrong. Repeatable")
    p_review.set_defaults(func=cmd_log_review)

    p_hook = sub.add_parser("install-git-hook", help="Install agent-pre-push hook into one or more git repos")
    p_hook.add_argument("repos", nargs="+")
    p_hook.set_defaults(func=cmd_install_git_hook)

    p_hist = sub.add_parser("history", help="Rank slow tool calls and repeated errors in local agent transcripts. Error text is tool output and can hold secrets")
    p_hist.add_argument("--days", type=int, default=30)
    p_hist.add_argument("--repo", help="Keep sessions whose working directory contains this text")
    p_hist.add_argument("--top", type=int, default=20)
    p_hist.add_argument("--json", action="store_true")
    p_hist.set_defaults(func=cmd_history)

    p_prune = sub.add_parser("prune-audit", help="Audit skill count, prompt token overhead, and overlapping clusters")
    p_prune.add_argument("--skills-dir", default=str(Path.home() / "configs/opencode-macos/skills"))
    p_prune.add_argument("--json", action="store_true")
    p_prune.set_defaults(func=cmd_prune_audit)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
