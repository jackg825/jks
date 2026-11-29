#!/usr/bin/env bash
# jstack tidy    Close Herdr App tabs left by tickets that are no longer running or waiting for you.
set -uo pipefail
st() { python3 "$JSTACK_PLUGIN_ROOT/lib/jstack_state.py" "$@"; }
command -v herdr-app >/dev/null || { echo "tidy: herdr-app is not installed"; exit 0; }
live=$(st task list --status running,needs_you --limit 100000 --json 2>/dev/null | jq -c '[.[] | [.repo_dir, .task]]')
known=$(st task list --limit 100000 --json 2>/dev/null | jq -c '[.[] | [.repo_dir, .task]]')
n=0
while IFS=$'\t' read -r tab name; do
  [ -n "$tab" ] || continue
  herdr-app do tab.close --id "$tab" --confirmed true >/dev/null 2>&1 && { echo "closed tab $name"; n=$((n + 1)); }
done < <(herdr-app ls 2>/dev/null | jq -r --argjson live "${live:-[]}" --argjson known "${known:-[]}" '
  .spaces[] | .folder as $f | .tabs[]
  | select(all(.terminals[]; .status == null or .status == "idle" or .status == "done"))
  | select([$f, .name] as $k | ($known | index([$k])) and (($live | index([$k])) | not))
  | [.id, .name] | @tsv')
echo "tidy: $n tab(s) closed"
