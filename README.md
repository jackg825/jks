# agent-team

A small harness that runs coding tickets through three steps: a worker, a deterministic script gate, and one
fresh-context reviewer. State lives outside the agents in SQLite and git, and the worker harness
(Claude Code, Codex or agy) is chosen per ticket.

Status: experimental. The Claude Code path has been run for real; the Codex and agy adapters have not.

![Control centre in Herdr App](docs/herdr-app-overview.png)

## Layout

| Path | What it is |
|---|---|
| `herdr-plugin/agent-team/bin/team` | the CLI: tickets, scheduling, the task pipeline, state and kb |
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
team new "Add a max length to slugify"   # writes .team/tasks/T-<n>/task.json as a draft
team queue T-1                            # after filling acceptance and scope.paths
team tick                                 # starts the highest-priority queued ticket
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
`$TEAM_HOME/worktrees/`. Merging is manual. `team review <ref>` reruns only the reviewer.
