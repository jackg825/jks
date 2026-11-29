#!/usr/bin/env bash
# jks orch    Interactive orchestrator agent (claude) in this terminal, for the current repo.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
. "$JKS_PLUGIN_ROOT/lib/common.sh"
role=$(plugin_file agents/orchestrator.md)
settings=$(cfg_file settings/claude-orchestrator.json)
[ -f "$role" ] || { echo "missing $role: copy the jks project template into this repo, or run 'jks setup'" >&2; exit 2; }
[ -f "$settings" ] || { echo "missing $settings: copy it from the jks project template" >&2; exit 2; }
body=$(awk 'f >= 2 { print } /^---$/ { f++ }' "$role")
args=(--model "${JKS_ORCHESTRATOR_MODEL:-claude-opus-5-5}" --append-system-prompt "$body" --settings "$settings")
[ -n "${JKS_ORCHESTRATOR_EFFORT:-}" ] && args+=(--effort "$JKS_ORCHESTRATOR_EFFORT")
exec claude "${args[@]}"
