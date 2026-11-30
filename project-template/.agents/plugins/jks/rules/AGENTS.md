# jks rules

- Files under `.jks/` are the only channel between agents. Nothing said in a terminal counts.
- Project commands and conventions are in `.jks/project.md`.
- If you cannot finish, write `BLOCKED: <reason>` as the first line of your output and stop.
- In any jks task role (`JKS_ROLE` set), never push, open or merge pull requests, deploy, or delete outside your worktree; a human does those. In an interactive session with the human present (`JKS_ROLE` unset), only push or open/merge PRs when explicitly requested or confirmed (never silently), and always confirm before destructive actions (force-push, hard reset, deploy, or hook bypass).
- Say what you verified and what you did not.
- Run one plain command per call. A command with `cd … &&`, a pipe into another program, `$?` or an environment prefix does not match the allowed list and is refused.
- Run a project command defined in `.jks/checks.json` (`commands` or `exercise.commands`) as
  `bash .agents/plugins/jks/bin/run.sh [--tail N | --full] <name> [arguments]`. It runs from the worktree root,
  passes the arguments to the command as positional parameters, prints the output (capped at 200 lines by default,
  saving longer output to a log file whose path it prints) and then `exit status: N`. `--tail N` keeps only the
  last N lines; `--full` prints all lines. With no name it lists the defined names.
