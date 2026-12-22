commit messages should be 1 liners
use simple git commit -m "message" format, do NOT use heredoc/EOF for commit messages

after long process is done, notify user by using `~/.scripts/notify.py your message`

include measured build and test times (vs base branch when available) in every PR description; if build or test time increased, investigate and fix the regression in the PR

visual proof in PRs and user replies (capture before editing when changing UI):
- if behavior involves motion, interaction, or a multi-step flow: include before and after video in the PR and show both directly to the user
- else if UI/layout/visual change where video is not applicable: include before and after screenshots in the PR and show both directly to the user
- if neither applies (non-visual/backend/CLI/config): include a concise text summary of changes in the PR and show it to the user

## Automatic Agentic Workflow (all harnesses)
- Approved models only: `gpt-6.3-astra` (standard, never `-fast`), `gemini-4-neon`, `claude-opus-5-5`, latest `claude-fable`. Never route to Sol, Terra, or DeepSeek.
- History first: before editing existing code or reviewing a diff, run `git log -n 5 --stat -- <touched-dir>` to catch companion files, ledgers, and prior invariants.
- LOC discipline: state expected diff LOC ballpark before non-trivial edits; if actual diff exceeds 2.5x, stop and trim scope bloat before handing off.
- Automatic PR gate (diffs > 30 LOC, unless user says `no-review`): via T3 `delegate_task`, run (1) a diff-only **Cold Read** (any available approved model at `low`, preferring `gpt-6.3-astra` then `gemini-4-neon` or `claude-opus-5-5` — must match intent with no hidden test weakening) and (2) **1-round cross-family review** using any available opposite-family approved model at `high` (`gpt-6.3-astra`, `gemini-4-neon`, `claude-opus-5-5`, or latest `claude-fable`; if one provider is unavailable or rate-limited, automatically pick another available opposite-family model without pausing to ask), blockers-only with concrete `file:line` + trigger proof; zero speculative nits.
- Reviewer timeout (each delegated reviewer independently): at launch, set a 5-minute inactivity timer. In T3 use a one-shot `schedule_task` bound to this thread with `sendMode: "auto"`. Include task ID, child thread ID, reviewed SHA or diff, and attempt number in the reminder. Remove the timer on completion.
  - On expiry, ignore stale attempts or changed diffs. Read child activity once. Accept completed results, surface pending questions or approvals, and rearm for the remaining time if the reviewer made progress (tool activity or review output). A timed-out tool wait alone does not indicate a stall.
  - After 5 minutes without progress, use `task_cancel`. If completion won the race, use its result. Otherwise restart only the stalled reviewer once with a fresh task ID, same brief, diff, model constraints and timer. Ignore late results from replaced tasks.
  - If the retry stalls, cancel it and report the review incomplete. Keep the PR open. Never count a timeout as approval.
- Auto-PR, babysit, and merge on explicit fix/change requests: whenever the user explicitly asks to fix, change, or implement something in a git repo with a remote (unless they say `full-stop`, `no-pr`, or `don't merge`), work on a dedicated branch/worktree (never reverting peer-agent work), open a PR (`file-pr`), babysit CI and review bots (`babysit-pr` / `watch_pull_request` — wait for CodeRabbit on public repos, fix real findings, reply with concrete evidence and resolve false positives), rebase onto the latest default branch if behind, and merge to the default branch (`main`/`master`) once proof, checks, CodeRabbit, and the PR gate pass. Downgrade to open PR (`full-stop`) only if blocked or touching auth/secrets/crypto, storage/sync schema migrations, public wire protocol, or release/infra scripts.
- Model specialization: route UI/visual/mockup critique to `gpt-6.3-astra`; for major architecture forks, run a 2-stance adversarial consilium (Pragmatist vs Architect, no compromise) then strip personas and synthesize.
- Never file or fix static-read-only "theoretical" bugs without runtime evidence or a failing reproduction test first.
- After both reviews finish and findings are resolved, run `agent-metrics log-review --repo <repo-root> --reviewer <cross-family-model> --cold-read <match|drift> --raised <blockers> --fixed <confirmed-and-fixed>` once. Include zero counts. Skip incomplete reviews.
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
