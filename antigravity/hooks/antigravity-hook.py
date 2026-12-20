#!/usr/bin/env python3
"""Antigravity CLI hook wrapper delegating to the shared agent-hook engine."""

import json
import os
import sys
from pathlib import Path


def load_shared_engine():
    candidates = [
        Path.home() / ".local/bin/agent-hook",
        Path(__file__).resolve().parents[2] / "scripts/agent-hook.py",
        Path.home() / "configs/scripts/agent-hook.py",
    ]
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_file():
            sys.path.insert(0, str(resolved.parent))
            import importlib.util

            spec = importlib.util.spec_from_file_location("agent_hook", resolved)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    return None


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    engine = load_shared_engine()
    if engine is None:
        json.dump({}, sys.stdout)
        sys.stdout.write("\n")
        return
    payload = engine.read_payload()
    event = payload.get("hookEventName") or ("PreToolUse" if mode == "secret-guard" else "")
    response = engine.process("antigravity", event, mode, payload)
    json.dump(response, sys.stdout)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
