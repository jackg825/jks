#!/usr/bin/env bash
# jks start <task-id>    Run from the project's main checkout. Needs tasks/<id>/task.json in the project's jks
# directory: $JKS_HOME/projects/<project>/ when it exists, else .jks/ in the repo.
set -euo pipefail
task=${1:?usage: jks start <task-id>}
[[ $task =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$ ]] || { echo "bad task id" >&2; exit 2; }
cd "$(git rev-parse --show-toplevel)"
. "$JKS_PLUGIN_ROOT/lib/common.sh"
if [ "$layout" = outside ]; then
  echo "jks: project files in $cfg_dir (outside the repository), plugin files in $plugin_dir" >&2
  [ -d "$main_dir/.jks" ] && echo "jks: $main_dir/.jks is not used while $cfg_dir exists" >&2
  [ -d "$plugin_dir" ] || { echo "missing the jks plugin files ($plugin_dir); set JKS_TEMPLATE to the project-template directory of your jks checkout" >&2; exit 2; }
else
  echo "jks: project files in $cfg_dir" >&2
fi
src=$cfg_dir/tasks/$task
[ -s "$src/task.json" ] || { echo "missing $src/task.json" >&2; exit 2; }
base=$(jq -er '.base_ref' "$src/task.json")
st task add --project "$project" --task "$task" --title "$(jq -r '.title // ""' "$src/task.json")" \
  --repo-dir "$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")" >/dev/null
status=$(st task show "$project/$task" --json | jq -r '.task.status')
case $status in
  cancelled) echo "$project/$task is cancelled; reopen it with 'jks task set $project/$task --status draft' first" >&2; exit 2 ;;
  done) echo "$project/$task is done (closed by you); create a new task with 'jks new' instead" >&2; exit 2 ;;
  paused) echo "$project/$task is paused; resume it with 'jks resume $project/$task' first" >&2; exit 2 ;;
esac
st feature contract "$project/$task" >/dev/null || exit 2
wt="${JKS_HOME:-$HOME/.local/share/jks}/worktrees/$project/$task"
branch="jks/$task"

if [ ! -d "$wt" ]; then
  mkdir -p "$(dirname "$wt")"
  if git show-ref --verify --quiet "refs/heads/$branch"; then
    git worktree add -q "$wt" "$branch"
  else
    git worktree add -q -b "$branch" "$wt" "$base"
  fi
fi
mkdir -p "$wt/.jks/tasks/$task"
cp "$src"/task.json "$wt/.jks/tasks/$task/"
[ -f "$src/design.md" ] && cp "$src/design.md" "$wt/.jks/tasks/$task/"
[ -f "$src/investigate.json" ] && cp "$src/investigate.json" "$wt/.jks/tasks/$task/"
sync_copies "$wt"

run="bash '$JKS_PLUGIN_ROOT/bin/jks' run-task $task"
if [ "${JKS_UI:-}" = herdr-app ] || { [ -n "${HC_TERMINAL_ID:-}" ] && [ "${HERDR_ENV:-}" != 1 ]; }; then
  root=$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")
  space=$(herdr-app ls | jq -r --arg f "$root" --arg n "$project" \
            '[.spaces[] | select(.folder == $f or .name == $n)][0].id // empty')
  argv=$(env | grep -E '^(JKS_[A-Z_]+|PATH)=' | jq -R . | jq -sc --arg jks "$JKS_PLUGIN_ROOT/bin/jks" --arg task "$task" \
           '["/usr/bin/env"] + . + ["bash", $jks, "run-task", $task]')
  herdr-app do tab.new --name "$task" --folder "$wt" --argv "$argv" --focus false ${space:+--space "$space"} >/dev/null
  echo "STARTED $task in a Herdr tab, worktree $wt"
elif [ "${HERDR_ENV:-}" = 1 ]; then
  pane=$(herdr pane split --current --direction down --ratio 0.3 --cwd "$wt" --no-focus \
           --env JKS_ORCH_PANE="${HERDR_PANE_ID:-}" | jq -er '.result.pane.pane_id')
  herdr pane rename "$pane" "$task" >/dev/null
  herdr pane run "$pane" "$run" >/dev/null
  echo "STARTED $task in pane $pane, worktree $wt"
else
  echo "not inside herdr: running $task in the foreground, worktree $wt" >&2
  cd "$wt" && exec bash "$JKS_PLUGIN_ROOT/bin/jks" run-task "$task"
fi
