#!/usr/bin/env bash
# jks orch    Interactive orchestrator agent (agy or claude) in this terminal, for the current repo.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
. "$JKS_PLUGIN_ROOT/lib/common.sh"
role=$(plugin_file agents/orchestrator.md)
[ -f "$role" ] || { echo "missing $role: copy the jks project template into this repo, or run 'jks setup'" >&2; exit 2; }
body=$(awk 'f >= 2 { print } /^---$/ { f++ }' "$role")
harness=${JKS_ORCHESTRATOR_HARNESS:-${JKS_HARNESS:-agy}}

if [ -n "${HC_TERMINAL_ID:-}" ] && [ "${HERDR_ENV:-}" != 1 ]; then
  st orch register --project "$project" --backend hc --target "$HC_TERMINAL_ID" --pid "$$" >/dev/null 2>&1 || true
  export JKS_ORCH_TERMINAL="$HC_TERMINAL_ID"
elif [ "${HERDR_ENV:-}" = 1 ] && [ -n "${HERDR_PANE_ID:-}" ]; then
  st orch register --project "$project" --backend herdr --target "$HERDR_PANE_ID" --pid "$$" >/dev/null 2>&1 || true
  export JKS_ORCH_PANE="$HERDR_PANE_ID"
fi

case "$harness" in
  claude)
    settings=$(cfg_file settings/claude-orchestrator.json)
    [ -f "$settings" ] || { echo "missing $settings: copy it from the jks project template" >&2; exit 2; }
    args=(--model "${JKS_ORCHESTRATOR_MODEL:-claude-opus-5-5}" --append-system-prompt "$body" --settings "$settings")
    [ -n "${JKS_ORCHESTRATOR_EFFORT:-}" ] && args+=(--effort "$JKS_ORCHESTRATOR_EFFORT")
    JKS_ROLE=orchestrator JKS_LAYOUT=$layout exec claude "${args[@]}" ;;
  agy)
    settings=$(cfg_file settings/orchestrator.json)
    [ -f "$settings" ] || { echo "missing $settings: copy it from the jks project template" >&2; exit 2; }
    args=(--model "${JKS_ORCHESTRATOR_MODEL:-gemini-4-neon-medium}" --settings "$settings" --mode accept-edits)
    [ -n "${JKS_ORCHESTRATOR_EFFORT:-}" ] && args+=(--effort "$JKS_ORCHESTRATOR_EFFORT")
    if [ "$layout" = outside ] || [ "${JKS_AGY_DEFAULT_AGENT:-}" = 1 ]; then
      rules_file=$(plugin_file rules/AGENTS.md)
      rules=""
      [ -f "$rules_file" ] && rules="$(cat "$rules_file")"$'\n\n'
      prompt="$body

${rules}Project $project uses outside layout ($cfg_dir). Run 'jks board' first and ask what to work on."
      JKS_ROLE=orchestrator JKS_LAYOUT=$layout exec agy "${args[@]}" -i "$prompt"
    else
      JKS_ROLE=orchestrator JKS_LAYOUT=$layout exec agy --agent orchestrator "${args[@]}"
    fi ;;
  *)
    echo "jks orch: unsupported harness '$harness' (set JKS_ORCHESTRATOR_HARNESS or JKS_HARNESS to agy or claude)" >&2
    exit 2 ;;
esac
