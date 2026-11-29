# jstack rules

- Files under `.jstack/` are the only channel between agents. Nothing said in a terminal counts.
- Project commands and conventions are in `.jstack/project.md`.
- If you cannot finish, write `BLOCKED: <reason>` as the first line of your output and stop.
- Never push, open or merge pull requests, deploy, or delete outside your worktree. A human does those.
- Say what you verified and what you did not.
- Run one plain command per call. A command with `cd … &&`, a pipe into another program, `$?` or an environment prefix does not match the allowed list and is refused.
