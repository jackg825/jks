#!/usr/bin/env bash
# Installs the control-centre mod and a "team" layout into Herdr App.
set -euo pipefail
usage='usage: herdr-app/install.sh --repo <project checkout> [--home <state dir>] [--kb <kb dir>]'
repo="" home="${TEAM_HOME:-$HOME/.local/share/agent-team}" kb="${TEAM_KB_DIR:-$HOME/agent-kb}"
while [ $# -gt 0 ]; do
  case $1 in
    --repo) repo=${2:?$usage}; shift ;;
    --home) home=${2:?$usage}; shift ;;
    --kb) kb=${2:?$usage}; shift ;;
    *) echo "$usage" >&2; exit 2 ;;
  esac
  shift
done
[ -n "$repo" ] && [ -d "$repo" ] || { echo "$usage" >&2; exit 2; }
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
jstack=$(cd "$here/../herdr-plugin/agent-team/bin" && pwd)/jstack
app=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
[ -f "$app/layouts/main.json" ] || { echo "Herdr App is not set up at $app; start it once first" >&2; exit 1; }

mkdir -p "$app/mods/team-centre"
cp "$here/mods/team-centre/main.js" "$here/mods/team-centre/mod.json" "$app/mods/team-centre/"
jq --arg jstack "$jstack" --arg home "$home" --arg kb "$kb" --arg repo "$(cd "$repo" && pwd)" \
   --arg harness "${TEAM_HARNESS:-claude}" --arg wm "${TEAM_WORKER_MODEL:-claude-opus-5-5}" \
   --arg rm "${TEAM_REVIEWER_MODEL:-claude-opus-5-5}" --arg we "${TEAM_WORKER_EFFORT:-medium}" \
   --arg re "${TEAM_REVIEWER_EFFORT:-medium}" --arg ver "$(herdr-app --version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1)" '
  .cloned_from = {name: "main", version: $ver}
  | (.. | objects | select(.id? == "work-body") | .children) |= (map(select(.id != "team-centre")) + [{
      id: "team-centre", type: "block", size: {px: 440}, min: 340, max: 760, radius: 10,
      border: {width: 1, color: "border"}, background: "chrome",
      content: {mod: "team-centre", props: {jstack: $jstack, repo: $repo,
        env: {TEAM_HOME: $home, TEAM_KB_DIR: $kb, TEAM_HARNESS: $harness, TEAM_WORKER_MODEL: $wm,
              TEAM_REVIEWER_MODEL: $rm, TEAM_WORKER_EFFORT: $we, TEAM_REVIEWER_EFFORT: $re}}}}])' \
  "$app/layouts/main.json" > "$app/layouts/team.json.tmp"
mv "$app/layouts/team.json.tmp" "$app/layouts/team.json"
herdr-app check "$app/mods/team-centre"
echo "installed. Switch with: herdr-app do layout.switch --name team"
