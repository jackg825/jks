# Codex CLI. Run for real once (0.172.0, gpt-6.2-astra): worker, rework by resume, and reviewer all worked.
# Its sandbox keeps .git read-only, so the pipeline commits for a codex worker (pipeline_commits in common.sh).
# There is no --agent flag, so the role file's body is put in front of the prompt.
codex_modes() { printf '%s' "read-only workspace-write danger-full-access"; }
codex_run() {  # <role> <model> <prompt> <raw-out> [schema] [conversation-id]
  local role=$1 model=$2 prompt=$3 raw=$4 schema=${5:-} resume=${6:-} sandbox effort
  sandbox=$(role_var "$role" MODE)
  effort=$(role_var "$role" EFFORT)
  local full; full="$(role_body "$role")

$prompt"
  local args=(--json -o "$raw.last" -m "$model" -c "sandbox_mode=\"${sandbox:-workspace-write}\"")
  [ -n "$effort" ] && args+=(-c "model_reasoning_effort=\"$effort\"")
  if [ -n "$schema" ]; then  # the API wants strict schemas: every property required, optional ones nullable
    jq 'def strict: if type != "object" then . else
          (if .properties then (.required // []) as $req
             | .properties |= with_entries(.key as $k | .value |= strict
                 | if ($req | index($k)) then . else .value |= ((if .enum then .enum += [null] else . end)
                     | .type = ([.type] | flatten | . + ["null"] | unique)) end)
             | .required = (.properties | keys) | .additionalProperties = false else . end)
          | if .items then .items |= strict else . end end; strict' "$schema" > "$raw.schema" || return 1
    args+=(--output-schema "$raw.schema")
  fi
  if [ -n "$resume" ]; then
    JKS_ROLE=$role codex exec resume "$resume" "${args[@]}" "$full" > "$raw.native" 2> "${raw%.json}.err" || return 1
  else
    JKS_ROLE=$role codex exec "${args[@]}" "$full" > "$raw.native" 2> "${raw%.json}.err" || return 1
  fi
  local id; id=$(jq -rs 'map(.thread_id? // empty) | first // empty' "$raw.native" 2>/dev/null)
  if [ -n "$schema" ]; then
    jq --arg id "$id" '{status: "SUCCESS", structured_output: ., conversation_id: $id}' "$raw.last" > "$raw"
  else
    jq -n --arg id "$id" '{status: "SUCCESS", structured_output: null, conversation_id: $id}' > "$raw"
  fi
}
