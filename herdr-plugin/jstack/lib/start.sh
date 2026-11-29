#!/usr/bin/env bash
# jstack start <task-id>    Run from the project's main checkout. Needs .jstack/tasks/<id>/task.json.
set -euo pipefail
task=${1:?usage: jstack start <task-id>}
[[ $task =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$ ]] || { echo "bad task id" >&2; exit 2; }
cd "$(git rev-parse --show-toplevel)"
. "$JSTACK_PLUGIN_ROOT/lib/common.sh"
src=.jstack/tasks/$task
[ -s "$src/task.json" ] || { echo "missing $src/task.json" >&2; exit 2; }
base=$(jq -er '.base_ref' "$src/task.json")
st task add --project "$project" --task "$task" --title "$(jq -r '.title // ""' "$src/task.json")" \
  --repo-dir "$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")" >/dev/null
status=$(st task show "$project/$task" --json | jq -r '.task.status')
case $status in
  cancelled) echo "$project/$task is cancelled; reopen it with 'jstack task set $project/$task --status draft' first" >&2; exit 2 ;;
  done) echo "$project/$task is done (closed by you); create a new task with 'jstack new' instead" >&2; exit 2 ;;
esac
wt="${JSTACK_HOME:-$HOME/.local/share/jstack}/worktrees/$project/$task"
branch="jstack/$task"

if [ ! -d "$wt" ]; then
  mkdir -p "$(dirname "$wt")"
  if git show-ref --verify --quiet "refs/heads/$branch"; then
    git worktree add -q "$wt" "$branch"
  else
    git worktree add -q -b "$branch" "$wt" "$base"
  fi
fi
mkdir -p "$wt/.jstack/tasks/$task"
cp "$src"/task.json "$wt/.jstack/tasks/$task/"
[ -f "$src/design.md" ] && cp "$src/design.md" "$wt/.jstack/tasks/$task/"
[ -f "$src/investigate.json" ] && cp "$src/investigate.json" "$wt/.jstack/tasks/$task/"

run="bash '$JSTACK_PLUGIN_ROOT/bin/jstack' run-task $task"
if [ "${JSTACK_UI:-}" = herdr-app ] || { [ -n "${HC_TERMINAL_ID:-}" ] && [ "${HERDR_ENV:-}" != 1 ]; }; then
  root=$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")
  space=$(herdr-app ls | jq -r --arg f "$root" --arg n "$project" \
            '[.spaces[] | select(.folder == $f or .name == $n)][0].id // empty')
  argv=$(env | grep -E '^(JSTACK_[A-Z_]+|PATH)=' | jq -R . | jq -sc --arg jstack "$JSTACK_PLUGIN_ROOT/bin/jstack" --arg task "$task" \
           '["/usr/bin/env"] + . + ["bash", $jstack, "run-task", $task]')
  herdr-app do tab.new --name "$task" --folder "$wt" --argv "$argv" --focus false ${space:+--space "$space"} >/dev/null
  echo "STARTED $task in a Herdr tab, worktree $wt"
elif [ "${HERDR_ENV:-}" = 1 ]; then
  pane=$(herdr pane split --current --direction down --ratio 0.3 --cwd "$wt" --no-focus \
           --env JSTACK_ORCH_PANE="${HERDR_PANE_ID:-}" | jq -er '.result.pane.pane_id')
  herdr pane rename "$pane" "$task" >/dev/null
  herdr pane run "$pane" "$run" >/dev/null
  echo "STARTED $task in pane $pane, worktree $wt"
else
  echo "not inside herdr: running $task in the foreground, worktree $wt" >&2
  cd "$wt" && exec bash "$JSTACK_PLUGIN_ROOT/bin/jstack" run-task "$task"
fi
