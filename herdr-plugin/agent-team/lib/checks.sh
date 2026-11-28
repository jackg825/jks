#!/usr/bin/env bash
# checks.sh <task-id>    Deterministic gate. Writes checks.feedback.md. Exit 0 pass, 1 fail.
set -uo pipefail
task=${1:?}
dir=.team/tasks/$task
base=$(jq -er '.base_ref' "$dir/task.json") || exit 1
fb="$dir/checks.feedback.md"
mkdir -p "$dir/checks"
printf '# Checks failed\n\n' > "$fb"
fail=0
note() { printf '%s\n' "$1" >> "$fb"; fail=1; }

[ -s "$dir/impl-notes.md" ] || note "- $dir/impl-notes.md is missing or empty."
dirty=$(git status --porcelain | cut -c4- | grep -v '^\.team/tasks/' || true)
[ -z "$dirty" ] || note "- Uncommitted changes. Commit your work: $(printf '%s' "$dirty" | tr '\n' ' ')"
changed=$(git diff --name-only "$base"...HEAD)
[ -n "$changed" ] || note "- No committed changes against $base."

while IFS= read -r f; do
  [ -n "$f" ] || continue
  ok=0
  while IFS= read -r p; do
    case $f in "$p"*) ok=1; break ;; esac
  done < <(jq -r '.scope.paths[]' "$dir/task.json")
  [ "$ok" = 1 ] || note "- Out of scope: $f is not under scope.paths. Revert it, or write BLOCKED: need <path> because <reason>."
done <<<"$changed"

if [ -f .team/checks.json ]; then
  while IFS=$(printf '\t') read -r name cmd; do
    [ -n "$name" ] || continue
    log="$dir/checks/$name.log"
    if ! bash -c "$cmd" > "$log" 2>&1; then
      note "- Check '$name' failed (\`$cmd\`). Last lines of $log:"
      tail -n "${TEAM_CHECK_TAIL:-30}" "$log" | sed 's/^/    /' >> "$fb"
    fi
  done < <(jq -r '.commands[] | [.name, .run] | @tsv' .team/checks.json)
else
  note "- .team/checks.json is missing: this project has no checks defined."
fi
exit "$fail"
