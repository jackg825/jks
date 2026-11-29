# Project facts for the agent team

jstack is the harness itself: a `jstack` CLI (bash + python) that runs tickets through worker, script gate and reviewer.

## Commands

| Purpose | Command |
|---|---|
| All tests | `python3 -m unittest discover -s tests` |
| One test class or method | `python3 tests/test_gates.py <TestClass>[.<test_method>]` |
| Syntax of one shell file | `/bin/bash -n <file>` |
| Try the CLI on throwaway state | `bash tests/try-team.sh [--home DIR] <jstack arguments>` |

A command listed here must also be allowed in `.team/settings/claude-worker.json` and `claude-reviewer.json`.

## Layout

- `herdr-plugin/agent-team/bin/jstack` is the entry point (`bin/team` is the old name and forwards to it); `lib/` holds the pipeline (`run-task.sh`, `checks.sh`, `review.sh`), state (`team_state.py`) and the knowledge base (`team_kb.py`); `adapters/` has one file per harness.
- `project-template/` is what a project copies. This repo's `.agents` is a symlink to `project-template/.agents`, so role prompts are edited there.
- `tests/test_gates.py` runs the real scripts against `tests/fixtures/bin/claude`, a fake model whose behaviour each test plans.

## Conventions

- Shell must parse and run under macOS `/bin/bash` 3.2: no associative arrays, no `mapfile`, no `case` inside `$(...)`.
- Terse code in the style already there. Comments only where the reason is not visible from the code.
- A new behaviour gets a stub-driven test in `tests/test_gates.py`: Arrange, Act, Assert, separated by blank lines.
- Never run the `jstack` command (or its old name `team`) directly: it would touch the real state directory. Use `tests/try-team.sh`.
- Commit message: one English sentence saying what changed, no prefix, for example "Fail the script gate when added lines look like a secret".
- Update `docs/GUIDE.zh-TW.md` (Traditional Chinese) and `README.md` when behaviour a user sees changes.
- Diagrams in `docs/` are hand-written SVG, laid out explicitly and checked by rendering a preview. A Mermaid `.mmd` file beside one is optional reference only: do not generate the SVG from it and do not treat it as the source.
