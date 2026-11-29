#!/usr/bin/env bash
in=$(cat)
role=${JKS_ROLE:-}
cmd=$(jq -r '.toolCall.args.CommandLine // ""' <<<"$in")
[ -z "${JKS_CMD_LOG:-}" ] || printf '%s\n' "$cmd" >> "$JKS_CMD_LOG"

b='(^|[^[:alnum:]_.-])'          # start of a command word
mid='([^;&|]*[[:space:]])?'      # anything up to a later word of the same command
rules=(
  "${b}git[[:space:]]${mid}push([^[:alnum:]_-]|\$)"
  "${b}git[[:space:]]${mid}reset[[:space:]]${mid}--hard"
  "${b}git[[:space:]]${mid}--no-ver[[:alpha:]]*([^[:alnum:]_-]|\$)"
  "${b}git[[:space:]]+commit[[:space:]]${mid}-[[:alnum:]]*n[[:alnum:]]*([^[:alnum:]_-]|\$)"
  "${b}git[[:space:]]${mid}core\\.hooksPath([^[:alnum:]_-]|\$)"
  "${b}gh[[:space:]]+pr[[:space:]]+(merge|create|close)"
  "${b}rm[[:space:]]+(-[[:alnum:]-]+[[:space:]]+)+\"?(/|~|\\\$HOME)/?\\*?\"?([[:space:]]|\$)"
  "${b}(firebase|wrangler|vercel|netlify)[[:space:]]${mid}deploy"
  "${b}herdr[[:space:]]${mid}(server|session)[[:space:]]+stop"
  "${b}sudo[[:space:]]"
)
for re in "${rules[@]}"; do
  if [[ $cmd =~ $re ]]; then
    if [ -n "$role" ]; then
      jq -n --arg c "$cmd" '{decision: "deny",
        reason: ("jks policy: this command needs a human. Write a BLOCKED note and stop. Command: " + $c)}'
    else
      jq -n --arg c "$cmd" '{decision: "force_ask",
        reason: ("Interactive confirmation required for high-impact command: " + $c)}'
    fi
    exit 0
  fi
done
if [ -n "$role" ] && [ "$role" != "orchestrator" ] && [[ $cmd =~ (^|[;\&|][[:space:]]*)(herdr|jks)([[:space:]]|\$) ]]; then
  echo '{"decision":"deny","reason":"Only the orchestrator role runs herdr and jks commands."}'
  exit 0
fi
