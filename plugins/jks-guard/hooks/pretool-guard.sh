#!/usr/bin/env bash
# External PreToolUse guard for jks runs (mounted via ~/.gemini/config/plugins.json).
# Self-contained so plugins/ can be copied to a stable path such as ~/.local/share/jks/plugins.
# Dormant outside jks runs (when JKS_ROLE is unset), so normal interactive sessions are unaffected.
# Enforces default-deny per-role tool allowlists (matching agents/<role>.md frontmatter when --agent
# is omitted in outside layout), worktree/protected-path boundaries, and command policy.
set -uo pipefail
role=${JKS_ROLE:-}
[ -n "$role" ] || exit 0

in=$(cat)
tool=$(jq -r '.toolCall.name // ""' <<<"$in")
cwd=$(jq -r '.cwd // ""' <<<"$in")

deny() {
  jq -n --arg r "$1" '{decision: "deny", reason: $r}'
  exit 0
}

check_write_bounds() {
  local target root real_root real_target rel
  target=$(jq -r '.toolCall.args.Path // .toolCall.args.TargetFile // .toolCall.args.path // ""' <<<"$in")
  if [ -n "$target" ] && [ -n "$cwd" ]; then
    root=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null || printf '%s' "$cwd")
    real_root=$(cd "$root" 2>/dev/null && pwd -P || printf '%s' "$root")
    real_target=$(python3 -c 'import os, sys; p=sys.argv[1]; b=sys.argv[2]; print(os.path.realpath(p if os.path.isabs(p) else os.path.join(b, p)))' "$target" "$cwd" 2>/dev/null || printf '%s' "$target")
    case "$real_target" in
      "$real_root"/*)
        rel=${real_target#"$real_root"/}
        case "$rel" in
          .jks/checks.json|.jks/settings/*|.agents/plugins/jks/*)
            deny "jks policy: $rel defines or permits checks and must not be edited. Write a BLOCKED note instead." ;;
        esac ;;
      *)
        deny "jks policy: refusing to write outside the worktree ($target)." ;;
    esac
  fi
}

check_readonly_cmd() {
  local cmd unquoted b mid re redir_re
  cmd=$(jq -r '.toolCall.args.CommandLine // ""' <<<"$in")
  unquoted=$(sed -E "s/'[^']*'/__Q__/g; s/\"[^\"]*\"/__Q__/g" <<<"$cmd")
  b='(^|[^[:alnum:]_.-])'
  mid='([^;&|]*[[:space:]])?'
  redir_re='(^|[[:space:]0-9&])>>?[[:space:]]*[^&]'
  if [[ $unquoted =~ $redir_re ]]; then
    deny "jks policy: $role is read-only and must not redirect shell output ($cmd)."
  fi
  local ro_rules=(
    "${b}sed[[:space:]]${mid}(-[[:alnum:]]*i|--in-place)"
    "${b}perl[[:space:]]${mid}-[[:alnum:]]*i"
    "${b}(tee|rm|mv|cp|touch|chmod|chown|mkdir|rmdir|truncate|dd|install)[[:space:]]"
    "${b}git[[:space:]]+(add|commit|checkout|switch|restore|apply|am|merge|rebase|cherry-pick|stash|clean|rm|mv|reset)([^[:alnum:]_-]|\$)"
  )
  for re in "${ro_rules[@]}"; do
    if [[ $cmd =~ $re ]]; then
      deny "jks policy: $role is read-only and must not run mutating shell commands ($cmd)."
    fi
  done
}

check_command_policy() {
  # In repo layout, the in-repo .agents/plugins/jks/hooks.json already runs pretool-guard.sh
  # for run_command; skip duplicating it (and double-logging JKS_CMD_LOG) here.
  [ "${JKS_LAYOUT:-}" = repo ] && exit 0
  local cmd b mid re
  cmd=$(jq -r '.toolCall.args.CommandLine // ""' <<<"$in")
  [ -z "${JKS_CMD_LOG:-}" ] || printf '%s\n' "$cmd" >> "$JKS_CMD_LOG"

  b='(^|[^[:alnum:]_.-])'
  mid='([^;&|]*[[:space:]])?'
  local rules=(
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
      deny "jks policy: this command needs a human. Write a BLOCKED note and stop. Command: $cmd"
    fi
  done
  if [ "$role" != "orchestrator" ] && [[ $cmd =~ (^|[;\&|][[:space:]]*)(herdr|jks)([[:space:]]|\$) ]]; then
    deny "Only the orchestrator role runs herdr and jks commands."
  fi
  exit 0
}

case "$role" in
  reviewer|planner|investigator)
    case "$tool" in
      read_file|view_file|grep_search|find_by_name|list_dir|manage_task|update_steps)
        exit 0 ;;
      run_command)
        check_readonly_cmd
        check_command_policy ;;
      *)
        deny "jks policy: $role is read-only and may not call tool '$tool'." ;;
    esac ;;
  worker)
    case "$tool" in
      read_file|view_file|grep_search|find_by_name|list_dir|manage_task|update_steps)
        exit 0 ;;
      write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content)
        check_write_bounds
        exit 0 ;;
      run_command)
        check_command_policy ;;
      *)
        deny "jks policy: worker may not call tool '$tool'." ;;
    esac ;;
  designer)
    case "$tool" in
      read_file|view_file|grep_search|find_by_name|list_dir|manage_task|update_steps|write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content)
        exit 0 ;;
      run_command)
        check_command_policy ;;
      *)
        deny "jks policy: designer may not call tool '$tool'." ;;
    esac ;;
  orchestrator)
    [ "$tool" = run_command ] && check_command_policy
    exit 0 ;;
  *)
    [ "$tool" = run_command ] && check_command_policy
    exit 0 ;;
esac
