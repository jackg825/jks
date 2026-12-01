#!/usr/bin/env bash
# External PreToolUse guard for jks runs (mounted via ~/.gemini/config/plugins.json).
# Self-contained so plugins/ can be copied to a stable path such as ~/.local/share/jks/plugins.
# Dormant outside jks runs (when JKS_ROLE is unset), so normal interactive sessions are unaffected.
# Enforces default-deny per-role tool allowlists (matching agents/<role>.md frontmatter when --agent
# is omitted in outside layout), fail-closed write bounds, and command policy.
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

find_jks_core() {
  local cand hook_dir repo_dir
  if [ -n "${JKS_CORE_BIN:-}" ] && [ -x "$JKS_CORE_BIN" ]; then
    printf '%s' "$JKS_CORE_BIN"; return 0
  fi
  if [ -n "${JKS_PLUGIN_ROOT:-}" ] && [ -x "$JKS_PLUGIN_ROOT/bin/jks-core" ]; then
    printf '%s' "$JKS_PLUGIN_ROOT/bin/jks-core"; return 0
  fi
  hook_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
  repo_dir=$(cd "$hook_dir/../../.." 2>/dev/null && pwd || true)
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

check_write_bounds() {
  local mode=${1:-worker} target git_root root real_root real_target rel proj_root real_proj feat_root real_feat core
  target=$(jq -r '.toolCall.args.Path // .toolCall.args.TargetFile // .toolCall.args.path // .toolCall.args.FilePath // .toolCall.args.file_path // ""' <<<"$in")
  if [ -z "$target" ] || [ -z "$cwd" ]; then
    deny "jks policy: refusing write tool '$tool' without a verifiable target path and cwd."
  fi
  core=$(find_jks_core) || deny "jks policy: missing jks-core binary for $role guard checks; build it with herdr-plugin/jks/build.sh --install."
  git_root=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null || true)
  root=${git_root:-$cwd}
  real_root=$(cd "$root" 2>/dev/null && pwd -P || printf '%s' "$root")
  real_target=$("$core" guard realpath "$target" "$cwd" 2>/dev/null) || \
    deny "jks policy: could not resolve write target ($target)."
  if [ "$mode" = orchestrator ]; then
    if [ "${JKS_LAYOUT:-}" != global ] && [ -n "$git_root" ]; then
      case "$real_target" in "$real_root"/.jks/*) return 0 ;; esac
    fi
  else
    case "$real_target" in
      "$real_root"/*)
        rel=${real_target#"$real_root"/}
        case "$rel" in
          .jks/checks.json|.jks/settings/*|.agents/plugins/jks/*)
            deny "jks policy: $rel defines or permits checks and must not be edited. Write a BLOCKED note instead." ;;
        esac
        return 0 ;;
    esac
  fi
  if [ "$mode" = orchestrator ]; then
    proj_root="${JKS_HOME:-$HOME/.local/share/jks}/projects"
    real_proj=$("$core" guard realpath "$proj_root" 2>/dev/null || printf '%s' "$proj_root")
    case "$real_target" in "$real_proj"/*) return 0 ;; esac
    feat_root="${JKS_HOME:-$HOME/.local/share/jks}/features"
    real_feat=$("$core" guard realpath "$feat_root" 2>/dev/null || printf '%s' "$feat_root")
    case "$real_target" in
      "$real_feat"/*/contract|"$real_feat"/*/contract/*|"$real_feat"/*/contract.*|"$real_feat"/*/contract.*/*|"$real_feat"/*/.lock)
        deny "jks policy: contract snapshots under $feat_root/*/contract are immutable; update the source file and run 'jks feature snapshot' ($target)." ;;
      "$real_feat"/*)
        return 0 ;;
    esac
    deny "jks policy: orchestrator may write only under .jks/, $proj_root, or $feat_root ($target)."
  fi
  deny "jks policy: refusing to write outside the worktree ($target)."
}

check_readonly_cmd() {
  local cmd unquoted redir_check b mid git_pre re
  cmd=$(jq -r '.toolCall.args.CommandLine // ""' <<<"$in")
  unquoted=$(sed -E "s/'[^']*'/__Q__/g; s/\"[^\"]*\"/__Q__/g" <<<"$cmd")
  redir_check=$(sed -E 's/[0-9&]*>[[:space:]]*\/dev\/null($|[[:space:];|&)])/\1/g; s/[0-9]*>&[0-9-]+($|[[:space:];|&)])/\1/g' <<<"$unquoted")
  if [[ $redir_check == *'>'* ]]; then
    deny "jks policy: $role is read-only and must not redirect shell output ($cmd)."
  fi
  # Defense-in-depth for read-only roles (real write/git bounds come from the harness sandbox and post-review diff checks).
  b='(^|[^[:alnum:]_.-])'
  mid='([^;&|]*[[:space:]])?'
  git_pre='git[[:space:]]+((-[Cc][[:space:]]+[^[:space:];&|]+|--(git-dir|work-tree)(=|[[:space:]]+)[^[:space:];&|]+)[[:space:]]+)*'
  local ro_rules=(
    "${b}(sh|bash|zsh|dash)[[:space:]]${mid}-[[:alnum:]]*c([^[:alnum:]_-]|\$)"
    "${b}python[0-9.]*[[:space:]]${mid}-[[:alnum:]]*c([^[:alnum:]_-]|\$)"
    "${b}eval[[:space:]]"
    "${b}sed[[:space:]]${mid}(-[[:alnum:]]*i|--in-place)"
    "${b}perl[[:space:]]${mid}-[[:alnum:]]*i"
    "${b}(tee|rm|mv|cp|touch|chmod|chown|mkdir|rmdir|truncate|dd|install)[[:space:]]"
    "${b}${git_pre}(add|commit|checkout|switch|restore|apply|am|merge|rebase|cherry-pick|stash|clean|rm|mv|reset|update-ref|config)([^[:alnum:]_-]|\$)"
    "${b}${git_pre}branch[[:space:]]${mid}(-[[:alnum:]]*[dDmMf]|--delete|--move|--copy|--force)([^[:alnum:]_-]|\$)"
  )
  for re in "${ro_rules[@]}"; do
    if [[ $unquoted =~ $re ]]; then
      deny "jks policy: $role is read-only and must not run mutating shell commands ($cmd)."
    fi
  done
}

check_git_worktree_bounds() {
  local cmd=$1 root real_root reason core
  [ "$role" != "orchestrator" ] || return 0
  [[ $cmd =~ (^|[^[:alnum:]_.-])git[[:space:]](.*[[:space:]])?(-C|--git-dir|--work-tree) ]] || return 0
  if [ -z "$cwd" ]; then
    deny "jks policy: $role must not run git with -C/--git-dir/--work-tree without a verifiable cwd ($cmd)."
  fi
  core=$(find_jks_core) || deny "jks policy: missing jks-core binary for $role guard checks; build it with herdr-plugin/jks/build.sh --install."
  root=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null || printf '%s' "$cwd")
  real_root=$(cd "$root" 2>/dev/null && pwd -P || printf '%s' "$root")
  if ! reason=$("$core" guard git-bounds --cmd "$cmd" --cwd "$cwd" --root "$real_root" --role "$role"); then
    deny "${reason:-jks policy: $role must not run git against paths outside this worktree ($cmd).}"
  fi
}

check_settings_allowlist() {
  local cmd=$1 settings=${JKS_SETTINGS:-} reason core
  [ -n "$settings" ] || return 0
  core=$(find_jks_core) || deny "jks policy: missing jks-core binary for $role guard checks; build it with herdr-plugin/jks/build.sh --install."
  if ! reason=$("$core" guard allowlist --settings "$settings" --role "$role" --cmd "$cmd"); then
    deny "${reason:-jks policy: command is not allowed for $role ($cmd).}"
  fi
}

check_command_policy() {
  local cmd b mid re
  cmd=$(jq -r '.toolCall.args.CommandLine // ""' <<<"$in")
  # In repo layout, the in-repo hook also logs JKS_CMD_LOG; skip duplicating the log entry while still enforcing policy.
  [ "${JKS_LAYOUT:-}" != repo ] && [ -n "${JKS_CMD_LOG:-}" ] && printf '%s\n' "$cmd" >> "$JKS_CMD_LOG"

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
    "${b}(herdr|hc)[[:space:]]${mid}(server|session)[[:space:]]+stop"
    "${b}sudo[[:space:]]"
  )
  for re in "${rules[@]}"; do
    if [[ $cmd =~ $re ]]; then
      deny "jks policy: this command needs a human. Write a BLOCKED note and stop. Command: $cmd"
    fi
  done
  if [ "$role" != "orchestrator" ] && [[ $cmd =~ (^|[;\&|][[:space:]]*)([^[:space:];&|]*/)?(herdr|jks|jks-core)([[:space:]]|\$) ]]; then
    deny "Only the orchestrator role runs herdr and jks commands."
  fi
  check_git_worktree_bounds "$cmd"
  check_settings_allowlist "$cmd"
  exit 0
}

case "$role" in
  reviewer)
    case "$tool" in
      read_file|view_file|grep_search|find_by_name|list_dir|manage_task|update_steps|command_status|read_terminal|finish)
        exit 0 ;;
      run_command)
        check_readonly_cmd
        check_command_policy ;;
      *)
        deny "jks policy: $role is read-only and may not call tool '$tool'." ;;
    esac ;;
  worker)
    case "$tool" in
      read_file|view_file|grep_search|find_by_name|list_dir|manage_task|update_steps|command_status|read_terminal|finish)
        exit 0 ;;
      write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content)
        check_write_bounds worker
        exit 0 ;;
      run_command)
        check_command_policy ;;
      *)
        deny "jks policy: worker may not call tool '$tool'." ;;
    esac ;;
  orchestrator)
    case "$tool" in
      write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content)
        check_write_bounds orchestrator
        exit 0 ;;
      run_command)
        check_command_policy ;;
    esac
    exit 0 ;;
  *)
    deny "jks policy: unknown role '$role'." ;;
esac
