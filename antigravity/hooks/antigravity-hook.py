#!/usr/bin/env python3
"""Antigravity CLI hook runner mirroring Claude Code's secret-file deny rules and iTerm2 status hooks."""

import fnmatch
import json
import os
import subprocess
import sys

ALLOWED_PATHS = {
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

EVENT_MAP = {
    "SessionStart": "SessionStart",
    "PreInvocation": "UserPromptSubmit",
    "PreToolUse": "PreToolUse",
    "PostToolUse": "PostToolUse",
    "Stop": "Stop",
}


def read_payload():
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def is_denied_secret_path(path):
    if not isinstance(path, str) or not path:
        return False
    normalized = os.path.normpath(os.path.expanduser(path))
    if normalized in ALLOWED_PATHS:
        return False
    basename = os.path.basename(normalized).lower()
    if fnmatch.fnmatchcase(basename, "*.env.example"):
        return False
    return any(fnmatch.fnmatchcase(basename, pattern) for pattern in DENY_BASENAME_PATTERNS)


def handle_secret_guard(payload):
    tool_call = payload.get("toolCall") or {}
    args = tool_call.get("args") or {}
    path = args.get("AbsolutePath") or args.get("Path") or ""
    if is_denied_secret_path(path):
        return {
            "decision": "deny",
            "reason": f"Reading '{path}' is blocked by global secret-file policy.",
        }
    return {"decision": "allow"}


def handle_iterm2(payload):
    event = payload.get("hookEventName", "")
    if sys.platform == "darwin":
        it2 = os.path.expanduser("~/.config/iterm2/it2")
        claude_event = EVENT_MAP.get(event)
        if claude_event and os.path.isfile(it2) and os.access(it2, os.X_OK):
            translated = {
                "hook_event_name": claude_event,
                "session_id": payload.get("conversationId", ""),
                "cwd": payload.get("cwd", ""),
            }
            tool_call = payload.get("toolCall")
            if isinstance(tool_call, dict):
                translated["tool_name"] = tool_call.get("name", "")
                translated["tool_input"] = tool_call.get("args") or {}
            try:
                subprocess.run(
                    [it2, "handle-agent-hook", "--agent", "claude"],
                    input=json.dumps(translated),
                    text=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass

    if event == "PreToolUse":
        return {"decision": "allow"}
    if event == "Stop":
        return {"decision": "allow"}
    return {}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    payload = read_payload()
    if mode == "secret-guard":
        response = handle_secret_guard(payload)
    elif mode == "iterm2":
        response = handle_iterm2(payload)
    else:
        response = {}
    json.dump(response, sys.stdout)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
