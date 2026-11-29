#!/usr/bin/env bash
# silencers.sh --range <base>...HEAD [file...] | --staged
# Scans added lines of changed code files (including renames and UTF-8 paths) for inline lint/type/test silencers.
# With --range: prints "<count>\t<file>" for each hit and exits 1 if any found.
# With --staged: prints remediation guidance to stderr and exits 1 if any found (for git pre-commit).
set -uo pipefail

mode=${1:?usage: silencers.sh --range <rev-range> [file...] | --staged}
shift

# Single-char bracket classes keep this file from matching its own pattern when edited in jks.
re='[e]slint-disable|@[t]s-(ignore|expect-error|nocheck)|[b]iome-ignore|//[[:space:]]*[i]gnore(_for_file)?:|#[[:space:]]*[n]oqa([^[:alnum:]_]|$)|#[[:space:]]*[t]ype:[[:space:]]*ignore([^[:alnum:]_]|$)|[p]ylint:[[:space:]]*disable([^[:alnum:]_]|$)|@[S]uppressWarnings([^[:alnum:]_]|$)|[p]ytest\.mark\.(skip|xfail)([^[:alnum:]_]|$)|@[u]nittest\.skip\(|@[S]kip\(|,[[:space:]]*[s]kip:[[:space:]]*(true|['"'"'"])|(^|[^[:alnum:]_])(it|test|describe|suite|context)\.[s]kip\(|(^|[^[:alnum:]_])[t]\.Skip\(|//[n]olint([^[:alnum:]_]|$)|#!?\[[a]llow\('

is_doc() {
  case $1 in
    *.md|*.txt|*.html|*.json|*.svg|*.lock) return 0 ;;
    *) return 1 ;;
  esac
}

count_added() {
  grep '^+' | grep -v '^+++' | grep -cE -e "$re"
}

found=0
if [ "$mode" = "--staged" ]; then
  while IFS=$(printf '\t') read -r status old new; do
    [ -n "$status" ] || continue
    case $status in
      R*) target=$new ;;
      *)  target=$old ;;
    esac
    [ -n "$target" ] || continue
    is_doc "$target" && continue
    if [ -n "${new:-}" ]; then
      n=$(git -c core.quotePath=false diff --cached -M -U0 -- "$old" "$new" | count_added)
    else
      n=$(git -c core.quotePath=false diff --cached -U0 -- "$old" | count_added)
    fi
    if [ "${n:-0}" -gt 0 ]; then
      printf 'silencer blocked: %s adds %s lint/type/test suppression line(s); fix the root cause instead of silencing the check.\n' "$target" "$n" >&2
      found=1
    fi
  done < <(git -c core.quotePath=false diff --cached --name-status -M --diff-filter=AMR)
elif [ "$mode" = "--range" ]; then
  range=${1:?missing rev-range}; shift
  if [ $# -gt 0 ]; then
    for f in "$@"; do
      [ -n "$f" ] || continue
      is_doc "$f" && continue
      n=$(git -c core.quotePath=false diff -U0 "$range" -- "$f" | count_added)
      if [ "${n:-0}" -gt 0 ]; then
        printf '%s\t%s\n' "$n" "$f"
        found=1
      fi
    done
  else
    while IFS=$(printf '\t') read -r status old new; do
      [ -n "$status" ] || continue
      case $status in
        R*) target=$new ;;
        *)  target=$old ;;
      esac
      [ -n "$target" ] || continue
      is_doc "$target" && continue
      if [ -n "${new:-}" ]; then
        n=$(git -c core.quotePath=false diff -M -U0 "$range" -- "$old" "$new" | count_added)
      else
        n=$(git -c core.quotePath=false diff -U0 "$range" -- "$old" | count_added)
      fi
      if [ "${n:-0}" -gt 0 ]; then
        printf '%s\t%s\n' "$n" "$target"
        found=1
      fi
    done < <(git -c core.quotePath=false diff --name-status -M --diff-filter=AMR "$range")
  fi
else
  echo "usage: silencers.sh --range <rev-range> [file...] | --staged" >&2
  exit 2
fi
exit "$found"
