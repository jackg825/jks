#!/usr/bin/env bash
# jstack orch    Interactive orchestrator agent (claude) in this terminal, for the current repo.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
role=.agents/plugins/jstack/agents/orchestrator.md
settings=.jstack/settings/claude-orchestrator.json
[ -f "$role" ] || { echo "missing $role: copy the jstack project template into this repo" >&2; exit 2; }
[ -f "$settings" ] || { echo "missing $settings: copy it from the jstack project template" >&2; exit 2; }
body=$(awk 'f >= 2 { print } /^---$/ { f++ }' "$role")
args=(--model "${JSTACK_ORCHESTRATOR_MODEL:-claude-opus-5-5}" --append-system-prompt "$body" --settings "$settings")
[ -n "${JSTACK_ORCHESTRATOR_EFFORT:-}" ] && args+=(--effort "$JSTACK_ORCHESTRATOR_EFFORT")
exec claude "${args[@]}"
