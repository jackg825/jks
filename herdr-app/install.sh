#!/usr/bin/env bash
# Installs the control-centre mod and a "jstack" layout into Herdr App.
set -euo pipefail
usage='usage: herdr-app/install.sh --repo <project checkout> [--home <state dir>] [--kb <kb dir>]'
repo="" home="${JSTACK_HOME:-$HOME/.local/share/jstack}" kb="${JSTACK_KB_DIR:-$HOME/agent-kb}"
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
jstack=$(cd "$here/../herdr-plugin/jstack/bin" && pwd)/jstack
app=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
[ -f "$app/layouts/main.json" ] || { echo "Herdr App is not set up at $app; start it once first" >&2; exit 1; }

mkdir -p "$app/mods/jstack-centre"
cp "$here/mods/jstack-centre/main.js" "$here/mods/jstack-centre/mod.json" "$app/mods/jstack-centre/"
jq --arg jstack "$jstack" --arg home "$home" --arg kb "$kb" --arg repo "$(cd "$repo" && pwd)" \
   --arg harness "${JSTACK_HARNESS:-claude}" --arg wm "${JSTACK_WORKER_MODEL:-claude-opus-5-5}" \
   --arg rm "${JSTACK_REVIEWER_MODEL:-claude-opus-5-5}" --arg we "${JSTACK_WORKER_EFFORT:-medium}" \
   --arg re "${JSTACK_REVIEWER_EFFORT:-medium}" --arg ver "$(herdr-app --version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1)" '
  .cloned_from = {name: "main", version: $ver}
  | (.. | objects | select(.id? == "work-body") | .children) |= (map(select(.id != "jstack-centre")) + [{
      id: "jstack-centre", type: "block", size: {px: 440}, min: 340, max: 760, radius: 10,
      border: {width: 1, color: "border"}, background: "chrome",
      content: {mod: "jstack-centre", props: {jstack: $jstack, repo: $repo,
        env: {JSTACK_HOME: $home, JSTACK_KB_DIR: $kb, JSTACK_HARNESS: $harness, JSTACK_WORKER_MODEL: $wm,
              JSTACK_REVIEWER_MODEL: $rm, JSTACK_WORKER_EFFORT: $we, JSTACK_REVIEWER_EFFORT: $re}}}}])' \
  "$app/layouts/main.json" > "$app/layouts/jstack.json.tmp"
mv "$app/layouts/jstack.json.tmp" "$app/layouts/jstack.json"
herdr-app check "$app/mods/jstack-centre"
echo "installed. Switch with: herdr-app do layout.switch --name jstack"
