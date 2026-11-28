#!/usr/bin/env bash
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
lost=$(python3 "$here/team_state.py" reconcile) || exit 1
n=$(jq 'length' <<<"$lost")
[ "$n" -gt 0 ] || exit 0
jq -r '.[] | "\(.project)/\(.task) interrupted in \(.worktree // "?")"' <<<"$lost"
"${HERDR_BIN_PATH:-herdr}" notification show "$n interrupted task(s). Open the team board, then: team start <task-id> in each project." --sound request >/dev/null 2>&1 || true
