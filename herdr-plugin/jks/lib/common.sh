here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/core.sh"
if [ -z "${JKS_CORE_BIN:-}" ] && _jks_b=$(jks_core_bin 2>/dev/null); then
  export JKS_CORE_BIN=$_jks_b
fi
role_var() {  # role_var <role> <SUFFIX>: task.json .agents.<role>.<suffix> first, then JKS_<ROLE>_<SUFFIX>
  local v
  if [ "$1" = worker ] && [ "$2" = EFFORT ] && [ -n "${JKS_ROUND_EFFORT:-}" ]; then
    printf '%s' "$JKS_ROUND_EFFORT"; return
  fi
  if [ -n "${JKS_TASK_FILE:-}" ] && [ -f "$JKS_TASK_FILE" ]; then
    v=$(jq -r --arg r "$1" --arg k "$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]')" \
          '.agents[$r][$k] // empty' "$JKS_TASK_FILE" 2>/dev/null)
    [ -n "$v" ] && { printf '%s' "$v"; return; }
  fi
  v="JKS_$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]')_$2"
  printf '%s' "${!v:-}"
}
need_model() {
  local m
  m=$(role_var "$1" MODEL)
  [ -n "$m" ] || { echo "no model for $1: set agents.$1.model in task.json or JKS_$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]')_MODEL" >&2; return 1; }
  printf '%s' "$m"
}
common_dir=$(cd "$(git rev-parse --git-common-dir)" && pwd)
main_dir=$(dirname "$common_dir")
project=$(basename "$main_dir")
jks_home=${JKS_HOME:-$HOME/.local/share/jks}
jks_template() {  # the project template that ships with this jks installation
  local t=${JKS_TEMPLATE:-$JKS_PLUGIN_ROOT/../../project-template}
  [ -d "$t" ] && (cd "$t" && pwd)
}
outside_dir=$jks_home/projects/$project
if [ -d "$outside_dir" ]; then  # outside layout: jks files live under $JKS_HOME, plugin files come from the installation
  layout=outside cfg_dir=$outside_dir plugin_dir="$(jks_template)/.agents/plugins/jks"
else
  layout=repo cfg_dir=$main_dir/.jks plugin_dir=$main_dir/.agents/plugins/jks
fi
main_file() {  # main_file <path>: the main checkout's copy, which a task branch cannot change; else the worktree's
  if [ -f "$main_dir/$1" ]; then printf '%s' "$main_dir/$1"; else printf '%s' "$1"; fi
}
cfg_file() {  # cfg_file <path under .jks>: the copy a run enforces
  if [ "$layout" = outside ]; then printf '%s' "$cfg_dir/$1"; else main_file ".jks/$1"; fi
}
plugin_file() {  # plugin_file <path under .agents/plugins/jks>: the copy a run enforces
  if [ "$layout" = outside ]; then printf '%s' "$plugin_dir/$1"; else main_file ".agents/plugins/jks/$1"; fi
}
role_body() {  # the role file without its frontmatter
  awk 'f >= 2 { print } /^---$/ { f++ }' "$(plugin_file "agents/$1.md")"
}
copy_ok() {  # copy_ok <worktree> <path>: not tracked and not reached through a symlink, so a working copy may go there
  local p=$2 d
  [ -z "$(git -C "$1" ls-files -- "$p" | head -n 1)" ] || return 1
  d=$p
  while [ "$d" != . ]; do [ ! -L "$1/$d" ] || return 1; d=$(dirname "$d"); done
}
sync_copies() {  # sync_copies <worktree>: outside layout only; working copies the prompts name, excluded locally
  [ "$layout" = outside ] || return 0
  local wt=$1 ex=$common_dir/info/exclude f
  mkdir -p "$common_dir/info"
  grep -qxF '/.jks/' "$ex" 2>/dev/null || printf '# jks working copies (outside layout)\n/.jks/\n' >> "$ex"
  grep -qxF '/.agents/plugins/jks/' "$ex" 2>/dev/null || printf '/.agents/plugins/jks/\n' >> "$ex"
  for f in checks.json project.md; do
    [ -f "$cfg_dir/$f" ] && copy_ok "$wt" ".jks/$f" && mkdir -p "$wt/.jks" && cp "$cfg_dir/$f" "$wt/.jks/$f"
  done
  if [ -f "$plugin_dir/bin/run.sh" ] && copy_ok "$wt" .agents/plugins/jks; then
    rm -rf "$wt/.agents/plugins/jks"
    mkdir -p "$wt/.agents/plugins/jks/bin" && cp "$plugin_dir/bin/run.sh" "$wt/.agents/plugins/jks/bin/run.sh"
  fi
  return 0
}
outside_hint() {  # outside_hint <task>: prompt text for the outside layout, naming only copies present in this worktree
  local s="" f copies=""
  [ -f .jks/project.md ] && s="Project commands and conventions are in .jks/project.md. "
  [ -f .agents/plugins/jks/bin/run.sh ] && s="${s}Run a command named in .jks/checks.json as \`bash .agents/plugins/jks/bin/run.sh [--tail N] <name> [arguments]\`; it runs from the worktree root. "
  for f in .jks/checks.json .jks/project.md ".jks/tasks/$1/task.json" .agents/plugins/jks/; do
    [ -e "$f" ] && copies="$copies, $f"
  done
  [ -n "$copies" ] && s="${s}In this worktree ${copies#, } are copies that git ignores; jks enforces the originals outside the repository, so editing the copies changes nothing. "
  printf '%sNever commit anything under .jks/ or .agents/plugins/jks/.' "$s"
}
pipeline_commits() {  # harnesses whose sandbox keeps .git read-only
  [ "${JKS_PIPELINE_COMMIT:-}" = 1 ] || [ "$(harness_of worker)" = codex ] ||
    { [ "$(harness_of worker)" = agy ] && [ "$(role_var worker MODE)" = unattended ]; }
}
harness_of() { local h; h=$(role_var "$1" HARNESS); printf '%s' "${h:-${JKS_HARNESS:-agy}}"; }
check_mode() {  # check_mode <role>: refuse a mode the role's adapter does not know
  local h m known
  m=$(role_var "$1" MODE); [ -n "$m" ] || return 0
  h=$(harness_of "$1")
  declare -F "${h}_modes" >/dev/null || return 0
  known=$("${h}_modes")
  case " $known " in *" $m "*) return 0 ;; esac
  echo "agents.$1.mode '$m' is not a mode the $h harness knows; use one of: $known" >&2
  return 1
}
for a in "$here"/../adapters/*.sh; do . "$a"; done
adapter_run()          { rm -f "$4"; "$(harness_of "$1")_run" "$@"; }
adapter_ok()           { jq -e '.status == "SUCCESS"' "$1" >/dev/null 2>&1; }
adapter_structured()   { jq -e 'select(.status == "SUCCESS") | .structured_output' "$1"; }
adapter_cost()         { jq -r '.cost_usd // 0' "$1" 2>/dev/null || echo 0; }
adapter_has_cost()     { jq -e '.cost_usd != null' "$1" >/dev/null 2>&1; }
adapter_tokens()       { jq -r --arg k "$2" '.[$k] // 0' "$1" 2>/dev/null || echo 0; }
adapter_conversation() { jq -r '.conversation_id // empty' "$1" 2>/dev/null; }
