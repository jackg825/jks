#!/usr/bin/env bash
# jks start <task-id|project/task-id>    Start a task pipeline. Uses repo_dir from state.db when given
# <project>/<task-id>; otherwise runs from the project's main checkout.
set -euo pipefail
ref=${1:?usage: jks start <task-id|project/task-id>}
case $ref in
  */*)
    repo=$(python3 "$JKS_PLUGIN_ROOT/lib/jks_state.py" task show "$ref" --json 2>/dev/null | jq -r '.task.repo_dir // empty')
    [ -n "$repo" ] && [ -d "$repo" ] || { echo "jks start: cannot find repo for $ref" >&2; exit 2; }
    cd "$repo"
    task=${ref#*/} ;;
  *)
    task=$ref ;;
esac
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

preflight_claim() {
  JKS_TASK_FILE=$src/task.json
  export JKS_TASK_FILE
  local models
  models=$(role_var worker MODELS | tr -d ' ')
  if [ -n "$models" ]; then wmodel=${models%%,*}; else wmodel=$(need_model worker) || exit 2; fi
  need_model reviewer >/dev/null || exit 2
  check_mode worker && check_mode reviewer || exit 2
}

run="bash '$JKS_PLUGIN_ROOT/bin/jks' run-task $task"
if [ "${JKS_UI:-}" = herdr-app ] || { [ -n "${HC_TERMINAL_ID:-}" ] && [ "${HERDR_ENV:-}" != 1 ]; }; then
  preflight_claim
  root=$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")
  space=$(herdr-app ls | jq -r --arg f "$root" --arg n "$project" \
            '[.spaces[] | select(.folder == $f or .name == $n)][0].id // empty')
  rid=$(st run start --project "$project" --task "$task" --role worker --kind pipeline \
          --worktree "$wt" --harness "$(harness_of worker)" --model "$wmodel" \
          --stage starting --claim-task --lease-sec "${JKS_START_LEASE:-120}") || exit $?
  argv=$({ env | grep -E '^(JKS_[A-Z_]+|PATH)=' | grep -v -E '^JKS_(RUN_ID|TASK_FILE)=' || true; } | jq -R . | jq -sc \
           --arg jks "$JKS_PLUGIN_ROOT/bin/jks" --arg task "$task" --arg rid "JKS_RUN_ID=$rid" \
           '["/usr/bin/env"] + . + [$rid, "bash", $jks, "run-task", $task]')
  if ! herdr-app do tab.new --name "$task" --folder "$wt" --argv "$argv" --focus false ${space:+--space "$space"} >/dev/null; then
    st run release "$rid" --restore-status "$status" --reason "tab spawn failed" >/dev/null 2>&1 || true
    exit 1
  fi
  echo "STARTED $task in a Herdr tab, worktree $wt"
elif [ "${HERDR_ENV:-}" = 1 ]; then
  preflight_claim
  rid=$(st run start --project "$project" --task "$task" --role worker --kind pipeline \
          --worktree "$wt" --harness "$(harness_of worker)" --model "$wmodel" \
          --stage starting --claim-task --lease-sec "${JKS_START_LEASE:-120}") || exit $?
  if ! pane=$(herdr pane split --current --direction down --ratio 0.3 --cwd "$wt" --no-focus \
                --env JKS_ORCH_PANE="${HERDR_PANE_ID:-}" --env JKS_RUN_ID="$rid" | jq -er '.result.pane.pane_id'); then
    st run release "$rid" --restore-status "$status" --reason "pane spawn failed" >/dev/null 2>&1 || true
    exit 1
  fi
  herdr pane rename "$pane" "$task" >/dev/null || true
  if ! herdr pane run "$pane" "$run" >/dev/null; then
    st run release "$rid" --restore-status "$status" --reason "pane run failed" >/dev/null 2>&1 || true
    exit 1
  fi
  echo "STARTED $task in pane $pane, worktree $wt"
else
  echo "not inside herdr: running $task in the foreground, worktree $wt" >&2
  cd "$wt" && exec bash "$JKS_PLUGIN_ROOT/bin/jks" run-task "$task"
fi
