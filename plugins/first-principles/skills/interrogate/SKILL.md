---
name: interrogate
description: >-
  Use in interactive sessions (never inside unattended jks task roles) to run
  an adversarial, read-only cross-model review of a git diff, PR, design
  document, RFC, or API/schema contract using a different model family CLI
  (claude, codex, or agy). Filters hallucinations against local files/commands
  and reports triaged findings without auto-editing code.
---

# Interrogate (Cross-Model Adversarial Review)

Stress-test code changes, design docs, or API/schema contracts with an independent model family before committing, merging, or locking in an architecture.

## Guardrails

- **Interactive only**: If `JKS_ROLE` is set, stop. Unattended `jks` tickets already use a fresh-context reviewer and can choose a cross-family harness via `agents.reviewer.harness` / `JKS_REVIEWER_HARNESS`.
- **Read-only external run**: The external model must never edit files, commit, or push.
- **No auto-edits**: Present triaged findings and let the user decide which items to fix.

## Step 1: Lock the Review Target

Identify the exact scope (e.g., `git diff main...HEAD`, staged diff, PR diff, or specific spec/design/API files) and state the intended goal in 1–2 sentences. Do not pass vague prompts without file paths or a diff range.

For **Design / API Pre-Flight** reviews (design doc, RFC, or API/schema contract), also pass:
- Relevant local caller and downstream backend file paths so the external reviewer can verify As-Is claims against code.
- Any **off-repo context** invisible to the local checkout: cross-repo callers (frontend/other services) and concurrent **WIP To-Be** changes (in-flight PRs, parallel RFCs, planned caller shifts — or an explicit `none`). Authoring the upstream/downstream inventory stays a pre-review input; `interrogate` cannot discover missing off-repo context on its own.
- **Pre-call gate**: If the spec spans multiple callers or multiple downstream backends and neither the spec nor verifiable local code provides the relevant inventory/matrix (or off-repo/WIP status), ask the user to supply it before invoking the external CLI so you do not waste a cross-model turn.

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
1. **Intent & scope**: 1–2 sentences of what the change aims to achieve plus the exact git range or file paths (and local caller/backend paths plus any off-repo/WIP summary for design reviews).
2. **Focus** (apply both sections when a code/PR diff modifies an API or schema contract):
   - **Code / PR diffs**: Logic bugs, broken invariants, security/permission leaks, edge cases, unverified assumptions, and unnecessary complexity. Skip style nitpicks.
   - **Design / API Pre-Flight** (design doc, RFC, or API/schema contract):
     - **Missing-inventory backstop**: If the spec spans multiple callers or multiple downstream backends and the required caller inventory (including off-repo/WIP status) or backend matrix is missing from the spec, prompt, and verifiable local code, flag the missing prerequisite as a `blocker` instead of guessing.
     - **Upstream completeness (As-Is + WIP To-Be)**: Verify the interface covers both existing callers (in-repo and listed off-repo) and planned near-term caller shifts (e.g., unary -> streaming) without baking the first caller's name or shape into a generic API.
     - **Downstream key/capability matrix** *(when unifying multiple backends)*: Check each backend's native partition/routing keys and constraints (required / optional / unsupported-needs-change) and flag hidden semantic mismatches.
     - **External caller API surface**: Flag leaked implementation details, special-case omission rules, redundant parent/child knobs, boolean "all" switches where an unset optional selector is safe and unambiguous (e.g., `bool all_*` on read/filter APIs, not destructive deletes), and naming/ID asymmetry.
     - **Explicit delta from today**: Any target-state field requiring new downstream backend support must state that dependency/delta explicitly at the field definition.
3. **Evidence rule**: Every `blocker` or `major` finding must cite an exact `file:line`, concrete counterexample, or read-only command that proves it. For design/API specs, citing the spec section/field name plus a concrete caller/backend counterexample, contradicting local code `file:line`, or the exact missing inventory prerequisite satisfies this rule. Mark anything not directly verified as `[hypothesis]`.
4. **Hard constraint**: Read-only review only; do not modify files.

## Step 4: Locally Verify & Triage (Filter Hallucinations)

Never forward raw external output blindly:
1. Check every cited `file:line` or spec section/field claim against the real files and code (or run a read-only check/test if a concrete failure was claimed).
2. Bucket findings concisely for the user:
   - **Act On (verified)**: Real defects or blind spots confirmed against code/spec/tests, ordered by severity.
   - **Trade-offs / Open Questions**: Real design tensions or unverifiable off-repo claims requiring human judgment.
   - **Dismissed**: External claims disproved by local code/tests (1 line with why).
3. Ask the user which **Act On** items they want addressed before making edits.
