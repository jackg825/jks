# Codex CLI. Not yet run against a real codex: flags are from `codex exec --help` (0.172.0).
# There is no --agent flag, so the role file's body is put in front of the prompt.
codex_run() {  # <role> <model> <prompt> <raw-out> [schema] [conversation-id]
  local role=$1 model=$2 prompt=$3 raw=$4 schema=${5:-} resume=${6:-} sandbox effort
  sandbox=$(role_var "$role" MODE)
  effort=$(role_var "$role" EFFORT)
  local full; full="$(role_body "$role")

$prompt"
  local args=(--json -o "$raw.last" -m "$model" -s "${sandbox:-workspace-write}")
  [ -n "$effort" ] && args+=(-c "model_reasoning_effort=\"$effort\"")
  [ -n "$schema" ] && args+=(--output-schema "$schema")
  if [ -n "$resume" ]; then
    TEAM_ROLE=$role codex exec resume "$resume" "${args[@]}" "$full" > "$raw.native" 2> "${raw%.json}.err" || return 1
  else
    TEAM_ROLE=$role codex exec "${args[@]}" "$full" > "$raw.native" 2> "${raw%.json}.err" || return 1
  fi
  local id; id=$(jq -rs 'map(.thread_id? // empty) | first // empty' "$raw.native" 2>/dev/null)
  if [ -n "$schema" ]; then
    jq --arg id "$id" '{status: "SUCCESS", structured_output: ., conversation_id: $id}' "$raw.last" > "$raw"
  else
    jq -n --arg id "$id" '{status: "SUCCESS", structured_output: null, conversation_id: $id}' > "$raw"
  fi
}
