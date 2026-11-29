#!/usr/bin/env bash
in=$(cat)
role=${JSTACK_ROLE:-}
cmd=$(jq -r '.toolCall.args.CommandLine // ""' <<<"$in")
[ -z "${JSTACK_CMD_LOG:-}" ] || printf '%s\n' "$cmd" >> "$JSTACK_CMD_LOG"

b='(^|[^[:alnum:]_.-])'          # start of a command word
mid='([^;&|]*[[:space:]])?'      # anything up to a later word of the same command
rules=(
  "${b}git[[:space:]]${mid}push([^[:alnum:]_-]|\$)"
  "${b}git[[:space:]]${mid}reset[[:space:]]${mid}--hard"
  "${b}gh[[:space:]]+pr[[:space:]]+(merge|create|close)"
  "${b}rm[[:space:]]+(-[[:alnum:]-]+[[:space:]]+)+\"?(/|~|\\\$HOME)/?\\*?\"?([[:space:]]|\$)"
  "${b}(firebase|wrangler|vercel|netlify)[[:space:]]${mid}deploy"
  "${b}herdr[[:space:]]${mid}(server|session)[[:space:]]+stop"
  "${b}sudo[[:space:]]"
)
for re in "${rules[@]}"; do
  if [[ $cmd =~ $re ]]; then
    jq -n --arg c "$cmd" '{decision: "deny",
      reason: ("jstack policy: this command needs a human. Write a BLOCKED note and stop. Command: " + $c)}'
    exit 0
  fi
done
if [ "$role" != "orchestrator" ] && [[ $cmd =~ (^|[;\&|][[:space:]]*)(herdr|jstack)([[:space:]]|\$) ]]; then
  echo '{"decision":"deny","reason":"Only the orchestrator role runs herdr and jstack commands."}'
  exit 0
fi
