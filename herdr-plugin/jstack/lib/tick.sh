#!/usr/bin/env bash
# jstack tick    One scheduling step: start the highest-priority queued task, if capacity allows. Safe for cron.
set -uo pipefail
st() { python3 "$JSTACK_PLUGIN_ROOT/lib/jstack_state.py" "$@"; }
next=$(st task next --json 2>/dev/null); rc=$?
case $rc in
  0) ;;
  3) echo "tick: nothing queued"; exit 0 ;;
  6) echo "tick: at capacity, nothing started"; exit 0 ;;
  *) echo "tick: task next failed (exit $rc)" >&2; exit 1 ;;
esac
ref=$(jq -r '.ref' <<<"$next") task=$(jq -r '.task' <<<"$next") repo=$(jq -r '.repo_dir // empty' <<<"$next")
park() {
  st task set "$ref" --force --status draft --detail "tick: $1" >/dev/null
  echo "tick: $ref not started: $1; moved back to draft" >&2
  exit 1
}
[ -n "$repo" ] && [ -d "$repo" ] || park "repo_dir '${repo:-unset}' is missing"
cd "$repo" || park "cannot cd to $repo"
echo "tick: starting $ref in $repo"
bash "$JSTACK_PLUGIN_ROOT/bin/jstack" start "$task"; rc=$?
case $rc in
  0|4) echo "tick: $ref exited $rc" ;;
  5|6) echo "tick: $ref not started (exit $rc: claimed or at capacity)" ;;
  2) park "jstack start refused it (exit 2), see the output above" ;;
  *) echo "tick: $ref exited $rc" >&2; exit "$rc" ;;
esac
