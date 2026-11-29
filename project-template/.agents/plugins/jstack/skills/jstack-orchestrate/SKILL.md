---
name: jstack-orchestrate
description: >-
  Use when acting as the jstack orchestrator: to create and start tasks, read the
  board, handle escalations, produce the daily report and promote notes into the knowledge base.
---

# jstack orchestration

Every task is a ticket (`draft`, `queued`, `running`, `needs_you`, `review`, `done`, `cancelled`) and
runs the same pipeline on its own: worker, deterministic checks, one reviewer, repeated until approved
or the round limit is reached. You write tickets, queue them and handle what comes back.
`<ref>` is `<project>/<task>`, or just the task id inside the repo.

## Commands

| Need | Command |
|---|---|
| What is running, interrupted or waiting | `jstack board`, backlog `jstack task list --status draft,queued` |
| Create a ticket | `jstack new "<title>"`, fill `acceptance` and `scope.paths` in the printed task.json, `jstack queue <ref>` |
| Start queued work | `jstack tick` (one task, highest priority first, respects capacity), or the human runs it |
| Start one task now | `jstack start <task-id>` |
| Adjust a ticket | `jstack prio <ref> 1`, `jstack note <ref> "<guidance>"`, `jstack retry <ref> ["<guidance>"]`, `jstack cancel <ref>` |
| One ticket in detail | `jstack show <ref>` |
| Brief is large or ambiguous | `jstack role plan feature`, then create one task per `plan.json.tasks` entry |
| Bug, or a task rejected to the round limit | `jstack role investigate <task-id>`, then `jstack start` again |
| Task changes what users see | `jstack role design <task-id>` before `jstack start` |
| Answer an escalation | `jstack answer <id> --text "..."` (becomes a note; the ticket is queued again) |
| Daily report | `jstack report --hours 24` |
| Search earlier knowledge | `jstack kb search <words> --repo <name>`, `jstack kb map <repo>` |

## Writing a task

`.jstack/tasks/<id>/task.json` needs `id`, `title`, `goal`, `base_ref`, `scope.paths`, `acceptance`
(a list of `{"id": "A1", "text": "<observable, checkable result>"}` objects; plain strings are rejected by `jstack queue`) and `limits.max_rounds`. Optional `agents.<role>` with `harness`
(`agy`, `codex` or `claude`), `model`, `effort` (worker also `efforts`, one per round, comma-separated)
picks who does this task; without it the machine's `JSTACK_<ROLE>_*` defaults apply. Add `"exercise": true` to a criterion that must be verified by running the product (an `exercise` command in `.jstack/checks.json`), not by tests alone; a pass without that comes back as `needs_you`. Write each criterion as a result someone can observe, checkable with the commands in `.jstack/project.md`; do not add criteria like "all tests pass" or name other commands, because the script gate already runs `.jstack/checks.json`. Small, clear requests go straight to a ticket and
`jstack queue`. Do not run the planner for them.

## When a task comes back

- `review` (approved, not merged): report the branch and commit. Merging is the human's step; after
  merging they run `jstack close <ref>`.
- `needs_you`: relay the question from `jstack board` as it is. Do not guess the answer.
- `CLAIMED` or `AT_CAPACITY` from `jstack start`: the task is already running, or the limit is reached. Wait.

## Decide yourself, and record it

For choices that are reversible and inside the brief, decide and record one line:
`jstack state event --project <name> --type decision --detail "<what and why>"`.

Ask the human only for: irreversible actions (merge, deploy, delete, migrations), an open question
that changes scope, anything touching credentials or permissions, or a `needs_human` result.

## Knowledge base

After an approved task, read `.jstack/tasks/<id>/learned.md` in its worktree if the board shows a
`kb-proposal`. Promote only facts a future task could not see from the code:
`jstack kb add --type <pitfall|contract|flow|decision|runbook> --repos <a,b> --modules <repo/path,...>
--title "<fact>" --source <task-id> --status confirmed --verified "<how it was checked>" < note.md`.
A fact about how two repos talk to each other is a `contract` and lists both repos.
Notes from tasks that were not approved are not promoted.
A lesson that can be expressed as a command is proposed to the human as a `.jstack/checks.json` entry,
not only written down.
