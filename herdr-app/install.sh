#!/usr/bin/env bash
# Installs the control-centre mod and a "jks" layout into Herdr App.
set -euo pipefail
usage='usage: herdr-app/install.sh --repo <project checkout> [--home <state dir>] [--kb <kb dir>]'
repo="" home="${JKS_HOME:-$HOME/.local/share/jks}" kb="${JKS_KB_DIR:-$HOME/agent-kb}"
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
jks=$(cd "$here/../herdr-plugin/jks/bin" && pwd)/jks
app=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
[ -f "$app/layouts/main.json" ] || { echo "Herdr App is not set up at $app; start it once first" >&2; exit 1; }

mkdir -p "$app/mods/jks-centre"
cp "$here/mods/jks-centre/main.js" "$here/mods/jks-centre/mod.json" "$app/mods/jks-centre/"
jq --arg jks "$jks" --arg home "$home" --arg kb "$kb" --arg repo "$(cd "$repo" && pwd)" \
   --arg harness "${JKS_HARNESS:-claude}" --arg wm "${JKS_WORKER_MODEL:-claude-opus-5-5}" \
   --arg rm "${JKS_REVIEWER_MODEL:-claude-opus-5-5}" --arg we "${JKS_WORKER_EFFORT:-medium}" \
   --arg re "${JKS_REVIEWER_EFFORT:-medium}" --arg ver "$(herdr-app --version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1)" '
  .cloned_from = {name: "main", version: $ver}
  | (.. | objects | select(.id? == "work-body") | .children) |= (map(select(.id != "jks-centre")) + [{
      id: "jks-centre", type: "block", size: {px: 440}, min: 340, max: 760, radius: 10,
      border: {width: 1, color: "border"}, background: "chrome",
      content: {mod: "jks-centre", props: {jks: $jks, repo: $repo,
        env: {JKS_HOME: $home, JKS_KB_DIR: $kb, JKS_HARNESS: $harness, JKS_WORKER_MODEL: $wm,
              JKS_REVIEWER_MODEL: $rm, JKS_WORKER_EFFORT: $we, JKS_REVIEWER_EFFORT: $re}}}}])' \
  "$app/layouts/main.json" > "$app/layouts/jks.json.tmp"
mv "$app/layouts/jks.json.tmp" "$app/layouts/jks.json"
herdr-app check "$app/mods/jks-centre"
echo "installed. Switch with: herdr-app do layout.switch --name jks"
