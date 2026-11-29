#!/usr/bin/env bash
# jks role <plan|investigate|design> <task-id|feature>    Optional roles, run once, on demand.
# Prints ready | needs_human. Run from the checkout that holds the input files.
set -uo pipefail
kind=${1:?} id=${2:?}
cd "$(git rev-parse --show-toplevel)" || exit 1
. "$JKS_PLUGIN_ROOT/lib/common.sh"
if [ "$id" = feature ]; then dir=.jks/feature; else dir=.jks/tasks/$id; fi
[ "$layout" = outside ] && dir=$cfg_dir/${dir#.jks/}
if [ "$id" != feature ]; then JKS_TASK_FILE=$(cfg_file "tasks/$id/task.json"); export JKS_TASK_FILE; fi
case $kind in
  plan)        role=planner;      input=brief.json; out=plan.json ;;
  investigate) role=investigator; input=task.json;  out=investigate.json ;;
  design)      role=designer;     input=task.json;  out=design.md ;;
  *) echo "unknown role: $kind" >&2; exit 2 ;;
esac
[ -s "$dir/$input" ] || { echo "missing $dir/$input" >&2; exit 2; }
model=$(need_model "$role") || exit 2
check_mode "$role" || exit 2
[ -e "$dir/$out" ] && mv "$dir/$out" "$dir/$(date +%Y%m%dT%H%M%S)-$out"
kb context --project "$project" --task-file "$dir/$input" > "$dir/kb.md" 2>/dev/null || true
hint=""; [ -s "$dir/kb.md" ] && hint=" $dir/kb.md has notes from earlier work; verify them before relying on them."

if [ "$kind" = design ]; then
  adapter_run "$role" "$model" "Read $dir/$input and write $dir/design.md.$hint" "$dir/$kind.raw.json" || exit 1
  adapter_ok "$dir/$kind.raw.json" && [ -s "$dir/design.md" ] || { echo needs_human; exit 0; }
  head -n 1 "$dir/design.md" | grep -q '^BLOCKED:' && { echo needs_human; exit 0; }
  echo ready; exit 0
fi
adapter_run "$role" "$model" "Read $dir/$input and act as '$role'.$hint" "$dir/$kind.raw.json" \
  "$JKS_PLUGIN_ROOT/schemas/$kind.schema.json" || exit 1
adapter_structured "$dir/$kind.raw.json" > "$dir/$out" || exit 1
case $kind in
  plan)        jq -er 'if (.open_questions | length) > 0 then "needs_human" else "ready" end' "$dir/$out" ;;
  investigate) jq -er 'if .reproduced and (.root_cause.confidence | IN("high", "medium")) then "ready" else "needs_human" end' "$dir/$out" ;;
esac
