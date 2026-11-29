# jstack

A small harness that runs coding tickets through three steps: a worker, a deterministic script gate, and one
fresh-context reviewer. State lives outside the agents in SQLite and git, and the worker harness
(Claude Code, Codex or agy) is chosen per ticket.

使用指南（繁體中文）：[docs/GUIDE.zh-TW.md](docs/GUIDE.zh-TW.md)

Status: experimental. Claude Code and Codex have each run a whole ticket with a real model, rework included; with agy the worker has, the reviewer's structured output has not.

![Control centre in Herdr App](docs/herdr-app-overview.png)

## Layout

| Path | What it is |
|---|---|
| `herdr-plugin/agent-team/bin/jstack` | the CLI: tickets, scheduling, the task pipeline, state and kb (`bin/team` is the old name and still works) |
| `herdr-plugin/agent-team/lib/` | pipeline scripts, SQLite state (`team_state.py`), kb (`team_kb.py`), terminal overview (`overview.py`) |
| `herdr-plugin/agent-team/adapters/` | one adapter per harness |
| `herdr-app/` | control-centre mod for Herdr App and its installer |
| `project-template/` | files a project needs: `.team/` and the role definitions under `.agents/` |

## Requirements

`bash`, `git`, `jq`, `python3` (standard library only), and at least one harness CLI. For the panel:
Herdr App. The Herdr TUI plugin in `herdr-plugin/` still works without the app.

## Set up a project

```bash
cp -R project-template/.team project-template/.agents /path/to/project/
```

Fill in `.team/project.md` and `.team/checks.json`, then:

```bash
export PATH="$PWD/herdr-plugin/agent-team/bin:$PATH"
export TEAM_HARNESS=claude TEAM_WORKER_MODEL=claude-opus-5-5 TEAM_REVIEWER_MODEL=claude-opus-5-5
cd /path/to/project
jstack new "Add a max length to slugify"   # writes .team/tasks/T-<n>/task.json as a draft
jstack queue T-1                            # after filling acceptance and scope.paths
jstack tick                                 # starts the highest-priority queued ticket
```

## Control centre in Herdr App

```bash
herdr-app/install.sh --repo /path/to/project
herdr-app do layout.switch --name team
```

The panel lists what needs you first, expands a ticket in place, and has a review page with counts,
cost, time, tokens and the lessons workers reported.

## Ticket lifecycle

`draft → queued → running → needs_you | review → done | cancelled`

`review` means approved but not merged: the work is on branch `team/<task>` in a worktree under
`$TEAM_HOME/worktrees/`. Merging is manual. `jstack review <ref>` reruns only the reviewer.

## Gates

Optional fields; a ticket without them runs as before.

| Field | Effect |
|---|---|
| `limits.max_cost_usd` in task.json (default `TEAM_MAX_COST_USD`) | escalates once this run's cost reaches it; no worker or reviewer call starts past it. Cost counts within one run only. Codex and agy report no cost: with a cap set, a run on them records one `cost-unknown` event and continues |
| `agents.worker.models` (`"a,b"`) | model per round, the last one repeats; falls back to `agents.worker.model` / `TEAM_WORKER_MODEL` |
| `"tests": {"paths": ["tests/"], "run": "pytest {files}"}` in `.team/checks.json` | fail-first check: changed test files are run on the base commit; the outcome (`fails_on_base`, `passes_on_base`, `no_test_changes`, `not_configured`) is in `fail-first.json`, never fails the gate |
| `verify.fail_first: false` in task.json | skips the fail-first check for that ticket |
| `tests.paths` in `.team/checks.json` | pre-existing test files the branch modified, renamed or deleted are listed in `test-changes.json` with removed line counts; the reviewer must mark each `justified` or `weakened` in `test_changes`, a `weakened` file sends the work back and a file the reviewer left out goes to `needs_you`. Never fails the gate by itself |
| `"exercise": {"commands": [{"name": "e2e", "run": "..."}], "notes": "..."}` in `.team/checks.json` | not run by the gate; given to the reviewer as the allowed ways to run the product. Allow them in the reviewer settings |
| `"exercise": true` on an acceptance item | a `pass` whose `evidence_level` is not `exercised` goes to `needs_you`. Counts per evidence level (`exercised`, `test`, `none`) are recorded as an `evidence-levels` event |

Always on: a reviewer's `blocker`/`major` finding sends work back only with a `command`; the rest are
listed in `unproven.md` and on the ticket. Two rounds failing the same way ask the worker for a
`## Premise` section. A rerun on a branch with earlier work tells the worker to continue from it. The
review page lists checks and files that failed in two or more tickets. The gate also fails a
ticket whose added lines look like a key or token (AWS, GitHub, Slack, `sk-` keys, private keys),
whatever harness made the commit. It also fails a branch that changes `.team/checks.json`, `.team/settings/`
or anything under `.agents/plugins/agent-team/`.

## Tests

```bash
python3 -m unittest discover -s tests
```

Runs `tests/test_gates.py` (pipeline with a fake `claude`) and `tests/test_kb.py`.
