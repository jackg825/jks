#!/usr/bin/env bash
# checks.sh <task-id>    Deterministic gate. Writes checks.feedback.md, checks/failed.txt, fail-first.json and test-changes.json. Exit 0 pass, 1 fail.
set -uo pipefail
task=${1:?}
dir=.jks/tasks/$task
. "$JKS_PLUGIN_ROOT/lib/common.sh"
tj=$(cfg_file "tasks/$task/task.json")
base=$(jq -er '.base_ref' "$tj") || exit 1
fb="$dir/checks.feedback.md"
mkdir -p "$dir/checks"
printf '# Checks failed\n\n' > "$fb"
: > "$dir/checks/failed.txt"
fail=0
cj=$(cfg_file checks.json)
note() { printf '%s\n' "$1" >> "$fb"; fail=1; }
failed() { printf '%s\n' "$1" >> "$dir/checks/failed.txt"; }

[ "$tj" -ef "$dir/task.json" ] || cmp -s "$tj" "$dir/task.json" || {
  if [ "$layout" = outside ]; then src="the ticket file outside the repository"; else src="the main checkout's copy"; fi
  note "- $dir/task.json differs from $src. The ticket is read from there; leave $dir/task.json alone and do not edit, move or delete it. It is restored before the next round."
  failed task-json; }

if contract=$(st feature contract "$project/$task" 2>&1); then
  cfeat=$(jq -r '.feature // empty' <<<"$contract")
  if [ -n "$cfeat" ]; then
    want=$(jq -r .hash <<<"$contract")
    if [ ! -d "$dir/contract" ] || [ "$(st feature hash "$dir/contract")" != "$want" ]; then
      note "- $dir/contract/ differs from the contract snapshot of feature $cfeat (hash ${want:0:12}). It is the agreement every ticket of the feature is held to; leave it alone and do not edit, add, move or delete files in it. It is restored before the next round."
      failed contract
    fi
  fi
else
  note "- $contract"; failed contract
fi

[ -s "$dir/impl-notes.md" ] || { note "- $dir/impl-notes.md is missing or empty."; failed impl-notes; }
dirty=$(git status --porcelain | cut -c4- | grep -v '^\.jks/tasks/' || true)
[ -z "$dirty" ] || { note "- Uncommitted changes. Commit your work: $(printf '%s' "$dirty" | tr '\n' ' ')"; failed uncommitted; }
changed=$(git diff --name-only "$base"...HEAD)
[ -n "$changed" ] || { note "- No committed changes against $base."; failed no-changes; }

while IFS= read -r f; do
  [ -n "$f" ] || continue
  ok=0
  while IFS= read -r p; do
    case $f in "$p"*) ok=1; break ;; esac
  done < <(jq -r '.scope.paths[]' "$tj")
  [ "$ok" = 1 ] || { note "- Out of scope: $f is not under scope.paths. Revert it, or write BLOCKED: need <path> because <reason>."; failed scope; }
done <<<"$changed"

while IFS= read -r f; do
  case $f in
    .jks/checks.json|.jks/settings/*|.agents/plugins/jks/*)
      note "- Protected: $f defines or permits the checks and must not change on a task branch. Revert it, or write BLOCKED: need $f because <reason>."; failed protected ;;
    .jks/*)
      [ "$layout" = outside ] || continue
      note "- Protected: $f is under .jks/, but this project keeps its jks files outside the repository; remove it from the branch."; failed protected ;;
  esac
done < <(git diff --name-only --no-renames "$base"...HEAD)

secret='AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,}|-----BEGIN ([A-Z]+ )?PRIVATE KEY|xox[boaprs]-[A-Za-z0-9-]{10,}'
while IFS= read -r f; do
  [ -n "$f" ] || continue
  n=$(git diff -U0 "$base"...HEAD -- "$f" | grep '^+' | grep -v '^+++' | grep -cE -e "$secret")
  [ "$n" -eq 0 ] || { note "- Possible secret in $f ($n added line(s) look like a key or token). Remove it, read it from the environment instead, and rewrite the commit so it is not in the branch history."; failed secrets; }
done <<<"$changed"

if [ "$(jq -r '.verify.allow_silencers // false' "$tj" 2>/dev/null)" != true ] &&
   [ "$(jq -r 'if .silencers == false then "false" else "true" end' "$cj" 2>/dev/null || echo true)" != false ]; then
  while IFS=$(printf '\t') read -r n f; do
    [ -n "$f" ] || continue
    note "- Lint/type/test silencer in $f ($n added line(s) suppress checks). Fix the underlying issue instead of silencing it, or write BLOCKED: need silencer in $f because <reason> (a human can allow it with verify.allow_silencers: true in task.json)."
    failed silencers
  done < <(bash "$JKS_PLUGIN_ROOT/lib/silencers.sh" --range "$base"...HEAD)
fi

if [ -f "$cj" ]; then
  while IFS=$(printf '\t') read -r name cmd; do
    [ -n "$name" ] || continue
    log="$dir/checks/$name.log"
    if ! bash -c "$cmd" > "$log" 2>&1; then
      note "- Check '$name' failed (\`$cmd\`). Last lines of $log:"
      tail -n "${JKS_CHECK_TAIL:-30}" "$log" | sed 's/^/    /' >> "$fb"
      failed "$name"
    fi
  done < <(jq -r '.commands[] | [.name, .run] | @tsv' "$cj")
else
  note "- .jks/checks.json is missing: this project has no checks defined."
  failed checks-json
fi
sort -u -o "$dir/checks/failed.txt" "$dir/checks/failed.txt"

ff=not_configured tfiles=()
trun=$(jq -r '.tests.run // empty' "$cj" 2>/dev/null)
if [ -n "$trun" ] && [ "$(jq -r '.verify.fail_first' "$tj")" != false ]; then
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    while IFS= read -r p; do
      case $f in "$p"*) tfiles+=("$f"); break ;; esac
    done < <(jq -r '.tests.paths[]?' "$cj")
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
      q=$(printf '%q ' "${tfiles[@]}")
      if (cd "$tmp/base" && bash -c "${trun//\{files\}/${q% }}") >> "$log" 2>&1; then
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
rm -f "$dir/test-changes.json"
if jq -e '.tests.paths | length > 0' "$cj" >/dev/null 2>&1; then
  tc=""
  while IFS=$(printf '\t') read -r s old new; do
    while IFS= read -r p; do
      case $old in "$p"*)
        n=$(git diff -M --numstat "$base"...HEAD -- "$old" ${new:+"$new"} | awk '{ n += $2 } END { print n + 0 }')
        tc="$tc$(printf '%s\t%s\t%s' "$old" "${s:0:1}" "$n")"$'\n'; break ;;
      esac
    done < <(jq -r '.tests.paths[]' "$cj")
  done < <(git diff --name-status -M --diff-filter=MRD "$base"...HEAD)
  [ -z "$tc" ] || printf '%s' "$tc" | jq -R -s '[split("\n")[] | select(length > 0) | split("\t")
    | {file: .[0], change: {M: "modified", R: "renamed", D: "deleted"}[.[1]], removed_lines: (.[2] | tonumber)}]' > "$dir/test-changes.json"
fi
jq -n --arg s "$ff" '{status: $s, files: $ARGS.positional}' --args ${tfiles[@]+"${tfiles[@]}"} > "$dir/fail-first.json"
exit "$fail"
