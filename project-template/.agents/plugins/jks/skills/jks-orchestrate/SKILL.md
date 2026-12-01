---
name: jks-orchestrate
description: >-
  Use when acting as the jks orchestrator: to create and start tasks, read the
  board, handle escalations and produce the daily report.
---

# jks orchestration

Every task is a ticket (`draft`, `queued`, `running`, `needs_you`, `review`, `done`, `cancelled`) and
runs the same pipeline on its own: worker, deterministic checks, one reviewer, repeated until approved
or the round limit is reached. You write tickets, queue them and handle what comes back.
`<ref>` is `<project>/<task>`, or just the task id inside the repo.

## Commands

| Need | Command |
|---|---|
| What is running, interrupted or waiting | `jks board`, backlog `jks task list --status draft,queued [--feature <F-id>]` |
| Registered projects and repo paths | `jks state projects [--json]` |
| Stream or read new events from a cursor | `jks watch [--since <event-id>] [--feature <F-id>] [--json] [--once]` |
| Create a ticket | `jks new "<title>" [--repo <path>]`, fill `acceptance` and `scope.paths` in the printed task.json, `jks queue <ref>` |
| Start queued work | `jks tick` (one task, highest priority first, respects capacity), or the human runs it |
| Start one task now | `jks start <task-id\|project/task-id>` |
| Cross-repo feature coordination | `jks feature new "<title>"`, `jks feature add <F-id> <project>/<task>`, `jks feature snapshot <F-id> <paths>...`, `jks feature show <F-id>`, `jks feature list`, `jks feature close <F-id>` |
| Adjust a ticket | `jks prio <ref> 1`, `jks note <ref> "<guidance>"`, `jks retry <ref> ["<guidance>"] [--fresh]`, `jks review <ref>`, `jks cancel <ref>` |
| One ticket in detail (with failure `kind` & `diagnostic`) | `jks show <ref> [--json]` |
| Brief is large or ambiguous | `jks role plan feature`, then create one task per `plan.json.tasks` entry |
| Bug, or a task rejected to the round limit | `jks role investigate <task-id>`, then `jks start` again |
| Task changes what users see | `jks role design <task-id>` before `jks start` |
| Answer an escalation | `jks answer <id> --text "..."` (becomes a note; the ticket is queued again) |
| Daily report | `jks report --hours 24` |

## Writing a task

`.jks/tasks/<id>/task.json` needs `id`, `title`, `goal`, `base_ref`, `scope.paths`, `acceptance`
(a list of `{"id": "A1", "text": "<observable, checkable result>"}` objects; plain strings are rejected by `jks queue`) and `limits.max_rounds`. Optional `agents.<role>` with `harness`
(`agy`, `codex` or `claude`), `model`, `effort` (worker also `efforts`, one per round, comma-separated)
picks who does this task; without it the machine's `JKS_<ROLE>_*` defaults apply. Add `"exercise": true` to a criterion that must be verified by running the product (an `exercise` command in `.jks/checks.json`), not by tests alone; a pass without that comes back as `needs_you`. Write each criterion as a result someone can observe, checkable with the commands in `.jks/project.md`; do not add criteria like "all tests pass" or name other commands, because the script gate already runs `.jks/checks.json`. Small, clear requests go straight to a ticket and
`jks queue`. Do not run the planner for them.

## When a task comes back

- `review` (approved, not merged): report the branch and commit. Merging is the human's step; after
  merging they run `jks close <ref>`.
- `needs_you`: run `jks show <ref> --json` to read `escalation.kind`, `escalation.diagnostic`, and
  `escalation.artifact_path`. Follow the bounded triage matrix in `agents/orchestrator.md` (max 1
  auto-remediation attempt per failure `kind`, never modify repo source code, and log
  `triage-attempted` / `triage-resolved` / `triage-escalated` via
  `jks state event --project <p> --task <t> --type <type> --kind <kind> --detail "..."`).
  For `product_decision` or `worker_blocked` ambiguity, relay the question with root cause and
  1-line options without guessing.
- `CLAIMED` or `AT_CAPACITY` from `jks start`: the task is already running, or the limit is reached. Wait.

## Decide yourself, and record it

For choices that are reversible and inside the brief, decide and record one line:
`jks state event --project <name> --type decision --detail "<what and why>"`.

Ask the human only for: irreversible actions (merge, deploy, delete, migrations), an open question
that changes scope, anything touching credentials or permissions, or a `needs_human` result.

## Turning lessons into structure

jks has no separate knowledge base. Lessons from `## Learned` in `impl-notes.md` appear on the
review page as `lesson` events. When a fact matters across future tickets:
- Machine-checkable rule: propose a `.jks/checks.json` entry to the human.
- Cross-repo interface agreement: put it in contract files snapshotted with `jks feature snapshot`.
- Short project constraint not visible from code: add a line to `.jks/project.md` (keep it short).
