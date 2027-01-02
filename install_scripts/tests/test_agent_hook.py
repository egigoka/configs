#!/usr/bin/env python3

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
HOOK = ROOT / "scripts/agent-hook.py"
METRICS = ROOT / "scripts/agent-metrics.py"
PR_WAIT = ROOT / "opencode-macos/skills/babysit-pr/scripts/pr-wait"
OPENCODE_PLUGIN = ROOT / "opencode-macos/plugins/agent-loop/server.js"


def load_script(path):
    name = path.stem.replace("-", "_") + "_under_test"
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


class AgentHookAndMetricsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.metrics_dir = self.dir / "metrics"
        self.repo = self.dir / "demo-repo"
        self.repo.mkdir()
        (self.repo / ".git").mkdir()
        (self.repo / "go.mod").write_text("module demo\n")
        (self.repo / "graphify-out").mkdir()
        self.env = dict(
            os.environ,
            AGENT_METRICS_DIR=str(self.metrics_dir),
            AGENT_HOOK_ITERM2="0",
            AGENT_LOOP_LSP_NUDGE="1",
        )

    def run_hook(self, harness, event, payload, extra_env=None):
        env = dict(self.env, **(extra_env or {}))
        proc = subprocess.run(
            ["python3", str(HOOK), harness, event],
            input=json.dumps(payload),
            env=env,
            text=True,
            capture_output=True,
            timeout=8,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_lsp_nudge_fires_once_per_session_claude_and_codex(self):
        for harness in ("claude", "codex"):
            with self.subTest(harness=harness):
                payload = {
                    "session_id": f"s-{harness}",
                    "cwd": str(self.repo),
                    "tool_name": "Grep",
                    "tool_input": {"pattern": "Foo"},
                }
                first = self.run_hook(harness, "PreToolUse", payload)
                ctx = first.get("hookSpecificOutput", {}).get("additionalContext", "")
                self.assertIn("graphify-out/", ctx)
                self.assertNotIn("permissionDecision", first["hookSpecificOutput"])
                second = self.run_hook(harness, "PreToolUse", payload)
                self.assertEqual(second, {})

    def metrics(self, *args, expected=0):
        """Run agent-metrics in this process. A new interpreter per call is slow."""
        with (
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(sys, "argv", [str(METRICS), *args]),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            try:
                code = load_script(METRICS).main()
            except SystemExit as error:
                code = error.code
        self.assertEqual(code, expected, err.getvalue())
        return out.getvalue()

    def test_weekly_report_scopes_events_and_benchmarks(self):
        self.metrics_dir.mkdir()
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        rows = [
            {"repo": repo, "ts": ts, "event": "PreToolUse", "harness": "claude"}
            for repo, ts in [(self.repo.name, now), ("elsewhere", now), (self.repo.name, "2000-01-01T00:00:00Z"),
                             (self.repo.name, "invalid"), (self.repo.name, "2099-01-01T00:00:00Z")]
        ]
        for name in ("events", "benchmarks"):
            (self.metrics_dir / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        data = json.loads(self.metrics("report", "--repo", str(self.repo), "--json"))
        self.assertEqual(data["events"]["claude"]["tool_calls"], 1)
        self.assertEqual(data["benchmarks"], rows[:1])

    def test_review_results_distinguish_no_findings_from_rejected_findings(self):
        repo = self.dir / "reviewed"
        self.init_repo(repo)
        self.git(repo, "commit", "--no-verify", "--allow-empty", "-q", "-m", "fix")
        args = ("log-review", "--repo", str(repo), "--author", "gpt-6.3-astra", "--reviewer", "claude-opus-5-5")
        self.metrics("log-bench", "--json", json.dumps({"repo": repo.name, "kind": "review"}))
        # Every raised blocker needs a real fix commit or a written rejection.
        for evidence in (["--raised", "0", "--fix-commit", "HEAD"], ["--raised", "1"],
                         ["--raised", "1", "--fix-commit", "deadbeef"], ["--raised", "1", "--reject", " "],
                         ["--raised", "1", "--fixed", "1"]):
            with self.subTest(evidence=evidence):
                self.metrics(*args, "--cold-read", "match", *evidence, expected=2)
        self.metrics(*args, "--cold-read", "match", "--raised", "0")
        report = ("report", "--repo-name", repo.name, "--json")
        summary = json.loads(self.metrics(*report))["reviews"]["claude-opus-5-5"]
        self.assertIsNone(summary["actionable_pct"])
        text = self.metrics(*report[:-1])
        self.assertNotIn("below 40%", text)
        self.assertIn("1 review |", text)
        self.metrics(*args, "--cold-read", "drift", "--raised", "2", "--fix-commit", "HEAD", "--reject", "input is validated upstream")
        summary = json.loads(self.metrics(*report))["reviews"]["claude-opus-5-5"]
        self.assertEqual(summary, {"runs": 2, "drift": 1, "raised": 2, "fixed": 1, "unproven": 0, "same_family": 0, "actionable_pct": 50.0})
        self.metrics(*args, "--cold-read", "match", "--raised", "1", "--reject", "no trigger")
        self.assertIn("33.3% (1/3) (below 40%)", self.metrics(*report[:-1]))
        self.assertNotIn("self-reported", self.metrics(*report[:-1]))
        old_row = {"repo": repo.name, "kind": "review", "reviewer": "claude-opus-5-5", "cold_read": "match",
                   "blockers_raised": 1, "blockers_actionable": 1}
        self.metrics("log-bench", "--json", json.dumps(old_row))
        self.assertIn("(1 self-reported, no fix commit)", self.metrics(*report[:-1]))

    def test_same_family_review_needs_every_other_provider_quota_error(self):
        repo = self.dir / "quota"
        self.init_repo(repo)
        log = ("log-review", "--repo", str(repo), "--cold-read", "match", "--raised", "0", "--author", "claude-opus-5-6")
        codex = ("--quota-error", "codex=You\u2019ve hit your usage limit. Try again at 3:43 PM.")
        not_quota = ("", "stalled", "Context window limit exceeded", "Failed to fetch quota: connection timed out")
        for proof in ((), codex, *((*codex, "--quota-error", f"opencode={text}") for text in not_quota)):
            with self.subTest(proof=proof):
                self.metrics(*log, "--reviewer", "claude-opus-5-5", *proof, expected=2)
        for text in ("All enabled OpenAI accounts are cooling down. Try again in 2h 5m.", "Free usage limit reached."):
            self.metrics(*log, "--reviewer", "claude-opus-5-5", *codex, "--quota-error", f"opencode={text}")
        self.metrics(*log, "--reviewer", "openai/gpt-6.3-astra")
        for text in ("Claude API rate limit reached. Try again later.", "Claude Code can't use your Claude subscription"):
            self.metrics("log-review", "--repo", str(repo), "--cold-read", "match", "--raised", "0", "--author", "gpt-6.3-astra",
                         "--reviewer", "openai/gpt-6.3-astra", "--quota-error", f"claudeAgent={text}")
        reviews = json.loads(self.metrics("report", "--repo-name", repo.name, "--json"))["reviews"]
        self.assertEqual({m: (s["runs"], s["same_family"]) for m, s in reviews.items()},
                         {"claude-opus-5-5": (2, 2), "openai/gpt-6.3-astra": (3, 2)})

    def test_report_reads_remote_default_branch_not_stale_checkout(self):
        remote, local = self.dir / "remote", self.dir / "local"
        self.init_repo(remote)

        def commit(lines):
            (remote / f"f{lines}.txt").write_text("x\n" * lines)
            self.git(remote, "add", ".")
            self.git(remote, "commit", "--no-verify", "-q", "-m", f"add {lines}")

        commit(1)
        self.git(self.dir, "clone", "-q", "-o", "upstream", str(remote), str(local))
        commit(50)
        stats = json.loads(self.metrics("report", "--repo", str(local), "--json"))["git"]
        self.assertEqual((stats["ref"], stats["commits"], stats["p90_loc"], stats["warning"]), ("upstream/main", 2, 50, ""))
        # The remote moves its default branch and keeps the old one.
        self.git(remote, "checkout", "-q", "-b", "trunk")
        commit(20)
        stats = json.loads(self.metrics("report", "--repo", str(local), "--json"))["git"]
        self.assertEqual((stats["ref"], stats["commits"], stats["warning"]), ("upstream/trunk", 3, ""))
        remote.rename(self.dir / "gone")
        self.assertIn("WARNING: could not refresh upstream/trunk", self.metrics("report", "--repo", str(local)))
        self.git(local, "remote", "set-head", "upstream", "--delete")
        self.assertIn("WARNING: no default branch found on upstream", self.metrics("report", "--repo", str(local)))

    def test_git_followups_compare_complete_windows_only(self):
        repo = self.dir / "history"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.name=Tester", "-c", "user.email=t@t.local",
               "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q"], check=True)

        def commit(hours_ago, subject):
            date = f"@{int(time.time()) - hours_ago * 3600} +0000"
            (repo / "app.py").write_text(subject)
            subprocess.run([*git, "add", "."], check=True)
            subprocess.run([*git, "commit", "-qm", subject], check=True,
                           env=dict(self.env, GIT_COMMITTER_DATE=date, GIT_AUTHOR_DATE=date))

        def report():
            return json.loads(self.metrics("report", "--repo", str(repo), "--json"))["git"]

        commit(240, "older change")
        self.assertIsNone(report()["fixup_48h_pct"])
        commit(60, "feature")
        commit(24, "fix feature")
        commit(1, "fix again")
        stats = report()
        self.assertEqual(stats["commits"], 3)
        self.assertEqual(stats["fixup_48h_pending"], 2)
        self.assertEqual(stats["fixup_48h_eligible"], 1)
        self.assertEqual(stats["fixup_48h_pct"], 100.0)
        self.assertEqual(stats["previous"]["fixup_48h_pct"], 0.0)
        self.assertEqual(stats["previous"]["fixup_48h_eligible"], 1)

    def test_antigravity_queues_nudge_and_post_edit_to_pre_invocation(self):
        agent_dir = self.repo / ".agent"
        agent_dir.mkdir()
        check = agent_dir / "post-edit.sh"
        check.write_text("#!/bin/sh\necho 'line 42: function exceeds 50 lines' >&2\nexit 1\n")
        check.chmod(0o755)
        target = self.repo / "main.go"
        target.write_text("package main\n")

        pre = self.run_hook(
            "antigravity",
            "PreToolUse",
            {
                "conversationId": "ag-1",
                "cwd": str(self.repo),
                "hookEventName": "PreToolUse",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "rg Foo ."}},
            },
        )
        self.assertEqual(pre, {"decision": "allow"})

        post = self.run_hook(
            "antigravity",
            "PostToolUse",
            {
                "conversationId": "ag-1",
                "cwd": str(self.repo),
                "hookEventName": "PostToolUse",
                "toolCall": {"name": "edit_file", "args": {"Path": str(target)}},
            },
        )
        self.assertEqual(post, {})

        inv = self.run_hook(
            "antigravity",
            "PreInvocation",
            {"conversationId": "ag-1", "cwd": str(self.repo), "hookEventName": "PreInvocation"},
        )
        steps = inv.get("injectSteps", [])
        self.assertEqual(len(steps), 1)
        msg = steps[0]["systemMessage"]["systemMessage"]
        self.assertIn("graphify-out/", msg)
        self.assertIn("function exceeds 50 lines", msg)

        inv2 = self.run_hook(
            "antigravity",
            "PreInvocation",
            {"conversationId": "ag-1", "cwd": str(self.repo), "hookEventName": "PreInvocation"},
        )
        self.assertEqual(inv2, {})

    def test_post_edit_lint_as_prompt_and_metrics_report(self):
        agent_dir = self.repo / ".agent"
        agent_dir.mkdir()
        check = agent_dir / "post-edit.sh"
        check.write_text("#!/bin/sh\ngrep -q BAD \"$1\" && { echo 'BAD token found'; exit 1; } || exit 0\n")
        check.chmod(0o755)
        target = self.repo / "foo.go"
        target.write_text("BAD\n")

        fail_resp = self.run_hook(
            "claude",
            "PostToolUse",
            {"session_id": "s-lint", "cwd": str(self.repo), "tool_name": "Edit", "tool_input": {"file_path": str(target)}},
        )
        self.assertIn("BAD token found", fail_resp["hookSpecificOutput"]["additionalContext"])

        target.write_text("GOOD\n")
        ok_resp = self.run_hook(
            "claude",
            "PostToolUse",
            {"session_id": "s-lint", "cwd": str(self.repo), "tool_name": "Edit", "tool_input": {"file_path": str(target)}},
        )
        self.assertEqual(ok_resp, {})

        data = json.loads(self.metrics("report", "--json"))
        self.assertEqual(data["events"]["claude"]["post_edit_runs"], 2)
        self.assertEqual(data["events"]["claude"]["post_edit_fails"], 1)

    def test_opencode_v2_plugin_adapter_blocks_secrets_and_appends_feedback(self):
        agent_dir = self.repo / ".agent"
        agent_dir.mkdir()
        check = agent_dir / "post-edit.sh"
        check.write_text("#!/bin/sh\necho 'syntax error on line 3'\nexit 1\n")
        check.chmod(0o755)
        target = self.repo / "mod.js"
        target.write_text("const x = ;\n")

        node_script = f"""
import plugin from {json.dumps(OPENCODE_PLUGIN.as_uri())};
const hooks = {{}};
const ctx = {{
  location: {{ directory: {json.dumps(str(self.repo))}, workspaceID: 'w1' }},
  tool: {{ hook: async (name, fn) => {{ hooks[name] = fn; }} }},
  event: {{ subscribe: async function* () {{}} }},
}};
const dispose = await plugin.setup(ctx);
let denied = false;
try {{
  await hooks['execute.before']({{ id: 'c1', sessionID: 'oc-1', tool: 'read', input: {{ filePath: '/tmp/.env' }} }});
}} catch (e) {{
  denied = String(e.message).includes('secret-file');
}}
await hooks['execute.before']({{ id: 'c2', sessionID: 'oc-1', tool: 'grep', input: {{ pattern: 'FooBar' }} }});
const evGrep = {{ id: 'c2', sessionID: 'oc-1', tool: 'grep', input: {{ pattern: 'FooBar' }}, status: 'completed', result: {{ content: 'match' }} }};
await hooks['execute.after'](evGrep);
const evEdit = {{ id: 'c3', sessionID: 'oc-1', tool: 'edit', input: {{ filePath: {json.dumps(str(target))} }}, status: 'completed', result: {{ content: 'ok' }} }};
await hooks['execute.after'](evEdit);
await dispose();
console.log(JSON.stringify({{ denied, grepOut: evGrep.result.content, editOut: evEdit.result.content }}));
"""
        env = dict(self.env, AGENT_HOOK_BIN=str(HOOK))
        proc = subprocess.run(["node", "--input-type=module", "-e", node_script], env=env, text=True, capture_output=True, timeout=10, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertTrue(res["denied"])
        self.assertIn("graphify-out/", res["grepOut"])
        self.assertIn("syntax error on line 3", res["editOut"])

    def test_metrics_diff_check_detects_removed_test_assertions(self):
        git_repo = self.dir / "gitdemo"
        self.init_repo(git_repo)
        tfile = git_repo / "app_test.py"
        tfile.write_text("def test_ok():\n    self.assertEqual(1, 1)\n")
        subprocess.run(["git", "-C", str(git_repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(git_repo), "commit", "--no-verify", "-q", "-m", "init"], check=True)
        tfile.write_text("def test_ok():\n    pass\n")
        res = json.loads(self.metrics("diff-check", "--repo", str(git_repo), "--base", "HEAD", "--json"))
        self.assertEqual(res["removed_test_assertions"], 1)
        self.assertTrue(any("TEST_ASSERT_REMOVED" in w for w in res["warnings"]))

    def test_opencode_codemode_execute_triggers_post_edit_check_on_recent_git_files(self):
        git_repo = self.dir / "ocgit"
        self.init_repo(git_repo)
        (git_repo / "app.py").write_text("x = 1\n")
        subprocess.run(["git", "-C", str(git_repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(git_repo), "commit", "--no-verify", "-q", "-m", "init"], check=True)
        agent_dir = git_repo / ".agent"
        agent_dir.mkdir()
        check = agent_dir / "post-edit.sh"
        check.write_text("#!/bin/sh\npython3 -m py_compile \"$1\"\n")
        check.chmod(0o755)
        (git_repo / "app.py").write_text("def broken(:\n")

        resp = self.run_hook(
            "opencode",
            "PostToolUse",
            {"sessionID": "oc-exec", "cwd": str(git_repo), "tool": "execute", "input": {"code": "edit('app.py')"}, "status": "completed"},
        )
        self.assertIn("SyntaxError", resp.get("additionalContext", ""))

    def git(self, repo, *args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    def init_repo(self, repo):
        repo.mkdir(parents=True)
        self.git(repo, "init", "-q", "-b", "main")
        # One file write instead of two `git config` processes per repo.
        with (repo / ".git/config").open("a") as config:
            config.write("[user]\n\temail = t@t.local\n\tname = t\n")

    def test_opencode_execute_in_multi_repo_root_runs_child_repo_post_edit(self):
        workspace = self.dir / "suite"
        child = workspace / "server"
        self.init_repo(child)
        (child / "app.py").write_text("x = 1\n")
        self.git(child, "add", ".")
        self.git(child, "commit", "--no-verify", "-q", "-m", "init")
        check = workspace / ".agent/post-edit.sh"
        check.parent.mkdir()
        check.write_text("#!/bin/sh\npython3 -m py_compile \"$1\"\n")
        check.chmod(0o755)
        (child / "app.py").write_text("def broken(:\n")
        payload = {"sessionID": "oc-suite", "cwd": str(workspace), "tool": "execute", "status": "completed"}
        reads = self.run_hook("opencode", "PostToolUse", dict(payload, input={"code": "read('app.py')"}))
        self.assertNotIn("additionalContext", reads)
        edits = self.run_hook("opencode", "PostToolUse", dict(payload, input={"code": "write('app.py')"}))
        self.assertIn("SyntaxError", edits.get("additionalContext", ""))

    def test_lsp_nudge_defaults_on_for_symbol_greps_only_and_can_disable(self):
        env = dict(self.env)
        env.pop("AGENT_LOOP_LSP_NUDGE")
        text_resp = self.run_hook("claude", "PreToolUse", {"session_id": "s-def", "cwd": str(self.repo), "tool_name": "Grep", "tool_input": {"pattern": "timeout"}}, extra_env={"AGENT_LOOP_LSP_NUDGE": ""})
        self.assertEqual(text_resp, {})
        sym_resp = subprocess.run(
            ["python3", str(HOOK), "claude", "PreToolUse"],
            input=json.dumps({"session_id": "s-def", "cwd": str(self.repo), "tool_name": "Grep", "tool_input": {"pattern": "SessionStore"}}),
            env=env, text=True, capture_output=True, timeout=8, check=False,
        )
        parsed = json.loads(sym_resp.stdout)
        self.assertIn("SessionStore", parsed.get("hookSpecificOutput", {}).get("additionalContext", ""))
        self.assertNotIn("permissionDecision", parsed.get("hookSpecificOutput", {}))
        off_resp = self.run_hook("claude", "PreToolUse", {"session_id": "s-off", "cwd": str(self.repo), "tool_name": "Grep", "tool_input": {"pattern": "SessionStore"}}, extra_env={"AGENT_LOOP_LSP_NUDGE": "0"})
        self.assertEqual(off_resp, {})

    def test_lsp_nudge_capability_gates_harnesses_and_tracks_metrics(self):
        import concurrent.futures
        fake_home, fake_bin, go_only = self.dir / "fake-home", self.dir / "fake-bin", self.dir / "go-only"
        fake_bin.mkdir()
        for tool in ("cclsp", "gopls"):
            p = fake_bin / tool
            p.write_text("#!/bin/sh\nexit 0\n")
            p.chmod(0o755)
        (go_only / ".git").mkdir(parents=True)
        (go_only / "go.mod").write_text("module example.com/only\n")
        base_env = {"HOME": str(fake_home), "PATH": f"{fake_bin}:/usr/bin:/bin", "CODEX_HOME": str(fake_home / ".codex"), "OPENCODE_CONFIG_DIR": str(fake_home / ".config/opencode")}
        grep_req = lambda sid, pat="validateRequest": {"session_id": sid, "cwd": str(go_only), "tool_name": "shell", "tool_input": {"command": f"rg {pat} ."}}

        # Unconfigured, disabled, or missing configured launcher (cclsp-mcp) -> silent.
        self.assertEqual(self.run_hook("codex", "PreToolUse", grep_req("cx-cap"), extra_env=base_env), {})
        (fake_home / ".codex").mkdir(parents=True)
        (fake_home / ".codex/config.toml").write_text('[mcp_servers.cclsp]\ncommand = "cclsp-mcp"\nenabled = false\n')
        self.assertEqual(self.run_hook("codex", "PreToolUse", grep_req("cx-cap"), extra_env=base_env), {})
        (fake_home / ".codex/config.toml").write_text('[mcp_servers.cclsp]\ncommand = "cclsp-mcp"\n')
        self.assertEqual(self.run_hook("codex", "PreToolUse", grep_req("cx-cap"), extra_env=base_env), {})
        (fake_home / ".gemini/config").mkdir(parents=True)
        (fake_home / ".gemini/config/mcp_config.json").write_text(json.dumps({"mcpServers": {"cclsp": {"command": "cclsp-mcp", "disabled": True}}}))
        (fake_bin / "cclsp-mcp").write_text("#!/bin/sh\nexit 0\n")
        (fake_bin / "cclsp-mcp").chmod(0o755)
        ag_pre = self.run_hook("antigravity", "PreToolUse", {"conversationId": "ag-dis", "cwd": str(go_only), "toolCall": {"name": "run_command", "args": {"CommandLine": "rg validateRequest ."}}}, extra_env=base_env)
        self.assertEqual(ag_pre, {"decision": "allow"})
        self.assertEqual(self.run_hook("antigravity", "PreInvocation", {"conversationId": "ag-dis", "cwd": str(go_only)}, extra_env=base_env), {})

        # Enabled codex with cclsp-mcp on PATH -> nudges strictly once even under concurrent greps.
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda i: self.run_hook("codex", "PreToolUse", grep_req("cx-cap", f"Symbol{i}"), extra_env=base_env), range(6)))
        nudges = [r["hookSpecificOutput"]["additionalContext"] for r in results if r.get("hookSpecificOutput")]
        self.assertEqual(len(nudges), 1)
        for expected in ("cclsp", "gopls"):
            self.assertIn(expected, nudges[0])

        # Claude PostToolUseFailure records lsp_errors and suppresses later nudges.
        (fake_home / ".claude").mkdir(parents=True)
        (fake_home / ".claude/settings.json").write_text(json.dumps({"enabledPlugins": {"gopls-lsp@claude-plugins-official": True}}))
        self.run_hook("claude", "PostToolUseFailure", {"session_id": "cl-err", "cwd": str(go_only), "tool_name": "LSP", "error": "timeout"}, extra_env=base_env)
        self.assertEqual(self.run_hook("claude", "PreToolUse", {"session_id": "cl-err", "cwd": str(go_only), "tool_name": "Grep", "tool_input": {"pattern": "validateRequest"}}, extra_env=base_env), {})

        # Claude Code defers LSP tools, so only its tip names the load call.
        self.assertNotIn("ToolSearch", nudges[0])
        claude_tip = self.run_hook("claude", "PreToolUse", {"session_id": "cl-ok", "cwd": str(self.repo), "tool_name": "Grep", "tool_input": {"pattern": "validateRequest"}}, extra_env=base_env)
        self.assertIn("`select:LSP`", claude_tip["hookSpecificOutput"]["additionalContext"])
        tip_flag = "1 LSP tips, 0 LSP calls"
        self.assertIn(f"codex: {tip_flag}", self.metrics("report", "--repo", str(go_only)))

        # OpenCode hides MCP calls inside `execute`.
        codes = ("await tools.cclsp.find_references({})", 'await tools["bsl-ls"].definition({})',
                 'await tools["t3u-1a2b3c4d-cclsp"].find_definition({})', "await tools.shell({command: 'cclsp'})")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda code: self.run_hook("opencode", "PreToolUse", {"sessionID": "oc-lsp", "cwd": str(go_only), "tool": "execute", "input": {"code": code}}, extra_env=base_env), codes))

        events = json.loads(self.metrics("report", "--repo", str(go_only), "--json"))["events"]
        self.assertEqual((events["opencode"]["tool_calls"], events["opencode"]["lsp"]), (4, 3))
        self.assertEqual((events["codex"]["symbol_grep"], events["codex"]["nudges"]), (9, 1))
        self.assertEqual((events["claude"]["lsp_errors"], events["claude"]["nudges"]), (1, 0))

        # 1C BSL Cyrillic symbol grep nudges toward bsl-ls MCP when configured.
        bsl_repo = self.dir / "bsl-repo"
        (bsl_repo / ".git").mkdir(parents=True)
        (bsl_repo / "Configuration.xml").write_text("<MetaDataObject/>\n")
        (fake_bin / "bsl-language-server").write_text("#!/bin/sh\nexit 0\n")
        (fake_bin / "bsl-language-server").chmod(0o755)
        (fake_home / ".codex/config.toml").write_text('[mcp_servers.bsl-ls]\ncommand = "bsl-language-server"\nargs = ["mcp"]\n')
        bsl_resp = self.run_hook(
            "codex", "PreToolUse",
            {"session_id": "cx-bsl", "cwd": str(bsl_repo), "tool_name": "shell", "tool_input": {"command": 'rg "Функция ПолучитьСумму" Module.bsl'}},
            extra_env=base_env,
        )
        bsl_ctx = bsl_resp["hookSpecificOutput"]["additionalContext"]
        self.assertIn("bsl-ls", bsl_ctx)
        self.assertIn("ПолучитьСумму", bsl_ctx)

    def test_diff_check_ignores_newer_base_commits_and_names_worktrees(self):
        repo = self.dir / "apple"
        self.init_repo(repo)
        (repo / "a_test.py").write_text("def test_a():\n    assert True\n")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "--no-verify", "-q", "-m", "init")
        self.git(repo, "branch", "feature")
        (repo / "a_test.py").write_text("def test_a():\n    assert True\n    assert 1 == 1\n")
        self.git(repo, "commit", "--no-verify", "-qam", "base moves on")
        worktree = self.dir / "apple-fix-thing"
        self.git(repo, "worktree", "add", "-q", str(worktree), "feature")
        (worktree / "b.py").write_text("y = 2\n")
        self.git(worktree, "add", ".")
        self.git(worktree, "commit", "--no-verify", "-q", "-m", "feature work")
        res = json.loads(self.metrics("diff-check", "--repo", str(worktree), "--base", "main", "--committed", "--json"))
        self.assertEqual(res["removed_test_assertions"], 0)
        self.assertEqual((res["files"], res["total_loc"]), (1, 1))
        self.assertEqual(res["repo"], "apple")
        self.metrics("log-review", "--repo", str(worktree), "--author", "claude-opus-5-5", "--reviewer", "gpt-6.3-astra",
                     "--cold-read", "match", "--raised", "1", "--fix-commit", "HEAD")
        self.assertEqual(json.loads(self.metrics("report", "--repo", str(worktree), "--json"))["reviews"]["gpt-6.3-astra"]["runs"], 1)

    def test_pr_wait_treats_coderabbit_rate_limit_as_not_waited_on(self):
        mod = load_script(PR_WAIT)
        limit = "> [!WARNING]\n> ## Review limit reached\n> You've used all free OSS reviews for now."
        self.assertTrue(mod.BOT_SKIPPED.search(mod.plain(limit)))
        self.assertFalse(mod.BOT_SKIPPED.search(mod.plain("Walkthrough: refactors the timer view.")))
        stale = {"body": limit, "updatedAt": "2026-12-20T10:00:00Z"}
        fresh = {"body": limit, "updatedAt": "2026-12-20T12:00:00Z"}
        head_date = "2026-12-20T11:00:00Z"
        self.assertFalse(mod.skip_notice_for_head([stale], "abc1234", head_date))
        self.assertTrue(mod.skip_notice_for_head([stale, fresh], "abc1234", head_date))
        self.assertTrue(mod.skip_notice_for_head([{"body": limit + " abc1234"}], "abc1234", "9999"))
        self.assertFalse(mod.skip_notice_for_head([{"body": limit}], "abc1234", "9999"))

    def test_pr_wait_needs_a_coderabbit_review_or_its_limit(self):
        mod = load_script(PR_WAIT)
        mod.STATE_DIR = self.dir

        def comment(login, body, at):
            at = f"2026-12-20T{at}:00Z"
            return {"id": f"{login}{at}", "url": "u", "author": {"login": login, "__typename": "Bot" if login == "coderabbitai" else "User"},
                    "body": body, "createdAt": at, "updatedAt": at}

        def check(name, bucket):
            return {"name": name, "bucket": bucket, "link": "", "description": "", "startedAt": "2026-12-20T11:01:00Z"}

        few_stars = comment("coderabbitai", "Review skipped: fewer than 10 stars.", "11:01")
        early, late = (comment("dev", "@coderabbitai review", at) for at in ("10:30", "11:30"))
        quoted = comment("dev", "Do not post `@coderabbitai review` yet.", "11:30")
        # The head commit is older than both notices, but the check started between them.
        old_limit, limit = (comment("coderabbitai", "> [!WARNING]\n> ## Review limit reached\n> More text.", at) for at in ("10:59", "11:31"))
        forged = comment("coderabbit-fan", "Review limit reached", "11:31")
        other_limit = comment("coderabbitai", "The client retries on `API rate limit exceeded`.\nPreview limit reached is a new state.", "11:31")
        cases = (
            ("nobody asked", "skipping", [few_stars], 1),
            ("asked on an earlier head", "skipping", [few_stars, early], 1),
            ("only quoted the command", "skipping", [few_stars, quoted], 1),
            ("limit from an earlier head", "skipping", [old_limit], 1),
            ("limit notice from a person", "skipping", [few_stars, forged], 1),
            ("bot mentions another limit", "skipping", [few_stars, other_limit], 1),
            ("review failed", "fail", [few_stars], 1),
            ("asked, no answer yet", "skipping", [few_stars, late], None),
            ("review runs", "pending", [few_stars, late], None),
            ("limit reached", "skipping", [late, limit], 0),
            ("reviewed", "pass", [late], 0),
        )
        for name, bucket, comments, expected in cases:
            with self.subTest(name):
                watcher = mod.Watcher("o/r", 1, "ready", 5)
                watcher.required, watcher.behind = set(), lambda *_: ""
                # Greptile passed in every case. It does not replace CodeRabbit.
                checks = {c["name"]: c for c in (check("ci", "pass"), check("Greptile Review", "pass"), check("CodeRabbit", bucket))}
                watcher.fetch_checks = lambda: checks
                watcher.fetch_pr = lambda: {
                    "url": "u", "state": "OPEN", "headRefOid": "abc1234f", "baseRefName": "main", "mergeStateStatus": "CLEAN",
                    "commits": {"nodes": [{"commit": {"committedDate": "2026-12-20T10:00:00Z"}}]}, "author": {"login": "dev"}, "viewer": "dev",
                    "comments": {"nodes": comments}, "reviews": {"nodes": []}, "reviewThreads": {"nodes": []},
                }
                code = None
                with contextlib.redirect_stdout(io.StringIO()):
                    try:
                        watcher.poll()
                        watcher.poll()
                    except SystemExit as stop:
                        code = stop.code
                self.assertEqual(code, expected)

    def history(self, *args):
        return json.loads(self.metrics("history", "--json", *args))

    def test_history_ranks_slow_and_repeated_failures_across_agents(self):
        now = time.time()
        stamp = lambda offset: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now + offset))
        self.env.update(CLAUDE_CONFIG_DIR=str(self.dir / "claude"), CODEX_HOME=str(self.dir / "codex"), XDG_DATA_HOME=str(self.dir))
        projects = self.dir / "claude/projects/demo"
        projects.mkdir(parents=True)

        def claude(call, start, end, tool, command, error=None):
            return [
                {"timestamp": stamp(start), "cwd": "/work/demo", "message": {"content": [
                    {"type": "tool_use", "id": call, "name": tool, "input": {"command": command}}]}},
                {"timestamp": stamp(end), "message": {"content": [
                    {"type": "tool_result", "tool_use_id": call, "is_error": bool(error), "content": error or "ok"}]}},
            ]

        trace = "Exit code 1\nTraceback (most recent call last):\n  File \"/a/b.py\", line 3\nKeyError: 'id'"
        first = (claude("a", -900, -300, "Bash", "for i in 1 2; do sleep 300; done")
                 + claude("b", -200, -199, "Bash", "cd /work && API_TOKEN=hunter2 python3 run.py --key hunter2", trace)
                 + claude("q", -9000, -100, "AskUserQuestion", "")
                 + claude("old", -40 * 86400, -39 * 86400, "Bash", "make"))
        # A resumed session repeats call "a". It must count once.
        second = first[:2] + claude("c", -90, -89, "Bash", "python3 run.py", trace)
        for name, rows in (("one", first), ("two", second)):
            (projects / f"{name}.jsonl").write_text("not json\n" + "".join(json.dumps(r) + "\n" for r in rows))

        sessions = self.dir / "codex/sessions"
        sessions.mkdir(parents=True)
        (sessions / "rollout.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
            {"timestamp": stamp(-60), "type": "session_meta", "payload": {"cwd": "/work/other"}},
            {"timestamp": stamp(-50), "payload": {"type": "custom_tool_call", "call_id": "x", "name": "exec",
                                                  "input": "await tools.exec_command({cmd:`git push origin`})"}},
            {"timestamp": stamp(-40), "payload": {"type": "custom_tool_call_output", "call_id": "x", "output": [
                {"type": "input_text", "text": "Script failed\nWall time 9 seconds\nOutput:\n"}, {"type": "input_text", "text": "fatal: no"}]}},
        ]))

        (self.dir / "opencode").mkdir()
        with contextlib.closing(sqlite3.connect(self.dir / "opencode/opencode.db")) as db, db:
            db.execute("CREATE TABLE session_v2 (id, directory)")
            db.execute("CREATE TABLE session_part (session_id, message_id, ordinal, type, time_created, data)")
            db.execute("INSERT INTO session_v2 VALUES ('s', '/work/demo')")
            ms = int(now * 1000)
            db.execute("INSERT INTO session_part VALUES ('s', 'm', 0, 'tool', ?, ?)", (ms - 5000, json.dumps({
                "id": "o", "name": "execute", "time": {"ran": ms - 5000, "completed": ms - 3000},
                "state": {"status": "completed", "input": {"code": "tools.shell({command:'ls -la'})"}, "content": [],
                          "metadata": {"toolCalls": [{"tool": "shell", "status": "error"}]}}})))

        data = self.history()
        self.assertEqual({h: (r["calls"], r["failed"]) for h, r in data["harnesses"].items()},
                         {"claude": (4, 2), "codex": (1, 1), "opencode": (1, 1)})
        self.assertEqual((data["slow"][0]["group"], data["slow"][0]["total_min"]), ("Bash: sleep loop", 10.0))
        groups = {r["group"] for r in data["slow"]}
        self.assertEqual(groups, {"Bash: sleep loop", "Bash: python3", "exec: git push", "execute: ls"})
        error, = data["repeated_errors"]
        self.assertEqual((error["group"], error["error"], error["transcripts"]), ("Bash: python3", "KeyError: 'id'", 2))
        self.assertNotIn("hunter2", json.dumps(data))
        self.assertEqual(set(self.history("--repo", "other")["harnesses"]), {"codex"})

    def test_history_command_groups_never_show_arguments(self):
        metrics = load_script(METRICS)
        for command, expected in {
            "echo synthetic-secret": "Bash: echo",
            "git push hunter2": "Bash: git push",
            "xcrun secretword": "Bash: xcrun",
            "yarn secretword": "Bash: yarn",
            "end=$((SECONDS+90)); until test -f x; do sleep 5; done": "Bash: sleep loop",
            "TOKEN=$(echo hunter2) curl x": "Bash: curl",
            'TOKEN="$(echo "hunter2 x")" curl x': "Bash: TOKEN",
            "TOKEN=first\\ hunter2 curl x": "Bash: TOKEN",
            'TOKEN="a\\" hunter2" curl x': "Bash: TOKEN",
            "TOKEN=$'a\\' hunter2' curl x": "Bash: TOKEN",
            "echo>/tmp/hunter2": "Bash: echo",
            "cd /a hunter2": "Bash: cd",
            "git\nhunter": "Bash: git",
            "/opt/a\\ hunter2/run": "Bash",
            'cd "/a b" && A=1 B=\'x y\' python3 hunter2': "Bash: python3",
        }.items():
            with self.subTest(command=command):
                self.assertEqual(metrics.command_group("Bash", command), expected)

    def test_history_error_signatures_mask_paths_with_spaces(self):
        metrics = load_script(METRICS)
        for output, expected in {
            "error: /Users/Jane Doe/Client Alpha/file missing": "error: <path> missing",
            "error: '/Users/Jane Doe/Client Alpha/My File' missing": "error: '<path>' missing",
            "error: /tmp/one two three four five red/file missing": "error: <path> missing",
            "error: ~/a/b not found in /c/d": "error: <path> not found in <path>",
        }.items():
            with self.subTest(output=output):
                self.assertEqual(metrics.error_signature(output), expected)

    def test_history_ranks_groups_before_rounding(self):
        call = {"harness": "claude", "session": "s", "cmd": "", "failed": False, "output": "", "ref": "r", "start": 1.0}
        calls = [dict(call, tool="Fast", end=1.1), dict(call, tool="Slow", end=3.9)]
        self.assertEqual([r["group"] for r in load_script(METRICS).summarize_history(calls, 1)["slow"]], ["Slow"])

    def test_history_reads_codex_commands_and_nested_exit_codes(self):
        metrics = load_script(METRICS)
        nested = json.dumps({"i": 0, "status": "fulfilled", "value": {"exit_code": 65, "output": "error: broken"}})
        outputs = {
            "git status": ("Process exited with code 0\nOutput:\nProcess exited with code 1", False),
            "make all": ("Wall time: 1\nProcess exited with code 2\nOutput:\nboom", True),
            "swift test": ([{"type": "input_text", "text": "Script completed\nOutput:\n"}, {"type": "input_text", "text": nested}], True),
            "cat log": ('Process exited with code 0\nOutput:\n{"exit_code": 1, "output": "example"}', False),
            "go test": ('Script completed\nOutput:\n[{"value": {"exit_code": 1, "output": "error"}}]', True),
            "git diff\necho ok": ("Process exited with code 0\nOutput:\n", False),
            "python3 a.py": ([{"type": "input_text", "text": "Script completed\nOutput:\n"}, {"type": "input_text", "text": '{"exit_code": 0, "output": "error"}'}], False),
        }
        sessions = self.dir / "sessions"
        sessions.mkdir()
        rows = []
        for command, (output, _) in outputs.items():
            rows.append({"payload": {"type": "function_call", "call_id": command, "name": "exec_command", "arguments": json.dumps({"cmd": command})}})
            rows.append({"payload": {"type": "function_call_output", "call_id": command, "output": output}})
        (sessions / "a.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        calls = list(metrics.codex_calls(self.dir, 0))
        self.assertEqual({c["cmd"]: c["failed"] for c in calls}, {k: v[1] for k, v in outputs.items()})
        self.assertEqual(metrics.error_signature(calls[2]["output"]), "error: broken")
        self.assertIn("exec: git diff", {metrics.command_group("exec", c["cmd"]) for c in calls})

    def test_prune_audit_and_install_git_hook(self):
        skills = self.dir / "skills"
        for name in ("foo-a", "foo-b", "foo-c"):
            d = skills / name
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Desc for {name}\n---\n# {name}\n")
        audit = json.loads(self.metrics("prune-audit", "--skills-dir", str(skills), "--json"))
        self.assertEqual(audit["total_skills"], 3)
        self.assertIn("foo", audit["clusters"])

        git_repo = self.dir / "hookrepo"
        git_repo.mkdir()
        subprocess.run(["git", "-C", str(git_repo), "init", "-q"], check=True)
        inst = subprocess.run(
            ["python3", str(METRICS), "install-git-hook", str(git_repo)],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=8,
            check=False,
        )
        self.assertEqual(inst.returncode, 0, inst.stderr)
        hook_file = git_repo / ".git/hooks/pre-push"
        self.assertTrue(hook_file.is_file())
        self.assertIn("agent-pre-push", hook_file.read_text())

    def hook_inproc(self, mod, harness, event, payload, extra_env=None):
        with mock.patch.dict(os.environ, dict(self.env, **(extra_env or {})), clear=False):
            return mod.process(harness, event, "all", payload)

    def test_multi_repo_session_start_hint_across_harnesses(self):
        mod = load_script(HOOK)
        ws, home_like = self.dir / "multi", self.dir / "home-like"
        for root, names in ((ws, ("apple", "server", ".hidden-repo")), (home_like, ("configs", ".oh-my-zsh"))):
            for name in names:
                (root / name / ".git").mkdir(parents=True)

        self.assertEqual(self.hook_inproc(mod, "claude", "SessionStart", {"session_id": "mr-home", "cwd": str(home_like)}), {})
        self.assertEqual(self.hook_inproc(mod, "claude", "SessionStart", {"session_id": "mr-one", "cwd": str(self.repo)}), {})

        for harness in ("claude", "codex"):
            with self.subTest(harness=harness):
                first = self.run_hook(harness, "SessionStart", {"session_id": f"mr-{harness}", "cwd": str(ws)})
                ctx = first.get("hookSpecificOutput", {}).get("additionalContext", "")
                self.assertEqual(first["hookSpecificOutput"]["hookEventName"], "SessionStart")
                self.assertIn("apple, server", ctx)
                self.assertNotIn(".hidden-repo", ctx)
                self.assertIn("pull_request_create", ctx)
                self.assertEqual(self.hook_inproc(mod, harness, "SessionStart", {"session_id": f"mr-{harness}", "cwd": str(ws)}), {})

        self.assertEqual(self.hook_inproc(mod, "antigravity", "SessionStart", {"conversationId": "mr-ag", "cwd": str(ws)}), {})
        inv = self.hook_inproc(mod, "antigravity", "PreInvocation", {"conversationId": "mr-ag", "cwd": str(ws)})
        self.assertIn("apple, server", inv["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.assertEqual(self.hook_inproc(mod, "antigravity", "PreInvocation", {"conversationId": "mr-ag", "cwd": str(ws)}), {})

        self.assertEqual(self.hook_inproc(mod, "opencode", "SessionStart", {"sessionID": "mr-oc", "cwd": str(ws)}), {"decision": "allow"})
        oc_read = {"sessionID": "mr-oc", "cwd": str(ws), "tool": "read", "input": {"filePath": "README.md"}}
        self.assertIn("apple, server", self.hook_inproc(mod, "opencode", "PreToolUse", oc_read).get("additionalContext", ""))
        self.assertNotIn("additionalContext", self.hook_inproc(mod, "opencode", "PreToolUse", oc_read))
        self.assertEqual(self.hook_inproc(mod, "claude", "SessionStart", {"session_id": "mr-off", "cwd": str(ws)}, {"AGENT_LOOP_MULTI_REPO_HINT": "0"}), {})

    def test_wait_guard_blocks_foreground_sleep_and_flags_unbounded_loops(self):
        mod = load_script(HOOK)
        bash = lambda sid, inp, env=None: self.hook_inproc(
            mod, "claude", "PreToolUse", {"session_id": sid, "cwd": str(self.repo), "tool_name": "Bash", "tool_input": inp}, env
        )
        for cmd in ("sleep 30; cat /tmp/out.log", "cd /tmp && sleep 20 && ls", "SIM=123; sleep 1m; xcrun simctl list", "sleep 15\necho done", "sleep 25; rg Foo ."):
            with self.subTest(deny=cmd):
                out = bash("wg-1", {"command": cmd}).get("hookSpecificOutput", {})
                self.assertEqual(out.get("permissionDecision"), "deny")
                self.assertIn("sleep", out.get("permissionDecisionReason", ""))

        self.assertEqual(json.loads(self.metrics("report", "--repo", str(self.repo), "--json"))["events"]["claude"]["secret_denies"], 0)
        self.assertEqual(self.hook_inproc(mod, "antigravity", "PreToolUse", {"conversationId": "wg-ag", "cwd": str(self.repo), "toolCall": {"name": "run_command", "args": {"CommandLine": "sleep 45; ls", "WaitMsBeforeAsync": 5000}}})["decision"], "deny")
        self.assertEqual(self.hook_inproc(mod, "opencode", "PreToolUse", {"sessionID": "wg-oc", "cwd": str(self.repo), "tool": "shell", "input": {"command": "sleep 45; ls"}})["decision"], "deny")

        for cmd in ("while pgrep -f xcodebuild >/dev/null; do sleep 5; done", "until [ -f /tmp/ready ]; do sleep 10; done", 'until ! pgrep -f test; do python3 -c "import time; time.sleep(5)"; done'):
            with self.subTest(warn=cmd):
                out = bash("wg-2", {"command": cmd}).get("hookSpecificOutput", {})
                self.assertNotIn("permissionDecision", out)
                self.assertIn("Wait guard:", out.get("additionalContext", ""))

        for args in (
            {"command": "sleep 2; curl -s localhost:8080"}, {"command": "sleep 30"},
            {"command": "sleep 60; cat /tmp/log", "run_in_background": True},
            {"command": "while pgrep -f app; do sleep 10; done", "run_in_background": True},
            {"command": "end=$((SECONDS+90)); until [ -f x ]; do [ $SECONDS -ge $end ] && break; sleep 5; done"},
            {"command": "timeout 60 sh -c 'until [ -f x ]; do sleep 2; done'"},
            {"command": "i=0; while [ $i -lt 10 ]; do i=$((i+1)); sleep 2; done"},
            {"command": "for i in 1 2 3 4; do sleep 5; done"},
            {"command": "while pgrep -f app; do sleep 10; done &"},
            {"command": "cat <<'EOF'\nsleep 60; ls\nwhile true; do sleep 5; done\nEOF"},
        ):
            with self.subTest(allow=args):
                self.assertEqual(bash("wg-ok", args), {})

        self.assertEqual(self.hook_inproc(mod, "antigravity", "PreToolUse", {"conversationId": "wg-ag-bg", "cwd": str(self.repo), "toolCall": {"name": "run_command", "args": {"CommandLine": "sleep 45; ls", "WaitMsBeforeAsync": 500}}}), {"decision": "allow"})
        self.assertEqual(bash("wg-off", {"command": "sleep 60; ls"}, {"AGENT_LOOP_WAIT_GUARD": "0"}), {})

    def test_ssh_heredoc_hint_targets_fleet_hosts_without_posix_shell(self):
        mod = load_script(HOOK)
        bash = lambda sid, cmd, env=None: self.hook_inproc(
            mod, "claude", "PreToolUse", {"session_id": sid, "cwd": str(self.repo), "tool_name": "Bash", "tool_input": {"command": cmd}}, env
        )
        for host, cmd in (
            ("oracle", "ssh oracle <<'EOF'\necho hi\nEOF"),
            ("hostingby", "ssh -i ~/.ssh/.unlocked/id_ed25519_hostingby -o BatchMode=yes hostingby 'cat > ~/x.sh <<EOF\nhi\nEOF'"),
            ("oracle", "ssh user@oracle 'cd ~/logs; python3 - <<P\nprint(1)\nP'"),
            ("workt", "cat <<'EOF' | ssh -o BatchMode=yes workt\necho hi\nEOF"),
            ("workt", "cat <<'EOF' | tr a-z A-Z | ssh -o BatchMode=yes workt\necho hi\nEOF"),
            ("steamdeckt", "timeout 30 ssh steamdeckt <<EOF\nls\nEOF"),
            ("oracle", "ssh oracle 'grep foo bar; cat <<EOF\nx\nEOF'"),
        ):
            with self.subTest(hint=cmd):
                ctx = bash("ssh-1", cmd).get("hookSpecificOutput", {}).get("additionalContext", "")
                self.assertIn(f"'{host}'", ctx)
                self.assertIn("bash -s", ctx)

        for cmd in (
            "ssh -o BatchMode=yes -i ~/.ssh/.unlocked/id_ed25519_oracle oracle 'bash -s' <<'EOF'\necho hi\nEOF",
            "cat <<'EOF' | ssh oracle 'bash -s'\necho hi\nEOF",
            "ssh oracle /bin/sh -s <<'EOF'\necho hi\nEOF",
            "ssh example.com <<'EOF'\necho hi\nEOF",
            "ssh oracle 'ls -la'",
            'ssh oracle \'python3 -c "print(1 << 2)"\'',
            'rsync -a -e "ssh -i key" oracle:foo .',
        ):
            with self.subTest(quiet=cmd):
                self.assertEqual(bash("ssh-ok", cmd), {})
        self.assertEqual(bash("ssh-off", "ssh oracle <<'EOF'\nhi\nEOF", {"AGENT_LOOP_SSH_HEREDOC_HINT": "0"}), {})

        # Dynamic fleet hosts include newly added fleet/SKILL.md hosts and ~/.ssh/config variants,
        # while ignoring unrelated ~/.ssh/config hosts.
        fake_home = self.dir / "ssh-home"
        (fake_home / ".ssh").mkdir(parents=True)
        (fake_home / ".ssh/config").write_text("Host fuckingm1w2\n  HostName 10.0.4.9\nHost thirdparty\n  HostName 1.2.3.4\n")
        self.assertIn("'fuckingm1'", bash("ssh-dyn", "ssh fuckingm1 <<'EOF'\nls\nEOF", {"HOME": str(fake_home)}).get("hookSpecificOutput", {}).get("additionalContext", ""))
        self.assertIn("'fuckingm1w2'", bash("ssh-dyn2", "ssh fuckingm1w2 <<'EOF'\nls\nEOF", {"HOME": str(fake_home)}).get("hookSpecificOutput", {}).get("additionalContext", ""))
        self.assertEqual(bash("ssh-3p", "ssh thirdparty <<'EOF'\nls\nEOF", {"HOME": str(fake_home)}), {})

    def test_report_summarizes_guard_hints_and_wait_denies(self):
        mod = load_script(HOOK)
        ws = self.dir / "multi-rep"
        for name in ("a", "b"):
            (ws / name / ".git").mkdir(parents=True)
        self.hook_inproc(mod, "claude", "SessionStart", {"session_id": "g-1", "cwd": str(ws)})
        self.hook_inproc(mod, "claude", "PreToolUse", {"session_id": "g-1", "cwd": str(ws), "tool_name": "Bash", "tool_input": {"command": "sleep 30; ls"}})
        self.hook_inproc(mod, "claude", "PreToolUse", {"session_id": "g-1", "cwd": str(ws), "tool_name": "Bash", "tool_input": {"command": "while true; do sleep 5; done"}})
        self.hook_inproc(mod, "claude", "PreToolUse", {"session_id": "g-1", "cwd": str(ws), "tool_name": "Bash", "tool_input": {"command": "ssh oracle <<'EOF'\nls\nEOF"}})
        data = json.loads(self.metrics("report", "--repo", str(ws), "--json"))["events"]["claude"]
        self.assertEqual(data["secret_denies"], 0)
        self.assertEqual(data["wait_denies"], 1)
        self.assertEqual(data["hints"], {"multi_repo": 1, "ssh_heredoc": 1, "wait_loop": 1, "wait_sleep": 1})
        text = self.metrics("report", "--repo", str(ws))
        self.assertIn("claude guards: multi_repo=1, ssh_heredoc=1, wait_loop=1, wait_sleep=1", text)

    def test_multi_repo_mcp_pr_guard_blocks_parent_calls_and_allows_valid_calls(self):
        mod = load_script(HOOK)
        ws = self.dir / "multi-pr"
        for name in ("alpha", "beta"):
            (ws / name / ".git").mkdir(parents=True)

        # OpenCode execute calling pull_request_create (direct or destructured) -> deny; typeof probe -> allow.
        for code in (
            "var pr = await t3.pull_request_create(prArgs); return pr;",
            "const {pull_request_create} = t; return await pull_request_create(prArgs);",
            "const {pull_request_create: mkPr} = t; return await mkPr(prArgs);",
            "return `${await t3.pull_request_create(prArgs)}`;",
            "return await t.pull_request_read({number: 7});",
            "return await t.ci_logs({number: 7});",
        ):
            with self.subTest(oc_deny=code):
                oc_deny = self.hook_inproc(
                    mod, "opencode", "PreToolUse",
                    {"sessionID": "mp-1", "cwd": str(ws), "tool": "execute", "input": {"code": code}},
                )
                self.assertEqual(oc_deny["decision"], "deny")

        for code in (
            "return typeof t.pull_request_create;",
            'return await t.pull_request_read({url: "https://github.com/o/alpha/pull/7"});',
            "return await t.pull_request_read({...opts, number: 7});",
            'const n = ({value}) => value; return await t.pull_request_read({number: n({value: 7}), url: "https://github.com/o/alpha/pull/7"});',
            'return await tools.shell({command: "rg -F \'pull_request_create(\' ."});',
            "// t.pull_request_create({title: 'commented out'})",
        ):
            with self.subTest(oc_allow=code):
                oc_allow = self.hook_inproc(
                    mod, "opencode", "PreToolUse",
                    {"sessionID": "mp-1", "cwd": str(ws), "tool": "execute", "input": {"code": code}},
                )
                self.assertEqual(oc_allow["decision"], "allow")

        # Same call inside a real git repo -> allow.
        oc_ok = self.hook_inproc(
            mod, "opencode", "PreToolUse",
            {"sessionID": "mp-2", "cwd": str(ws / "alpha"), "tool": "execute",
             "input": {"code": "var pr = await t3.pull_request_create(prArgs); return pr;"}},
        )
        self.assertEqual(oc_ok["decision"], "allow")

        # Claude direct MCP pull_request_create and tool_call without url (including merge/review/respond) -> deny.
        cl_create = self.hook_inproc(
            mod, "claude", "PreToolUse",
            {"session_id": "mp-3", "cwd": str(ws), "tool_name": "mcp__t3-code__pull_request_create",
             "tool_input": {"title": "fix", "head": "branch"}},
        )
        self.assertEqual(cl_create["hookSpecificOutput"]["permissionDecision"], "deny")

        for pr_tool in ("pull_request_read", "pull_request_merge", "pull_request_respond", "pull_request_review"):
            with self.subTest(pr_tool=pr_tool):
                cl_bad = self.hook_inproc(
                    mod, "claude", "PreToolUse",
                    {"session_id": "mp-3", "cwd": str(ws), "tool_name": "mcp__t3-code__tool_call",
                     "tool_input": {"name": pr_tool, "arguments": {"number": 7}}},
                )
                self.assertEqual(cl_bad["hookSpecificOutput"]["permissionDecision"], "deny")

        # Passing url or repository -> allow.
        cl_read_ok = self.hook_inproc(
            mod, "claude", "PreToolUse",
            {"session_id": "mp-3", "cwd": str(ws), "tool_name": "mcp__t3-code__tool_call",
             "tool_input": {"name": "pull_request_read", "arguments": {"url": "https://github.com/o/alpha/pull/7"}}},
        )
        self.assertEqual(cl_read_ok, {})

    def test_stale_background_wait_guard_blocks_repeated_dead_task_ids(self):
        mod = load_script(HOOK)
        # First call allowed; PostToolUseFailure with task_not_found records the dead ID.
        wait_payload = {
            "session_id": "sw-1",
            "cwd": str(self.repo),
            "tool_name": "mcp__t3-code__t3_background_wait",
            "tool_input": {"taskIds": ["cm_dead123456"]},
        }
        self.assertEqual(self.hook_inproc(mod, "claude", "PreToolUse", wait_payload), {})
        self.hook_inproc(
            mod, "claude", "PostToolUseFailure",
            dict(wait_payload, error='{"code":"task_not_found","message":"None of these IDs is running"}'),
        )
        second = self.hook_inproc(mod, "claude", "PreToolUse", wait_payload)
        self.assertEqual(second["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("cm_dead123456", second["hookSpecificOutput"]["permissionDecisionReason"])

        # Fresh task ID is still allowed.
        fresh = dict(wait_payload, tool_input={"taskIds": ["cm_alive99999"]})
        self.assertEqual(self.hook_inproc(mod, "claude", "PreToolUse", fresh), {})

        # OpenCode execute (including ES6 shorthand {taskIds} + single-wait Promise.allSettled) blocks re-wait.
        oc_code = 'const taskIds = ["cm_ocdead7777"]; return await Promise.allSettled([T.t3_background_wait({taskIds})]);'
        oc_base = {"sessionID": "sw-oc", "cwd": str(self.repo), "tool": "execute", "input": {"code": oc_code}}
        self.assertEqual(self.hook_inproc(mod, "opencode", "PreToolUse", oc_base)["decision"], "allow")
        self.hook_inproc(mod, "opencode", "PostToolUse", dict(oc_base, status="completed", taskNotFound="partial"))
        oc_retry = self.hook_inproc(mod, "opencode", "PreToolUse", oc_base)
        self.assertEqual(oc_retry["decision"], "deny")
        self.assertIn("cm_ocdead7777", oc_retry["reason"])

        # Mixed or branched multi-wait execute must NOT poison live/unexecuted IDs even when taskNotFound='all'.
        mixed_code = (
            'return await Promise.allSettled(['
            'T.t3_background_wait({taskIds:["cm_dead000001"]}), '
            'T.t3_background_wait({taskIds:["cm_live123456"]})]);'
        )
        mixed_base = {"sessionID": "sw-mix", "cwd": str(self.repo), "tool": "execute", "input": {"code": mixed_code}}
        self.hook_inproc(mod, "opencode", "PostToolUse", dict(mixed_base, status="completed", taskNotFound="all"))
        live_retry = self.hook_inproc(
            mod, "opencode", "PreToolUse",
            {"sessionID": "sw-mix", "cwd": str(self.repo), "tool": "execute",
             "input": {"code": 'return await T.t3_background_wait({taskIds:["cm_live123456"]})'}},
        )
        self.assertEqual(live_retry["decision"], "allow")

        # Reassigned, index-mutated, or shadowed taskIds variable must NOT resolve to the earlier live assignment.
        for label, code in (
            ("reassigned", 'let taskIds = ["cm_live777777"];\ntaskIds = ["cm_dead888888"];\nreturn await T.t3_background_wait({taskIds});'),
            ("indexed", 'const taskIds = ["cm_live777777"];\ntaskIds[0] = "cm_dead888888";\nreturn await T.t3_background_wait({taskIds});'),
            ("shadowed", 'const taskIds = ["cm_live777777"];\nasync function wait(taskIds) { return await T.t3_background_wait({taskIds}); }\nreturn await wait(["cm_dead888888"]);'),
            ("inline_assign", 'let taskIds = ["cm_live777777"];\nreturn await T.t3_background_wait({taskIds: taskIds = ["cm_dead888888"]});'),
            ("spread_assign", 'let taskIds = ["cm_live777777"];\nreturn await T.t3_background_wait({...(taskIds = ["cm_dead888888"], {}), taskIds});'),
        ):
            with self.subTest(ambiguous=label):
                sid = f"sw-{label}"
                self.hook_inproc(
                    mod, "opencode", "PostToolUse",
                    {"sessionID": sid, "cwd": str(self.repo), "tool": "execute",
                     "input": {"code": code}, "status": "completed", "taskNotFound": "all"},
                )
                self.assertEqual(
                    self.hook_inproc(
                        mod, "opencode", "PreToolUse",
                        {"sessionID": sid, "cwd": str(self.repo), "tool": "execute",
                         "input": {"code": 'return await T.t3_background_wait({taskIds:["cm_live777777"]})'}},
                    )["decision"],
                    "allow",
                )

    def test_post_edit_skips_markdown_and_reports_git_pre_push_summary(self):
        agent_dir = self.repo / ".agent"
        agent_dir.mkdir()
        check = agent_dir / "post-edit.sh"
        check.write_text("#!/bin/sh\necho 'should not run on docs' >&2\nexit 1\n")
        check.chmod(0o755)
        doc = self.repo / "NOTES.md"
        doc.write_text("# hi\n")
        resp = self.run_hook(
            "claude", "PostToolUse",
            {"session_id": "s-md", "cwd": str(self.repo), "tool_name": "Write", "tool_input": {"file_path": str(doc)}},
        )
        self.assertEqual(resp, {})
        report_data = json.loads(self.metrics("report", "--repo", str(self.repo), "--json"))
        self.assertEqual(report_data["events"]["claude"]["post_edit_runs"], 0)

        # GitPrePush events summarize cleanly (summing multi-warning pushes) instead of printing `| git | 1 | 0 |`.
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with (self.metrics_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
            for w, ra in ((0, 0), (2, 2)):
                fh.write(json.dumps({
                    "ts": now, "harness": "git", "session": "git-pre-push", "repo": self.repo.name,
                    "event": "GitPrePush", "tool": "git-push", "cat": "git",
                    "loc": 550 if w else 40, "files": 3, "removed_asserts": ra, "warnings": w,
                }) + "\n")
        text = self.metrics("report", "--repo", str(self.repo))
        self.assertNotIn("| git |", text)
        self.assertIn("git pre-push: 2 pushes (2 warnings, 2 removed test asserts)", text)


if __name__ == "__main__":
    unittest.main()
