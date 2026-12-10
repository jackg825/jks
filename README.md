# jks

A small harness that runs coding tickets through three steps: a worker, a deterministic script gate, and one
fresh-context reviewer. State lives outside the agents in SQLite and git, and the worker harness
(Claude Code, Codex or agy) is chosen per ticket.

使用指南（繁體中文）：[docs/GUIDE.zh-TW.md](docs/GUIDE.zh-TW.md)

Status: experimental. Claude Code, Codex, and `agy` have each run a whole ticket end-to-end with a real model (including rework and structured review; `agy` verified under the final outside-layout `matcher: "*"` guard).

## Documentation

HTML guides are hosted via [GitHub Pages](https://jackg825.github.io/jks/) (or open `docs/*.html` locally after cloning):

| Topic | English (Web) | 繁體中文 (Web) | Markdown |
|---|---|---|---|
| Operational guide (`jks` + Herdr + work-machine isolation) | [GUIDE.en.html](https://jackg825.github.io/jks/GUIDE.en.html) | [GUIDE.zh-TW.html](https://jackg825.github.io/jks/GUIDE.zh-TW.html) | [docs/GUIDE.zh-TW.md](docs/GUIDE.zh-TW.md) |
| Final harness architecture overview (trees, diagrams, axioms) | [first-principles-harness-design.en.html](https://jackg825.github.io/jks/first-principles-harness-design.en.html) | [first-principles-harness-design.zh-TW.html](https://jackg825.github.io/jks/first-principles-harness-design.zh-TW.html) | — |
| Design rationale, falsified assumptions & evidence brief | [design-rationale-and-evidence.en.html](https://jackg825.github.io/jks/design-rationale-and-evidence.en.html) | [design-rationale-and-evidence.zh-TW.html](https://jackg825.github.io/jks/design-rationale-and-evidence.zh-TW.html) | — |
| Design evolution record (turning points & 3 red-team reviews) | [harness-design-journey.en.html](https://jackg825.github.io/jks/harness-design-journey.en.html) | [harness-design-journey.zh-TW.html](https://jackg825.github.io/jks/harness-design-journey.zh-TW.html) | — |
| ADR 001: Minimal, adaptable harness & three-role convergence | — | — | [docs/decisions/001-harness-design-principles.md](docs/decisions/001-harness-design-principles.md) |

![Control centre in Herdr App](docs/herdr-app-overview.png)

## Layout

| Path | What it is |
|---|---|
| `herdr-plugin/jks/bin/jks` | the CLI: tickets, scheduling, the task pipeline, state, and resident daemon |
| `rust/` | compiled Rust engine (`jks-core`, bundled SQLite): state store, Herdr App UI snapshots, PreToolUse guard helpers, and resident scheduler/Unix IPC daemon (`jks daemon`) |
| `herdr-plugin/jks/lib/` | pipeline scripts (`run-task.sh`, `checks.sh`, `review.sh`, `start.sh`), `jks-core` lookup (`core.sh`), silencer scanner (`silencers.sh`) |
| `herdr-plugin/jks/adapters/` | one adapter per harness (`agy`, `claude`, `codex`) |
| `plugins/` | standalone global `agy` plugins: `jks-guard` (default-deny role guard) and `first-principles` (5 axioms + interactive `record-decision` skill) |
| `herdr-app/` | control-centre mod for [Herdr App](https://herdr.dev) (currently Traditional Chinese UI) and its installer |
| `project-template/` | starter files a project copies (ships with a Flutter example to replace with your project's commands): `.jks/` and role definitions under `.agents/` |
| `docs/` | bilingual HTML/Markdown guides, architecture diagrams, and GitHub Pages entry (`index.html`) |
| `tests/` | stub-driven Python `unittest` suite and fake harness binaries (dev/test only; no Python required at runtime) |

## Requirements

macOS or Linux (`bash` 3.2+, `git`, `jq`, and Rust `cargo` 1.78+ to build `jks-core`), plus at least one supported harness CLI: Claude Code (`claude`), Codex CLI (`codex`), or Antigravity CLI (`agy`). Runtime requires no Python. For the optional control-centre panel: [Herdr App](https://herdr.dev).

Build `jks-core` once after cloning (or pulling Rust changes):

```bash
bash herdr-plugin/jks/build.sh --install
```

This compiles `rust/` in release mode to `herdr-plugin/jks/bin/jks-core` (and `--install` copies it to `$JKS_HOME/bin/jks-core` for standalone `plugins/jks-guard` hooks). `herdr-app/install.sh` and `jks setup` run `build.sh --if-stale --install` automatically, rebuilding and syncing `jks-core` whenever `rust/` sources are newer than the compiled binary (and noting if a running `jks daemon` should be restarted).

## Set up a project

```bash
cp -R project-template/.jks project-template/.agents /path/to/project/
```

This is the in-repository layout: `.jks/` and `.agents/plugins/jks/` are committed with the project.

To keep the repository free of jks files instead (no `.jks/`, no `.agents/plugins/jks/`, no `.gitignore`
change), use the outside layout:

```bash
herdr-plugin/jks/bin/jks setup --repo /path/to/project
```

`jks setup` creates `$JKS_HOME/projects/<project>/` with `checks.json`, `project.md` and `settings/` from
`project-template/.jks/` and leaves the repository untouched (`git status --porcelain` stays empty).
`<project>` is the main checkout's folder name. Where each file lives in that layout:

| What | Where |
|---|---|
| checks, project notes, per-role settings | `$JKS_HOME/projects/<project>/checks.json`, `project.md`, `settings/` |
| tickets | `$JKS_HOME/projects/<project>/tasks/<task>/task.json` |
| roles, rules, hooks, `run.sh` | `project-template/.agents/plugins/jks/` of the jks installation (override with `JKS_TEMPLATE`) |
| per-round output (notes, review, `run.log`) | `.jks/tasks/<task>/` in the ticket worktree |

The ticket worktree gets working copies of `checks.json`, `project.md`, the ticket and
`.agents/plugins/jks/bin/run.sh`, so prompts name only paths inside it; `jks start` adds `/.jks/` and
`/.agents/plugins/jks/` to the repository's `.git/info/exclude` so they are never tracked or committed.
The gate, the settings, the role prompts, `run.sh` and the ticket a run enforces are always read from
outside the repository; edited copies are restored before the next round and before review, and a
changed ticket copy still fails the gate. When both layouts exist, the outside one is used and
`jks start` prints the directory. The outside layout was tested with fake `claude`, `codex` and `agy`
binaries (a whole ticket each), plus one real-model `agy` (`gemini-4-neon-medium`) ticket end-to-end
(including structured review). For `agy` in the outside layout, `agy.sh` injects the role prompt and
`rules/AGENTS.md` from outside the worktree without `--agent` and omits `plugin.json` from the worktree
copy; mount `plugins/jks-guard` (and optionally `plugins/first-principles`) via
`~/.gemini/config/plugins.json` using an absolute path to a stable copy of `<jks>/plugins` (on
`agy 1.5.20`, `~/` in `plugins.json` is not expanded; copy `plugins/` out of an active dev checkout if
you switch branches on `jks`). `plugins/jks-guard` enforces default-deny per-role tool allowlists,
worktree/protected-path bounds, and shell guards when `JKS_ROLE` is set.

Fill in `project.md` and `checks.json` (in `.jks/` or in `$JKS_HOME/projects/<project>/`), then:

```bash
export PATH="$PWD/herdr-plugin/jks/bin:$PATH"
export JKS_HARNESS=claude JKS_WORKER_MODEL=claude-opus-5-5 JKS_REVIEWER_MODEL=claude-opus-5-5
cd /path/to/project
jks new "Add a max length to slugify"   # writes tasks/T-<n>/task.json as a draft and prints its path
jks queue T-1                            # after filling acceptance and scope.paths
jks tick                                 # starts the highest-priority queued ticket
```

## Control centre in Herdr App

```bash
herdr-app/install.sh --repo /path/to/project
herdr-app do layout.switch --name jks
```

The panel lists what needs you first, expands a ticket in place, and has a review page with counts,
cost, time, tokens and the lessons workers reported.

## Ticket lifecycle

`draft → queued → running ⇄ paused | needs_you | review → done | cancelled`

`review` means approved but not merged: the work is on branch `jks/<task>` in a worktree under
`$JKS_HOME/worktrees/`. Merging is manual. `jks pause <ref>` cleanly stops an active or queued ticket
without escalating, keeping its worktree and saved agent session (`conversation_id`); `jks resume <ref>`
queues it again with the saved session (pass `--fresh` to drop the session and continue from the branch).
`jks review <ref>` reruns only the reviewer.

When a run escalates (`needs_you`), `run-task.sh` classifies the failure `kind` (`quota_rate_limit`,
`harness_config`, `permission_denied`, `gate_misconfig`, `check_failed`, `worker_blocked`, `review_failed`,
`cost_cap`, `interrupted`, `harness_error`) and stores a redacted, bounded diagnostic excerpt in `state.db` (`jks show <ref> --json`).
In Herdr App (`hc`) and `herdr` modes, `jks orch` (supports `agy`, `claude`, and `codex`) registers its terminal/pane in `state.db` so `tell()` wakes
the orchestrator on `needs_you` and `approved`; pass `--feature <F-id>` or `--global` to launch the
orchestrator outside any single repository (loading `$JKS_HOME/settings/orchestrator.json` with template
fallback, injecting feature/repo/board context, and routing member-repo wakeups), and pass `--mode accept-edits|auto|plan`
or `--dangerously-skip-permissions` (or `JKS_ORCHESTRATOR_MODE`) to configure approval mode (`agy` enforces `jks-guard` write bounds and
exports `JKS_SETTINGS` allowlists in `auto`/`bypass`; `claude` enforces write bounds via `claude-orch-guard.sh` PreToolUse hook across all modes;
`codex` constrains writable roots via `-C` to `$JKS_HOME/projects` or `<cfg_dir>`, maps `auto` to `--approve-for-me`, reads the current board in `plan` without reconciling expired leases, and maps bypass to `--dangerously-bypass-approvals-and-sandbox`). `jks watch [--since <id>] [--feature <F-id>] [--json] [--once]` streams new events
from a cursor. `jks start [<project>/]<task>` claims the ticket synchronously before async tab/pane launch so back-to-back
`jks tick` calls never double-start the same ticket.

For continuous background scheduling and serialized high-concurrency SQLite writes without manual `jks tick`,
start the optional resident daemon:

```bash
jks daemon start [--dispatch-interval 2] [--no-dispatch]
jks daemon status [--json]
jks daemon stop
```

When running, `jks` state/UI commands transparently route over `$JKS_HOME/jksd.sock` (instant `watch` event push,
serialized WAL writes, detached `setsid`/`killpg` process groups); when stopped (or with `JKS_NO_DAEMON=1`),
`jks-core` transparently falls back to direct local SQLite access.

## Gates

Optional fields; a ticket without them runs as before.

| Field | Effect |
|---|---|
| `limits.max_cost_usd` in task.json (default `JKS_MAX_COST_USD`) | escalates once this run's cost reaches it; no worker or reviewer call starts past it. Cost carries across pause/resume; `retry` starts fresh. Codex and agy report no cost: with a cap set, a run on them records one `cost-unknown` event and continues |
| `agents.worker.models` (`"a,b"`) | model per round, the last one repeats; falls back to `agents.worker.model` / `JKS_WORKER_MODEL` |
| `"tests": {"paths": ["tests/"], "run": "pytest {files}"}` in `.jks/checks.json` | fail-first check: changed test files are run on the base commit; the outcome (`fails_on_base`, `passes_on_base`, `no_test_changes`, `not_configured`) is in `fail-first.json`, never fails the gate |
| `verify.fail_first: false` in task.json | skips the fail-first check for that ticket |
| `tests.paths` in `.jks/checks.json` | pre-existing test files the branch modified, renamed or deleted are listed in `test-changes.json` with removed line counts; the reviewer must mark each `justified` or `weakened` in `test_changes`, a `weakened` file sends the work back and a file the reviewer left out goes to `needs_you`. Never fails the gate by itself |
| `"exercise": {"commands": [{"name": "e2e", "run": "..."}], "notes": "..."}` in `.jks/checks.json` | not run by the gate; given to the reviewer as the allowed ways to run the product, through the run script below |
| `"exercise": true` on an acceptance item | a `pass` whose `evidence_level` is not `exercised` goes to `needs_you`. Counts per evidence level (`exercised`, `test`, `none`) are recorded as an `evidence-levels` event |

Always on: an acceptance `pass` without a `command` goes to `needs_you`. A reviewer's `blocker`/`major` finding
sends work back only with a `command`; the rest are listed in `unproven.md` and on the ticket. When two
consecutive rounds have the same failure, the next round starts a fresh worker session and asks for a
`## Premise` section. For a failing project check, jks needs a recognizable error and matching output from both runs.
If the output cannot identify the failure, the worker keeps its session.
Set `JKS_FRESH_REWORK=1` to start fresh on every rework round. A fresh worker gets the branch diff
and prior `impl-notes` as starting points. The
review page lists checks and files that failed in two or more tickets. The gate also fails a
ticket whose added lines look like a key or token (AWS, GitHub, Slack, `sk-` keys, private keys),
or whose added code lines (including renamed and non-ASCII files) introduce inline lint/type/test
silencers (`eslint-disable`, `@ts-ignore`, `// ignore:`, `# noqa`, `# type: ignore`, `pylint: disable`,
`@SuppressWarnings`, `pytest.mark.skip`/`xfail`, `@unittest.skip(`, Dart `@Skip(` / `skip: true`,
`it.skip(`, `t.Skip(`, `//nolint`, `#[allow(` — inline code directives only, not config files like
`.json`, `analysis_options.yaml`, `pyproject.toml`, or `.eslintrc.yml`; opt out with
`verify.allow_silencers: true` in `task.json` or `"silencers": false` in `checks.json`; reuse
standalone in git `pre-commit` via `herdr-plugin/jks/lib/silencers.sh --staged`),
whatever harness made the commit. It also fails a branch that changes `.jks/checks.json`, `.jks/settings/`
or anything under `.agents/plugins/jks/`; in the outside layout, any path under `.jks/` as well.

## Running project commands

The worker selects checks relevant to its changes. The gate runs every entry in `commands` after
handoff. The reviewer runs the product for criteria marked `exercise: true` or when tests alone
cannot demonstrate the result. To run a configured command, workers and reviewers use:

```bash
bash .agents/plugins/jks/bin/run.sh [--tail N | --full] <name> [arguments]
```

- It looks `<name>` up in `commands` and then `exercise.commands` of the main checkout's
  `.jks/checks.json` (outside layout: `$JKS_HOME/projects/<project>/checks.json`), so a task branch
  cannot change what runs.
- It runs the command with `bash -c` from the worktree root, whatever directory it is called from.
- Further arguments reach the command as positional parameters: write `"$@"` (or `$1`, `"${@:-default}"`)
  in `run` where they belong, for example `"run": "bash tests/try-jks.sh \"$@\""`. They are passed as
  separate arguments, so `$(…)` or `;` inside one is not executed by the script.
- It prints the command output, then `exit status: N`, and exits with N. Output longer than
  `JKS_RUN_MAX_LINES` (default `200`, `0` disables) is truncated to the last N lines and the full output
  is saved to `.jks/tasks/.run-logs/` (falling back to a temp file when read-only) with its path printed.
  `--tail N` keeps only the last N lines before that status line; `--full` prints all lines.
- With no name, or a name that is not defined, it lists the defined names, runs nothing and exits 2.

The worker and reviewer settings allow this script, so a command defined in `checks.json`
no longer needs its own entry in the settings allow lists, and roles never compose `cd … &&`, pipes or
`echo $?`.

## Tests

```bash
python3 -m unittest discover -s tests
```

Runs `tests/test_gates.py` (pipeline with a fake `claude`), `tests/test_run_script.py` (the run script)
and the other `tests/test_*.py` modules.

## License

[MIT](LICENSE)
