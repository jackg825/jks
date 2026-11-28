# Variant C: herdr Agent sidebar rows

No program. herdr already draws one Agent sidebar entry per pane. `lib/run-task.sh` reports
pane metadata on every stage change, so herdr can show the task, round and stage under each
task pane:

```bash
herdr pane report-metadata "$HERDR_PANE_ID" --source team --title "$task r$r $1" \
  --token task="$task" --token round="$r/$max" --token stage="$1"
herdr pane report-agent "$HERDR_PANE_ID" --source team --agent team --state "$state" ...
```

Stage values: `prepare`, `worker`, `checks`, `review`, `approved`, `needs_human`. The agent
state is `working`, `blocked` when the stage is `needs_human`, and `idle` when it is `approved`.

## Snippet

Add this to `~/.config/herdr/config.toml`. That file does not exist on this machine yet, so you
can create it with just this block:

```toml
[ui.sidebar.agents]
row_gap = 0
rows = [
  ["state_icon", "machine", "workspace", "tab"],
  [
    { token = "$task", bold = true },
    { token = "$round", dim = true },
    { token = "$stage", rules = [
      { equals = "review", fg = "#61afef", bold = true },
      { equals = "checks", fg = "#56b6c2" },
      { equals = "needs_human", fg = "#e5c07b", bold = true },
      { equals = "approved", fg = "#98c379" },
      { equals = "prepare", dim = true },
    ] },
  ],
  ["agent", { token = "state_text", rules = [
    { equals = "blocked", fg = "#e5c07b", bold = true },
    { starts_with = "blocked", fg = "#e5c07b", bold = true },
    { equals = "idle", dim = true },
  ] }],
]
```

With the snippet applied, a task pane should look roughly like this (colours not shown):

```
● shop-api · tab 1
T-14 · 2/3 · review          <- review in blue, bold
team · working
```

Panes that are not task panes have no `$task`, `$round` or `$stage` metadata. herdr removes
tokens that have no value, and removes a row once all of its tokens are gone, so those panes
keep the first and third rows only. Their layout is then the default
`[["state_icon", "machine", "workspace", "tab"], ["agent"]]` with `state_text` added.

Colours: the rules use 24-bit hex because herdr's `fg` field only accepts `#RGB` or `#RRGGBB`.
The values follow One Dark: blue for review (the stage that needs attention soon), cyan for
checks, amber for anything waiting on you, and green for approved. To match another theme,
change only the hex values.

## Apply

```bash
cp ~/.config/herdr/config.toml ~/.config/herdr/config.toml.bak 2>/dev/null || true
$EDITOR ~/.config/herdr/config.toml        # paste the [ui.sidebar.agents] block
herdr config check                          # expect "config: ok"
herdr server reload-config
```

If your config already has a `[ui.sidebar.agents]` table, merge the `rows` key into it instead of
adding a second table, because TOML rejects a table that is defined twice.

## Revert

```bash
mv ~/.config/herdr/config.toml.bak ~/.config/herdr/config.toml   # or delete the block / the file
herdr server reload-config
```

You can also remove only the `rows` line. herdr then goes back to its default Agent rows.

## What was verified and what is a guess

Verified:

- Key names, token syntax and rule syntax. These come from the herdr v0.9.5 docs: `configuration.mdx`
  under "Sidebar row layouts", and `config-reference.json`, which lists `ui.sidebar.agents.rows`.
  Both were fetched from `raw.githubusercontent.com/herdrdev/herdr/v0.9.5/...` through the index
  at https://herdr.dev/llms.txt. The same keys and the `$name` comment appear in the local
  `herdr --default-config`. Rules arrived in 0.9.0 and `hide` in 0.9.1, according to the local CHANGELOG.
- herdr 0.9.5 accepts the snippet. I wrote it to a scratch file and ran
  `HERDR_CONFIG_PATH=<scratch file> herdr config check`, which printed `config: ok` with exit 0.
  As a negative control, a rule with an unsupported `regex` condition was rejected with
  `data did not match any variant of untagged enum RawSidebarToken`. The user's real config was
  not read or changed.
- The docs state that `state_text` yields `idle`, `working`, `blocked`, `done` or `unknown`, that
  the first matching rule wins, and that unreported custom tokens disappear.
- `lib/run-task.sh` reports exactly the tokens `task`, `round` and `stage`, as shown above.

Not verified (guesses):

- How it looks in the live sidebar. Seeing it would mean loading the config into the running
  server with `herdr server reload-config`, and that reads the user's real config file, which
  this task did not touch.
- The exact `state_text` value while a display label is set. The docs say it "includes a reported
  display label when present", and `run-task.sh` does not set `--state-label`. My guess is that it
  stays plain `blocked`. The `starts_with = "blocked"` rule is a fallback in case herdr adds a suffix.
- The colour choices are taste, not anything herdr prescribes. Whether `dim` stays readable
  depends on the terminal theme.
