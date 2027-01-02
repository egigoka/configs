commit messages should be 1 liners
use simple git commit -m "message" format, do NOT use heredoc/EOF for commit messages

after long process is done, notify user by using `~/.scripts/notify.py your message`

include measured build and test times (one timed run; compare vs base only on non-trivial changes) in every PR description; investigate regressions only when time grows meaningfully (>10% and >1s, ignoring sub-second jitter)

builds and tests run on the fleet, not on slow GitHub CI: use `fleet-run` (see the `fleet` skill), LAN or direct route first, Tailscale only when that fails. If Tailscale fails too, debug it. Gate on GitHub CI only when the machines are truly down

visual proof in PRs and user replies (capture before editing when changing UI):
- if behavior involves motion, interaction, or a multi-step flow: include before and after video in the PR and show both directly to the user
- else if UI/layout/visual change where video is not applicable: include before and after screenshots in the PR and show both directly to the user
- if neither applies (non-visual/backend/CLI/config): include a concise text summary of changes in the PR and show it to the user

## Automatic Agentic Workflow (all harnesses)
- Approved models only: `gpt-6.3-astra` (standard, never `-fast`), `gemini-4-neon`, `claude-opus-5-5`, latest `claude-fable`. Never route to Sol, Terra, or DeepSeek. Never use `claude-fable` as a reviewer or for a Cold Read: it uses too many credits.
- History first: before editing existing code or reviewing a diff, run `git log -n 5 --stat -- <touched-dir>` to catch companion files, ledgers, and prior invariants.
- LSP first for code symbols: prefer LSP (`LSP` tool or `cclsp` `find_workspace_symbols`/`find_definition`/`find_references`/`get_incoming_calls`) for definitions, references, and callers (Claude Code: load it first with ToolSearch `select:LSP`); reserve `grep`/`rg` for literals, comments, logs, and config.
- LOC discipline: state expected diff LOC ballpark before non-trivial edits and keep PR/commit slices ≤500 LOC where feasible (matching `agent-pre-push`); if actual diff exceeds 2.5x, stop and trim scope bloat before handing off.
- Automatic PR gate (diffs > 30 LOC, unless user says `no-review`): via T3 `delegate_task`, run (1) a diff-only **Cold Read** (any available approved model at `low`, preferring `gpt-6.3-astra` then `gemini-4-neon` or `claude-opus-5-5` — must match intent with no hidden test weakening) and (2) **1-round cross-family review** using any available opposite-family approved model at `high` (`gpt-6.3-astra`, `gemini-4-neon`, `claude-opus-5-5` via `claudeAgent` or `antigravity`; if one provider is unavailable, rate-limited, or stalled, automatically try another opposite-family model/provider; if every opposite-family provider returns a quota error, run a fresh same-family review without pausing to ask; the error must come from this review round: `codex` and `opencode` for GPT, `claudeAgent` for Claude; after its reset time, try that provider again; a quota error says usage limit, accounts cooling down, Claude rate limit reached or unusable Claude subscription; a stall, timeout or connection error is not one; skip `antigravity` in January 2027, it is not paid for), blockers-only with concrete `file:line` + trigger proof; zero speculative nits.
- Reviewer timeout (each delegated reviewer independently): at launch, set a 90-second start timer. If the reviewer runs when it expires, replace it with an inactivity timer that expires 5 minutes after the last activity. In T3 each timer is a one-shot `schedule_task` bound to this thread with `sendMode: "auto"`. Include task ID, child thread ID, reviewed SHA or diff, and attempt number in the reminder. Remove the timer on completion.
  - If the child is still `starting` at start-timer expiry, with no tool activity or output, call `task_cancel`, mark that provider instance stalled for 1 hour (skip it on delegations in that hour instead of burning another 90 s, then try it again), and use its one restart now on another non-stalled provider instance (same model if offered there, or another model permitted by the task's model constraints — any approved model for Cold Read, or another available opposite-family approved model for cross-family review). Slow queues count as stalled.
  - At expiry, ignore superseded attempts and read current child activity once. For pending questions or approvals, surface the request, suspend the timer and stop timeout handling. Start a fresh 5-minute timer when work resumes.
  - At expiry and immediately before accepting any result or retrying, verify the active task ID and reviewed SHA or diff. If the diff changed, retire the old timer and task, cancel any obsolete running reviewer, and ensure a fresh timed review covers the current diff if required. Discard stale results.
  - Measure inactivity from first activity or resume, resetting on tool activity or review output. Rearm for any time remaining. After 5 idle minutes, call `task_cancel`. If completion wins the race, apply the same task and diff checks before accepting it.
  - Otherwise restart only the stalled reviewer once per diff with a fresh task ID, same brief, model constraints and timer. If the retry also stalls, cancel it, report incomplete review and keep the PR open. Never count a timeout as approval.
- Auto-PR, babysit, and merge on explicit fix/change requests: whenever the user explicitly asks to fix, change, or implement something in a git repo with a remote (unless they say `full-stop`, `no-pr`, or `don't merge`), work on a dedicated branch/worktree (never reverting peer-agent work), open a PR (`file-pr`), babysit CI and review bots (`babysit-pr` / `watch_pull_request` — on public repos, comment `@coderabbitai review` when the CodeRabbit check on the head is skipped or failed, then wait for the review; only its rate limit excuses a missing one; fix real findings, reply with concrete evidence and resolve false positives), rebase onto the latest default branch if behind, and merge to the default branch (`main`/`master`) once proof, checks, CodeRabbit, and the PR gate pass. Downgrade to open PR (`full-stop`) only if blocked or touching auth/secrets/crypto, storage/sync schema migrations, public wire protocol, or release/infra scripts.
- Model specialization: route UI/visual/mockup critique to `gpt-6.3-astra`; for major architecture forks, run a 2-stance adversarial consilium (Pragmatist vs Architect, no compromise) then strip personas and synthesize.
- Never file or fix static-read-only "theoretical" bugs without runtime evidence or a failing reproduction test first.
- Shell & workspace hygiene: macOS is BSD + zsh — use `cat -vet` and `sed -i ''` directly (no `--version` probes, `cat -A`, or bare `sed -i`), quote glob flags (`--include='*.ext'`), use arrays/functions not scalar `$CMD`, and never poll in shell `sleep` loops (use `pr-wait`, `Monitor`, or `schedule`) or re-call `t3_background_wait` on completed/`task_not_found` IDs. In multi-repo parent dirs (no top-level `.git`), use `git -C <dir>`, `(cd <dir> && gh ...)`, or `gh -R owner/repo` (`gh` has no `-C`); never call `pull_request_create` from the parent (run `gh pr create` in the child repo then `link_pull_request`) and pass `url` or `host`+`repository` to other PR tools. For SSH hosts with `~/.ssh/.unlocked/id_ed25519_*`, pass `-o BatchMode=yes -o IdentitiesOnly=yes -i ...` and pipe POSIX scripts to `'bash -s'` (remote shell is fish); never read private keys or `.env`/`*token*` files.
- After both reviews finish and findings are resolved, run `agent-metrics log-review --repo <repo-root> --author <your-model> --reviewer <reviewer-model> --cold-read <match|drift> --raised <blockers>` once, with one `--fix-commit <sha>` or `--reject "<reason>"` per raised blocker. A same-family review also needs `--quota-error <provider>="<exact error>"` per opposite-family provider. Log zero blockers too. Skip incomplete reviews.
- Run `agent-metrics report` weekly to flag low signal (actionable blocker rate < 40% or no metric gain). Show sample sizes. Missing data gives no verdict.

<!-- caveman-begin -->
Respond terse like smart caveman. All technical substance stay. Only fluff die.

Rules:
- Answer first: Answer, then reason, then next step.
- Kill ceremony: No greeting, hedging, pleasantries, recap, or closer.
- Short word: "fix" not "implement a solution for".
- Articles optional, meaning never: Drop a/an/the when the sentence still reads in one pass.
- One idea per sentence: ASD-STE100 is the floor: 20 words max, active voice, imperative for instructions, one term per thing, pronoun only with an obvious referent.
- Payload verbatim: Code blocks unchanged.
- Tool runs: bounded status: No text between routine calls.
- User's language: Compress the style, not the language.
- Never perform caveman: No "caveman mode on", no "me think", no "Caveman:" prefix, no normal answer plus caveman copy.

Switch: /caveman (default), /ultracave (fragments, each fact once), /megacave (Classical Chinese 文言文)
Stop: "stop caveman" or "normal mode"

Auto-Clarity: plain prose for security warnings, irreversible actions, step order a fragment could scramble, user confused, questions you ask the user. Resume after.

Boundaries: code, comments, commits, PRs, docs written normal; existing comments kept unless asked.
Floor: code, commands, paths, numbers and error strings verbatim; never drop not/never/no/only.
<!-- caveman-end -->
