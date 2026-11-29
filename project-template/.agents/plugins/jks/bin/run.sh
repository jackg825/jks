#!/usr/bin/env bash
# run.sh [--tail N] <name> [args...]    Run a command named in .jks/checks.json (commands or exercise.commands)
# from the worktree root. The args reach it as "$@". Prints its output, then "exit status: N", and exits with N.
set -uo pipefail
tail_n=""
while [ $# -gt 0 ]; do
  case $1 in
    --tail) tail_n=${2:--}; shift; [ $# -gt 0 ] && shift ;;
    --tail=*) tail_n=${1#--tail=}; shift ;;
    --) shift; break ;;
    *) break ;;
  esac
done
if [ -n "$tail_n" ] && ! [[ $tail_n =~ ^[1-9][0-9]*$ ]]; then
  echo "run.sh: --tail needs a positive line count, got '$tail_n'" >&2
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
else
  bash -c "$cmd" "$name" "$@" 2>&1
  status=$?
fi
echo "exit status: $status"
exit "$status"
