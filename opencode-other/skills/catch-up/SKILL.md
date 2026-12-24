---
name: catch-up
description: Use when the user says "catch up", "catch me up", or returns to a thread they lost track of.
---

# Catch Up

The user forgot this thread. Rebuild the context for them, then continue or ask.

1. Check live state first. The thread may be hours old. Run `git status` and
   `git log` for the branch. Read the PR's state, checks and reviews. Look at
   any delegate or background job the thread started. Done when every claim you
   will make about current state comes from a check in this turn.
2. Reply in at most 120 words, in this order. Leave out empty lines.
   - **Goal.** What the user asked for, in plain words. Explain any term this
     thread invented.
   - **State.** Done, in progress, blocked, or no longer needed, with the PR link.
   - **Changed since.** What happened while the user was away, such as a merge
     that made this work obsolete.
   - **Needs you.** One question with your recommended answer, or "nothing".
3. If the message also told you to continue, and nothing needs the user, do the
   next step in the same turn. A bare "catch up" asks for a report only.
