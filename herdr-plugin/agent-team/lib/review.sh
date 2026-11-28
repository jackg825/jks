#!/usr/bin/env bash
# review.sh <task-id>    One fresh-context reviewer. Prints approve | changes_requested | needs_human.
set -uo pipefail
task=${1:?}
dir=.team/tasks/$task
export TEAM_TASK_FILE="$PWD/$dir/task.json"
. "$TEAM_PLUGIN_ROOT/lib/common.sh"
model=$(need_model reviewer) || exit 1
base=$(jq -er '.base_ref' "$dir/task.json") || exit 1
git diff "$base"...HEAD > "$dir/diff.patch"
[ -e "$dir/review.json" ] && mv "$dir/review.json" "$dir/review.$(date +%H%M%S).json"

adapter_run reviewer "$model" \
  "Review task $task. Read $dir/task.json, then $dir/diff.patch (against $base). Do not read $dir/impl-notes.md. Give one result per acceptance id." \
  "$dir/review.raw.json" "$TEAM_PLUGIN_ROOT/schemas/review.schema.json" || exit 1
adapter_structured "$dir/review.raw.json" > "$dir/review.json" || exit 1

# The verdict is computed here, not taken from the model.
jq -er --slurpfile t "$dir/task.json" '
  ([.acceptance[].acceptance_id] | sort) as $got | ([$t[0].acceptance[].id] | sort) as $want
  | if $got != $want then "needs_human"
    elif any(.acceptance[]; .status == "blocked" or .status == "not_run") then "needs_human"
    elif any(.acceptance[]; .status == "fail") or any(.findings[]; .severity == "blocker" or .severity == "major") then "changes_requested"
    else "approve" end' "$dir/review.json"
