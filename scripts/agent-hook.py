#!/usr/bin/env python3
"""Unified cross-harness hook engine for Claude Code, Antigravity, Codex, and OpenCode.

Handles:
  - Secret-file read guard
  - One-shot per-session Grep -> LSP / graphify nudge
  - Repo-local fast PostToolUse lint-as-prompt runner (.agent/post-edit.sh)
  - macOS iTerm2 agent status forwarding
  - Append-only JSONL telemetry (~/.local/state/agent-metrics/events.jsonl)
"""

from __future__ import annotations

import contextlib
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

ALLOWED_SECRET_PATHS = {
    "/Users/egigoka/Developer/pomodorough/apple/Sources/UITestRoomSecretStore.swift",
}

DENY_BASENAME_PATTERNS = (
    "*.env",
    "*.env.*",
    "*secrets.py",
    "*secrets.*",
    "*token*",
    "*.key",
    "*.pem",
)

ANTIGRAVITY_TO_CLAUDE_EVENT = {
    "SessionStart": "SessionStart",
    "PreInvocation": "UserPromptSubmit",
    "PreToolUse": "PreToolUse",
    "PostToolUse": "PostToolUse",
    "Stop": "Stop",
}

EDIT_TOOLS = {
    "edit", "write", "multiedit", "notebookedit",
    "edit_file", "write_file", "replace_file_content", "multi_replace_file_content",
    "write_to_file", "apply_patch", "patch",
}

READ_TOOLS = {
    "read", "read_file", "view_file", "view_file_outline", "view_code_item",
}

GREP_TOOLS = {
    "grep", "grep_search", "ripgrep", "search_grep",
}

LSP_TOOL_HINTS = (
    "lsp", "graphify", "definition", "references", "hover",
    "symbol", "diagnostics", "implementation", "call_hierarchy",
    "incoming_calls", "outgoing_calls", "bsl-ls", "bsl_ls",
    "analyze_file", "global_member", "type_info", "type_at_position",
)

# OpenCode runs MCP tools inside `execute` code: tools.cclsp.find_references(...).
# T3 Code prefixes the server name: tools["t3u-1a2b3c4d-cclsp"].find_references(...)
EXECUTE_LSP_RE = re.compile(r"""\btools\s*(?:\.\s*|\[\s*["'])(?:t3u-\w+-)?(?:lsp|cclsp|bsl[-_]ls)\b""", re.IGNORECASE)

SHELL_TOOLS = {"bash", "run_command", "shell", "exec_command", "terminal"}

DELEGATE_TOOLS = {"delegate_task", "invoke_subagent", "agent", "task", "subagent"}

CODE_EXTENSIONS = {
    ".swift", ".go", ".rs", ".py", ".pyi", ".ts", ".tsx", ".mts", ".cts",
    ".js", ".jsx", ".mjs", ".cjs", ".kt", ".kts", ".c", ".cc", ".cpp", ".cxx",
    ".h", ".hh", ".hpp", ".m", ".mm", ".sh", ".bash", ".zsh", ".fish", ".lua", ".nix",
    ".bsl", ".os",
}

NON_CODE_EXTENSIONS = {
    ".md", ".markdown", ".json", ".jsonc", ".toml", ".yaml", ".yml",
    ".txt", ".log", ".lock", ".csv", ".xml", ".plist", ".ini", ".cfg", ".conf", ".env",
}

# (lang_key, repo_markers, extensions, server_bin, claude_plugin)
LSP_LANGUAGES = (
    ("swift", ("Package.swift", "project.yml"), (".swift",), "sourcekit-lsp", "swift-lsp@claude-plugins-official"),
    ("c_cpp", ("CMakeLists.txt", "compile_commands.json"), (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".m", ".mm"), "clangd", "clangd-lsp@claude-plugins-official"),
    ("go", ("go.mod",), (".go",), "gopls", "gopls-lsp@claude-plugins-official"),
    ("rust", ("Cargo.toml",), (".rs",), "rust-analyzer", "rust-analyzer-lsp@claude-plugins-official"),
    ("python", ("pyproject.toml", "setup.py", "requirements.txt"), (".py", ".pyi"), "pyright-langserver", "pyright-lsp@claude-plugins-official"),
    ("typescript", ("tsconfig.json", "package.json"), (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"), "typescript-language-server", "typescript-lsp@claude-plugins-official"),
    ("kotlin", ("build.gradle.kts", "settings.gradle.kts", "build.gradle"), (".kt", ".kts"), "kotlin-lsp", "kotlin-lsp@claude-plugins-official"),
    ("lua", (".luarc.json", "init.lua"), (".lua",), "lua-language-server", "lua-lsp@claude-plugins-official"),
    ("shell", ("setup.sh",), (".sh", ".bash", ".zsh"), "bash-language-server", ""),
    ("fish", ("config.fish",), (".fish",), "fish-lsp", ""),
    ("nix", ("flake.nix", "default.nix", "shell.nix"), (".nix",), "nil", ""),
    ("bsl", (".bsl-language-server.json", "Configuration.xml", "packagedef"), (".bsl", ".os"), "bsl-language-server", ""),
)

SHELL_GREP_RE = re.compile(r"(^|[;&|]\s*)(rg|grep|git\s+grep)\b")
SHELL_GRAPHIFY_RE = re.compile(r"(^|[;&|]\s*)graphify\b")
PATCH_FILE_RE = re.compile(r"^\*\*\*\s+(?:Update|Add)\s+File:\s+(.+)$", re.MULTILINE)
DECL_SYMBOL_RE = re.compile(
    r"^(?:func|def|class|struct|enum|protocol|interface|type|fn|trait|impl|actor|extension|procedure|function|процедура|функция)\s+([^\W\d]\w+)$",
    re.IGNORECASE,
)
QUALIFIED_SYMBOL_RE = re.compile(r"^[^\W\d]\w*(?:\.|::)[^\W\d]\w+$")
CALL_SYMBOL_RE = re.compile(r"^([^\W\d]\w{2,})\\?\($")
IDENT_RE = re.compile(r"^[^\W\d]\w{2,}$")
GREP_VALUE_FLAGS = {
    "-A", "-B", "-C", "-m", "-g", "-t", "-T", "-f", "-d", "-M", "-j",
    "--after-context", "--before-context", "--context", "--max-count", "--glob", "--iglob",
    "--type", "--type-not", "--file", "--max-depth", "--include", "--exclude", "--exclude-dir",
    "--color", "--sort", "--sortr", "--threads",
}


def env_flag(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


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


def read_payload() -> dict:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def is_denied_secret_path(path: str) -> bool:
    if not isinstance(path, str) or not path:
        return False
    normalized = os.path.normpath(os.path.expanduser(path))
    if normalized in ALLOWED_SECRET_PATHS:
        return False
    basename = os.path.basename(normalized).lower()
    if fnmatch.fnmatchcase(basename, "*.env.example"):
        return False
    return any(fnmatch.fnmatchcase(basename, pattern) for pattern in DENY_BASENAME_PATTERNS)


def find_git_root(start: Path) -> Path | None:
    cur = start if start.is_dir() else start.parent
    for directory in (cur, *cur.parents):
        if (directory / ".git").exists():
            return directory
    return None


def find_git_common_root(git_root: Path) -> Path | None:
    dot_git = git_root / ".git"
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                gitdir = Path(text.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (git_root / gitdir).resolve()
                # Worktree gitdir is <main-repo>/.git/worktrees/<name>
                for parent in gitdir.parents:
                    if parent.name == ".git":
                        return parent.parent
        except OSError:
            pass
    return None


def find_post_edit_script(start: Path) -> Path | None:
    cur = start if start.is_dir() else start.parent
    git_root = find_git_root(cur)
    candidates: list[Path] = []
    if git_root is not None:
        candidates.append(git_root / ".agent/post-edit.sh")
        candidates.append(git_root.parent / ".agent/post-edit.sh")
        common_root = find_git_common_root(git_root)
        if common_root is not None:
            candidates.append(common_root / ".agent/post-edit.sh")
            candidates.append(common_root.parent / ".agent/post-edit.sh")
    else:
        for directory in (cur, *cur.parents[:3]):
            candidates.append(directory / ".agent/post-edit.sh")
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def find_binary(name: str) -> str | None:
    if found := shutil.which(name):
        return found
    home = Path.home()
    extra = (home / ".local/bin", home / "go/bin", home / ".cargo/bin", home / ".npm-global/bin",
             Path("/opt/homebrew/opt/llvm/bin"), Path("/opt/homebrew/bin"), Path("/usr/local/bin"))
    return next((str(d / name) for d in extra if (d / name).is_file() and os.access(d / name, os.X_OK)), None)


def repo_has_graphify(cwd: Path) -> bool:
    git_root = find_git_root(cwd)
    roots = [cwd]
    if git_root is not None:
        roots = [git_root, git_root.parent]
        common_root = find_git_common_root(git_root)
        if common_root is not None:
            roots.extend([common_root, common_root.parent])
    return any((r / "graphify-out").is_dir() for r in roots)


TYPE_TO_EXT = {
    "swift": ".swift", "c": ".c", "cpp": ".cpp", "objc": ".m",
    "go": ".go", "rust": ".rs", "py": ".py", "python": ".py",
    "ts": ".ts", "js": ".js", "typescript": ".ts", "javascript": ".js",
    "kt": ".kt", "kotlin": ".kt", "lua": ".lua",
    "sh": ".sh", "bash": ".sh", "zsh": ".zsh", "fish": ".fish", "nix": ".nix",
    "bsl": ".bsl", "os": ".os", "1c": ".bsl",
}


def detect_repo_languages(cwd: Path, search_paths: list[str], glob_hint: str = "", type_hint: str = "") -> list[tuple[str, str, str]]:
    exts = {Path(p).suffix.lower() for p in search_paths if Path(p).suffix}
    exts.update(re.findall(r"\.[a-z0-9]+", glob_hint.lower()))
    if ext := TYPE_TO_EXT.get(type_hint.lower()):
        exts.add(ext)
    if exts:
        if matched := [(l, s, p) for l, _m, l_exts, s, p in LSP_LANGUAGES if any(e in l_exts for e in exts)]:
            return matched

    roots = (git_roots_under(str(cwd)) if cwd.exists() else []) or [cwd]
    found, seen = [], set()
    for root in roots:
        for lang, markers, _exts, server, plugin in LSP_LANGUAGES:
            if lang in seen:
                continue
            has_marker = any((root / m).exists() for m in markers)
            if not has_marker and lang == "swift":
                try:
                    has_marker = any(p.suffix in (".xcodeproj", ".xcworkspace") for p in root.iterdir())
                except OSError:
                    has_marker = False
            if has_marker:
                seen.add(lang)
                found.append((lang, server, plugin))
    return found


def load_json_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def mcp_command_available(cmd: object) -> bool:
    exe = cmd[0] if isinstance(cmd, list) and cmd else (cmd if isinstance(cmd, str) else "")
    if not isinstance(exe, str) or not exe.strip():
        return False
    exe = os.path.expanduser(exe.strip())
    ok = (os.path.isfile(exe) and os.access(exe, os.X_OK)) if os.sep in exe else bool(find_binary(exe))
    if not ok:
        return False
    if os.path.basename(exe) == "cclsp-mcp":
        return bool(find_binary("cclsp"))
    return True


def json_mcp_enabled(entry: object) -> bool:
    return (
        isinstance(entry, dict)
        and not entry.get("disabled")
        and entry.get("enabled", True) is not False
        and mcp_command_available(entry.get("command"))
    )


def harness_has_mcp(harness: str, name: str) -> bool:
    home = Path.home()
    if harness == "claude":
        mcp = load_json_file(home / ".claude.json").get("mcpServers")
        return isinstance(mcp, dict) and json_mcp_enabled(mcp.get(name))
    if harness == "antigravity":
        mcp = load_json_file(home / ".gemini/config/mcp_config.json").get("mcpServers")
        return isinstance(mcp, dict) and json_mcp_enabled(mcp.get(name))
    if harness == "codex":
        codex_home = Path(os.environ.get("CODEX_HOME") or (home / ".codex")).expanduser()
        try:
            text = (codex_home / "config.toml").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        m = re.search(rf'(?ms)^\[mcp_servers\.(?:{re.escape(name)}|"{re.escape(name)}")\]\s*(.*?)(?=^\[|\Z)', text)
        if not m or re.search(r"(?m)^\s*enabled\s*=\s*false\b", m.group(1)):
            return False
        cm = re.search(r'(?m)^\s*command\s*=\s*["\']([^"\']+)["\']', m.group(1))
        return bool(cm and mcp_command_available(cm.group(1)))
    if harness == "opencode":
        cfg_dir = Path(os.environ.get("OPENCODE_CONFIG_DIR") or (home / ".config/opencode")).expanduser()
        mcp = load_json_file(cfg_dir / "opencode.json").get("mcp")
        entry = (mcp.get("servers", mcp) if isinstance(mcp, dict) else {}).get(name)
        return json_mcp_enabled(entry)
    return False


def detect_harness_lsp(harness: str, repo_langs: list[tuple[str, str, str]]) -> tuple[str, list[str]]:
    installed = [(l, s, p) for l, s, p in repo_langs if find_binary(s)]
    if not installed:
        return "", []
    if any(l == "bsl" for l, _, _ in installed) and harness_has_mcp(harness, "bsl-ls"):
        return "bsl_mcp", ["bsl-language-server"]
    non_bsl = [(l, s, p) for l, s, p in installed if l != "bsl"]
    if not non_bsl:
        return "", []
    servers = [s for _, s, _ in non_bsl]

    if harness == "claude":
        enabled = load_json_file(Path.home() / ".claude/settings.json").get("enabledPlugins")
        if isinstance(enabled, dict):
            if plugin_servers := [s for _, s, p in non_bsl if p and enabled.get(p)]:
                return "claude_lsp", plugin_servers
    if harness_has_mcp(harness, "cclsp"):
        return "cclsp", servers
    return "", []


def extract_shell_grep(cmd: str) -> tuple[str, list[str], str, str]:
    for seg in re.split(r"(?:&&|\|\||[;|])", cmd):
        seg = seg.strip()
        if not re.match(r"^(?:rg|grep|git\s+grep)\b", seg):
            continue
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        idx = 2 if (len(tokens) > 1 and tokens[:2] == ["git", "grep"]) else 1
        pattern, paths, glob_hint, type_hint, lit = "", [], "", "", False
        while idx < len(tokens):
            tok = tokens[idx]
            if not lit and tok == "--":
                lit = True
            elif not lit and tok.startswith("-") and tok != "-":
                flag, eq, inline = tok.partition("=")
                if not eq and flag.startswith("-e") and len(flag) > 2:
                    flag, eq, inline = "-e", "=", flag[2:]
                val = inline if eq else (tokens[idx + 1] if idx + 1 < len(tokens) else "")
                if flag in ("-e", "--regexp"):
                    pattern = pattern or val
                elif flag in ("-g", "--glob", "--iglob", "--include"):
                    glob_hint = val
                elif flag in ("-t", "--type"):
                    type_hint = val
                if not eq and (flag in ("-e", "--regexp") or flag in GREP_VALUE_FLAGS):
                    idx += 1
            elif not pattern:
                pattern = tok
            else:
                paths.append(tok)
            idx += 1
        return pattern, paths, glob_hint, type_hint
    return "", [], "", ""


def extract_grep_details(tool_name: str, tool_args: dict, norm_paths: list[str]) -> tuple[str, list[str], str, str]:
    if tool_name.lower() in SHELL_TOOLS:
        return extract_shell_grep(str(tool_args.get("command") or tool_args.get("CommandLine") or tool_args.get("cmd") or ""))
    pattern = str(next((tool_args.get(k) for k in ("pattern", "Pattern", "query", "Query", "regex") if tool_args.get(k)), "")).strip()
    glob_hint = str(tool_args.get("glob") or tool_args.get("include") or "")
    if not glob_hint and isinstance(tool_args.get("Includes"), list):
        glob_hint = " ".join(str(x) for x in tool_args["Includes"])
    return pattern, list(norm_paths), glob_hint, str(tool_args.get("type") or "")


def extract_symbol_from_grep(pattern: str, search_paths: list[str], glob_hint: str = "", type_hint: str = "") -> str:
    if not pattern or type_hint.lower() in {"md", "markdown", "json", "toml", "yaml", "yml", "txt", "log"}:
        return ""
    glob_exts = set(re.findall(r"\.[a-z0-9]+", glob_hint.lower()))
    if glob_exts and glob_exts.issubset(NON_CODE_EXTENSIONS):
        return ""
    file_exts = [Path(p).suffix.lower() for p in search_paths if Path(p).suffix]
    if file_exts and all(ext in NON_CODE_EXTENSIONS for ext in file_exts):
        return ""
    cleaned = re.sub(r"^(?:\\b)+|(?:\\b)+$", "", pattern.strip()).strip()
    if m := (DECL_SYMBOL_RE.match(cleaned) or CALL_SYMBOL_RE.match(cleaned)):
        return m.group(1)
    if QUALIFIED_SYMBOL_RE.match(cleaned):
        return cleaned
    if IDENT_RE.match(cleaned) and ("_" in cleaned or (any(c.isupper() for c in cleaned) and any(c.islower() for c in cleaned))):
        return cleaned
    return ""


def extract_paths(tool_name: str, args: dict, cwd: str) -> list[str]:
    paths: list[str] = []
    for key in ("file_path", "filePath", "path", "Path", "AbsolutePath", "TargetFile", "filename"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    if tool_name.lower() in ("apply_patch", "patch"):
        patch_text = args.get("input") or args.get("patch") or args.get("patchText") or ""
        if isinstance(patch_text, str):
            for match in PATCH_FILE_RE.findall(patch_text):
                paths.append(match.strip())
    resolved: list[str] = []
    base = Path(cwd) if cwd else Path.cwd()
    for p in paths:
        path_obj = Path(p).expanduser()
        if not path_obj.is_absolute():
            path_obj = base / path_obj
        resolved.append(str(path_obj))
    return resolved


def normalize_event(harness: str, cli_event: str, payload: dict) -> dict:
    event = cli_event or payload.get("hook_event_name") or payload.get("hookEventName") or ""
    cwd = payload.get("cwd") or payload.get("directory") or ""
    if not cwd and isinstance(payload.get("workspacePaths"), list) and payload["workspacePaths"]:
        cwd = str(payload["workspacePaths"][0])
    session_id = str(
        payload.get("session_id")
        or payload.get("sessionID")
        or payload.get("conversationId")
        or payload.get("thread_id")
        or "default"
    )
    tool_name = ""
    tool_args: dict = {}
    tool_error = ""

    if harness == "antigravity":
        tc = payload.get("toolCall")
        if isinstance(tc, dict):
            tool_name = str(tc.get("name") or "")
            raw_args = tc.get("args")
            tool_args = raw_args if isinstance(raw_args, dict) else {}
        tool_error = str(payload.get("error") or "")
    elif harness == "opencode":
        tool_name = str(payload.get("tool") or payload.get("tool_name") or "")
        raw_args = payload.get("input") or payload.get("tool_input")
        tool_args = raw_args if isinstance(raw_args, dict) else {}
        if payload.get("status") == "error":
            tool_error = str(payload.get("error") or "error")
    else:
        # Claude Code & Codex share snake_case payloads.
        tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
        raw_args = payload.get("tool_input") or payload.get("toolInput")
        tool_args = raw_args if isinstance(raw_args, dict) else {}
        tool_resp = payload.get("tool_response")
        if isinstance(tool_resp, dict) and tool_resp.get("is_error"):
            tool_error = str(tool_resp.get("error") or "error")
        elif payload.get("error"):
            tool_error = str(payload.get("error"))
        elif event == "PostToolUseFailure":
            tool_error = "error"

    return {
        "harness": harness,
        "event": event,
        "session_id": session_id,
        "cwd": cwd,
        "tool_name": tool_name,
        "tool_args": tool_args,
        "tool_error": tool_error,
        "paths": extract_paths(tool_name, tool_args, cwd),
    }


def classify_tool(tool_name: str, tool_args: dict) -> str:
    low = tool_name.lower()
    if not low:
        return "none"
    if any(hint in low for hint in LSP_TOOL_HINTS):
        return "lsp"
    if low == "execute" and EXECUTE_LSP_RE.search(str(tool_args.get("code") or "")):
        return "lsp"
    if low in GREP_TOOLS:
        return "grep"
    if low in EDIT_TOOLS:
        return "edit"
    if low in READ_TOOLS:
        return "read"
    if low in DELEGATE_TOOLS or "delegate" in low or "subagent" in low:
        return "delegate"
    if low in SHELL_TOOLS:
        cmd = str(tool_args.get("command") or tool_args.get("CommandLine") or tool_args.get("cmd") or "")
        if SHELL_GRAPHIFY_RE.search(cmd):
            return "lsp"
        if SHELL_GREP_RE.search(cmd):
            return "grep"
        return "shell"
    return "other"


def session_state_file(harness: str, session_id: str) -> Path:
    digest = hashlib.sha256(f"{harness}:{session_id}".encode("utf-8")).hexdigest()[:16]
    return state_root() / "sessions" / f"{digest}.json"


@contextlib.contextmanager
def session_state_lock(harness: str, session_id: str):
    lock_path = session_state_file(harness, session_id).with_suffix(".lock")
    handle = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("a+", encoding="utf-8")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except OSError:
        if handle is not None:
            handle.close()
            handle = None
    try:
        yield
    finally:
        if handle is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            handle.close()


def load_session_state(harness: str, session_id: str) -> dict:
    path = session_state_file(harness, session_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"lsp_nudged": False, "queued": []}


def save_session_state(harness: str, session_id: str, state: dict) -> None:
    path = session_state_file(harness, session_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def append_metric(record: dict) -> None:
    if not env_flag("AGENT_METRICS_ENABLED", True):
        return
    path = events_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")
    except OSError:
        pass


def forward_iterm2(harness: str, norm: dict, payload: dict) -> None:
    if sys.platform != "darwin" or not env_flag("AGENT_HOOK_ITERM2", True):
        return
    it2 = Path.home() / ".config/iterm2/it2"
    if not (it2.is_file() and os.access(it2, os.X_OK)):
        return
    event = norm["event"]
    if harness == "antigravity":
        claude_event = ANTIGRAVITY_TO_CLAUDE_EVENT.get(event)
        if not claude_event:
            return
        forwarded = {
            "hook_event_name": claude_event,
            "session_id": norm["session_id"],
            "cwd": norm["cwd"],
        }
        if norm["tool_name"]:
            forwarded["tool_name"] = norm["tool_name"]
            forwarded["tool_input"] = norm["tool_args"]
        cmd = [str(it2), "handle-agent-hook", "--agent", "claude"]
        raw = json.dumps(forwarded)
    elif harness == "claude":
        cmd = [str(it2), "handle-agent-hook"]
        raw = json.dumps(payload)
    else:
        return
    try:
        subprocess.run(
            cmd,
            input=raw,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


EDIT_INTENT_RE = re.compile(r"write|edit|patch|replace|apply|rename", re.IGNORECASE)


def git_roots_under(cwd: str) -> list[Path]:
    """The repo containing cwd, or its direct child repos when cwd is a multi-repo
    workspace root (e.g. ~/Developer/pomodorough holds six repos, none at the top)."""
    base = Path(cwd)
    root = find_git_root(base)
    if root is not None:
        return [root]
    try:
        return sorted(p for p in base.iterdir() if p.is_dir() and (p / ".git").exists())[:12]
    except OSError:
        return []


def recently_modified_git_files(cwd: str, window_s: float = 6.0) -> list[str]:
    if not cwd:
        return []
    now = time.time()
    recent: list[str] = []
    for root in git_roots_under(cwd):
        proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            text=True,
            capture_output=True,
            timeout=2,
            check=False,
        )
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            if len(line) < 4:
                continue
            rel = line[3:].strip().split(" -> ")[-1]
            full = root / rel
            try:
                if full.is_file() and (now - full.stat().st_mtime) <= window_s:
                    recent.append(str(full))
            except OSError:
                continue
    return recent[:5]


def run_post_edit_check(edited_paths: list[str], cwd: str) -> tuple[bool | None, int, str]:
    if not env_flag("AGENT_LOOP_POST_EDIT", True):
        return None, 0, ""
    if not edited_paths:
        return None, 0, ""
    existing = [p for p in edited_paths if Path(p).is_file()]
    if not existing:
        return None, 0, ""
    target = Path(existing[0])
    script = find_post_edit_script(target)
    if script is None:
        return None, 0, ""
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [str(script), *existing],
            cwd=str(find_git_root(target) or (Path(cwd) if cwd else target.parent)),
            text=True,
            capture_output=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        elapsed = int((time.monotonic() - t0) * 1000)
        return False, elapsed, f"Post-edit check failed to run ({script.name}): {exc}"
    elapsed = int((time.monotonic() - t0) * 1000)
    if proc.returncode == 0:
        return True, elapsed, ""
    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if len(combined) > 1600:
        combined = combined[:1600] + "\n...[truncated]"
    prompt = (
        f"[post-edit check FAILED in {elapsed}ms for {target.name}]\n"
        f"{combined}\n"
        "Fix the reported issue now before moving on."
    )
    return False, elapsed, prompt


def load_step(harness: str, server: str, *tools: str) -> str:
    """Claude Code defers these tools, so the tip must name the call that loads them."""
    if harness != "claude":
        return ""
    names = ",".join(f"mcp__{server}__{tool}" if server else tool for tool in tools)
    return f" If not loaded yet, first call ToolSearch with query `select:{names}`."


def maybe_lsp_nudge(norm: dict, category: str, state: dict, symbol: str, search_paths: list[str], glob_hint: str, type_hint: str) -> str:
    if not env_flag("AGENT_LOOP_LSP_NUDGE", True) or category != "grep" or not symbol:
        return ""
    if state.get("lsp_nudged") or state.get("lsp_calls", 0) > 0 or state.get("lsp_errors", 0) > 0:
        return ""
    cwd_path = Path(norm["cwd"]) if norm["cwd"] else Path.cwd()
    has_graph = repo_has_graphify(cwd_path)
    tool_kind, servers = detect_harness_lsp(norm["harness"], detect_repo_languages(cwd_path, search_paths, glob_hint, type_hint))
    if not tool_kind and not has_graph:
        return ""
    state["lsp_nudged"] = True
    harness = norm["harness"]
    graph_note = " Repo also has graphify-out/ for structural queries." if has_graph else ""
    if tool_kind == "bsl_mcp":
        return f"1C BSL LSP active via bsl-ls ({', '.join(servers[:3])}). For symbol '{symbol}' definitions, references, or callers, prefer bsl-ls document_symbols / definition / find_references / call_hierarchy / analyze_file over repeated grep.{load_step(harness, 'bsl-ls', 'document_symbols', 'definition', 'find_references', 'call_hierarchy', 'analyze_file')}{graph_note}"
    if tool_kind == "claude_lsp":
        return f"LSP active ({', '.join(servers[:3])}). For symbol '{symbol}' definitions, references, or callers, prefer the LSP tool (workspaceSymbol, goToDefinition, findReferences, incomingCalls) over repeated grep.{load_step(harness, '', 'LSP')}{graph_note}"
    if tool_kind == "cclsp":
        return f"LSP active via cclsp ({', '.join(servers[:3])}). For symbol '{symbol}' definitions, references, or callers, prefer cclsp find_workspace_symbols / find_definition / find_references / get_incoming_calls over repeated grep.{load_step(harness, 'cclsp', 'find_workspace_symbols', 'find_definition', 'find_references', 'get_incoming_calls')}{graph_note}"
    return f"Loop tip: this repo has graphify-out/. For symbol '{symbol}' structure and callers, prefer `graphify` queries over repeated grep."


def format_response(harness: str, event: str, decision: str, reason: str, context_msgs: list[str]) -> dict:
    joined = "\n\n".join(m for m in context_msgs if m)
    if harness == "antigravity":
        if event == "PreToolUse":
            if decision == "deny":
                return {"decision": "deny", "reason": reason}
            return {"decision": "allow"}
        if event == "PreInvocation":
            if joined:
                return {"injectSteps": [{"systemMessage": {"systemMessage": joined}}]}
            return {}
        if event == "Stop":
            return {"decision": "allow"}
        return {}

    if harness == "opencode":
        resp: dict = {"decision": decision}
        if reason:
            resp["reason"] = reason
        if joined:
            resp["additionalContext"] = joined
        return resp

    # Claude Code and Codex share hookSpecificOutput schema.
    if event == "PreToolUse":
        if decision == "deny":
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        if joined:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "additionalContext": joined,
                }
            }
        return {}

    if event == "PostToolUse" and joined:
        return {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": joined,
            }
        }
    return {}


def process(harness: str, cli_event: str, mode: str, payload: dict) -> dict:
    norm = normalize_event(harness, cli_event, payload)
    event = norm["event"]
    category = classify_tool(norm["tool_name"], norm["tool_args"])
    decision = "allow"
    reason = ""
    context_msgs: list[str] = []
    nudge_fired = False
    grep_symbol = ""
    grep_paths: list[str] = []
    grep_glob = ""
    grep_type = ""
    post_edit_ok: bool | None = None
    post_edit_ms = 0

    if category == "grep" and event == "PreToolUse":
        pattern, grep_paths, grep_glob, grep_type = extract_grep_details(
            norm["tool_name"], norm["tool_args"], norm["paths"]
        )
        grep_symbol = extract_symbol_from_grep(pattern, grep_paths, grep_glob, grep_type)

    if mode in ("iterm2", "all"):
        forward_iterm2(harness, norm, payload)

    if mode in ("secret-guard", "all") and event == "PreToolUse" and category == "read":
        for p in norm["paths"]:
            if is_denied_secret_path(p):
                decision = "deny"
                reason = f"Reading '{p}' is blocked by global secret-file policy."
                break

    loop_enabled = mode in ("loop", "all") and not env_flag("AGENT_LOOP_DISABLE", False)
    if loop_enabled and decision == "allow":
        with session_state_lock(harness, norm["session_id"]):
            state = load_session_state(harness, norm["session_id"])
            dirty_state = False

            if event == "PreToolUse":
                if category == "lsp":
                    state["lsp_calls"] = int(state.get("lsp_calls", 0)) + 1
                    dirty_state = True
                nudge = maybe_lsp_nudge(norm, category, state, grep_symbol, grep_paths, grep_glob, grep_type)
                if nudge:
                    nudge_fired = True
                    dirty_state = True
                    if harness == "antigravity":
                        state.setdefault("queued", []).append(nudge)
                    else:
                        context_msgs.append(nudge)

            elif event in ("PostToolUse", "PostToolUseFailure") and category == "lsp" and norm["tool_error"]:
                state["lsp_errors"] = int(state.get("lsp_errors", 0)) + 1
                dirty_state = True

            elif event == "PostToolUse" and not norm["tool_error"] and (
                category == "edit" or (
                    harness == "opencode" and norm["tool_name"].lower() == "execute"
                    and EDIT_INTENT_RE.search(json.dumps(norm["tool_args"]))
                )
            ):
                targets = norm["paths"] if category == "edit" else recently_modified_git_files(norm["cwd"])
                post_edit_ok, post_edit_ms, lint_msg = run_post_edit_check(targets, norm["cwd"])
                if lint_msg:
                    if harness == "antigravity":
                        state.setdefault("queued", []).append(lint_msg)
                        dirty_state = True
                    else:
                        context_msgs.append(lint_msg)

            elif event == "PreInvocation" and harness == "antigravity":
                queued = state.get("queued") or []
                if queued:
                    context_msgs.extend(str(m) for m in queued)
                    state["queued"] = []
                    dirty_state = True

            if dirty_state:
                save_session_state(harness, norm["session_id"], state)

    if mode in ("loop", "all") and event in ("PreToolUse", "PostToolUse", "PostToolUseFailure", "SessionStart", "Stop"):
        cwd_path = Path(norm["cwd"]) if norm["cwd"] else None
        git_root = find_git_root(cwd_path) if cwd_path and cwd_path.exists() else None
        record = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "harness": harness,
            "session": norm["session_id"][:32],
            "repo": (find_git_common_root(git_root) or git_root).name if git_root else (cwd_path.name if cwd_path else ""),
            "event": event,
            "tool": norm["tool_name"],
            "cat": category,
            "decision": decision,
        }
        if category == "grep" and event == "PreToolUse":
            record["grep_kind"] = "symbol" if grep_symbol else "text"
        if category == "lsp" and event in ("PostToolUse", "PostToolUseFailure") and norm["tool_error"]:
            record["lsp_error"] = True
        if nudge_fired:
            record["nudge"] = "lsp"
        if post_edit_ok is not None:
            record["post_edit_ok"] = post_edit_ok
            record["post_edit_ms"] = post_edit_ms
            if norm["paths"]:
                record["file"] = os.path.basename(norm["paths"][0])
        exp = os.environ.get("AGENT_EXPERIMENT_TAG")
        if exp:
            record["exp"] = exp
        append_metric(record)

    return format_response(harness, event, decision, reason, context_msgs)


def main() -> int:
    args = sys.argv[1:]
    harness = args[0] if len(args) >= 1 else "claude"
    cli_event = args[1] if len(args) >= 2 and not args[1].startswith("--") else ""
    mode = "all"
    for i, arg in enumerate(args):
        if arg == "--mode" and i + 1 < len(args):
            mode = args[i + 1]
    payload = read_payload()
    response = process(harness, cli_event, mode, payload)
    json.dump(response, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
