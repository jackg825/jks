#!/usr/bin/env bash
# jks new "<title>" [--repo DIR] [--queue] [--priority N]    Writes tasks/T-<n>/task.json in the project's jks
# directory (.jks/ in the repo, or $JKS_HOME/projects/<project>/) and registers a draft ticket.
set -euo pipefail
usage='usage: jks new "<title>" [--repo DIR] [--queue] [--priority 1|2|3]'
title="" repo="" queue=0 prio=2
while [ $# -gt 0 ]; do
  case $1 in
    --repo) repo=${2:?$usage}; shift ;;
    --queue) queue=1 ;;
    --priority) prio=${2:?$usage}; shift ;;
    -*) echo "$usage" >&2; exit 2 ;;
    *) [ -z "$title" ] || { echo "$usage" >&2; exit 2; }; title=$1 ;;
  esac
  shift
done
[ -n "$title" ] || { echo "$usage" >&2; exit 2; }
[[ $prio =~ ^[123]$ ]] || { echo "priority must be 1, 2 or 3" >&2; exit 2; }
[ -z "$repo" ] || cd "$repo"
root=$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")
cd "$root"
. "$JKS_PLUGIN_ROOT/lib/common.sh"

base=$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null || true)
base=${base#*/}
[ -n "$base" ] || base=$(git branch --show-current)
[ -n "$base" ] || { echo "cannot tell the default branch; check out a branch first" >&2; exit 2; }

tasks=$cfg_dir/tasks
n=$( { ls -1 "$tasks" 2>/dev/null; st task list --project "$project" --limit 1000000 --json | jq -r '.[].task'; } \
     | sed -n 's/^T-\([0-9][0-9]*\)$/\1/p' | sort -n | tail -1)
n=$(( 10#${n:-0} + 1 ))
mkdir -p "$tasks"
until mkdir "$tasks/T-$n" 2>/dev/null; do n=$((n + 1)); done
id=T-$n
file=$tasks/$id/task.json
jq -n --arg id "$id" --arg title "$title" --arg base "$base" \
  '{id: $id, title: $title, goal: $title, base_ref: $base, scope: {paths: []}, acceptance: [{id: "A1", text: ""}], limits: {max_rounds: 3}}' > "$file"
st task add --project "$project" --task "$id" --title "$title" --priority "$prio" --repo-dir "$root" >/dev/null
echo "$project/$id draft"
echo "$file"
if [ "$queue" = 1 ]; then
  st task set "$project/$id" --status queued || exit $?
  echo "$project/$id queued"
fi
