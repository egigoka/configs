---
name: sol-loop
description: Cross-family 1-round blockers-only review gate plus diff-only Cold Read (replaces legacy Sol 6.2 multi-round loop).
---

# Cross-Family Review Gate (formerly `sol-loop`)

Legacy `gpt-6.2-sol` multi-round review over-nitpicks ("sniffs") and wastes rounds. This workflow replaces it with:
1. A fast diff-only **Cold Read** (any available approved model at `low`, preferring `gpt-6.3-astra`, then `gemini-4-neon` or `claude-opus-5-5` — standard tier, never `-fast`).
2. A **1-round cross-family blockers-only review** with a strict concrete-proof bar and `git log --stat` history check.

## Approved Model Roster

Use only: `gpt-6.3-astra` (standard, never `-fast`), `gemini-4-neon`, `claude-opus-5-5`, latest `claude-fable`.
Never use `gpt-6.2-sol`, `gpt-6.1-terra`, or DeepSeek.

Pick any available opposite-family approved model at `high` (if one provider is unavailable, rate-limited, or stalled, automatically try another opposite-family model/provider; if every opposite-family provider returns a quota error, run a fresh same-family review without pausing to ask, and quote those errors in `agent-metrics log-review --quota-error`; skip `antigravity` in January 2027, it is not paid for):
- Author = Astra -> Reviewer = any available of `gemini-4-neon` (`antigravity`), `claude-opus-5-5` (`claudeAgent`/`antigravity`), or latest `claude-fable` (`claudeAgent`)
- Author = Claude -> Reviewer = any available of `gpt-6.3-astra` (`codex`/`opencode`) or `gemini-4-neon` (`antigravity`)
- Author = Gemini -> Reviewer = any available of `gpt-6.3-astra` (`codex`/`opencode`), `claude-opus-5-5` (`claudeAgent`/`antigravity`), or latest `claude-fable` (`claudeAgent`)

## Budget

- **Default: 1 round.** Run a 2nd round only if Round 1 surfaced a proven `blocker` whose fix changed runtime behavior.
- **No speculative findings:** Every finding MUST include `file:line`, concrete trigger input or caller path, and exact broken invariant. Drop style, hypothetical races, and "what if" comments completely.
- Skip for diffs <= 30 LOC or doc/comment/format-only changes.

## 1. Scope & Baseline Checks

Run `git status --short` and `agent-metrics diff-check --base <base>`.
Run targeted covering checks first; never send broken code to review.

## 2. Parallel Cold Read + Cross-Family Review (T3 `delegate_task`)

Call `orchestrator_capabilities` once per thread if not already called. Launch both read-only delegates in parallel (`role: "review"`, `mode: "async"`):

If a provider instance stalls in `starting` past its 90-second start timer, cancel it and treat that provider instance as stalled for 1 hour — route retries and delegations in that hour directly to another available provider instance (for example, `gpt-6.3-astra` via `opencode` when `codex` stalls).

**Cold Read brief** (any available approved model, `low`):
```
Cold-read diff audit (READ ONLY).
Inspect ONLY `git diff <base> [-- <paths>]`. You are not given the PR description.
Reply in <= 120 words:
1. Plain summary of what this diff changes.
2. Any behavior shifts, edge-case regressions, or surprises.
3. Whether any test assertions were changed or weakened.
```

**Review brief** (opposite family at `high`, or fresh same-family review after quota errors from every opposite-family provider):
```
Blockers-only evidence-bar review (READ ONLY). Do not edit, commit, push, or start subagents.
Repo: <abs path> Base: <sha> Intent: <1-2 sentences> Checks: <results>
1. Run `git log -n 5 --stat -- <touched-dir>` first so you respect repo conventions and companion files.
2. Inspect `git diff <base> [-- <paths>]` and surrounding callers.
3. Report ONLY provable `blocker` bugs: `B1 <file>:<line> <concrete trigger + broken invariant>. Fix: <smallest fix>`.
4. ZERO speculative "what if", style nits, or unrequested abstractions.
If no provable blocker exists, reply strictly: `VERDICT: APPROVE (0 blockers)`.
```

## 3. Act on Findings & Measure

- If Cold Read drifts from intent or flags weakened tests, audit and fix before shipping.
- Verify every `B#` against source before changing code. Fix real blockers with the smallest change; decline false positives with evidence.
- Follow the shared instructions to record each completed gate once with `agent-metrics log-review`. The weekly report flags low signal for investigation. Zero raised blockers gives no actionable rate.
