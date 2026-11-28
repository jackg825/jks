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
rm -f "$dir/unproven.md"

prompt="Review task $task. Read $dir/task.json, then $dir/diff.patch (against $base). Do not read $dir/impl-notes.md. Give one result per acceptance id."
case $(jq -r '.status // empty' "$dir/fail-first.json" 2>/dev/null) in
  passes_on_base) prompt="$prompt The changed test files ($(jq -r '.files | join(", ")' "$dir/fail-first.json")) also pass on the base commit (see $dir/checks/fail-first.log), so check whether any test actually fails without this change." ;;
  no_test_changes) prompt="$prompt The diff adds or changes no file under the test paths in .team/checks.json, so check which test covers each acceptance criterion." ;;
esac
adapter_run reviewer "$model" "$prompt" \
  "$dir/review.raw.json" "$TEAM_PLUGIN_ROOT/schemas/review.schema.json" || exit 1
adapter_structured "$dir/review.raw.json" > "$dir/review.json" || exit 1

counted='(.severity == "blocker" or .severity == "major") and ((.command | type) == "string") and ((.command | gsub("\\s"; "")) != "")'
jq -r "[.findings[] | select((.severity == \"blocker\" or .severity == \"major\") and (($counted) | not))]
       | if length > 0 then \"# Unproven (reviewer did not run anything)\n\",
         (.[] | \"- [\(.severity)] \(.file):\(.line // \"?\") \(.summary)\n  \(.evidence)\") else empty end" \
  "$dir/review.json" > "$dir/unproven.md"
n=$(grep -c '^- \[' "$dir/unproven.md")
if [ "$n" -gt 0 ]; then
  st event --project "$project" --task "$task" --type unproven-findings --detail "$n unproven blocker/major findings" --evidence "$PWD/$dir/unproven.md" >/dev/null
else
  rm -f "$dir/unproven.md"
fi
files=$(jq -r "[.findings[] | select($counted) | .file] | unique | join(\" \")" "$dir/review.json")
[ -n "$files" ] && st event --project "$project" --task "$task" --type counted-findings --detail "$files" --evidence "$PWD/$dir/review.json" >/dev/null

# The verdict is computed here, not taken from the model.
jq -er --slurpfile t "$dir/task.json" "
  ([.acceptance[].acceptance_id] | sort) as \$got | ([\$t[0].acceptance[].id] | sort) as \$want
  | if \$got != \$want then \"needs_human\"
    elif any(.acceptance[]; .status == \"blocked\" or .status == \"not_run\") then \"needs_human\"
    elif any(.acceptance[]; .status == \"fail\") or any(.findings[]; $counted) then \"changes_requested\"
    else \"approve\" end" "$dir/review.json"
