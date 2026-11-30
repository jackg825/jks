# Project facts for jks

Replace every value in this file with this repository's own. The values shown are an example for a Flutter app.

## Commands

| Purpose | Command |
|---|---|
| Static analysis | `flutter analyze` |
| All tests | `flutter test` |
| One test file | `flutter test <path>` |

A command listed here must also be allowed in `.jks/settings/worker.json`, `reviewer.json` and `investigator.json`,
and in their Claude Code variants `claude-worker.json`, `claude-reviewer.json` and `claude-investigator.json`.
Headless roles do not run a command that is not allowed.
The `exercise` commands in `.jks/checks.json` are not run by the script gate; the reviewer runs them to drive the product,
so they must be allowed in `.jks/settings/reviewer.json` and `claude-reviewer.json`.

### Designing `checks.json` for this machine and repo

- Keep `commands[]` fast, deterministic, and within local OS limits. If tests need machine-specific env
  (such as a shared local test DB to avoid embedded-DB limits like macOS `SHMMNI=32`), configure those env
  vars or a project wrapper script in `checks.json` — not per-ticket in `task.json`.
- Split heavy or slow integration suites into `exercise.commands[]` (accepting `"$@"` for single-file runs)
  so only tickets with `"exercise": true` acceptance criteria trigger them.

## Conventions

- Commit message: `<type>(<scope>): <summary>` in English. Types: `feat`, `fix`, `refactor`, `test`, `chore`.
- Tests: `test/` mirrors `lib/`. Arrange, Act, Assert.

## Design system

- Tokens: `lib/theme/`
- Shared components: `lib/widgets/`
- Localization: `lib/l10n/*.arb`
