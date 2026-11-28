#!/usr/bin/env bash
# checks.sh <task-id>    Deterministic gate. Writes checks.feedback.md, checks/failed.txt and fail-first.json. Exit 0 pass, 1 fail.
set -uo pipefail
task=${1:?}
dir=.team/tasks/$task
base=$(jq -er '.base_ref' "$dir/task.json") || exit 1
fb="$dir/checks.feedback.md"
mkdir -p "$dir/checks"
printf '# Checks failed\n\n' > "$fb"
: > "$dir/checks/failed.txt"
fail=0
note() { printf '%s\n' "$1" >> "$fb"; fail=1; }
failed() { printf '%s\n' "$1" >> "$dir/checks/failed.txt"; }

[ -s "$dir/impl-notes.md" ] || { note "- $dir/impl-notes.md is missing or empty."; failed impl-notes; }
dirty=$(git status --porcelain | cut -c4- | grep -v '^\.team/tasks/' || true)
[ -z "$dirty" ] || { note "- Uncommitted changes. Commit your work: $(printf '%s' "$dirty" | tr '\n' ' ')"; failed uncommitted; }
changed=$(git diff --name-only "$base"...HEAD)
[ -n "$changed" ] || { note "- No committed changes against $base."; failed no-changes; }

while IFS= read -r f; do
  [ -n "$f" ] || continue
  ok=0
  while IFS= read -r p; do
    case $f in "$p"*) ok=1; break ;; esac
  done < <(jq -r '.scope.paths[]' "$dir/task.json")
  [ "$ok" = 1 ] || { note "- Out of scope: $f is not under scope.paths. Revert it, or write BLOCKED: need <path> because <reason>."; failed scope; }
done <<<"$changed"

if [ -f .team/checks.json ]; then
  while IFS=$(printf '\t') read -r name cmd; do
    [ -n "$name" ] || continue
    log="$dir/checks/$name.log"
    if ! bash -c "$cmd" > "$log" 2>&1; then
      note "- Check '$name' failed (\`$cmd\`). Last lines of $log:"
      tail -n "${TEAM_CHECK_TAIL:-30}" "$log" | sed 's/^/    /' >> "$fb"
      failed "$name"
    fi
  done < <(jq -r '.commands[] | [.name, .run] | @tsv' .team/checks.json)
else
  note "- .team/checks.json is missing: this project has no checks defined."
  failed checks-json
fi
sort -u -o "$dir/checks/failed.txt" "$dir/checks/failed.txt"

ff=not_configured tfiles=()
trun=$(jq -r '.tests.run // empty' .team/checks.json 2>/dev/null)
if [ -n "$trun" ] && [ "$(jq -r '.verify.fail_first' "$dir/task.json")" != false ]; then
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    while IFS= read -r p; do
      case $f in "$p"*) tfiles+=("$f"); break ;; esac
    done < <(jq -r '.tests.paths[]?' .team/checks.json)
  done < <(git diff --name-only --diff-filter=AM "$base"...HEAD)
  if [ ${#tfiles[@]} -eq 0 ]; then
    ff=no_test_changes
  else
    tmp=$(mktemp -d) log="$PWD/$dir/checks/fail-first.log"
    if git worktree add -q --detach "$tmp/base" "$(git merge-base "$base" HEAD)" > "$log" 2>&1; then
      for f in "${tfiles[@]}"; do
        mkdir -p "$tmp/base/$(dirname "$f")"
        git show "HEAD:$f" > "$tmp/base/$f"
      done
      if (cd "$tmp/base" && bash -c "${trun//\{files\}/${tfiles[*]}}") >> "$log" 2>&1; then
        ff=passes_on_base
      else
        ff=fails_on_base
      fi
      git worktree remove --force "$tmp/base" >/dev/null 2>&1
    else
      ff=not_configured
    fi
    rm -rf "$tmp"
  fi
fi
jq -n --arg s "$ff" '{status: $s, files: $ARGS.positional}' --args ${tfiles[@]+"${tfiles[@]}"} > "$dir/fail-first.json"
exit "$fail"
