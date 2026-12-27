#!/usr/bin/env python3
"""Unified cross-harness hook engine for Claude Code, Antigravity, Codex, and OpenCode.

Handles:
  - Secret-file read guard
  - Multi-repo workspace hint at session start
  - Foreground sleep / unbounded sleep-loop wait guard
  - Fleet SSH heredoc (fish) hint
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
    "id_ed25519*",
    "id_rsa*",
    "id_ecdsa*",
    "id_dsa*",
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

POST_EDIT_SKIP_EXTENSIONS = {
    ".md", ".markdown", ".txt", ".log", ".csv", ".lock",
    ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".ico",
}

MULTI_REPO_PR_TOOLS = {
    "pull_request_create", "pull_request_read", "pull_request_list",
    "pull_request_comments", "pull_request_comment", "pull_request_update",
    "pull_request_merge", "pull_request_respond", "pull_request_review",
    "watch_pull_request", "unwatch_pull_request",
    "link_pull_request", "link_pull_requests",
    "unlink_pull_request", "unlink_pull_requests",
    "ci_logs", "ci_rerun",
}
MULTI_REPO_PR_NON_CREATE = MULTI_REPO_PR_TOOLS - {"pull_request_create"}
EXECUTE_PR_CREATE_RE = re.compile(
    r"""(?:\.\s*|\[\s*["'])pull_request_create(?:["']\s*\])?\s*\("""
    r"""|name["']?\s*:\s*["']pull_request_create["']"""
    r"""|(?<!function\s)\bpull_request_create\s*\("""
)
EXECUTE_PR_CREATE_ALIAS_RE = re.compile(r"""\bpull_request_create\s*:\s*([A-Za-z_$]\w*)""")
EXECUTE_PR_CALL_HEAD_RE = re.compile(
    r"""(?:\.\s*|\[\s*["']|(?<!function\s)\b)("""
    + "|".join(sorted(MULTI_REPO_PR_NON_CREATE))
    + r""")(?:["']\s*\])?\s*\("""
)
EXECUTE_PR_CONTEXT_KEY_RE = re.compile(r"""(?:\.\.\.|["']?\b(?:url|urls|repository|host)\b["']?\s*(?::|,|\}|$))""")
EXECUTE_BG_WAIT_HEAD_RE = re.compile(r"""\bt3_background_wait\s*\(""")
EXECUTE_TASK_IDS_RE = re.compile(r"""taskIds["']?\s*:\s*\[([^\]]*)\]""")
TASK_ID_LITERAL_RE = re.compile(r"""["']([A-Za-z0-9_-]{6,})["']""")
EXECUTE_OTHER_TASK_OP_RE = re.compile(r"""\b(?:task_cancel|task_status)\s*\(""")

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
HEREDOC_OP_RE = re.compile(r"(?<!<)<<(-?)\s*(?:'([^']+)'|\"([^\"]+)\"|\\?([A-Za-z_][A-Za-z0-9_.-]*))")
SLEEP_BLOCK_MIN_SECONDS = 15.0
SLEEP_UNIT_MULT = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
LEADING_SLEEP_RE = re.compile(
    r"^(?:(?:export\s+)?[A-Za-z_]\w*=(?:'[^']*'|\"[^\"]*\"|[^\s;&|]+)\s*(?:;|&&|\n)?\s*"
    r"|cd\s+(?:'[^']*'|\"[^\"]*\"|[^\s;&|]+)\s*(?:;|&&|\n)\s*)*"
    r"sleep\s+(\d+(?:\.\d+)?)([smhd]?)\b\s*(?:;|&&|\n)\s*[^#\s]",
)
SLEEP_LOOP_RE = re.compile(
    r"(?:^|[;&|\n])\s*(?:while|until)\b[\s\S]*?\bdo\b[\s\S]*?\b(?:sleep|time\.sleep)\b[\s\S]*?\bdone\b"
)
LOOP_BOUND_RE = re.compile(
    r"\b(?:g?timeout\s+(?:-|\d)|SECONDS\b|date\s+\+%s|deadline|max_wait|max_tries|max_attempts|max_iter|timeout_s)\b"
    r"|\$\(\(\s*[A-Za-z_]\w*\s*[+-]\s*1\s*\)\)"
    r"|\(\(\s*[A-Za-z_]\w*\s*(?:\+\+|--|\+=\s*\d|-=\s*\d)\s*\)\)"
    r"|\bexpr\s+\$?[A-Za-z_]\w*\s*[+-]\s*1\b",
    re.IGNORECASE,
)
DEFAULT_FLEET_SSH_HOSTS = {
    "hetzner", "hetznerw",
    "hostingby",
    "oracle",
    "steamdeckt", "steamdecklocal", "steamdeckw",
    "proxmoxt", "proxmoxlocal", "proxmoxw",
    "beyond", "beyondt", "beyondlocal", "beyondw", "beyondw1",
    "workt", "workw", "17t",
    "fuckingm1", "fuckingm1t", "fuckingm1w",
    "oyanlocal",
}
FLEET_HOST_SUFFIX_RE = re.compile(r"(?:local|w\d*|[tw])$")
SSH_HOST_LINE_RE = re.compile(r"(?i)^\s*Host\s+(.+)$")
SSH_VALUE_FLAGS = set("bcDEeFIiJLlmOopQRSWwBP")
POSIX_SHELL_RE = re.compile(r"^(?:(?:env\s+)?(?:[A-Za-z_]\w*=\S+\s+)*)?(?:/\S*/)?(?:ba|z|da|k)?sh\b")
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_]\w*=")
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
    if fnmatch.fnmatchcase(basename, "*.env.example") or basename.endswith(".pub"):
        return False
    return any(fnmatch.fnmatchcase(basename, pattern) for pattern in DENY_BASENAME_PATTERNS)


SHELL_SECRET_READ_CMDS = {
    "cat", "head", "tail", "awk", "sed", "grep", "rg", "egrep", "fgrep",
    "less", "more", "cut", "strings", "bat", "nl", "od", "xxd", "hexdump",
    "base64", "cp", "mv", "python", "python3", "perl", "ruby", "node", "source", ".",
}
ZSH_UNQUOTED_GLOB_FLAG_RE = re.compile(r"(?:^|\s)--(?:include|exclude|glob|iglob)=[^\s'\"`]*\*")
SCALAR_CMD_ASSIGN_RE = re.compile(r"""(?:^|[;\n&|]\s*)([A-Za-z_][A-Za-z0-9_]*)=(["'])([^"'\n]*\s+[^"'\n]*)\2""")
BSD_CAT_BAD_RE = re.compile(r"(?:^|[;&|\n]\s*)cat\s+(?:-[a-zA-Z]*A\b|--version\b)")
BSD_SED_VER_RE = re.compile(r"(?:^|[;&|\n]\s*)sed\s+--version\b")
BSD_SED_INPLACE_RE = re.compile(r"""(?:^|[;&|\n]\s*)sed\b[^\n;|&]*\s-i(?:\s+(?:-[a-zA-Z]|['"]?s[/|#@]))""")
GH_DASH_C_RE = re.compile(r"(?:^|[;&|\n]\s*)gh\b[^\n;|&]*\s-C(?:\s|$)")
FISH_POSIX_SYNTAX_RE = re.compile(r"(?:^|[;&|\n]\s*)[A-Za-z_][A-Za-z0-9_]*=\S|\bfor\s+\w+\s+in\b[^;]*;\s*do\b|&&|\|\||\$\(")


def shell_secret_read_target(cmd: str) -> str:
    if not cmd:
        return ""
    body = strip_heredoc_bodies(cmd)
    parts = [body, *re.findall(r"\$\(([^()]+)\)", body)]
    for part in parts:
        for seg, _sep in split_shell_segments(part):
            try:
                tokens = shlex.split(seg)
            except ValueError:
                tokens = seg.split()
            idx = 0
            while idx < len(tokens) and ENV_ASSIGN_RE.match(tokens[idx]):
                idx += 1
            if idx >= len(tokens):
                continue
            prog = os.path.basename(tokens[idx]).lower()
            if prog in ("ssh", "scp", "sftp", "rsync", "ssh-keygen", "ls", "stat", "chmod", "test", "["):
                continue
            if prog in SHELL_SECRET_READ_CMDS:
                for tok in tokens[idx + 1:]:
                    cleaned = tok.lstrip("<").strip("'\"`,;()[]{}")
                    if not cleaned or cleaned.startswith("-"):
                        continue
                    if is_denied_secret_path(cleaned):
                        return cleaned
                    for quoted in re.findall(r"""['"]([^'"]+)['"]""", tok):
                        if is_denied_secret_path(quoted):
                            return quoted
    return ""


def check_shell_fleet_guards(cmd: str, cwd: str) -> tuple[str, str]:
    """Return (kind, reason) for preventable shell/fleet hazards, or ('', '')."""
    if not cmd or not env_flag("AGENT_LOOP_SHELL_GUARDS", True):
        return "", ""
    shell_text = strip_heredoc_bodies(cmd)
    if ZSH_UNQUOTED_GLOB_FLAG_RE.search(shell_text):
        return "zsh_glob", "Quote glob flags in zsh (e.g. --include='*.ext') to prevent 'no matches found' aborts."
    for m in SCALAR_CMD_ASSIGN_RE.finditer(shell_text):
        var = m.group(1)
        if re.search(rf"(?:^|[;&|\n]\s*)\${re.escape(var)}\b", shell_text[m.end():]):
            return (
                "zsh_scalar_cmd",
                f"Zsh does not word-split scalar ${var} in command position. "
                f"Use a zsh array ({var}=(...); \"${{{var}[@]}}\") or a shell function instead.",
            )
    if sys.platform == "darwin":
        if BSD_CAT_BAD_RE.search(shell_text):
            return "bsd_flags", "macOS uses BSD cat (no -A or --version). Use 'cat -vet' (or python3) instead."
        if BSD_SED_VER_RE.search(shell_text):
            return "bsd_flags", "macOS uses BSD sed (no --version). Use BSD flags directly: sed -i '' 's/.../' file."
        if BSD_SED_INPLACE_RE.search(shell_text):
            return "bsd_flags", "macOS uses BSD sed. Pass an empty backup suffix: sed -i '' 's/.../' file."
    if GH_DASH_C_RE.search(shell_text):
        return "multi_repo_gh", "'gh' does not accept -C. Target a subrepo via '(cd <dir> && gh ...)' or 'gh -R owner/repo'."
    # Remote fleet fish POSIX syntax guard (defers heredoc cases to maybe_ssh_heredoc_hint).
    if "<<" not in shell_text:
        fleet_hosts = load_fleet_ssh_hosts()
        for seg, _sep in split_shell_segments(shell_text):
            host, remote_args = _parse_ssh_segment(seg)
            if not host or host not in fleet_hosts or not remote_args:
                continue
            remote_cmd = " ".join(remote_args).strip()
            if remote_cmd and not POSIX_SHELL_RE.match(remote_cmd) and FISH_POSIX_SYNTAX_RE.search(remote_cmd):
                return (
                    "ssh_fish_posix",
                    f"Remote fleet host '{host}' uses fish as login shell. "
                    "Pipe POSIX bash syntax into 'bash -s' (e.g. ssh ... <host> 'bash -s' <<'EOF') instead of running it directly.",
                )
    if cwd:
        cwd_path = Path(cwd)
        if cwd_path.is_dir() and find_git_root(cwd_path) is None:
            repos = child_git_repos(cwd)
            if len(repos) >= 2 and not re.search(r"(?:^|[;&|\n(]\s*)cd\s+", shell_text):
                for seg, _sep in split_shell_segments(shell_text):
                    seg_clean = seg.lstrip("( \t")
                    if re.match(r"^git\s+(?!-C\b)(?!init\b)(?!clone\b)", seg_clean) or re.match(
                        r"^gh\s+(?:pr|issue|run|release)\b(?!.*(?:-R\b|--repo\b))", seg_clean
                    ):
                        names = ", ".join(p.name for p in repos[:6])
                        return (
                            "multi_repo_root",
                            f"Current directory is a multi-repo parent ({names}), not a git repository. "
                            "Target a subrepo via 'git -C <dir>', '(cd <dir> && gh ...)', or 'gh -R owner/repo'.",
                        )
    return "", ""


def extract_mcp_call(tool_name: str, tool_args: dict) -> tuple[str, dict]:
    """Unwrap direct or wrapped MCP tool calls into (short_tool_name, args_dict)."""
    low = (tool_name or "").lower()
    if low in ("tool_call", "mcp_t3-code_tool_call", "mcp__t3-code__tool_call"):
        inner = tool_args.get("arguments")
        return str(tool_args.get("name") or "").lower(), (inner if isinstance(inner, dict) else {})
    if low == "call_mcp_tool":
        inner = tool_args.get("Arguments")
        return str(tool_args.get("ToolName") or "").lower(), (inner if isinstance(inner, dict) else {})
    if low.startswith("mcp__") and "__" in low[5:]:
        return low.split("__", 2)[-1], tool_args
    if low.startswith("mcp_t3-code_"):
        return low[len("mcp_t3-code_"):], tool_args
    return low, tool_args


def strip_js_strings_and_comments(code: str, keep_exact: frozenset[str] = frozenset()) -> str:
    """Replace JS comments and string/template text with spaces, preserving keep_exact literals and ${...} expressions."""
    out: list[str] = []
    i, n = 0, len(code)
    template_brace_depths: list[int] = []
    while i < n:
        ch = code[i]
        if ch == "/" and i + 1 < n and code[i + 1] == "/":
            out.append("  ")
            i += 2
            while i < n and code[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == "/" and i + 1 < n and code[i + 1] == "*":
            out.append("  ")
            i += 2
            while i < n and not (code[i] == "*" and i + 1 < n and code[i + 1] == "/"):
                out.append("\n" if code[i] == "\n" else " ")
                i += 1
            if i < n:
                out.append("  ")
                i += 2
        elif ch in ("'", '"'):
            quote = ch
            start = i
            i += 1
            while i < n:
                if code[i] == "\\" and i + 1 < n:
                    i += 2
                elif code[i] == quote:
                    i += 1
                    break
                else:
                    i += 1
            lit = code[start:i]
            inner = lit[1:-1] if len(lit) >= 2 and lit[-1] == quote else ""
            if inner in keep_exact:
                out.append(lit)
            else:
                out.append("".join("\n" if c == "\n" else " " for c in lit))
        elif ch == "`":
            out.append(" ")
            i += 1
            while i < n:
                if code[i] == "\\" and i + 1 < n:
                    out.append("  ")
                    i += 2
                elif code[i] == "$" and i + 1 < n and code[i + 1] == "{":
                    out.append("  ")
                    i += 2
                    template_brace_depths.append(0)
                    break
                elif code[i] == "`":
                    out.append(" ")
                    i += 1
                    break
                else:
                    out.append("\n" if code[i] == "\n" else " ")
                    i += 1
        elif template_brace_depths and ch == "{":
            template_brace_depths[-1] += 1
            out.append(ch)
            i += 1
        elif template_brace_depths and ch == "}":
            if template_brace_depths[-1] > 0:
                template_brace_depths[-1] -= 1
                out.append(ch)
                i += 1
            else:
                template_brace_depths.pop()
                out.append(" ")
                i += 1
                while i < n:
                    if code[i] == "\\" and i + 1 < n:
                        out.append("  ")
                        i += 2
                    elif code[i] == "$" and i + 1 < n and code[i + 1] == "{":
                        out.append("  ")
                        i += 2
                        template_brace_depths.append(0)
                        break
                    elif code[i] == "`":
                        out.append(" ")
                        i += 1
                        break
                    else:
                        out.append("\n" if code[i] == "\n" else " ")
                        i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def extract_balanced(text: str, open_idx: int, open_ch: str, close_ch: str) -> tuple[str, int] | None:
    """Return (inner_text, end_idx_exclusive) for balanced delimiters starting at open_idx."""
    if open_idx >= len(text) or text[open_idx] != open_ch:
        return None
    depth = 0
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : idx], idx + 1
    return None


def execute_calls_pr_create(stripped_code: str) -> bool:
    if EXECUTE_PR_CREATE_RE.search(stripped_code):
        return True
    for m in EXECUTE_PR_CREATE_ALIAS_RE.finditer(stripped_code):
        if re.search(rf"\b{re.escape(m.group(1))}\s*\(", stripped_code):
            return True
    return False


def check_multi_repo_mcp_guard(tool_name: str, tool_args: dict, cwd: str) -> tuple[str, str]:
    """Block multi-repo MCP PR calls that will fail because cwd has no top-level git repo."""
    if not cwd or not env_flag("AGENT_LOOP_SHELL_GUARDS", True):
        return "", ""
    cwd_path = Path(cwd)
    if not cwd_path.is_dir() or find_git_root(cwd_path) is not None:
        return "", ""
    repos = child_git_repos(cwd)
    if len(repos) < 2:
        return "", ""
    names = ", ".join(p.name for p in repos[:6])
    pr_create_msg = (
        f"Current directory is a multi-repo parent ({names}), not a git repository. "
        "`pull_request_create` cannot select a child repo here; run `(cd <dir> && gh pr create ...)` "
        "or `gh pr create -R owner/repo ...`, then call `link_pull_request` with the full PR URL."
    )
    if (tool_name or "").lower() == "execute":
        code = str(tool_args.get("code") or "")
        stripped = strip_js_strings_and_comments(code, frozenset(MULTI_REPO_PR_TOOLS))
        if execute_calls_pr_create(stripped):
            return "multi_repo_pr_create", pr_create_msg
        for m in EXECUTE_PR_CALL_HEAD_RE.finditer(stripped):
            fn_name = m.group(1)
            paren_span = extract_balanced(stripped, m.end() - 1, "(", ")")
            if paren_span is None:
                continue
            arg_text = paren_span[0].strip()
            if not arg_text:
                obj_body = ""
            elif arg_text.startswith("{"):
                obj_span = extract_balanced(arg_text, 0, "{", "}")
                if obj_span is None or arg_text[obj_span[1]:].strip():
                    continue
                obj_body = obj_span[0]
            else:
                continue
            if not EXECUTE_PR_CONTEXT_KEY_RE.search(obj_body):
                return (
                    "multi_repo_pr_args",
                    f"Current directory is a multi-repo parent ({names}) with no top-level remote. "
                    f"Pass full `url` (or `host` and `repository`) to `{fn_name}`.",
                )
        return "", ""
    mcp_name, mcp_args = extract_mcp_call(tool_name, tool_args)
    if mcp_name == "pull_request_create":
        return "multi_repo_pr_create", pr_create_msg
    if mcp_name in MULTI_REPO_PR_TOOLS:
        if not any(mcp_args.get(k) for k in ("url", "urls", "repository", "host")):
            return (
                "multi_repo_pr_args",
                f"Current directory is a multi-repo parent ({names}) with no top-level remote. "
                f"Pass full `url` (or `host` and `repository`) to `{mcp_name}`.",
            )
    return "", ""


def extract_bg_wait_calls(tool_name: str, tool_args: dict) -> list[list[str]]:
    """Return one task-ID list per t3_background_wait invocation in this tool call."""
    calls: list[list[str]] = []
    if (tool_name or "").lower() == "execute":
        code = str(tool_args.get("code") or "")
        stripped = strip_js_strings_and_comments(code)
        for match in EXECUTE_BG_WAIT_HEAD_RE.finditer(stripped):
            paren_span = extract_balanced(stripped, match.end() - 1, "(", ")")
            if paren_span is None:
                continue
            raw_arg = code[match.end() : paren_span[1] - 1].strip()
            if not raw_arg.startswith("{"):
                calls.append([])
                continue
            stripped_arg = paren_span[0].strip()
            obj_span = extract_balanced(stripped_arg, 0, "{", "}")
            if obj_span is None:
                calls.append([])
                continue
            raw_obj_start = code.find("{", match.end())
            raw_obj = code[raw_obj_start + 1 : raw_obj_start + obj_span[1] - 1]
            ids: list[str] = []
            inline = list(EXECUTE_TASK_IDS_RE.finditer(raw_obj))
            if inline:
                for ids_match in inline:
                    ids.extend(TASK_ID_LITERAL_RE.findall(ids_match.group(1)))
            else:
                var_name = ""
                if var_match := re.search(r"""taskIds["']?\s*:\s*([A-Za-z_$]\w*)(?=\s*(?:,|\}|$))""", stripped_arg):
                    var_name = var_match.group(1)
                elif re.search(r"""(?<!\.)\btaskIds(?=\s*(?:,|\}|$))""", stripped_arg):
                    var_name = "taskIds"
                if var_name and "..." not in stripped_arg:
                    prefix_stripped = stripped[:match.start()]
                    # Resolve only a single top-level declaration with no other mentions in prefix or call args.
                    mentions = list(re.finditer(rf"\b{re.escape(var_name)}\b", prefix_stripped))
                    arg_mentions = list(re.finditer(rf"\b{re.escape(var_name)}\b", stripped_arg))
                    expected_arg_mentions = 2 if (var_name == "taskIds" and re.search(r"\btaskIds\s*:\s*taskIds\b", stripped_arg)) else 1
                    assigns = list(re.finditer(rf"\b{re.escape(var_name)}\s*=(?!=)", prefix_stripped))
                    call_top_level = prefix_stripped.count("{") == prefix_stripped.count("}")
                    if len(mentions) == 1 and len(arg_mentions) == expected_arg_mentions and len(assigns) == 1 and call_top_level:
                        before_decl = prefix_stripped[:assigns[0].start()]
                        if before_decl.count("{") == before_decl.count("}"):
                            after_eq = code[assigns[0].end():match.start()].lstrip()
                            if after_eq.startswith("["):
                                arr_span = extract_balanced(
                                    strip_js_strings_and_comments(after_eq), 0, "[", "]"
                                )
                                if arr_span is not None:
                                    arr_inner = after_eq[1 : arr_span[1] - 1]
                                    if re.fullmatch(
                                        r"""\s*["'][A-Za-z0-9_-]{6,}["'](?:\s*,\s*["'][A-Za-z0-9_-]{6,}["'])*\s*,?\s*""",
                                        arr_inner,
                                    ):
                                        ids.extend(TASK_ID_LITERAL_RE.findall(arr_inner))
            calls.append(list(dict.fromkeys(ids)))
    else:
        mcp_name, mcp_args = extract_mcp_call(tool_name, tool_args)
        if mcp_name == "t3_background_wait":
            ids = []
            raw_ids = mcp_args.get("taskIds")
            if isinstance(raw_ids, list):
                ids.extend(str(x) for x in raw_ids if isinstance(x, str) and x)
            elif isinstance(mcp_args.get("taskId"), str) and mcp_args["taskId"]:
                ids.append(mcp_args["taskId"])
            calls.append(list(dict.fromkeys(ids)))
    return calls


def extract_bg_wait_task_ids(tool_name: str, tool_args: dict) -> list[str]:
    """Extract all task IDs passed to t3_background_wait directly, via tool_call, or inside execute."""
    return list(dict.fromkeys(tid for call_ids in extract_bg_wait_calls(tool_name, tool_args) for tid in call_ids))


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

    raw_tnf = payload.get("taskNotFound")
    if isinstance(raw_tnf, str) and raw_tnf in ("all", "partial"):
        task_not_found = raw_tnf
    elif raw_tnf:
        task_not_found = "all"
    elif "task_not_found" in tool_error.lower():
        task_not_found = "all"
    else:
        task_not_found = ""
    if not task_not_found and harness in ("claude", "codex"):
        resp_text = json.dumps(payload.get("tool_response") or "", ensure_ascii=False)
        if "task_not_found" in resp_text.lower():
            task_not_found = "all"

    return {
        "harness": harness,
        "event": event,
        "session_id": session_id,
        "cwd": cwd,
        "tool_name": tool_name,
        "tool_args": tool_args,
        "tool_error": tool_error,
        "task_not_found": task_not_found,
        "paths": extract_paths(tool_name, tool_args, cwd),
    }


def classify_tool(tool_name: str, tool_args: dict) -> str:
    low = tool_name.lower()
    if not low:
        return "none"
    if any(hint in low for hint in LSP_TOOL_HINTS):
        return "lsp"
    if low == "call_mcp_tool":
        mcp_id = f"{tool_args.get('ServerName') or ''} {tool_args.get('ToolName') or ''}".lower()
        if "cclsp" in mcp_id or "bsl-ls" in mcp_id or "bsl_ls" in mcp_id or any(hint in mcp_id for hint in LSP_TOOL_HINTS):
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


def child_git_repos(cwd: str) -> list[Path]:
    """Direct non-hidden child git repos when cwd is a multi-repo workspace root."""
    if not cwd:
        return []
    base = Path(cwd)
    if not base.is_dir() or find_git_root(base) is not None:
        return []
    try:
        return sorted(
            p for p in base.iterdir()
            if p.is_dir() and not p.name.startswith(".") and (p / ".git").exists()
        )[:12]
    except OSError:
        return []


def git_roots_under(cwd: str) -> list[Path]:
    """The repo containing cwd, or its direct child repos when cwd is a multi-repo
    workspace root (e.g. ~/Developer/pomodorough holds six repos, none at the top)."""
    base = Path(cwd)
    root = find_git_root(base)
    if root is not None:
        return [root]
    return child_git_repos(cwd)


def extract_shell_command(tool_args: dict) -> str:
    return str(tool_args.get("command") or tool_args.get("CommandLine") or tool_args.get("cmd") or "")


def is_background_shell(tool_args: dict) -> bool:
    if tool_args.get("run_in_background") or tool_args.get("IsDaemon"):
        return True
    wait_ms = tool_args.get("WaitMsBeforeAsync")
    return isinstance(wait_ms, (int, float)) and 0 < wait_ms <= 2000


def _unquoted_heredoc_openers(line: str, in_single: bool, in_double: bool) -> tuple[list[tuple[str, bool]], bool, bool]:
    openers: list[tuple[str, bool]] = []
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if in_single:
            in_single = ch != "'"
            i += 1
        elif in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
            else:
                in_double = ch != '"'
                i += 1
        elif ch == "\\" and i + 1 < n:
            i += 2
        elif ch in "'\"":
            in_single, in_double = ch == "'", ch == '"'
            i += 1
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            break
        elif ch == "<" and i + 1 < n and line[i + 1] == "<":
            if (i > 0 and line[i - 1] == "<") or (i + 2 < n and line[i + 2] == "<"):
                i += 1
                continue
            if m := HEREDOC_OP_RE.match(line, i):
                if delim := (m.group(2) or m.group(3) or m.group(4) or ""):
                    openers.append((delim, bool(m.group(1))))
                i = m.end()
            else:
                i += 2
        else:
            i += 1
    return openers, in_single, in_double


def strip_heredoc_bodies(cmd: str) -> str:
    """Drop lines inside unquoted shell heredoc bodies so embedded scripts are not scanned."""
    kept: list[str] = []
    pending: list[tuple[str, bool]] = []
    in_single = in_double = False
    for raw_line in cmd.splitlines():
        if pending:
            delim, strip_tabs = pending[0]
            if (raw_line.lstrip("\t") if strip_tabs else raw_line) == delim:
                pending.pop(0)
            continue
        kept.append(raw_line)
        openers, in_single, in_double = _unquoted_heredoc_openers(raw_line, in_single, in_double)
        pending.extend(openers)
    return "\n".join(kept)


def split_shell_segments(text: str) -> list[tuple[str, str]]:
    """Split shell text into (segment, separator_before) pairs outside quotes."""
    segments: list[tuple[str, str]] = []
    buf: list[str] = []
    sep_before, in_single, in_double = "", False, False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if not in_single and ch == "\\" and i + 1 < n:
            buf.append(text[i : i + 2])
            i += 2
            continue
        if in_single or in_double:
            buf.append(ch)
            if (in_single and ch == "'") or (in_double and ch == '"'):
                in_single = in_double = False
            i += 1
        elif ch in "'\"":
            in_single, in_double = ch == "'", ch == '"'
            buf.append(ch)
            i += 1
        elif ch in ";\n|" or (ch == "&" and i + 1 < n and text[i + 1] == "&"):
            sep = text[i : i + 2] if (ch in "&|" and i + 1 < n and text[i + 1] == ch) else ch
            if seg := "".join(buf).strip():
                segments.append((seg, sep_before))
            buf, sep_before = [], sep
            i += len(sep)
        else:
            buf.append(ch)
            i += 1
    if tail := "".join(buf).strip():
        segments.append((tail, sep_before))
    return segments


def maybe_multi_repo_hint(norm: dict, state: dict) -> str:
    if not env_flag("AGENT_LOOP_MULTI_REPO_HINT", True) or state.get("multi_repo_hinted"):
        return ""
    repos = child_git_repos(norm["cwd"])
    if len(repos) < 2:
        return ""
    state["multi_repo_hinted"] = True
    names = ", ".join(p.name for p in repos)
    return (
        f"Multi-repo workspace (not a git repo itself): {names}. "
        "For PR tools (pull_request_read, link_pull_request, watch_pull_request), pass full `url` "
        "or both `host` and `repository` (`owner/repo`). "
        "`pull_request_create` cannot pick a child repo here; run `gh pr create` inside the child repo "
        "(or with `-R owner/repo`) and then `link_pull_request`."
    )


def check_wait_guard(tool_name: str, tool_args: dict) -> tuple[str, str, str]:
    """Return (decision, kind, message) for blocking foreground sleep or unbounded sleep loops."""
    if not env_flag("AGENT_LOOP_WAIT_GUARD", True) or tool_name.lower() not in SHELL_TOOLS:
        return "allow", "", ""
    if is_background_shell(tool_args):
        return "allow", "", ""
    cmd = extract_shell_command(tool_args)
    if not cmd or "sleep" not in cmd:
        return "allow", "", ""
    shell_text = strip_heredoc_bodies(cmd).strip()
    if not shell_text:
        return "allow", "", ""
    if m := LEADING_SLEEP_RE.match(shell_text):
        seconds = float(m.group(1)) * SLEEP_UNIT_MULT[m.group(2)]
        if seconds >= SLEEP_BLOCK_MIN_SECONDS:
            raw_dur = f"{m.group(1)}{m.group(2)}"
            return (
                "deny",
                "wait_sleep",
                f"Blocked: foreground `sleep {raw_dur}` before another command stalls the turn "
                "(and Claude Code blocks it). Run the wait in the background "
                "(`run_in_background` / `Monitor` / async task) or wait on a real condition/event.",
            )
    if SLEEP_LOOP_RE.search(shell_text) and not LOOP_BOUND_RE.search(shell_text) and not re.search(r"\bdone\s*&(?!&)", shell_text):
        return (
            "allow",
            "wait_loop",
            "Wait guard: unbounded foreground sleep loop detected. Add a time limit "
            "(e.g. `SECONDS` deadline or `timeout`) or run it in the background "
            "(`run_in_background` / `Monitor`) so it does not stall the turn.",
        )
    return "allow", "", ""


def _parse_ssh_segment(seg: str) -> tuple[str, list[str]]:
    try:
        tokens = shlex.split(seg)
    except ValueError:
        tokens = seg.split()
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if ENV_ASSIGN_RE.match(tok) or tok in ("env", "command", "nohup"):
            idx += 1
        elif tok in ("timeout", "gtimeout"):
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                if tokens[idx] in ("-k", "-s", "--kill-after", "--signal") and idx + 1 < len(tokens):
                    idx += 2
                else:
                    idx += 1
            if idx < len(tokens):
                idx += 1
        else:
            break
    if idx >= len(tokens) or os.path.basename(tokens[idx]) != "ssh":
        return "", []
    idx += 1
    host = ""
    remote_args: list[str] = []
    while idx < len(tokens):
        tok = tokens[idx]
        if not host:
            if tok == "--":
                idx += 1
                if idx < len(tokens):
                    host = tokens[idx]
                    idx += 1
                continue
            if tok.startswith("-") and len(tok) > 1:
                flag = tok[1]
                idx += 2 if (len(tok) == 2 and flag in SSH_VALUE_FLAGS) else 1
                continue
            if tok.startswith("<") or tok.startswith(">") or re.match(r"^\d+[<>]", tok):
                idx += 2 if (tok in ("<<", "<<-", "<", ">", ">>") and idx + 1 < len(tokens)) else 1
                continue
            host = tok
            idx += 1
        else:
            if tok.startswith("<<") or tok.startswith(">") or re.match(r"^\d+[<>]", tok):
                if tok in ("<<", "<<-", ">", ">>", "<") and idx + 1 < len(tokens):
                    idx += 2
                else:
                    idx += 1
                continue
            remote_args.append(tok)
            idx += 1
    return host.rsplit("@", 1)[-1].lower(), remote_args


def _fleet_host_stem(alias: str) -> str:
    stem = FLEET_HOST_SUFFIX_RE.sub("", alias.lower())
    return stem if len(stem) >= 3 else alias.lower()


def load_fleet_ssh_hosts() -> set[str]:
    """Read fleet host aliases from fleet/SKILL.md and match network variants in ~/.ssh/config."""
    hosts: set[str] = set()
    home = Path.home()
    candidates = (
        Path(__file__).resolve().parents[1] / "opencode-macos/skills/fleet/SKILL.md",
        home / ".claude/skills/fleet/SKILL.md",
        home / ".gemini/config/skills/fleet/SKILL.md",
    )
    for skill in candidates:
        try:
            text = skill.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        in_hosts = False
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("## "):
                if in_hosts:
                    break
                in_hosts = stripped.lower() == "## hosts"
                continue
            if in_hosts and stripped.startswith("|"):
                first_col = stripped.split("|")[1].strip()
                if first_col and not first_col.startswith("---") and first_col.lower() != "alias":
                    for alias in re.findall(r"`([A-Za-z0-9_.-]+)`", first_col):
                        hosts.add(alias.lower())
        if hosts:
            break
    if not hosts:
        hosts = set(DEFAULT_FLEET_SSH_HOSTS)
    stems = {_fleet_host_stem(h) for h in hosts}
    try:
        ssh_cfg = (home / ".ssh/config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        ssh_cfg = ""
    for line in ssh_cfg.splitlines():
        if m := SSH_HOST_LINE_RE.match(line):
            for tok in m.group(1).split("#", 1)[0].split():
                if any(ch in tok for ch in "*?!"):
                    continue
                low = tok.lower()
                if _fleet_host_stem(low) in stems:
                    hosts.add(low)
    return hosts


def maybe_ssh_heredoc_hint(tool_name: str, tool_args: dict) -> str:
    if not env_flag("AGENT_LOOP_SSH_HEREDOC_HINT", True) or tool_name.lower() not in SHELL_TOOLS:
        return ""
    cmd = extract_shell_command(tool_args)
    if "ssh" not in cmd or "<<" not in cmd:
        return ""
    fleet_hosts = load_fleet_ssh_hosts()
    shell_text = strip_heredoc_bodies(cmd)
    segments = split_shell_segments(shell_text)
    prev_heredoc = False
    for seg, sep_before in segments:
        piped_heredoc = sep_before == "|" and prev_heredoc
        seg_has_heredoc = bool(_unquoted_heredoc_openers(seg, False, False)[0])
        host, remote_args = _parse_ssh_segment(seg)
        if host in fleet_hosts:
            remote_cmd = " ".join(remote_args).strip()
            if not POSIX_SHELL_RE.match(remote_cmd):
                remote_heredoc = bool(HEREDOC_OP_RE.search(remote_cmd))
                if seg_has_heredoc or piped_heredoc or remote_heredoc:
                    return (
                        f"SSH heredoc tip: fleet host '{host}' uses fish as its login shell, "
                        "which rejects heredocs (`<<`) and POSIX syntax. Pipe scripts into "
                        f"`ssh ... {host} 'bash -s' <<'EOF'` instead."
                    )
        prev_heredoc = seg_has_heredoc or piped_heredoc
    return ""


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
    existing = [
        p for p in edited_paths
        if Path(p).is_file() and Path(p).suffix.lower() not in POST_EDIT_SKIP_EXTENSIONS
    ]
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

    if event in ("PostToolUse", "SessionStart") and joined:
        return {
            "hookSpecificOutput": {
                "hookEventName": event,
                "additionalContext": joined,
            }
        }
    return {}


def process(harness: str, cli_event: str, mode: str, payload: dict) -> dict:
    norm = normalize_event(harness, cli_event, payload)
    event = norm["event"]
    category = classify_tool(norm["tool_name"], norm["tool_args"])
    decision = "allow"
    deny_kind = ""
    reason = ""
    context_msgs: list[str] = []
    nudge_fired = False
    hints_fired: list[str] = []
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

    if mode in ("secret-guard", "all") and event == "PreToolUse":
        if category == "read":
            for p in norm["paths"]:
                if is_denied_secret_path(p):
                    decision = "deny"
                    deny_kind = "secret"
                    reason = f"Reading '{p}' is blocked by global secret-file policy."
                    break
        elif norm["tool_name"].lower() in SHELL_TOOLS:
            secret_target = shell_secret_read_target(extract_shell_command(norm["tool_args"]))
            if secret_target:
                decision = "deny"
                deny_kind = "secret"
                reason = f"Reading '{secret_target}' via shell is blocked by global secret-file policy."

    loop_enabled = mode in ("loop", "all") and not env_flag("AGENT_LOOP_DISABLE", False)
    if loop_enabled and decision == "allow":
        with session_state_lock(harness, norm["session_id"]):
            state = load_session_state(harness, norm["session_id"])
            dirty_state = False

            def emit_context(msg: str) -> None:
                nonlocal dirty_state
                if not msg:
                    return
                if harness == "antigravity":
                    state.setdefault("queued", []).append(msg)
                    dirty_state = True
                else:
                    context_msgs.append(msg)

            if event == "SessionStart" and harness != "opencode":
                mr_hint = maybe_multi_repo_hint(norm, state)
                if mr_hint:
                    hints_fired.append("multi_repo")
                    dirty_state = True
                    emit_context(mr_hint)

            elif event == "PreToolUse":
                if harness == "opencode":
                    mr_hint = maybe_multi_repo_hint(norm, state)
                    if mr_hint:
                        hints_fired.append("multi_repo")
                        dirty_state = True
                        emit_context(mr_hint)
                wait_dec, wait_kind, wait_msg = check_wait_guard(norm["tool_name"], norm["tool_args"])
                if wait_dec == "deny":
                    decision = "deny"
                    deny_kind = "wait"
                    reason = wait_msg
                    hints_fired.append(wait_kind)
                else:
                    dead_ids = set(state.get("dead_task_ids") or ())
                    stale_ids = [
                        tid for tid in extract_bg_wait_task_ids(norm["tool_name"], norm["tool_args"])
                        if tid in dead_ids
                    ]
                    if stale_ids:
                        decision = "deny"
                        deny_kind = "wait"
                        reason = (
                            f"Task ID(s) already returned `task_not_found` in this session ({', '.join(stale_ids[:4])}). "
                            "Do not re-call `t3_background_wait` on completed or unknown IDs; check `task_status` or continue."
                        )
                        hints_fired.append("stale_task_wait")
                    else:
                        guard_kind, guard_msg = (
                            check_shell_fleet_guards(extract_shell_command(norm["tool_args"]), norm["cwd"])
                            if norm["tool_name"].lower() in SHELL_TOOLS
                            else check_multi_repo_mcp_guard(norm["tool_name"], norm["tool_args"], norm["cwd"])
                        )
                        if guard_msg:
                            decision = "deny"
                            deny_kind = "shell_guard" if norm["tool_name"].lower() in SHELL_TOOLS else "mcp_guard"
                            reason = guard_msg
                            hints_fired.append(guard_kind)
                        else:
                            if wait_msg:
                                hints_fired.append(wait_kind)
                                emit_context(wait_msg)
                            ssh_hint = maybe_ssh_heredoc_hint(norm["tool_name"], norm["tool_args"])
                            if ssh_hint:
                                hints_fired.append("ssh_heredoc")
                                emit_context(ssh_hint)
                            if category == "lsp":
                                state["lsp_calls"] = int(state.get("lsp_calls", 0)) + 1
                                dirty_state = True
                            nudge = maybe_lsp_nudge(norm, category, state, grep_symbol, grep_paths, grep_glob, grep_type)
                            if nudge:
                                nudge_fired = True
                                dirty_state = True
                                emit_context(nudge)

            elif event in ("PostToolUse", "PostToolUseFailure"):
                if norm["task_not_found"]:
                    wait_calls = extract_bg_wait_calls(norm["tool_name"], norm["tool_args"])
                    other_task_op = (
                        norm["tool_name"].lower() == "execute"
                        and bool(EXECUTE_OTHER_TASK_OP_RE.search(strip_js_strings_and_comments(str(norm["tool_args"].get("code") or ""))))
                    )
                    # Record dead IDs only when a single unambiguous wait call is present.
                    if len(wait_calls) == 1 and not other_task_op:
                        new_dead = wait_calls[0]
                        if new_dead:
                            dead_ids = list(state.get("dead_task_ids") or [])
                            merged = list(dict.fromkeys([*dead_ids, *new_dead]))[-64:]
                            if merged != dead_ids:
                                state["dead_task_ids"] = merged
                                dirty_state = True
                if category == "lsp" and norm["tool_error"]:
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
                        emit_context(lint_msg)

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
        if deny_kind:
            record["deny_kind"] = deny_kind
        if category == "grep" and event == "PreToolUse":
            record["grep_kind"] = "symbol" if grep_symbol else "text"
        if category == "lsp" and event in ("PostToolUse", "PostToolUseFailure") and norm["tool_error"]:
            record["lsp_error"] = True
        if nudge_fired:
            record["nudge"] = "lsp"
        if hints_fired:
            record["hints"] = hints_fired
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
