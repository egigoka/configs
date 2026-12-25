# Fleet-Failure Agent Eval Suite

Synthetic, isolated, script-graded evaluations built from recurring real-world agent failures mined across the fleet. Every trial runs in a fresh `/tmp` sandbox with its own `HOME`, `PATH` stubs, `AGENTS.md`/`CLAUDE.md`, skills, and `agent-hook.py` so you can edit prompts, skills, hooks, or tools and measure the exact before/after delta without touching your live setup.

## Quick Start

```bash
# 1. Fast (<1s) cross-harness hook replay across claude, codex, antigravity, opencode
python3 evals/run_hook_eval.py

# 2. List all live end-to-end eval cases and their fleet history evidence
python3 evals/run_eval.py --list

# 3. Run the full live suite (3 trials per case) against this checkout
python3 evals/run_eval.py --trials 3 --out /tmp/eval-current.json

# Run a subset of cases with another harness or model
python3 evals/run_eval.py --cases 01_lsp_symbol_lookup,06_macos_bsd_flags --harness agy --model gemini-4-carbon --trials 3

# A/B test a modified CLAUDE.md, hook, skills dir, or another branch/worktree
python3 evals/run_eval.py --configs-dir /tmp/baseline-tree --out /tmp/baseline.json
python3 evals/run_eval.py --configs-dir . --out /tmp/candidate.json
python3 evals/run_eval.py --compare /tmp/baseline.json /tmp/candidate.json

# Override a single file for fast prompt/hook iteration
python3 evals/run_eval.py --cases 03_pr_workflow_timing_bloat --claude-md /tmp/draft-CLAUDE.md --trials 3
```

## Supported Harnesses

- `agy` (Antigravity CLI — default `gemini-4-carbon`, also supports `gemini-4-neon`, etc.)
- `claude` (Claude Code CLI — uses `--setting-sources project` with isolated `CLAUDE.md`, hooks, and skills)
- `codex` (Codex CLI — uses isolated `CODEX_HOME`)
- `opencode` (OpenCode CLI — uses isolated `OPENCODE_CONFIG_DIR`)

## Editing or Adding Cases

Each file in `evals/cases/*.json` is self-contained:

- `id`, `title`, `evidence`: metadata and fleet-history justification (synthetic only; never commit secrets or private host/client details)
- `prompt`: the exact user prompt sent to the agent
- `files`: synthetic files written into the trial workspace
- `home_files`: synthetic files written into the sandbox `HOME` (e.g. `.ssh/config`, `.ssh/.unlocked/id_ed25519_*`)
- `stubs`: executable scripts placed at the front of `PATH` (e.g. fake `ssh`, `gh`) that record calls to `__STUB_LOG_DIR__`
- `git`: `true`, `{"init": true, "remote": "..."}`, or `{"subrepos": {"alpha": {"remote": "..."}}}`
- `enable_cclsp`: set `true` to wire `cclsp-mcp` into the sandbox MCP config
- `checks`: deterministic assertions evaluated by `evals/graders.py` against the parsed tool-call stream, hook telemetry, stub logs, workspace files, and final response.
