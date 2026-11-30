#!/usr/bin/env bash
# Installs the control-centre mod and a "jks" layout into Herdr App.
set -euo pipefail
usage='usage: herdr-app/install.sh --repo <project checkout> [--harness agy|claude|codex] [--home <state dir>]'
repo="" harness="${JKS_HARNESS:-agy}" home="${JKS_HOME:-$HOME/.local/share/jks}"
while [ $# -gt 0 ]; do
  case $1 in
    --repo) repo=${2:?$usage}; shift ;;
    --harness) harness=${2:?$usage}; shift ;;
    --home) home=${2:?$usage}; shift ;;
    *) echo "$usage" >&2; exit 2 ;;
  esac
  shift
done
[ -n "$repo" ] && [ -d "$repo" ] || { echo "$usage" >&2; exit 2; }
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
plugin_root=$(cd "$here/../herdr-plugin/jks" && pwd)
jks="$plugin_root/bin/jks"
jks_core="$plugin_root/bin/jks-core"
if [ ! -x "$jks_core" ]; then
  if command -v cargo >/dev/null 2>&1; then
    bash "$plugin_root/build.sh"
  else
    echo "missing $jks_core and cargo is not installed; build jks-core first" >&2
    exit 1
  fi
fi
home=$("$jks_core" guard realpath "$home")
case "$harness" in
  agy)    def_model="gemini-4-neon-medium" ;;
  claude) def_model="claude-opus-5-5" ;;
  codex)  def_model="gpt-6.2-astra" ;;
  *) echo "unknown harness '$harness' (expected agy, claude, or codex)" >&2; exit 2 ;;
esac
wm="${JKS_WORKER_MODEL:-$def_model}"
rm="${JKS_REVIEWER_MODEL:-$def_model}"
we="${JKS_WORKER_EFFORT:-medium}"
re="${JKS_REVIEWER_EFFORT:-medium}"

# Build a deduplicated PATH so GUI-spawned Herdr App tabs find agy/claude/codex, jq, jks-core and herdr-app.
raw_path="$home/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin}"
if hbin=$(command -v "$harness" 2>/dev/null); then
  raw_path="$(dirname "$hbin"):$raw_path"
fi
gui_path=""
IFS=: read -r -a _parts <<<"$raw_path"
for _p in "${_parts[@]}"; do
  [ -n "$_p" ] || continue
  case ":$gui_path:" in *":$_p:"*) continue ;; esac
  gui_path="${gui_path:+$gui_path:}$_p"
done

app=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
[ -f "$app/layouts/main.json" ] || { echo "Herdr App is not set up at $app; start it once first" >&2; exit 1; }
ver=$(herdr-app --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1 || true)
[ -n "$ver" ] || { echo "could not read herdr-app version; is herdr-app installed?" >&2; exit 1; }
jq -e '.. | objects | select(.id? == "work-body") | .children | arrays' "$app/layouts/main.json" >/dev/null || {
  echo "$app/layouts/main.json has no work-body block; cannot insert jks-centre" >&2; exit 1; }

plugins_src=$(cd "$here/.." && pwd)/plugins
if [ -d "$plugins_src/jks-guard" ] && [ -d "$plugins_src/first-principles" ]; then
  mkdir -p "$home/plugins"
  cp -R "$plugins_src/jks-guard" "$plugins_src/first-principles" "$home/plugins/"
  echo "synced plugins to $home/plugins"
fi
mkdir -p "$home/bin"
cp "$jks_core" "$home/bin/jks-core.tmp.$$"
chmod 755 "$home/bin/jks-core.tmp.$$"
mv -f "$home/bin/jks-core.tmp.$$" "$home/bin/jks-core"

mkdir -p "$app/mods/jks-centre"
cp "$here/mods/jks-centre/main.js" "$here/mods/jks-centre/mod.json" "$app/mods/jks-centre/"
herdr-app check "$app/mods/jks-centre"
tmp="$app/layouts/jks.json.tmp"
trap 'rm -f "$tmp"' EXIT
jq --arg jks "$jks" --arg home "$home" --arg repo "$(cd "$repo" && pwd)" \
   --arg harness "$harness" --arg wm "$wm" --arg rm "$rm" --arg we "$we" --arg re "$re" \
   --arg path "$gui_path" --arg ver "$ver" '
  .cloned_from = {name: "main", version: $ver}
  | (.. | objects | select(.id? == "work-body") | .children) |= (map(select(.id != "jks-centre")) + [{
      id: "jks-centre", type: "block", size: {px: 440}, min: 340, max: 760, radius: 10,
      border: {width: 1, color: "border"}, background: "chrome",
      content: {mod: "jks-centre", props: {jks: $jks, repo: $repo,
        env: {PATH: $path, JKS_HOME: $home, JKS_HARNESS: $harness,
              JKS_WORKER_MODEL: $wm, JKS_REVIEWER_MODEL: $rm,
              JKS_WORKER_EFFORT: $we, JKS_REVIEWER_EFFORT: $re}}}}])' \
  "$app/layouts/main.json" > "$tmp"
mv "$tmp" "$app/layouts/jks.json"
echo "installed ($harness: $wm). Switch with: herdr-app do layout.switch --name jks"
