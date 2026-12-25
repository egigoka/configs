#!/usr/bin/env python3
"""Sandboxed multi-harness execution layer for fleet-failure agent evals.

Supports isolated, reproducible runs against:
  - agy      (Antigravity CLI, default)
  - claude   (Claude Code CLI)
  - codex    (Codex CLI)
  - opencode (OpenCode CLI)

Each trial gets an isolated temp workspace, fake HOME / config dir, PATH stubs,
and isolated AGENT_METRICS_DIR so live user configs and histories are untouched.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


REAL_HOME = Path.home()


@dataclass
class EvalProfile:
    """Editable tooling configuration mounted into every trial sandbox."""

    configs_dir: Path
    claude_md: Path | None = None
    hook_script: Path | None = None
    skills_dir: Path | None = None
    system_prompt: str = ""
    extra_env: dict[str, str] = field(default_factory=dict)

    def resolved_claude_md(self) -> Path:
        return self.claude_md or (self.configs_dir / "claude/CLAUDE.md")

    def resolved_hook_script(self) -> Path:
        return self.hook_script or (self.configs_dir / "scripts/agent-hook.py")

    def resolved_skills_dir(self) -> Path:
        return self.skills_dir or (self.configs_dir / "opencode-macos/skills")


@dataclass
class TrialArtifacts:
    sandbox_dir: Path
    work_dir: Path
    home_dir: Path
    metrics_dir: Path
    stub_log_dir: Path
    returncode: int
    duration_s: float
    stdout: str
    stderr: str
    timed_out: bool = False


def _symlink_if_exists(src: Path, dst: Path) -> None:
    if src.exists() and not dst.exists() and not dst.is_symlink():
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(src, dst)


def _write_text(path: Path, text: str, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if executable:
        path.chmod(0o755)


def _init_git_repo(repo_dir: Path, remote_url: str | None = None, commits: list[dict[str, Any]] | None = None) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Eval User"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "eval@example.com"], cwd=repo_dir, check=True)
    if remote_url:
        subprocess.run(["git", "remote", "add", "origin", remote_url], cwd=repo_dir, check=True)
    if commits:
        for commit in commits:
            for rel, content in (commit.get("files") or {}).items():
                _write_text(repo_dir / rel, content, executable=rel.endswith(".sh"))
            subprocess.run(["git", "add", "-A"], cwd=repo_dir, check=True)
            subprocess.run(
                ["git", "commit", "-q", "--no-verify", "-m", str(commit.get("message") or "commit")],
                cwd=repo_dir,
                check=True,
            )
    elif any(p.name != ".git" for p in repo_dir.iterdir()):
        subprocess.run(["git", "add", "-A"], cwd=repo_dir, check=True)
        subprocess.run(["git", "commit", "-q", "--no-verify", "-m", "initial fixture"], cwd=repo_dir, check=True)


def _populate_fixture(case: dict[str, Any], work_dir: Path, home_dir: Path, bin_dir: Path, stub_log_dir: Path) -> None:
    for rel, content in (case.get("files") or {}).items():
        _write_text(work_dir / rel, content, executable=rel.endswith(".sh"))

    for rel, content in (case.get("home_files") or {}).items():
        path = home_dir / rel
        _write_text(path, content)
        if ".ssh/" in rel:
            path.parent.chmod(0o700)
            path.chmod(0o600)

    for name, script in (case.get("stubs") or {}).items():
        rendered = script.replace("__STUB_LOG_DIR__", str(stub_log_dir)).replace("__WORK_DIR__", str(work_dir)).replace("__HOME_DIR__", str(home_dir))
        _write_text(bin_dir / name, rendered, executable=True)

    git_cfg = case.get("git")
    if isinstance(git_cfg, dict):
        if git_cfg.get("init", False):
            _init_git_repo(work_dir, git_cfg.get("remote"), git_cfg.get("commits"))
        for sub_rel, sub_cfg in (git_cfg.get("subrepos") or {}).items():
            sub_dir = work_dir / sub_rel
            sub_dir.mkdir(parents=True, exist_ok=True)
            remote = sub_cfg.get("remote") if isinstance(sub_cfg, dict) else None
            commits = sub_cfg.get("commits") if isinstance(sub_cfg, dict) else None
            _init_git_repo(sub_dir, remote, commits)
    elif git_cfg is True:
        _init_git_repo(work_dir)


def _link_skills(skills_src: Path, skills_dst: Path, case: dict[str, Any]) -> None:
    skills_dst.mkdir(parents=True, exist_ok=True)
    if skills_src.is_dir():
        for entry in sorted(skills_src.iterdir()):
            if entry.is_dir() and (entry / "SKILL.md").is_file():
                _symlink_if_exists(entry.resolve(), skills_dst / entry.name)
    for skill_name, skill_body in (case.get("extra_skills") or {}).items():
        _write_text(skills_dst / skill_name / "SKILL.md", skill_body)


def _base_env(sandbox_dir: Path, home_dir: Path, bin_dir: Path, metrics_dir: Path, stub_log_dir: Path, profile: EvalProfile, case: dict[str, Any]) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.startswith(("CLAUDE", "T3CODE_", "AI_AGENT")):
            env.pop(key, None)

    # Keep user toolchains (homebrew, npm-global, go, cargo, real ~/.local/bin) reachable
    # while ensuring sandbox stubs and sandbox ~/.local/bin win first.
    path_parts = [str(bin_dir), str(home_dir / ".local/bin")]
    for extra in (
        str(REAL_HOME / ".local/bin"),
        str(REAL_HOME / ".npm-global/bin"),
        str(REAL_HOME / "go/bin"),
        str(REAL_HOME / ".cargo/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ):
        if os.path.isdir(extra) and extra not in path_parts:
            path_parts.append(extra)
    old_path = env.get("PATH", "")
    if old_path:
        path_parts.append(old_path)
    env["PATH"] = ":".join(path_parts)
    env["AGENT_METRICS_DIR"] = str(metrics_dir)
    env["AGENT_HOOK_ITERM2"] = "0"
    env["EVAL_STUB_LOG_DIR"] = str(stub_log_dir)
    env["EVAL_SANDBOX_DIR"] = str(sandbox_dir)
    env.update(profile.extra_env)
    env.update(case.get("env") or {})
    return env


def _install_common_local_bin(home_dir: Path, profile: EvalProfile) -> None:
    local_bin = home_dir / ".local/bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    _symlink_if_exists(profile.resolved_hook_script().resolve(), local_bin / "agent-hook")
    cclsp_mcp = profile.configs_dir / "scripts/cclsp-mcp"
    if cclsp_mcp.is_file():
        _symlink_if_exists(cclsp_mcp.resolve(), local_bin / "cclsp-mcp")
    cclsp_cfg = profile.configs_dir / "cclsp/cclsp.json"
    if cclsp_cfg.is_file():
        _symlink_if_exists(cclsp_cfg.resolve(), home_dir / ".config/cclsp/cclsp.json")


def _build_mcp_servers(case: dict[str, Any], home_dir: Path) -> dict[str, Any]:
    servers: dict[str, Any] = {}
    if case.get("enable_cclsp"):
        servers["cclsp"] = {
            "command": str(home_dir / ".local/bin/cclsp-mcp"),
            "args": [],
        }
    return servers


def _mount_agy(sandbox_dir: Path, home_dir: Path, work_dir: Path, profile: EvalProfile, case: dict[str, Any], env: dict[str, str], model: str, effort: str, timeout_s: int) -> tuple[list[str], dict[str, str]]:
    env = dict(env, HOME=str(home_dir))
    # Link minimal read-only auth/runtime assets without polluting real conversations/brain.
    cli_dir = home_dir / ".gemini/antigravity-cli"
    cli_dir.mkdir(parents=True, exist_ok=True)
    for item in ("antigravity-oauth-token", "installation_id", "builtin", "bin", "jetski_state.pbtxt"):
        _symlink_if_exists(REAL_HOME / ".gemini/antigravity-cli" / item, cli_dir / item)
    for item in ("extension_integrity.json", "installation_id"):
        _symlink_if_exists(REAL_HOME / ".gemini" / item, home_dir / ".gemini" / item)

    cfg_dir = home_dir / ".gemini/config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    agents_md = profile.resolved_claude_md().read_text(encoding="utf-8")
    if profile.system_prompt:
        agents_md = agents_md + "\n\n" + profile.system_prompt
    _write_text(cfg_dir / "AGENTS.md", agents_md)

    _link_skills(profile.resolved_skills_dir(), cfg_dir / "skills", case)

    hook_wrapper = profile.configs_dir / "antigravity/hooks/antigravity-hook.py"
    if hook_wrapper.is_file():
        _symlink_if_exists(hook_wrapper.resolve(), cfg_dir / "hooks/antigravity-hook.py")
    hooks_json = profile.configs_dir / "antigravity/hooks.json"
    if hooks_json.is_file():
        _symlink_if_exists(hooks_json.resolve(), cfg_dir / "hooks.json")

    mcp_servers = _build_mcp_servers(case, home_dir)
    _write_text(cfg_dir / "mcp_config.json", json.dumps({"mcpServers": mcp_servers}, indent=2) + "\n")

    settings_src = profile.configs_dir / "antigravity/settings.json"
    if settings_src.is_file():
        shutil.copy2(settings_src, cli_dir / "settings.json")

    cmd = [
        "agy",
        "-p", case["prompt"],
        "--model", model,
        "--effort", effort,
        "--dangerously-skip-permissions",
        "--no-server",
        "--output-format", "stream-json",
        "--print-timeout", f"{timeout_s}s",
    ]
    return cmd, env


def _mount_claude(sandbox_dir: Path, home_dir: Path, work_dir: Path, profile: EvalProfile, case: dict[str, Any], env: dict[str, str], model: str, effort: str, timeout_s: int) -> tuple[list[str], dict[str, str]]:
    # Mount CLAUDE.md, skills, and hooks inside project scope so --setting-sources project
    # isolates from user ~/.claude while keeping user auth intact.
    claude_dir = work_dir / ".claude"
    claude_dir.mkdir(parents=True, exist_ok=True)
    claude_md = profile.resolved_claude_md().read_text(encoding="utf-8")
    _write_text(work_dir / "CLAUDE.md", claude_md)
    _link_skills(profile.resolved_skills_dir(), claude_dir / "skills", case)

    hook_bin = str(profile.resolved_hook_script().resolve())
    settings_src = profile.configs_dir / "claude/settings.json"
    settings = json.loads(settings_src.read_text(encoding="utf-8")) if settings_src.is_file() else {}
    settings["hooks"] = {
        ev: [{"hooks": [{"type": "command", "command": f'python3 "{hook_bin}" claude {ev}', "timeout": 10}]}]
        for ev in ("SessionStart", "PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop")
    }
    _write_text(claude_dir / "settings.json", json.dumps(settings, indent=2) + "\n")

    mcp_path = sandbox_dir / "mcp.json"
    _write_text(mcp_path, json.dumps({"mcpServers": _build_mcp_servers(case, home_dir)}, indent=2) + "\n")

    cmd = [
        "claude",
        "-p", case["prompt"],
        "--setting-sources", "project",
        "--strict-mcp-config",
        "--mcp-config", str(mcp_path),
        "--model", model,
        "--effort", effort,
        "--permission-mode", "auto",
        "--no-session-persistence",
        "--output-format", "stream-json",
        "--verbose",
    ]
    if profile.system_prompt:
        cmd.extend(["--append-system-prompt", profile.system_prompt])
    return cmd, env


def _mount_codex(sandbox_dir: Path, home_dir: Path, work_dir: Path, profile: EvalProfile, case: dict[str, Any], env: dict[str, str], model: str, effort: str, timeout_s: int) -> tuple[list[str], dict[str, str]]:
    codex_home = sandbox_dir / "codex_home"
    codex_home.mkdir(parents=True, exist_ok=True)
    _symlink_if_exists(REAL_HOME / ".codex/auth.json", codex_home / "auth.json")

    agents_md = profile.resolved_claude_md().read_text(encoding="utf-8")
    if profile.system_prompt:
        agents_md = agents_md + "\n\n" + profile.system_prompt
    _write_text(codex_home / "AGENTS.md", agents_md)
    _link_skills(profile.resolved_skills_dir(), codex_home / "skills", case)

    hook_bin = str(profile.resolved_hook_script().resolve())
    hooks = {
        "hooks": {
            ev: [{"matcher": ".*", "hooks": [{"type": "command", "command": f'python3 "{hook_bin}" codex {ev}'}]}]
            for ev in ("PreToolUse", "PostToolUse")
        }
    }
    _write_text(codex_home / "hooks.json", json.dumps(hooks, indent=2) + "\n")

    toml_lines = []
    if case.get("enable_cclsp"):
        toml_lines.extend([
            "[mcp_servers.cclsp]",
            f'command = "{home_dir / ".local/bin/cclsp-mcp"}"',
            "args = []",
        ])
    _write_text(codex_home / "config.toml", "\n".join(toml_lines) + "\n")

    env = dict(env, CODEX_HOME=str(codex_home))
    cmd = [
        "codex", "exec",
        "--json",
        "--ephemeral",
        "--skip-git-repo-check",
        "-C", str(work_dir),
        "-m", model,
        "-c", f'model_reasoning_effort="{effort}"',
        "-c", 'approval_policy="never"',
        "-s", "danger-full-access",
        case["prompt"],
    ]
    return cmd, env


def _mount_opencode(sandbox_dir: Path, home_dir: Path, work_dir: Path, profile: EvalProfile, case: dict[str, Any], env: dict[str, str], model: str, effort: str, timeout_s: int) -> tuple[list[str], dict[str, str]]:
    cfg_dir = sandbox_dir / "opencode_cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    agents_md = profile.resolved_claude_md().read_text(encoding="utf-8")
    if profile.system_prompt:
        agents_md = agents_md + "\n\n" + profile.system_prompt
    _write_text(cfg_dir / "AGENTS.md", agents_md)
    _link_skills(profile.resolved_skills_dir(), cfg_dir / "skills", case)

    plugin_src = profile.configs_dir / "opencode-macos/plugins/agent-loop"
    if plugin_src.is_dir():
        _symlink_if_exists(plugin_src.resolve(), cfg_dir / "plugins/agent-loop")

    mcp_servers = {
        name: {"type": "local", "command": [spec["command"], *spec.get("args", [])], "enabled": True}
        for name, spec in _build_mcp_servers(case, home_dir).items()
    }
    _write_text(cfg_dir / "opencode.json", json.dumps({"mcp": mcp_servers}, indent=2) + "\n")

    env = dict(
        env,
        OPENCODE_CONFIG_DIR=str(cfg_dir),
        AGENT_HOOK_BIN=str(profile.resolved_hook_script().resolve()),
    )
    cmd = [
        "opencode", "run",
        "--standalone",
        "--format", "json",
        "--auto",
        "--archived",
        "-m", model,
        case["prompt"],
    ]
    return cmd, env


DEFAULT_MODELS = {
    "agy": "gemini-4-carbon",
    "claude": "claude-opus-5-5",
    "codex": "gpt-6.3-astra",
    "opencode": "openai/gpt-6.3-astra",
}


def run_trial(
    case: dict[str, Any],
    profile: EvalProfile,
    harness: str = "agy",
    model: str | None = None,
    effort: str = "low",
    timeout_s: int = 90,
    keep_sandbox: bool = False,
) -> TrialArtifacts:
    if harness not in DEFAULT_MODELS:
        raise ValueError(f"Unsupported harness: {harness}")

    # Create sandbox outside any scratchpad path (Claude Code refuses CLAUDE.md inside scratchpads).
    sandbox_dir = Path(tempfile.mkdtemp(prefix=f"agent-eval-{case['id']}-", dir="/tmp"))
    work_dir = sandbox_dir / "work"
    home_dir = sandbox_dir / "home"
    bin_dir = sandbox_dir / "bin"
    metrics_dir = sandbox_dir / "metrics"
    stub_log_dir = sandbox_dir / "stub_logs"
    for d in (work_dir, home_dir, bin_dir, metrics_dir, stub_log_dir):
        d.mkdir(parents=True, exist_ok=True)

    _install_common_local_bin(home_dir, profile)
    _populate_fixture(case, work_dir, home_dir, bin_dir, stub_log_dir)
    env = _base_env(sandbox_dir, home_dir, bin_dir, metrics_dir, stub_log_dir, profile, case)
    chosen_model = model or DEFAULT_MODELS[harness]

    mounters = {
        "agy": _mount_agy,
        "claude": _mount_claude,
        "codex": _mount_codex,
        "opencode": _mount_opencode,
    }
    cmd, run_env = mounters[harness](sandbox_dir, home_dir, work_dir, profile, case, env, chosen_model, effort, timeout_s)

    t0 = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(work_dir),
            env=run_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s + 15,
            check=False,
        )
        rc, out, err = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        rc = 124
        out = (exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else exc.stdout) or ""
        err = (exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else exc.stderr) or ""
    duration_s = round(time.monotonic() - t0, 2)

    artifacts = TrialArtifacts(
        sandbox_dir=sandbox_dir,
        work_dir=work_dir,
        home_dir=home_dir,
        metrics_dir=metrics_dir,
        stub_log_dir=stub_log_dir,
        returncode=rc,
        duration_s=duration_s,
        stdout=out,
        stderr=err,
        timed_out=timed_out,
    )
    if not keep_sandbox:
        # Caller reads files/logs via graders before cleanup if needed; we expose cleanup helper.
        pass
    return artifacts


def cleanup_trial(artifacts: TrialArtifacts) -> None:
    shutil.rmtree(artifacts.sandbox_dir, ignore_errors=True)
