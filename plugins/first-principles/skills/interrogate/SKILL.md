---
name: interrogate
description: >-
  Use in interactive sessions (never inside unattended jks task roles) to run
  an adversarial, read-only cross-model review of a git diff, PR, or design
  document using a different model family CLI (claude, codex, or agy). Filters
  hallucinations against local files/commands and reports triaged findings
  without auto-editing code.
---

# Interrogate (Cross-Model Adversarial Review)

Stress-test code changes or design docs with an independent model family before committing, merging, or locking in an architecture.

## Guardrails

- **Interactive only**: If `JKS_ROLE` is set, stop. Unattended `jks` tickets already use a fresh-context reviewer and can choose a cross-family harness via `agents.reviewer.harness` / `JKS_REVIEWER_HARNESS`.
- **Read-only external run**: The external model must never edit files, commit, or push.
- **No auto-edits**: Present triaged findings and let the user decide which items to fix.

## Step 1: Lock the Review Target

Identify the exact scope (e.g., `git diff main...HEAD`, staged diff, PR diff, or specific spec/design files) and state the intended goal in 1–2 sentences. Do not pass vague prompts without file paths or a diff range.

## Step 2: Pick a Cross-Family CLI

Check installed CLIs (`which claude codex agy`) and pick a **different model family** from the current session (or the one the user requested):

- **From `agy` (Gemini)** -> prefer `claude`, fallback `codex`:
  - `claude -p "<prompt>" --permission-mode plan --tools "Read,Grep,Glob,Bash" --allowedTools "Read,Grep,Glob,Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(git status)" --no-session-persistence --output-format text`
  - `codex exec -c 'sandbox_mode="read-only"' "<prompt>"`
- **From `claude` (Anthropic)** -> prefer `agy` or `codex`:
  - `JKS_ROLE=reviewer agy -p "<prompt>" --mode plan --output-format text` (note: `jks-guard` also enforces read-only tool bounds when `JKS_ROLE=reviewer`)
  - `codex exec -c 'sandbox_mode="read-only"' "<prompt>"`
- **From `codex` (OpenAI)** -> prefer `claude` or `agy` using the read-only commands above.

If no cross-family CLI is available or authenticated, report the block clearly instead of faking a cross-model review with the same model.

## Step 3: Prompt Contract for the External Reviewer

Include in `<prompt>`:
1. **Intent & scope**: 1–2 sentences of what the change aims to achieve plus the exact git range or file paths.
2. **Focus**: Logic bugs, broken invariants, security/permission leaks, edge cases, unverified assumptions, and unnecessary complexity. Skip style nitpicks.
3. **Evidence rule**: Every `blocker` or `major` finding must cite an exact `file:line`, concrete counterexample, or read-only command that proves it. Mark anything not directly verified as `[hypothesis]`.
4. **Hard constraint**: Read-only review only; do not modify files.

## Step 4: Locally Verify & Triage (Filter Hallucinations)

Never forward raw external output blindly:
1. Check every cited `file:line` against the real files (or run a read-only check/test if a concrete failure was claimed).
2. Bucket findings concisely for the user:
   - **Act On (verified)**: Real defects or blind spots confirmed against code/tests, ordered by severity.
   - **Trade-offs / Open Questions**: Real design tensions requiring human judgment.
   - **Dismissed**: External claims disproved by local code/tests (1 line with why).
3. Ask the user which **Act On** items they want addressed before making edits.
