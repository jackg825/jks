# Antigravity CLI. In repo layout, role persona comes from .agents/plugins/jks/agents/<role>.md via --agent.
# In outside layout (or JKS_AGY_DEFAULT_AGENT=1), role persona is injected from outside the worktree and the
# default agent runs so a worktree copy cannot override roles or hooks (mount plugins/jks-guard via ~/.gemini/config/plugins.json).
agy_modes() { printf '%s' "accept-edits unattended"; }
agy_run() {  # <role> <model> <prompt> <raw-out> [schema] [conversation-id]
  local role=$1 model=$2 prompt=$3 raw=$4 schema=${5:-} resume=${6:-} mode effort
  mode=$(role_var "$role" MODE)
  effort=$(role_var "$role" EFFORT)
  local allowed=""; [ "$mode" = unattended ] || allowed=$(jq -r '[.permissions.allow[]? | select(startswith("command(")) | .[8:-1]] | join("; ")' "$(cfg_file "settings/$role.json")" 2>/dev/null)
  [ -n "$allowed" ] && prompt="$prompt Shell commands are limited to these: $allowed. Any other shell command ends your turn with no output, so read and search with your file tools (view_file, list_dir, grep_search, find_by_name) instead of ls, find or cat pipelines."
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
              --settings "$(cfg_file "settings/$role.json")" --output-format json
              --print-timeout "${JKS_PRINT_TIMEOUT:-60m}")
  [ -n "$effort" ] && args+=(--effort "$effort")
  [ -n "$schema" ] && args+=(--json-schema "$schema")
  [ -n "$resume" ] && args+=(--conversation "$resume")
  local err="${raw%.json}.err" cmds="$PWD/${raw%.json}.cmds" denied=0
  rm -f "$cmds"
  JKS_ROLE=$role JKS_LAYOUT=$layout JKS_CMD_LOG=$cmds agy -p "$prompt" "${args[@]}" > "$raw.native" 2> "$err" || return 1
  if [ -n "$schema" ] && jq -e '.structured_output == null and (.response // "") != "" and .conversation_id != null' "$raw.native" >/dev/null 2>&1; then
    # agy does not constrain the answer to the schema; ask once more in the same conversation
    cp "$raw.native" "$raw.native.prose"
    JKS_ROLE=$role JKS_LAYOUT=$layout JKS_CMD_LOG=$cmds agy -p "Return the same result again as only the JSON object that matches the schema. Run nothing." \
      "${args[@]}" --conversation "$(jq -r .conversation_id "$raw.native.prose")" > "$raw.native" 2>> "$err" || return 1
  fi
  if grep -q 'auto-denied' "$err"; then  # one refused command leaves the whole turn without output
    denied=1
    echo "last command the agent tried: $(tail -n 1 "$cmds" 2>/dev/null || echo unknown). Allow it in $(cfg_file "settings/$role.json") or tell the agent not to use it." >> "$err"
  fi
  jq --argjson denied "$denied" '{
       status: (if $denied == 1 then "ERROR" else .status end),
       structured_output: (.structured_output // null),
       conversation_id: (.conversation_id // null),
       cost_usd: (.cost_usd // null),
       tokens_in: (.usage | if . then (.input_tokens // 0) + (.cache_read_tokens // 0) else null end),
       tokens_out: (.usage.output_tokens // null)}' "$raw.native" > "$raw"
}
