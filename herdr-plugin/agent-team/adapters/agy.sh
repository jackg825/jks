# Antigravity CLI. Role persona comes from the agy plugin's agents/<role>.md via --agent.
agy_run() {  # <role> <model> <prompt> <raw-out> [schema] [conversation-id]
  local role=$1 model=$2 prompt=$3 raw=$4 schema=${5:-} resume=${6:-} mode effort
  mode=$(role_var "$role" MODE)
  effort=$(role_var "$role" EFFORT)
  local args=(-p "$prompt" --agent "$role" --model "$model" --mode "${mode:-accept-edits}"
              --settings "$(main_file ".team/settings/$role.json")" --output-format json
              --print-timeout "${TEAM_PRINT_TIMEOUT:-60m}")
  [ -n "$effort" ] && args+=(--effort "$effort")
  [ -n "$schema" ] && args+=(--json-schema "$schema")
  [ -n "$resume" ] && args+=(--conversation "$resume")
  TEAM_ROLE=$role agy "${args[@]}" > "$raw.native" 2> "${raw%.json}.err" || return 1
  jq '{status, structured_output: (.structured_output // null), conversation_id: (.conversation_id // null)}' \
     "$raw.native" > "$raw"
}
