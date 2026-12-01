# Antigravity CLI. In repo layout, role persona comes from .agents/plugins/jks/agents/<role>.md via --agent.
# In outside layout (or JKS_AGY_DEFAULT_AGENT=1), role persona is injected from outside the worktree and the
# default agent runs so a worktree copy cannot override roles or hooks (mount plugins/jks-guard via ~/.gemini/config/plugins.json).
agy_modes() { printf '%s' "accept-edits auto unattended"; }
agy_run() {  # <role> <model> <prompt> <raw-out> [schema] [conversation-id]
  local role=$1 model=$2 prompt=$3 raw=$4 schema=${5:-} resume=${6:-} mode effort settings guard_settings=""
  mode=$(role_var "$role" MODE)
  effort=$(role_var "$role" EFFORT)
  settings=$(cfg_file "settings/$role.json")
  local allowed=""
  if [ "$mode" != unattended ]; then
    [ -f "$settings" ] && guard_settings=$settings
    allowed=$(jq -r '[.permissions.allow[]? | select(startswith("command(")) | .[8:-1]] | join("; ")' "$settings" 2>/dev/null)
  fi
  if [ -n "$allowed" ]; then
    prompt="$prompt Shell commands are limited to these: $allowed. Any other shell command is refused, so read and search with your file tools (view_file, list_dir, grep_search, find_by_name) instead of ls, find or cat pipelines. Never run git -C or shell commands targeting paths outside this worktree; inspect only the current worktree and its task directory (.jks/tasks/<id>/)."
  else
    prompt="$prompt Never run git -C or shell commands targeting paths outside this worktree; inspect only the current worktree and its task directory (.jks/tasks/<id>/)."
  fi
  [ -n "$schema" ] && prompt="$prompt Your final message must be only a JSON object that validates against this schema, with no prose around it: $(jq -c . "$schema")"
  local args=(--model "$model")
  if [ "$layout" = outside ] || [ "${JKS_AGY_DEFAULT_AGENT:-}" = 1 ]; then
    local rules_file rules=""
    rules_file=$(plugin_file rules/AGENTS.md)
    [ -f "$rules_file" ] && rules="$(cat "$rules_file")"$'\n\n'
    prompt="$(role_body "$role")

${rules}$prompt"
  else
    args=(--agent "$role" "${args[@]}")
  fi
  if [ "$mode" = unattended ]; then  # every tool call is approved; the guard hook still denies, the sandbox keeps .git read-only
    args+=(--mode accept-edits --dangerously-skip-permissions --sandbox)
  else
    args+=(--mode "${mode:-accept-edits}")
  fi
  args+=(
              --settings "$settings" --output-format json
              --print-timeout "${JKS_PRINT_TIMEOUT:-60m}")
  [ -n "$effort" ] && args+=(--effort "$effort")
  [ -n "$schema" ] && args+=(--json-schema "$schema")
  local first_args=("${args[@]}")
  [ -n "$resume" ] && first_args+=(--conversation "$resume")
  local err="${raw%.json}.err" cmds="$PWD/${raw%.json}.cmds" denied=0
  rm -f "$cmds" "$raw.native.prose"
  JKS_ROLE=$role JKS_LAYOUT=$layout JKS_CMD_LOG=$cmds JKS_SETTINGS=$guard_settings agy -p "$prompt" "${first_args[@]}" > "$raw.native" 2> "$err" || return 1
  local files=("$raw.native")
  if [ -n "$schema" ] && jq -e '.structured_output == null and (.response // "") != "" and .conversation_id != null' "$raw.native" >/dev/null 2>&1; then
    # agy does not constrain the answer to the schema; ask once more in the same conversation
    cp "$raw.native" "$raw.native.prose"
    JKS_ROLE=$role JKS_LAYOUT=$layout JKS_CMD_LOG=$cmds JKS_SETTINGS=$guard_settings agy -p "Return the same result again as only the JSON object that matches the schema. Run nothing." \
      "${args[@]}" --conversation "$(jq -r .conversation_id "$raw.native.prose")" > "$raw.native" 2>> "$err" || return 1
    files=("$raw.native.prose" "$raw.native")
  fi
  if grep -q 'auto-denied' "$err"; then  # one refused command leaves the whole turn without output
    denied=1
    echo "last command the agent tried: $(tail -n 1 "$cmds" 2>/dev/null || echo unknown). Allow it in $settings or tell the agent not to use it." >> "$err"
  fi
  jq -s --argjson denied "$denied" '
    def tok_in: .usage | if . then (.input_tokens // 0) + (.cache_read_tokens // 0) else null end;
    (last) as $r
    | ([.[].cost_usd | select(. != null)]) as $c
    | ([.[] | tok_in | select(. != null)]) as $in
    | ([.[].usage.output_tokens | select(. != null)]) as $out
    | {
        status: (if $denied == 1 then "ERROR" else $r.status end),
        structured_output: ($r.structured_output // null),
        conversation_id: ($r.conversation_id // null),
        cost_usd: (if ($c | length) > 0 then ($c | add) else null end),
        tokens_in: (if ($in | length) > 0 then ($in | add) else null end),
        tokens_out: (if ($out | length) > 0 then ($out | add) else null end)
      }' "${files[@]}" > "$raw"
}
