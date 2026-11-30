#!/usr/bin/env bash
# run.sh [--tail N | --full] <name> [args...]    Run a command named in .jks/checks.json (commands or exercise.commands)
# from the worktree root. The args reach it as "$@". Prints its output (capped at JKS_RUN_MAX_LINES=200 by default,
# with full output saved to a log file when truncated), then "exit status: N", and exits with N.
set -uo pipefail
tail_n=""
full=0
while [ $# -gt 0 ]; do
  case $1 in
    --tail) tail_n=${2:--}; shift; [ $# -gt 0 ] && shift ;;
    --tail=*) tail_n=${1#--tail=}; shift ;;
    --full) full=1; shift ;;
    --) shift; break ;;
    *) break ;;
  esac
done
if [ -n "$tail_n" ] && ! [[ $tail_n =~ ^[1-9][0-9]*$ ]]; then
  echo "run.sh: --tail needs a positive line count, got '$tail_n'" >&2
  exit 2
fi
max_lines=${JKS_RUN_MAX_LINES:-200}
if ! [[ $max_lines =~ ^[0-9]+$ ]]; then
  echo "run.sh: JKS_RUN_MAX_LINES needs a non-negative integer, got '$max_lines'" >&2
  exit 2
fi

root=$(git rev-parse --show-toplevel 2>/dev/null) || { echo "run.sh: not inside a git worktree" >&2; exit 2; }
cd "$root" || exit 2
main=$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")
outside="${JKS_HOME:-$HOME/.local/share/jks}/projects/$(basename "$main")"
if [ -d "$outside" ]; then  # this project keeps its jks files outside the repository
  cj="$outside/checks.json"
  [ -f "$cj" ] || { echo "run.sh: no $cj" >&2; exit 2; }
else
  cj="$main/.jks/checks.json"
  [ -f "$cj" ] || cj="$root/.jks/checks.json"
  [ -f "$cj" ] || { echo "run.sh: no .jks/checks.json in $main or $root" >&2; exit 2; }
fi

names() { jq -r '((.commands // [])[], (.exercise.commands // [])[]) | .name' "$cj"; }
name=${1:-}
cmd=""
[ -n "$name" ] && cmd=$(jq -r --arg n "$name" \
  'first(((.commands // [])[], (.exercise.commands // [])[]) | select(.name == $n) | .run) // empty' "$cj")
if [ -z "$cmd" ]; then
  if [ -z "$name" ]; then echo "run.sh: give a command name." >&2; else echo "run.sh: no command named '$name'." >&2; fi
  echo "Defined in $cj:" >&2
  names | sed 's/^/  /' >&2
  exit 2
fi
shift

if [ -n "$tail_n" ]; then
  out=$(mktemp)
  bash -c "$cmd" "$name" "$@" > "$out" 2>&1
  status=$?
  tail -n "$tail_n" "$out"
  rm -f "$out"
elif [ "$full" = 0 ] && [ "$max_lines" -gt 0 ]; then
  out=$(mktemp)
  bash -c "$cmd" "$name" "$@" > "$out" 2>&1
  status=$?
  total=$(awk 'END { print NR }' "$out")
  if [ "$total" -le "$max_lines" ]; then
    cat "$out"
    rm -f "$out"
  else
    safe=$(printf '%s' "$name" | tr -c 'A-Za-z0-9._-' '_')
    log=".jks/tasks/.run-logs/${safe}-$(date +%Y%m%d-%H%M%S)-$$.log"
    if mkdir -p .jks/tasks/.run-logs 2>/dev/null && cp "$out" "$log" 2>/dev/null; then
      rm -f "$out"
    else
      log=$out
    fi
    echo "... (showing last $max_lines of $total lines; full output: $log)"
    tail -n "$max_lines" "$log"
  fi
else
  bash -c "$cmd" "$name" "$@" 2>&1
  status=$?
fi
echo "exit status: $status"
exit "$status"
