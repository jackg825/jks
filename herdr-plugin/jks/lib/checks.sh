#!/usr/bin/env bash
# checks.sh <task-id>    Deterministic gate. Writes checks.feedback.md, checks/failed.txt, fail-first.json and test-changes.json. Exit 0 pass, 1 fail.
set -uo pipefail
task=${1:?}
dir=.jks/tasks/$task
rm -f "$dir/checks/failure.sig"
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
dirty=$(git -c core.quotePath=false status --porcelain | cut -c4- | grep -v '^\.jks/tasks/' || true)
[ -z "$dirty" ] || { note "- Uncommitted changes. Commit your work: $(printf '%s' "$dirty" | tr '\n' ' ')"; failed uncommitted; }
changed=$(git -c core.quotePath=false diff --name-only --no-renames "$base"...HEAD)
[ -n "$changed" ] || { note "- No committed changes against $base."; failed no-changes; }

while IFS= read -r f; do
  [ -n "$f" ] || continue
  ok=0
  while IFS= read -r p; do
    case $p in
      */) case $f in "$p"*) ok=1; break ;; esac ;;
      *)  case $f in "$p"|"$p"/*) ok=1; break ;; esac ;;
    esac
  done < <(jq -r '.scope.paths[]' "$tj")
  [ "$ok" = 1 ] || { note "- Out of scope: $f is not under scope.paths. Revert it, or write BLOCKED: need <path> because <reason>."; failed scope; }
done <<<"$changed"

while IFS= read -r f; do
  [ -n "$f" ] || continue
  case $f in
    .jks/checks.json|.jks/settings/*|.agents/plugins/jks/*)
      note "- Protected: $f defines or permits the checks and must not change on a task branch. Revert it, or write BLOCKED: need $f because <reason>."; failed protected ;;
    .jks/*)
      [ "$layout" = outside ] || continue
      note "- Protected: $f is under .jks/, but this project keeps its jks files outside the repository; remove it from the branch."; failed protected ;;
  esac
done <<<"$changed"

secret='AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,}|-----BEGIN ([A-Z]+ )?PRIVATE KEY|xox[boaprs]-[A-Za-z0-9-]{10,}'
while IFS= read -r f; do
  [ -n "$f" ] || continue
  n=$(git -c core.quotePath=false diff -U0 "$base"...HEAD -- "$f" | grep '^+' | grep -v '^+++' | grep -cE -e "$secret")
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

read_check_config() {
  local text=""
  # read -d '' succeeds at a NUL. At EOF it leaves the whole file available to the JSON parser.
  LC_ALL=C IFS= read -r -d '' text && return 1
  printf '%s' "$text"
}
jks_gate_manifest=$(mktemp) || exit 1
trap 'rm -f "$jks_gate_manifest"' EXIT
if [ ! -f "$cj" ]; then
  note "- .jks/checks.json is missing: this project has no checks defined."
  failed checks-json
elif ! read_check_config < "$cj" | jq -sj '
  def text: type == "string" and test("[^[:space:]]") and index("\u0000") == null;
  if length == 1 then .[0].commands else null end
  | if type == "array" and all(.[]; (.name | text and (test("[/\r\n]") | not)) and (.run | text))
    then .[] | .name, "\u0000", .run, "\u0000"
    else error("expected an array of named commands") end' > "$jks_gate_manifest"; then
  : > "$jks_gate_manifest"
  note "- Invalid .jks/checks.json: commands must be an array of named shell commands."
  failed checks-json
fi
jks_gate_identified=1
jks_gate_evidence=$(git hash-object --no-filters "$fb") || jks_gate_identified=0
failure_output() {
  local direct_analyzer=0
  [ "$2" = "flutter analyze" ] && direct_analyzer=1
  # Some awks truncate a line at NUL, losing the bytes that distinguish two failures.
  LC_ALL=C tr -d '\000' < "$1" | cmp -s "$1" - || return 1
  LC_ALL=C tr '\r' '\n' < "$1" | LC_ALL=C awk -v direct_analyzer="$direct_analyzer" '
    BEGIN {
      count="[0-9]+ ((subtests )?(passed|failed)|skipped|deselected|xfailed|xpassed|errors?|warnings?)"
      pytest_summary="^(=+ )?" count "(, " count ")* in [0-9.]+s( \\([0-9]+:[0-9]+:[0-9]+\\))?( =+)?$"
    }
    /^(FAIL|ERROR): [^ ]+ \([^)]+\)|^FAILED [^ ]+::|^test [^ ]+ \.\.\. FAILED$|:[0-9]+:[[:space:]]*(fatal )?[Ee]rror/ { found=1 }
    $0 ~ pytest_summary { sub(/^=+ /, ""); sub(/ in [0-9].*$/, "") }
    /^[[:space:]]*Finished `(dev|test|release|bench)` profile \[[^]]+\] target\(s\) in ([0-9]+m )?[0-9.]+s$/ { sub(/ in ([0-9]+m )?[0-9.]+s$/, "") }
    /^test result: (ok|FAILED)\. [0-9]+ passed; [0-9]+ failed; [0-9]+ ignored; [0-9]+ measured; [0-9]+ filtered out; finished in [0-9.]+s$/ { sub(/; finished in [0-9.]+s$/, "") }
    /^[[:space:]]*error (•|-) / && /:[0-9]+:[0-9]+ (•|-) / { found=1 }
    direct_analyzer && /^[[:space:]]*(warning|info) (•|-) / && /:[0-9]+:[0-9]+ (•|-) [[:alnum:]_]+[[:space:]]*$/ { advice=1 }
    /^[[:space:]]*--> .+:[0-9]+:[0-9]+$/ && previous ~ /^error(\[[[:alnum:]]+\])?: / { found=1 }
    previous == "Failing tests:" && /^  .+\.dart: .+/ { found=1 }
    { previous=$0 }
    /^[0-9]+:[0-9][0-9] \+[0-9]+( [~-][0-9]+)*: / {
      if (/\.dart: .+ \[E\][[:space:]]*$/) found=1
      sub(/^[0-9]+:[0-9][0-9] /, "")
    }
    /^Ran [0-9]+ tests? in [0-9.]+s$/ { sub(/ in [0-9.]+s$/, "") }
    /^[0-9]+ issues? found\. \(ran in [0-9.]+s\)$/ { issues=$1; sub(/ \(ran in [0-9.]+s\)$/, "") }
    { print }
    END { exit !(found || (advice && issues > 0)) }'
}
jks_gate_command_index=0
while IFS= read -r -d '' name && IFS= read -r -d '' cmd; do
  jks_gate_command_index=$((jks_gate_command_index + 1))
  log="$dir/checks/$name.log"
  if ! bash -c "$cmd" </dev/null > "$log" 2>&1; then
    # A marker establishes failure; compare the whole log so a shared header cannot hide changed details.
    if jks_gate_digest=$(failure_output "$log" "$cmd" | git hash-object --stdin); then
      jks_gate_evidence="$jks_gate_evidence"$'\n'"$jks_gate_command_index $name $jks_gate_digest"
    else
      jks_gate_identified=0
    fi
    note "- Check '$name' failed (\`$cmd\`). Last lines of $log:"
    tail -n "${JKS_CHECK_TAIL:-30}" "$log" | sed 's/^/    /' >> "$fb"
    failed "$name"
  fi
done < "$jks_gate_manifest"
rm -f "$jks_gate_manifest"
sort -u -o "$dir/checks/failed.txt" "$dir/checks/failed.txt"

ff=not_configured tfiles=() ff_tmp="" ff_pid=""
cleanup_ff() {
  if [ -n "${ff_pid:-}" ]; then
    kill -TERM "$ff_pid" 2>/dev/null || true
    wait "$ff_pid" 2>/dev/null || true
    ff_pid=""
  fi
  [ -n "${ff_tmp:-}" ] || return 0
  [ -d "$ff_tmp/base" ] && git worktree remove --force "$ff_tmp/base" >/dev/null 2>&1 || true
  rm -rf "$ff_tmp"
  ff_tmp=""
}
trap 'cleanup_ff' EXIT
trap 'cleanup_ff; exit 143' TERM
trap 'cleanup_ff; exit 130' INT
trun=$(jq -r '.tests.run // empty' "$cj" 2>/dev/null)
if [ -n "$trun" ] && [ "$(jq -r '.verify.fail_first' "$tj")" != false ]; then
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    while IFS= read -r p; do
      case $f in "$p"*) tfiles+=("$f"); break ;; esac
    done < <(jq -r '.tests.paths[]?' "$cj")
  done < <(git -c core.quotePath=false diff --name-only --diff-filter=AM "$base"...HEAD)
  if [ ${#tfiles[@]} -eq 0 ]; then
    ff=no_test_changes
  else
    ff_tmp=$(mktemp -d) log="$PWD/$dir/checks/fail-first.log"
    if git worktree add -q --detach "$ff_tmp/base" "$(git merge-base "$base" HEAD)" > "$log" 2>&1; then
      for f in "${tfiles[@]}"; do
        mkdir -p "$ff_tmp/base/$(dirname "$f")"
        git show "HEAD:$f" > "$ff_tmp/base/$f"
      done
      q=$(printf '%q ' "${tfiles[@]}")
      (cd "$ff_tmp/base" && bash -c "${trun//\{files\}/${q% }}") >> "$log" 2>&1 &
      ff_pid=$!
      if wait "$ff_pid"; then
        ff=passes_on_base
      else
        ff=fails_on_base
      fi
      ff_pid=""
    else
      ff=not_configured
    fi
    cleanup_ff
  fi
fi
rm -f "$dir/test-changes.json"
if jq -e '.tests.paths | length > 0' "$cj" >/dev/null 2>&1; then
  tc=""
  while IFS=$(printf '\t') read -r s old new; do
    while IFS= read -r p; do
      case $old in "$p"*)
        n=$(git -c core.quotePath=false diff -M --numstat "$base"...HEAD -- "$old" ${new:+"$new"} | awk '{ n += $2 } END { print n + 0 }')
        tc="$tc$(printf '%s\t%s\t%s' "$old" "${s:0:1}" "$n")"$'\n'; break ;;
      esac
    done < <(jq -r '.tests.paths[]' "$cj")
  done < <(git -c core.quotePath=false diff --name-status -M --diff-filter=MRD "$base"...HEAD)
  [ -z "$tc" ] || printf '%s' "$tc" | jq -R -s '[split("\n")[] | select(length > 0) | split("\t")
    | {file: .[0], change: {M: "modified", R: "renamed", D: "deleted"}[.[1]], removed_lines: (.[2] | tonumber)}]' > "$dir/test-changes.json"
fi
jq -n --arg s "$ff" '{status: $s, files: $ARGS.positional}' --args ${tfiles[@]+"${tfiles[@]}"} > "$dir/fail-first.json"
if [ "$fail" = 1 ] && [ "$jks_gate_identified" = 1 ]; then
  printf 'checks %s\n' "$jks_gate_evidence" > "$dir/checks/failure.sig"
fi
exit "$fail"
