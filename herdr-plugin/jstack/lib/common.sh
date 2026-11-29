here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
st() { python3 "$here/jstack_state.py" "$@"; }
kb() { python3 "$here/jstack_kb.py" "$@"; }
role_var() {  # role_var <role> <SUFFIX>: task.json .agents.<role>.<suffix> first, then JSTACK_<ROLE>_<SUFFIX>
  local v
  if [ "$1" = worker ] && [ "$2" = EFFORT ] && [ -n "${JSTACK_ROUND_EFFORT:-}" ]; then
    printf '%s' "$JSTACK_ROUND_EFFORT"; return
  fi
  if [ -n "${JSTACK_TASK_FILE:-}" ] && [ -f "$JSTACK_TASK_FILE" ]; then
    v=$(jq -r --arg r "$1" --arg k "$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]')" \
          '.agents[$r][$k] // empty' "$JSTACK_TASK_FILE" 2>/dev/null)
    [ -n "$v" ] && { printf '%s' "$v"; return; }
  fi
  v="JSTACK_$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]')_$2"
  printf '%s' "${!v:-}"
}
need_model() {
  local m
  m=$(role_var "$1" MODEL)
  [ -n "$m" ] || { echo "no model for $1: set agents.$1.model in task.json or JSTACK_$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]')_MODEL" >&2; return 1; }
  printf '%s' "$m"
}
main_dir=$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")
project=$(basename "$main_dir")
main_file() {  # main_file <path>: the main checkout's copy, which a task branch cannot change; else the worktree's
  if [ -f "$main_dir/$1" ]; then printf '%s' "$main_dir/$1"; else printf '%s' "$1"; fi
}
role_body() {  # the role file without its frontmatter
  awk 'f >= 2 { print } /^---$/ { f++ }' "$(main_file ".agents/plugins/jstack/agents/$1.md")"
}
pipeline_commits() {  # harnesses whose sandbox keeps .git read-only
  [ "${JSTACK_PIPELINE_COMMIT:-}" = 1 ] || [ "$(harness_of worker)" = codex ] ||
    { [ "$(harness_of worker)" = agy ] && [ "$(role_var worker MODE)" = unattended ]; }
}
harness_of() { local h; h=$(role_var "$1" HARNESS); printf '%s' "${h:-${JSTACK_HARNESS:-agy}}"; }
for a in "$here"/../adapters/*.sh; do . "$a"; done
adapter_run()          { rm -f "$4"; "$(harness_of "$1")_run" "$@"; }
adapter_ok()           { jq -e '.status == "SUCCESS"' "$1" >/dev/null 2>&1; }
adapter_structured()   { jq -e 'select(.status == "SUCCESS") | .structured_output' "$1"; }
adapter_cost()         { jq -r '.cost_usd // 0' "$1" 2>/dev/null || echo 0; }
adapter_has_cost()     { jq -e '.cost_usd != null' "$1" >/dev/null 2>&1; }
adapter_tokens()       { jq -r --arg k "$2" '.[$k] // 0' "$1" 2>/dev/null || echo 0; }
adapter_conversation() { jq -r '.conversation_id // empty' "$1" 2>/dev/null; }
