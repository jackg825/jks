# jks rules

- Files under `.jks/` are the only channel between agents. Nothing said in a terminal counts.
- Project commands and conventions are in `.jks/project.md`.
- A worker that cannot finish writes `BLOCKED: <reason>` as the first line of `impl-notes.md` and stops.
- In any jks task role (`JKS_ROLE` set), never push, open or merge pull requests, deploy, or delete outside your worktree; a human does those. In an interactive session with the human present (`JKS_ROLE` unset), only push or open/merge PRs when explicitly requested or confirmed (never silently), and always confirm before destructive actions (force-push, hard reset, deploy, or hook bypass).
- Say what you verified and what you did not.
- Run one plain command per call. A command with `cd … &&`, a pipe into another program, `$?` or an environment prefix does not match the allowed list and is refused.
- Run a command named in `.jks/checks.json` as `bash .agents/plugins/jks/bin/run.sh [--tail N | --full] <name> [arguments]`;
  with no name it lists the names.
