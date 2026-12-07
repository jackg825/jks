# Project facts for jks

Replace every value in this file with this repository's own. The values shown are an example for a Flutter app.

## Commands

| Purpose | Command |
|---|---|
| Static analysis | `flutter analyze` |
| All tests | `flutter test` |
| One test file | `flutter test <path>` |

Roles run a command named in `.jks/checks.json` through `bash .agents/plugins/jks/bin/run.sh <name>`, which the role
settings already allow; a command run any other way must be in the role's allow list or it is refused.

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
