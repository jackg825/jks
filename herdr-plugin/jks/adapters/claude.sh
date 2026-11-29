# Claude Code. Run for real once (2.1.332, claude-opus-5-5, effort medium): worker and reviewer both worked.
# The role file's body is appended to the system prompt.
claude_modes() { printf '%s' "acceptEdits auto bypassPermissions default manual dontAsk plan"; }
claude_run() {  # <role> <model> <prompt> <raw-out> [schema] [conversation-id]
  local role=$1 model=$2 prompt=$3 raw=$4 schema=${5:-} resume=${6:-} mode effort settings
  mode=$(role_var "$role" MODE)
  effort=$(role_var "$role" EFFORT)
  settings=$(main_file ".jks/settings/claude-$role.json")
  local args=(-p "$prompt" --model "$model" --output-format json --permission-mode "${mode:-acceptEdits}"
              --append-system-prompt "$(role_body "$role")")
  [ -f "$settings" ] && args+=(--settings "$settings")
  [ -n "$effort" ] && args+=(--effort "$effort")
  [ -n "$schema" ] && args+=(--json-schema "$(cat "$schema")")
  [ -n "$resume" ] && args+=(--resume "$resume")
  JKS_ROLE=$role claude "${args[@]}" > "$raw.native" 2> "${raw%.json}.err" || return 1
  jq '{status: (if .is_error then "ERROR" else "SUCCESS" end),
       structured_output: (.structured_output // null), conversation_id: (.session_id // null),
       cost_usd: (.total_cost_usd // null),
       tokens_in: (.usage | if . then (.input_tokens // 0) + (.cache_creation_input_tokens // 0) + (.cache_read_input_tokens // 0) else null end),
       tokens_out: (.usage.output_tokens // null),
       denials: (if (.permission_denials | type) == "array" then .permission_denials else null end)}' \
     "$raw.native" > "$raw"
}
