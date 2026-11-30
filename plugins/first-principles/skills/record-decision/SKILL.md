---
name: record-decision
description: >-
  Use in interactive sessions (never inside unattended jks task roles) when a
  project architecture/spec decision is finalized, a recurring preference is
  corrected, or jks review lessons are triaged. Routes the decision to the
  right persistence tier (executable check -> docs/specs -> project.md ->
  global prefs), replaces or prunes outdated entries instead of appending
  blindly, and writes only after user confirmation.
---

# Record Decision (4-Tier Routing & Reconciliation)

Persist finalized decisions once, in the highest-leverage location, while keeping existing rules and specs clean and contradiction-free.

## Guardrails

- **Interactive only**: If `JKS_ROLE` is set, do not edit specs or global rules; background workers report lessons via `## Learned` in `impl-notes.md` only.
- **Propose before writing**: Always read the target file first and show a brief proposed diff (tier, target path, and exact add/replace/delete items). Apply only after the user confirms (e.g. `ok`).
- **Personal / work isolation**: Never write company repo names, internal schemas, URLs, or proprietary logic into personal repos (`jks`) or global personal rules. Keep work-repo decisions inside that work repo or `$JKS_HOME/projects/<work-repo>/`.

## Step 1: Pick the Highest-Leverage Tier (Strict Order 1 -> 4)

Always choose the earliest tier that fits; never push a Tier 1–3 item down into Tier 4.

1. **Tier 1 — Executable enforcement (highest priority)**:
   Unit/behavioral test, linter rule, `checks.json` command (`.jks/checks.json` or `$JKS_HOME/projects/<project>/checks.json`), or hook/guard script. If a machine can verify it deterministically, encode it in code instead of prose.
2. **Tier 2 — Project product or architecture spec (single repo)**:
   `<repo>/docs/specs/` or `<repo>/docs/decisions/` (ADR). Use for business semantics, data ownership, API/schema contracts, and trade-offs with explicit rationale and revisit triggers.
3. **Tier 3 — Project operational convention or pitfall (single repo)**:
   Outside layout: `$JKS_HOME/projects/<project>/project.md` (default `~/.local/share/jks/projects/<project>/project.md`); in-repo layout: `.jks/project.md` or repo-root `AGENTS.md`. Use for build/test quirks, marked legacy anti-patterns not to mimic, and short repo-only constraints.
4. **Tier 4 — Cross-project personal interaction / authorization preference (last resort)**:
   Only when the rule applies across every repo regardless of stack: `~/.gemini/GEMINI.md`, `~/.codex/AGENTS.md` (also loaded by `~/.claude/CLAUDE.md`), or Claude-only overrides in `~/.claude/CLAUDE.md`. Keep these files short and bounded.

## Step 2: Reconcile & Prune Before Adding

Before drafting any edit:
1. Read the target file (and closely related specs/rules in the same tier).
2. Check for **superseded, duplicated, or conflicting** entries.
3. Prefer **replacing, merging, or deleting** obsolete lines over appending new ones.
4. For Tier 4 edits, check whether an existing bullet can be tightened or retired so global context stays O(1).

## Step 3: Present Proposal, Apply on Confirmation, Verify

1. Present a compact summary:
   - **Tier & target path**
   - **Action**: `add` / `replace` / `merge` / `delete` (show the exact lines affected)
   - **Skipped tiers** (one short clause if a decision could have been Tier 1 but is deferred)
2. Wait for user confirmation (`ok` or edits).
3. Apply the edit and verify according to tier:
   - Tier 1: run the new test, linter, `syntax`, or `json` check.
   - Tier 2–3: verify links/formatting and `git status` (confirm no unintended files touched).
   - Tier 4: confirm edits stay concise and leak zero project-specific secrets or paths.
