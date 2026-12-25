---
name: slop-audit
description: Audit a repo for dead code, pass-through wrappers, and regression-free tests. Reports findings first and deletes only after approval.
disable-model-invocation: true
---

# Slop Audit

Find code and tests that add maintenance drag without earning their keep.
Report first. Never delete or refactor anything until the user approves the list.

## Audit

1. Check recent history (`git log --stat -n 30`) and repo layout to understand
   active areas and test runners.
2. Hunt for concrete slop with proof:
   - **Dead / unused code:** helpers, flags, config keys, or fallback branches
     with zero live callers (verify with LSP `find_references` or compiler/linter
     diagnostics, not grep alone).
   - **Pass-through wrappers:** single-caller interfaces, factories, or layers
     that forward arguments without adding invariants or domain meaning.
   - **Regression-free tests:** tests that only mock the unit under test, assert
     tautologies/constants, duplicate another test, or stayed green through bugs
     in the area they claim to cover.
   - **Orphaned fixtures / scripts:** test data or scripts no test or entry point
     references.
3. Prove every candidate with `file:line`, reference count or test proof, and
   estimated LOC removed. Skip anything reached via reflection, CLI entry points,
   or external callers unless verified.

## Output

Return a ranked table (highest LOC / drag reduction first):
`item` | `file:line` | `category` | `proof` | `LOC` | `risk (low/med)`.

Stop and ask which items to delete. After approval, remove only approved items
in one focused commit and run the full test suite.
