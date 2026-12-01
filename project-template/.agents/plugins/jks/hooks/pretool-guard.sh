#!/usr/bin/env bash
in=$(cat)
role=${JKS_ROLE:-}
cmd=$(jq -r '.toolCall.args.CommandLine // ""' <<<"$in")
cwd=$(jq -r '.cwd // ""' <<<"$in")
[ -z "${JKS_CMD_LOG:-}" ] || printf '%s\n' "$cmd" >> "$JKS_CMD_LOG"

deny() {
  jq -n --arg r "$1" '{decision: "deny", reason: $r}'
  exit 0
}

find_jks_core() {
  local cand hook_dir repo_dir
  if [ -n "${JKS_CORE_BIN:-}" ] && [ -x "$JKS_CORE_BIN" ]; then
    printf '%s' "$JKS_CORE_BIN"; return 0
  fi
  if [ -n "${JKS_PLUGIN_ROOT:-}" ] && [ -x "$JKS_PLUGIN_ROOT/bin/jks-core" ]; then
    printf '%s' "$JKS_PLUGIN_ROOT/bin/jks-core"; return 0
  fi
  hook_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
  repo_dir=$(cd "$hook_dir/../../../../.." 2>/dev/null && pwd || true)
  for cand in \
    "${JKS_HOME:-$HOME/.local/share/jks}/bin/jks-core" \
    "${repo_dir:+$repo_dir/herdr-plugin/jks/bin/jks-core}" \
    "${repo_dir:+$repo_dir/rust/target/release/jks-core}" \
    "${repo_dir:+$repo_dir/rust/target/debug/jks-core}"
  do
    if [ -n "$cand" ] && [ -x "$cand" ]; then
      printf '%s' "$cand"; return 0
    fi
  done
  if cand=$(command -v jks-core 2>/dev/null) && [ -x "$cand" ]; then
    printf '%s' "$cand"; return 0
  fi
  return 1
}

b='(^|[^[:alnum:]_.-])'          # start of a command word
mid='([^;&|]*[[:space:]])?'      # anything up to a later word of the same command
# Destructive, deploy, privilege-escalation, or hook-bypass rules:
# deny for unattended jks roles (JKS_ROLE set); force_ask in interactive sessions.
destructive_rules=(
  "${b}git[[:space:]]${mid}push[[:space:]]${mid}(-[[:alnum:]]*f|--force|--force-with-lease|--force-if-includes|\\+[^[:space:];&|]+)([^[:alnum:]_-]|\$)"
  "${b}git[[:space:]]${mid}reset[[:space:]]${mid}--hard"
  "${b}git[[:space:]]${mid}--no-ver[[:alpha:]]*([^[:alnum:]_-]|\$)"
  "${b}git[[:space:]]+commit[[:space:]]${mid}-[[:alnum:]]*n[[:alnum:]]*([^[:alnum:]_-]|\$)"
  "${b}git[[:space:]]${mid}core\\.hooksPath([^[:alnum:]_-]|\$)"
  "${b}rm[[:space:]]+(-[[:alnum:]-]+[[:space:]]+)+\"?(/|~|\\\$HOME)/?\\*?\"?([[:space:]]|\$)"
  "${b}(firebase|wrangler|vercel|netlify)[[:space:]]${mid}deploy"
  "${b}(herdr|hc)[[:space:]]${mid}(server|session)[[:space:]]+stop"
  "${b}sudo[[:space:]]"
)
# Routine remote push / PR rules: deny for unattended jks roles only; interactive sessions
# rely on explicit conversation authorization without extra PreToolUse popups.
role_only_rules=(
  "${b}git[[:space:]]${mid}push([^[:alnum:]_-]|\$)"
  "${b}gh[[:space:]]+pr[[:space:]]+(merge|create|close)"
)
for re in "${destructive_rules[@]}"; do
  if [[ $cmd =~ $re ]]; then
    if [ -n "$role" ]; then
      jq -n --arg c "$cmd" '{decision: "deny",
        reason: ("jks policy: this command needs a human. Write a BLOCKED note and stop. Command: " + $c)}'
    else
      jq -n --arg c "$cmd" '{decision: "force_ask",
        reason: ("Interactive confirmation required for destructive/high-impact command: " + $c)}'
    fi
    exit 0
  fi
done
if [ -n "$role" ]; then
  for re in "${role_only_rules[@]}"; do
    if [[ $cmd =~ $re ]]; then
      jq -n --arg c "$cmd" '{decision: "deny",
        reason: ("jks policy: this command needs a human. Write a BLOCKED note and stop. Command: " + $c)}'
      exit 0
    fi
  done
fi
if [ -n "$role" ] && [ "$role" != "orchestrator" ] && [[ $cmd =~ (^|[;\&|][[:space:]]*)([^[:space:];&|]*/)?(herdr|jks|jks-core)([[:space:]]|\$) ]]; then
  echo '{"decision":"deny","reason":"Only the orchestrator role runs herdr and jks commands."}'
  exit 0
fi

if [ -n "$role" ] && [ "$role" != "orchestrator" ] && [[ $cmd =~ (^|[^[:alnum:]_.-])git[[:space:]](.*[[:space:]])?(-C|--git-dir|--work-tree) ]]; then
  if [ -z "$cwd" ]; then
    deny "jks policy: $role must not run git with -C/--git-dir/--work-tree without a verifiable cwd ($cmd)."
  fi
  core=$(find_jks_core) || deny "jks policy: missing jks-core binary for $role guard checks; build it with herdr-plugin/jks/build.sh --install."
  root=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null || printf '%s' "$cwd")
  real_root=$(cd "$root" 2>/dev/null && pwd -P || printf '%s' "$root")
  if ! reason=$("$core" guard git-bounds --cmd "$cmd" --cwd "$cwd" --root "$real_root" --role "$role"); then
    deny "${reason:-jks policy: $role must not run git against paths outside this worktree ($cmd).}"
  fi
fi

if [ -n "$role" ] && [ -n "${JKS_SETTINGS:-}" ]; then
  core=$(find_jks_core) || deny "jks policy: missing jks-core binary for $role guard checks; build it with herdr-plugin/jks/build.sh --install."
  if ! reason=$("$core" guard allowlist --settings "$JKS_SETTINGS" --role "$role" --cmd "$cmd"); then
    deny "${reason:-jks policy: command is not allowed for $role ($cmd).}"
  fi
fi
