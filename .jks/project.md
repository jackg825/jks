# Project facts for jks

jks is the harness itself: a `jks` CLI (bash + compiled Rust `jks-core` binary) that runs tickets through worker, script gate and reviewer.

## Commands

| Purpose | Command |
|---|---|
| All tests | `bash .agents/plugins/jks/bin/run.sh --tail 30 tests` |
| Rust unit tests | `bash .agents/plugins/jks/bin/run.sh rust-test` |
| Some tests | `bash .agents/plugins/jks/bin/run.sh pipeline tests.test_gates.<TestClass>[.<test_method>]` |
| Syntax of every shell file | `bash .agents/plugins/jks/bin/run.sh syntax` |
| No bash-4-only syntax | `bash .agents/plugins/jks/bin/run.sh bash3` |
| JSON files | `bash .agents/plugins/jks/bin/run.sh json` |
| Try the CLI on throwaway state | `bash .agents/plugins/jks/bin/run.sh cli [--home DIR] <jks arguments>` |

`run.sh` runs a command named in `.jks/checks.json`, from the worktree root, and ends with its exit status. Add a command there instead of composing a shell line.

## Layout

- `herdr-plugin/jks/bin/jks` is the entry point; `herdr-plugin/jks/build.sh` builds the Rust `jks-core` binary (`rust/`) to `herdr-plugin/jks/bin/jks-core`; `lib/` holds the pipeline (`run-task.sh`, `checks.sh`, `review.sh`); `adapters/` has one file per harness.
- `rust/` holds `jks-core`: SQLite state store (`rusqlite` bundled), Herdr App UI snapshots, PreToolUse guard helpers, and the optional resident scheduler/IPC daemon (`jks daemon`).
- Projects copy `project-template/`. Edit shared role prompts in `project-template/.agents/plugins/jks/`, the target of this repo's `.agents/plugins/jks` symlink.
- `tests/test_gates.py` runs the real scripts against `tests/fixtures/bin/claude`, a fake model whose behaviour each test plans.

## Conventions

- Shell must parse and run under macOS `/bin/bash` 3.2: no associative arrays, no `mapfile`, no `case` inside `$(...)`.
- Terse code in the style already there. Comments only where the reason is not visible from the code.
- A new behaviour gets a stub-driven test in the fitting `tests/test_*.py` module: Arrange, Act, Assert, separated by blank lines.
- Never run the `jks` command directly: it would touch the real state directory. Use `run.sh cli`.
- Commit message: one English sentence saying what changed, no prefix, for example "Fail the script gate when added lines look like a secret".
- Update `docs/GUIDE.zh-TW.md` (Traditional Chinese) and `README.md` when behaviour a user sees changes.
- Diagrams in `docs/` are hand-written SVG, checked by rendering a preview; never generate them from a Mermaid `.mmd`.
