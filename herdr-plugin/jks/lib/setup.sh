#!/usr/bin/env bash
# jks setup [--repo DIR]    Keep this project's jks files outside its repository: creates
# $JKS_HOME/projects/<project>/ with checks.json, project.md and settings/ from the project template.
# The repository is not touched.
set -euo pipefail
usage='usage: jks setup [--repo DIR]'
repo=""
while [ $# -gt 0 ]; do
  case $1 in
    --repo) repo=${2:?$usage}; shift ;;
    *) echo "$usage" >&2; exit 2 ;;
  esac
  shift
done
[ -z "$repo" ] || cd "$repo"
git rev-parse --git-common-dir >/dev/null 2>&1 || { echo "jks setup: not inside a git repository" >&2; exit 2; }
JKS_PLUGIN_ROOT=${JKS_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
. "$JKS_PLUGIN_ROOT/lib/common.sh"
tpl=$(jks_template) || { echo "jks setup: no project template; set JKS_TEMPLATE to the project-template directory of your jks checkout" >&2; exit 2; }
[ -d "$tpl/.jks" ] && [ -d "$tpl/.agents/plugins/jks" ] || { echo "jks setup: $tpl is not a jks project template" >&2; exit 2; }
sync_plugins() {
  local src core
  src=$(cd "$tpl/.." && pwd)/plugins
  if [ -d "$jks_home/plugins" ] && [ -d "$src/jks-guard" ] && [ -d "$src/first-principles" ]; then
    cp -R "$src/jks-guard" "$src/first-principles" "$jks_home/plugins/"
    echo "  synced global plugins in $jks_home/plugins"
  fi
  if [ -f "$JKS_PLUGIN_ROOT/build.sh" ] && [ -f "$JKS_PLUGIN_ROOT/../../rust/Cargo.toml" ]; then
    JKS_HOME="$jks_home" bash "$JKS_PLUGIN_ROOT/build.sh" --if-stale --install
  elif core=$(jks_core_bin 2>/dev/null); then
    mkdir -p "$jks_home/bin"
    cp "$core" "$jks_home/bin/jks-core.tmp.$$"
    chmod 755 "$jks_home/bin/jks-core.tmp.$$"
    mv -f "$jks_home/bin/jks-core.tmp.$$" "$jks_home/bin/jks-core"
  fi
}
if [ -d "$outside_dir" ]; then
  [ -f "$outside_dir/repo.path" ] || printf '%s\n' "$main_dir" > "$outside_dir/repo.path"
  echo "$project already uses $outside_dir"
  sync_plugins
  exit 0
fi
mkdir -p "$jks_home/projects"
tmp=$(mktemp -d "$jks_home/projects/.setup.XXXXXX")
cp "$tpl/.jks/checks.json" "$tpl/.jks/project.md" "$tmp/"
cp -R "$tpl/.jks/settings" "$tmp/settings"
[ ! -d "$tpl/.jks/examples" ] || cp -R "$tpl/.jks/examples" "$tmp/examples"
mkdir -p "$tmp/tasks"
printf '%s\n' "$main_dir" > "$tmp/repo.path"
mv "$tmp" "$outside_dir"
echo "$project: jks files in $outside_dir"
echo "  fill in $outside_dir/project.md and $outside_dir/checks.json; plugin files come from $tpl/.agents/plugins/jks"
sync_plugins
[ -d "$main_dir/.jks" ] && echo "  $main_dir/.jks is no longer used for $project; remove it when you no longer need it" >&2
exit 0
