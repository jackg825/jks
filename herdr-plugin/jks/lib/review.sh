#!/usr/bin/env bash
# review.sh <task-id>    One fresh-context reviewer. Prints approve | changes_requested | needs_human.
set -uo pipefail
task=${1:?}
dir=.jks/tasks/$task
. "$JKS_PLUGIN_ROOT/lib/common.sh"
JKS_TASK_FILE=$(cfg_file "tasks/$task/task.json")
export JKS_TASK_FILE
model=$(need_model reviewer) || exit 1
check_mode reviewer || exit 1
base=$(jq -er '.base_ref' "$JKS_TASK_FILE") || exit 1
git diff "$base"...HEAD > "$dir/diff.patch"
[ -e "$dir/review.json" ] && mv "$dir/review.json" "$dir/review.$(date +%H%M%S).json"
rm -f "$dir/unproven.md" "$dir/test-changes.feedback.md" "$dir/test-changes.missing"

prompt="Review task $task. Read $dir/task.json, then $dir/diff.patch (against $base). Do not read $dir/impl-notes.md. Give one result per acceptance id."
[ "$layout" = outside ] && prompt="$prompt $(outside_hint "$task")"
contract=$(st feature contract "$project/$task" 2>/dev/null)
cfeat=$(jq -r '.feature // empty' <<<"$contract" 2>/dev/null)
[ -n "$cfeat" ] && prompt="$prompt This ticket belongs to feature $cfeat: $dir/contract/ is its contract (hash $(jq -r '.hash[:12]' <<<"$contract")), the interface agreement shared with tickets in other repositories. The change must conform to it; a deviation is a blocker finding."
case $(jq -r '.status // empty' "$dir/fail-first.json" 2>/dev/null) in
  passes_on_base) prompt="$prompt The changed test files ($(jq -r '.files | join(", ")' "$dir/fail-first.json")) also pass on the base commit (see $dir/checks/fail-first.log), so check whether any test actually fails without this change." ;;
  no_test_changes) prompt="$prompt The diff adds or changes no file under the test paths in .jks/checks.json, so check which test covers each acceptance criterion." ;;
esac
tlist=$(jq -r 'map(.file) | join(", ")' "$dir/test-changes.json" 2>/dev/null)
[ -n "$tlist" ] && prompt="$prompt The diff modifies, renames or deletes existing test files ($tlist; removed line counts in $dir/test-changes.json). Return one test_changes entry per file: justified with the acceptance id that requires the change, or weakened with a major finding."
ex=$(jq -r '.exercise // empty | ([.commands[]? | "\(.name): `\(.run)`"] | join("; ")) + (if .notes then " (\(.notes))" else "" end)' "$(cfg_file checks.json)" 2>/dev/null)
[ -n "$ex" ] && prompt="$prompt To exercise the product you may run: $ex. Run each as \`bash .agents/plugins/jks/bin/run.sh <name> [arguments]\`: it runs from the worktree root and passes the arguments to the command as positional parameters."
eids=$(jq -r '[.acceptance[] | select(.exercise == true) | .id] | join(", ")' "$JKS_TASK_FILE")
[ -n "$eids" ] && prompt="$prompt Criteria $eids must be exercised: a pass needs evidence_level exercised, from running the product and observing the result."
adapter_run reviewer "$model" "$prompt" \
  "$dir/review.raw.json" "$JKS_PLUGIN_ROOT/schemas/review.schema.json" || exit 1
adapter_structured "$dir/review.raw.json" > "$dir/review.json" || exit 1

ran='((.command | type) == "string") and ((.command | gsub("\\s"; "")) != "")'
counted="(.severity == \"blocker\" or .severity == \"major\") and $ran"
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

ev=$(jq -r '[.acceptance[].evidence_level // "none"] | "exercised \(map(select(. == "exercised")) | length), test \(map(select(. == "test")) | length), none \(map(select(. == "none")) | length)"' "$dir/review.json")
echo "evidence: $ev" >&2
st event --project "$project" --task "$task" --type evidence-levels --detail "$ev" --evidence "$PWD/$dir/review.json" >/dev/null

jq -r --argjson tc "$(cat "$dir/test-changes.json" 2>/dev/null || echo '[]')" '
  (.test_changes // []) as $r
  | $tc[] | .file as $f | ([$r[] | select(.file == $f)] | last) as $e
  | if $e == null then empty elif $e.verdict != "justified" then "- [test \($f): \($e.verdict)] \($e.reason)" else empty end' \
  "$dir/review.json" > "$dir/test-changes.feedback.md"
[ -s "$dir/test-changes.feedback.md" ] || rm -f "$dir/test-changes.feedback.md"
jq -r --argjson tc "$(cat "$dir/test-changes.json" 2>/dev/null || echo '[]')" '
  [(.test_changes // [])[].file] as $r | $tc[] | select(.file | IN($r[]) | not) | .file' "$dir/review.json" > "$dir/test-changes.missing"
[ -s "$dir/test-changes.missing" ] || rm -f "$dir/test-changes.missing"

# The verdict is computed here, not taken from the model.
jq -er --slurpfile t "$JKS_TASK_FILE" --arg tbad "$([ -s "$dir/test-changes.feedback.md" ] && echo 1)" \
   --arg tmiss "$([ -s "$dir/test-changes.missing" ] && echo 1)" "
  ([.acceptance[].acceptance_id] | sort) as \$got | ([\$t[0].acceptance[].id] | sort) as \$want
  | [\$t[0].acceptance[] | select(.exercise == true) | .id] as \$ex
  | if \$got != \$want then \"needs_human\"
    elif any(.acceptance[]; .status == \"blocked\" or .status == \"not_run\") then \"needs_human\"
    elif any(.acceptance[]; .status == \"pass\" and (.acceptance_id | IN(\$ex[])) and .evidence_level != \"exercised\") then \"needs_human\"
    elif any(.acceptance[]; .status == \"pass\" and (($ran) | not)) then \"needs_human\"
    elif \$tmiss != \"\" then \"needs_human\"
    elif any(.acceptance[]; .status == \"fail\") or any(.findings[]; $counted) or \$tbad != \"\" then \"changes_requested\"
    else \"approve\" end" "$dir/review.json"
