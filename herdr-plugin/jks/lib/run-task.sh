#!/usr/bin/env bash
# jks run-task <task-id>    Runs inside the task's worktree: worker -> checks -> reviewer, until approved.
# Exit codes: 0 approved | 4 needs a human | 5 already claimed | 6 at capacity | 7 paused | 1 harness failure
# limits.max_cost_usd (or JKS_MAX_COST_USD) caps the cost of this run; cost accumulates within one run only.
set -uo pipefail
task=${1:?usage: jks run-task <task-id>}
cd "$(git rev-parse --show-toplevel)" || exit 1
dir=.jks/tasks/$task
. "$JKS_PLUGIN_ROOT/lib/common.sh"
JKS_TASK_FILE=$(cfg_file "tasks/$task/task.json")
export JKS_TASK_FILE
[ -s "$JKS_TASK_FILE" ] || { echo "missing $JKS_TASK_FILE" >&2; exit 2; }
mkdir -p "$dir"
exec > >(tee -a "$dir/run.log") 2>&1
models=$(role_var worker MODELS | tr -d ' ')
if [ -n "$models" ]; then wmodel=${models%%,*}; else wmodel=$(need_model worker) || exit 2; fi
need_model reviewer >/dev/null || exit 2
check_mode worker && check_mode reviewer || exit 2
cfeat=$(st feature contract "$project/$task" | jq -r '.feature // empty') || exit 2
chash=""
put_contract() {  # the feature's contract snapshot, copied read-only into the ticket folder; a changed copy is replaced
  [ -n "$cfeat" ] || return 0
  local c
  c=$(st feature contract "$project/$task") || return 1
  chash=$(jq -r .hash <<<"$c")
  chmod -R u+w "$dir/contract" 2>/dev/null; rm -rf "$dir/contract"
  mkdir -p "$dir/contract" && cp -R "$(jq -r .dir <<<"$c")/." "$dir/contract/" &&
    find "$dir/contract" -type f -exec chmod a-w {} +
}
max=$(jq -r '.limits.max_rounds // 3' "$JKS_TASK_FILE")
cap=$(jq -r '.limits.max_cost_usd // empty' "$JKS_TASK_FILE")
cap=${cap:-${JKS_MAX_COST_USD:-}}
base=$(jq -r '.base_ref' "$JKS_TASK_FILE")

rid=$(st run start --project "$project" --task "$task" --role worker --kind pipeline --pid "$$" \
        --worktree "$PWD" --pane "${HERDR_PANE_ID:-${HC_TERMINAL_ID:-}}" --harness "$(harness_of worker)" --model "$wmodel" \
        --lease-sec "${JKS_TASK_LEASE:-14400}") || exit $?

child_pid=""
kill_tree() {
  local p=$1 c
  for c in $(pgrep -P "$p" 2>/dev/null); do kill_tree "$c"; done
  kill -TERM "$p" 2>/dev/null || true
}
check_paused() {
  if [ "$(st run status "$rid" 2>/dev/null || true)" = "paused" ]; then
    echo "PAUSED $project/$task (run $rid)"
    exit 7
  fi
}
on_signal() {
  local code=$1
  if [ -n "${child_pid:-}" ]; then
    kill_tree "$child_pid"
    wait "$child_pid" 2>/dev/null || true
    child_pid=""
  fi
  check_paused
  exit "$code"
}
trap 'on_signal 143' TERM
trap 'on_signal 130' INT
run_interruptible() {
  "$@" &
  child_pid=$!
  wait "$child_pid"
  local rc=$?
  child_pid=""
  check_paused
  return "$rc"
}

ticket() { st task set "$project/$task" --force --status "$@" 2>/dev/null || true; }
check_paused
ticket running --detail "run $rid"

round=1 conv="" cost=0 tin=0 tout=0 nocost=0
stage() {  # stage <name> <detail>
  local r=$(( round > max ? max : round )) state=working where
  where="$task round $r/$max"
  [ "$1" = prepare ] && where=$task
  printf '[%s] %s: %s%s\n' "$(date +%H:%M:%S)" "$where" "$1" "${2:+ ($2)}"
  st run stage "$rid" --stage "$1" --round "$r" >/dev/null 2>&1 || true
  case $1 in needs_human) state=blocked ;; approved) state=idle ;; esac
  if [ -n "${HC_TERMINAL_ID:-}" ] && [ "${HERDR_ENV:-}" != 1 ]; then
    [ "$state" = idle ] && state=done
    printf '\033]7501;state=%s:app=jks\033\\' "$state" > /dev/tty 2>/dev/null || true
    return 0
  fi
  [ "${HERDR_ENV:-}" = 1 ] && [ -n "${HERDR_PANE_ID:-}" ] || return 0
  herdr pane report-metadata "$HERDR_PANE_ID" --source jks --title "$task r$r $1" \
    --token task="$task" --token round="$r/$max" --token stage="$1" >/dev/null 2>&1 || true
  herdr pane report-agent "$HERDR_PANE_ID" --source jks --agent jks --state "$state" \
    ${2:+--message "$1: $2"} >/dev/null 2>&1 || true
}

tell() {
  if [ -n "${HC_TERMINAL_ID:-}" ] && [ "${HERDR_ENV:-}" != 1 ]; then
    return 0
  fi
  [ "${HERDR_ENV:-}" = 1 ] || return 0
  herdr notification show "$project/$task: $1" --sound "${2:-done}" >/dev/null 2>&1 || true
  [ -n "${JKS_ORCH_PANE:-}" ] && herdr agent prompt "$JKS_ORCH_PANE" \
    "Task $task finished: $1. Run 'jks board' and decide the next step." >/dev/null 2>&1 || true
}
human() {  # human <question>
  check_paused
  stage needs_human "$1"
  st escalate --project "$project" --task "$task" --question "$1" >/dev/null
  ticket needs_you --detail "$1"
  st run finish "$rid" --result needs_human --cost "${cost:-0}" --tokens-in "${tin:-0}" --tokens-out "${tout:-0}" --evidence "$PWD/$dir"
  tell "needs you: $1" request
  echo "NEEDS_HUMAN $1"
  exit 4
}

stage prepare "$(harness_of worker) $wmodel"
hnote=$(st task show "$project/$task" --json 2>/dev/null | jq -r '.task.note // empty')
if [ -n "$hnote" ]; then
  printf '# Guidance from the human\n\n%s\n' "$hnote" > "$dir/human-note.md"
  st task note "$project/$task" --clear --text "note consumed by run $rid, written to $dir/human-note.md" || true
fi

resume=$(st task resume "$project/$task" --clear 2>/dev/null || true)
if [ "$resume" = review ] && { [ ! -s "$dir/impl-notes.md" ] || [ -z "$(git log --oneline "$base"..HEAD 2>/dev/null)" ]; }; then
  echo "review-only was requested but there is no finished work on this branch; running the worker"
  resume=""
fi
pickup=""
if [ "$resume" != review ]; then
  ncommits=$(git rev-list --count "$base"..HEAD 2>/dev/null || echo 0)
  nfiles=$(git status --porcelain | cut -c4- | grep -vc '^\.jks/tasks/')
  if [ "${ncommits:-0}" -gt 0 ] || [ "$nfiles" -gt 0 ]; then
    pickup="$ncommits commits since $base, $nfiles uncommitted files"
    st event --project "$project" --task "$task" --type pickup --detail "$pickup"
  fi
  ckpt=$(st task checkpoint "$project/$task" 2>/dev/null || echo '{}')
  saved_conv=$(jq -r '.conv_id // empty' <<<"$ckpt")
  saved_harness=$(jq -r '.conv_harness // empty' <<<"$ckpt")
  if [ -n "$saved_conv" ] && [ "$saved_harness" = "$(harness_of worker)" ]; then
    conv=$saved_conv
    st event --project "$project" --task "$task" --type resumed-session \
      --detail "harness $saved_harness session ${conv:0:24}" >/dev/null 2>&1 || true
  elif [ -n "$saved_conv" ] && [ -n "$saved_harness" ]; then
    st event --project "$project" --task "$task" --type fresh-session \
      --detail "harness changed ($saved_harness -> $(harness_of worker)); starting fresh session" >/dev/null 2>&1 || true
  fi
fi
app_tab() {
  [ -n "${HC_TERMINAL_ID:-}" ] && [ "${HERDR_ENV:-}" != 1 ] || return 0
  herdr-app ls 2>/dev/null | jq -r --arg t "$HC_TERMINAL_ID" \
    '.spaces[].tabs[] | select(any(.terminals[]; .terminal == $t)) | .id' | head -n 1
}
efforts=$(role_var worker EFFORTS)
add_cost() {  # add_cost <raw> <role>
  if [ -n "$cap" ] && [ "$nocost" = 0 ] && ! adapter_has_cost "$1"; then
    nocost=1
    local why="cost cap \$$cap cannot be enforced: the $(harness_of "$2") harness reports no cost for the $2"
    echo "$why"
    st event --project "$project" --task "$task" --type cost-unknown --detail "$why"
  fi
  cost=$(awk -v a="$cost" -v b="$(adapter_cost "$1")" 'BEGIN { printf "%.4f", a + b }')
  tin=$(( tin + $(adapter_tokens "$1" tokens_in) )); tout=$(( tout + $(adapter_tokens "$1" tokens_out) ))
}
refusals() {  # refusals <raw> <role>: one event per refused tool call, one run.log line when there were any
  st refusals --project "$project" --task "$task" --role "$2" --round "$round" --raw "$1" 2>/dev/null || true
}
capped() {
  [ -n "$cap" ] && awk -v a="$cost" -v b="$cap" 'BEGIN { exit !(a + 0 >= b + 0) }' || return 0
  human "cost cap reached: \$$(printf '%.2f' "$cost") of \$$cap after $1 in round $round; raise limits.max_cost_usd or tell the worker what to drop"
}
failsig() {
  printf '%s\n' "$1" > "$dir/fail.r$round.sig"
  if [ -f "$dir/fail.r$((round - 1)).sig" ] && cmp -s "$dir/fail.r$round.sig" "$dir/fail.r$((round - 1)).sig"; then
    same=1
    st event --project "$project" --task "$task" --type same-failure --detail "round $round: $(printf '%s' "$1" | tr '\n' ' ')"
  fi
}
last=start same=0
while [ "$round" -le "$max" ]; do
  st run heartbeat "$rid" --lease-sec "${JKS_TASK_LEASE:-14400}"
  if [ -n "$efforts" ]; then
    e=$(printf '%s' "$efforts" | cut -d, -f"$round"); [ -n "$e" ] || e=${efforts##*,}
    export JKS_ROUND_EFFORT=$e
  fi
  if [ -n "$models" ]; then
    wmodel=$(printf '%s' "$models" | cut -d, -f"$round"); [ -n "$wmodel" ] || wmodel=${models##*,}
  fi
  [ "$JKS_TASK_FILE" -ef "$dir/task.json" ] || cp "$JKS_TASK_FILE" "$dir/task.json"
  sync_copies "$PWD"
  put_contract || human "cannot copy the contract of $cfeat into $dir/contract"
  [ -e "$dir/impl-notes.md" ] && mv "$dir/impl-notes.md" "$dir/impl-notes.r$((round - 1)).md"
  msg="Task $task, round $round of $max. Read $dir/task.json."
  [ "$layout" = outside ] && msg="$msg $(outside_hint "$task")"
  [ -s "$dir/design.md" ] && msg="$msg Follow $dir/design.md."
  [ -n "$cfeat" ] && msg="$msg $dir/contract/ holds the contract of feature $cfeat (hash ${chash:0:12}), the interface agreement this ticket shares with tickets in other repositories: your work must conform to it. It is a read-only copy; do not edit, move or delete it."
  [ -s "$dir/investigate.json" ] && msg="$msg $dir/investigate.json has the root cause and fix plan."
  [ -n "$hnote" ] && msg="$msg Read $dir/human-note.md first: it is guidance from the human and overrides earlier assumptions."
  [ "$round" -gt 1 ] && msg="$msg The last round was rejected: $dir/feedback.md says why. Fix every item in it."
  [ "$same" = 1 ] && msg="$msg The last two rounds failed the same way: before any code change, add a ## Premise section to $dir/impl-notes.md stating the assumption both attempts shared and the command that tests it."
  same=0
  if [ -n "$pickup" ]; then
    notes=$(cd "$dir" && ls impl-notes*.md 2>/dev/null | sed "s|^|$dir/|" | tr '\n' ' ')
    msg="$msg Prior work exists on this branch ($pickup${notes:+; earlier notes: ${notes% }}): continue from it rather than restart."
    pickup=""
  fi
  if pipeline_commits; then
    msg="$msg Done means: every acceptance criterion is met and has a test, the checks in .jks/checks.json pass, and $dir/impl-notes.md says what changed and how you verified it. Do not stage or commit: this harness cannot write the Git index, so the pipeline commits your changes when you stop."
  else
    msg="$msg Done means: every acceptance criterion is met and has a test, the checks in .jks/checks.json pass, your work is committed, and $dir/impl-notes.md says what changed and how you verified it."
  fi

  if [ "$resume" = review ]; then
    resume=""
    [ -e "$dir/impl-notes.r$((round - 1)).md" ] && mv "$dir/impl-notes.r$((round - 1)).md" "$dir/impl-notes.md"
    echo "[$(date +%H:%M:%S)] $task: review only, worker skipped"
  else
  raw="$dir/worker.r$round.raw.json"
  capped "$last"
  stage worker "$(harness_of worker), $wmodel${JKS_ROUND_EFFORT:+, effort $JKS_ROUND_EFFORT}"
  [ -n "$models" ] && st event --project "$project" --task "$task" --type round-model --detail "round $round: $wmodel"
  run_interruptible adapter_run worker "$wmodel" "$msg" "$raw" "" "$conv"
  refusals "$raw" worker
  if ! adapter_ok "$raw"; then
    check_paused
    err_note=""
    if [ -n "$conv" ]; then
      st task checkpoint "$project/$task" --clear >/dev/null 2>&1 || true
      err_note=" (cleared saved session so retry starts fresh)"
    fi
    st event --project "$project" --task "$task" --type harness-error --detail "worker round $round"
    human "worker run failed in round $round$err_note; see $dir/worker.r$round.raw.err"
  fi
  conv=$(adapter_conversation "$raw")
  [ -n "$conv" ] && st run checkpoint "$rid" --conversation "$conv" --harness "$(harness_of worker)" --round "$round" >/dev/null 2>&1 || true
  add_cost "$raw" worker
  last=worker
  capped worker
  if head -n 1 "$dir/impl-notes.md" 2>/dev/null | grep -q '^BLOCKED:'; then
    human "worker: $(head -n 1 "$dir/impl-notes.md")"
  fi
  fi
  if pipeline_commits && [ -n "$(git status --porcelain -- . ':(exclude).jks/tasks')" ]; then
    git add -A -- . && { git reset -q -- .jks/tasks 2>/dev/null; git commit -q -m "jks/$task: round $round"; } && echo "committed the worker's changes: $(git rev-parse --short HEAD)"
  fi

  stage checks ".jks/checks.json"
  run_interruptible bash "$JKS_PLUGIN_ROOT/lib/checks.sh" "$task"; crc=$?
  ffs=$(jq -r '.status // empty' "$dir/fail-first.json" 2>/dev/null)
  [ -n "$ffs" ] && [ "$ffs" != not_configured ] && st event --project "$project" --task "$task" --type fail-first \
      --detail "$ffs" --evidence "$PWD/$dir/fail-first.json"
  if [ "$crc" != 0 ]; then
    cp "$dir/checks.feedback.md" "$dir/feedback.md"
    names=$(tr '\n' ' ' < "$dir/checks/failed.txt" 2>/dev/null)
    st event --project "$project" --task "$task" --type checks-failed --detail "round $round: ${names% }" --evidence "$PWD/$dir/checks.feedback.md"
    failsig "$(cat "$dir/checks/failed.txt" 2>/dev/null)"
    round=$((round + 1)); continue
  fi

  capped "$last"
  stage review "$(harness_of reviewer), $(need_model reviewer)"
  sync_copies "$PWD"
  rhead=$(git rev-parse HEAD) rdirty=$(git diff HEAD --name-only -- . ':(exclude).jks/tasks')
  runtracked=$(git ls-files --others --exclude-standard -- . ':(exclude).jks/tasks')
  rm -f "$dir/review.raw.json" "$dir/review.verdict"
  check_paused
  bash "$JKS_PLUGIN_ROOT/lib/review.sh" "$task" > "$dir/review.verdict" &
  child_pid=$!
  wait "$child_pid"; rrc=$?
  child_pid=""
  check_paused
  verdict=$(cat "$dir/review.verdict" 2>/dev/null || true)
  [ -s "$dir/review.raw.json" ] && add_cost "$dir/review.raw.json" reviewer
  refusals "$dir/review.raw.json" reviewer
  if [ "$(git rev-parse HEAD)" != "$rhead" ]; then
    human "the reviewer moved HEAD from ${rhead:0:12} to $(git rev-parse --short=12 HEAD); nothing was restored, inspect the branch before retrying"
  fi
  changed=$(git diff HEAD --name-only -- . ':(exclude).jks/tasks')
  if [ "$changed" != "$rdirty" ]; then
    human "the reviewer changed tracked files: $(printf '%s' "$changed" | tr '\n' ' '); nothing was restored, inspect the worktree before retrying"
  fi
  untracked=$(git ls-files --others --exclude-standard -- . ':(exclude).jks/tasks')
  if [ "$untracked" != "$runtracked" ]; then
    human "the reviewer created untracked files: $(printf '%s' "$untracked" | tr '\n' ' '); nothing was restored, inspect the worktree before retrying"
  fi
  [ "$rrc" -eq 0 ] || human "review run failed; see $dir/review.raw.err"
  last=review
  [ "$verdict" = approve ] || capped review
  case $verdict in
    approve)
      head=$(git rev-parse --short HEAD)
      sed -n '/^## Learned/,/^## /p' "$dir/impl-notes.md" | sed '1d;/^## /d' > "$dir/learned.md"
      awk '/^[[:space:]]*$/ { next }
           /^[[:space:]]+[^-*[:space:]]/ && n { sub(/^[[:space:]]+/, ""); line[n] = line[n] " " $0; next }
           { sub(/^[[:space:]]*[-*][[:space:]]+/, ""); line[++n] = $0 }
           END { for (i = 1; i <= n && i <= 5; i++) print substr(line[i], 1, 600) }' "$dir/learned.md" | while IFS= read -r lesson; do
        st event --project "$project" --task "$task" --type lesson --detail "$lesson" --evidence "$PWD/$dir/learned.md"
      done
      ok="approved in round $round"
      [ -n "$cfeat" ] && { st feature approved "$project/$task" --hash "$chash"; ok="$ok against the $cfeat contract ${chash:0:12}"; }
      nun=$(grep -c '^- \[' "$dir/unproven.md" 2>/dev/null)
      [ "${nun:-0}" -gt 0 ] && ok="$ok with $nun unproven findings, see $dir/unproven.md"
      check_paused
      st event --project "$project" --task "$task" --type done --detail "$ok" \
          --evidence "branch $(git rev-parse --abbrev-ref HEAD) @ $head"
      stage approved "$(git rev-parse --abbrev-ref HEAD) @ $head"
      st task checkpoint "$project/$task" --clear >/dev/null 2>&1 || true
      ticket review --detail "$ok"
      st run finish "$rid" --result approved --cost "$cost" --tokens-in "$tin" --tokens-out "$tout" --evidence "branch $(git rev-parse --abbrev-ref HEAD) @ $head"
      tell "approved in round $round, ready to merge"
      echo "APPROVED $(git rev-parse --abbrev-ref HEAD) @ $head"
      tab=$(app_tab)
      if [ -n "$tab" ] && [ "${JKS_KEEP_TAB:-}" != 1 ]; then
        echo "closing this tab; the log is $PWD/$dir/run.log"
        sleep 2
        herdr-app do tab.close --id "$tab" --confirmed true >/dev/null 2>&1 || true
      fi
      exit 0 ;;
    changes_requested)
      counted='(.severity == "blocker" or .severity == "major") and (.command | type) == "string" and (.command | gsub("\\s"; "")) != ""'
      jq -r '"# Review feedback\n",
             (.findings[] | select('"$counted"') | "- [\(.severity)] \(.file):\(.line // "?") \(.summary)\n  \(.evidence)\n  command: \(.command)"),
             (.acceptance[] | select(.status != "pass") | "- [acceptance \(.acceptance_id): \(.status)] \(.evidence)")' \
         "$dir/review.json" > "$dir/feedback.md"
      [ -s "$dir/test-changes.feedback.md" ] && cat "$dir/test-changes.feedback.md" >> "$dir/feedback.md"
      [ -s "$dir/unproven.md" ] && { echo; sed "1s/^# /## /" "$dir/unproven.md"; } >> "$dir/feedback.md"
      st event --project "$project" --task "$task" --type changes-requested --detail "round $round" --evidence "$PWD/$dir/review.json"
      failsig "$(jq -r '([.acceptance[] | select(.status != "pass") | .acceptance_id] | sort | .[]),
                        ([.findings[] | select('"$counted"') | "\(.file):\(.line // "?")"] | sort | .[])' "$dir/review.json"
                 sed 's/\].*//' "$dir/test-changes.feedback.md" 2>/dev/null)"
      round=$((round + 1)) ;;
    *) why=$(jq -r --slurpfile t "$JKS_TASK_FILE" '[$t[0].acceptance[] | select(.exercise == true) | .id] as $ex
                     | [.acceptance[] | select(.status == "blocked" or .status == "not_run")
                     | "\(.acceptance_id) \(.status): \(.evidence | gsub("\\s+"; " ") | .[0:160])"]
                     + [.acceptance[] | select(.status == "pass" and (.acceptance_id | IN($ex[])) and .evidence_level != "exercised")
                     | "\(.acceptance_id) not exercised: task.json sets exercise: true but the pass rests on evidence_level \(.evidence_level // "none"), not on running the product"]
                     | join(" | ")' "$dir/review.json" 2>/dev/null)
       [ -s "$dir/test-changes.missing" ] && why="${why:+$why | }no test_changes entry for $(tr '\n' ' ' < "$dir/test-changes.missing")(rerun the review: jks review $task)"
       human "reviewer could not check ${why:-every criterion (ids do not match task.json)}. Fix the criterion or tell the worker what to do; details in $dir/review.json" ;;
  esac
done
human "not approved after $max rounds; see $dir/feedback.md"
