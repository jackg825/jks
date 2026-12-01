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

check_write_bounds() {
  local mode=${1:-worker} target git_root root real_root real_target rel proj_root real_proj feat_root real_feat
  target=$(jq -r '.toolCall.args.Path // .toolCall.args.TargetFile // .toolCall.args.path // .toolCall.args.FilePath // .toolCall.args.file_path // ""' <<<"$in")
  if [ -z "$target" ] || [ -z "$cwd" ]; then
    deny "jks policy: refusing write tool '$tool' without a verifiable target path and cwd."
  fi
  git_root=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null || true)
  root=${git_root:-$cwd}
  real_root=$(cd "$root" 2>/dev/null && pwd -P || printf '%s' "$root")
  real_target=$(python3 -c 'import os, sys; p=sys.argv[1]; b=sys.argv[2]; print(os.path.realpath(p if os.path.isabs(p) else os.path.join(b, p)))' "$target" "$cwd" 2>/dev/null) || \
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
  if [ "$mode" = designer ] || [ "$mode" = orchestrator ]; then
    proj_root="${JKS_HOME:-$HOME/.local/share/jks}/projects"
    real_proj=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$proj_root" 2>/dev/null || printf '%s' "$proj_root")
    case "$real_target" in "$real_proj"/*) return 0 ;; esac
  fi
  if [ "$mode" = orchestrator ]; then
    feat_root="${JKS_HOME:-$HOME/.local/share/jks}/features"
    real_feat=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$feat_root" 2>/dev/null || printf '%s' "$feat_root")
    case "$real_target" in
      "$real_feat"/*/contract|"$real_feat"/*/contract/*|"$real_feat"/*/contract.old|"$real_feat"/*/contract.old/*|"$real_feat"/*/.lock)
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
  local cmd=$1 root real_root reason
  [ "$role" != "orchestrator" ] || return 0
  [[ $cmd =~ (^|[^[:alnum:]_.-])git[[:space:]](.*[[:space:]])?(-C|--git-dir|--work-tree) ]] || return 0
  if [ -z "$cwd" ]; then
    deny "jks policy: $role must not run git with -C/--git-dir/--work-tree without a verifiable cwd ($cmd)."
  fi
  root=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null || printf '%s' "$cwd")
  real_root=$(cd "$root" 2>/dev/null && pwd -P || printf '%s' "$root")
  if ! reason=$(python3 -c '
import os, shlex, sys

cmd, cwd, real_root, role = sys.argv[1:5]
try:
    tokens = shlex.split(cmd)
except ValueError:
    print(f"jks policy: {role} must not run unparseable git -C/--git-dir/--work-tree command ({cmd}).")
    sys.exit(1)

git_val_flags = {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix", "--exec-path"}
targets = []
i = 0
while i < len(tokens):
    if os.path.basename(tokens[i]) == "git":
        j = i + 1
        while j < len(tokens):
            t = tokens[j]
            if t == "--":
                break
            if t == "-C" and j + 1 < len(tokens):
                targets.append(tokens[j + 1]); j += 2; continue
            if t.startswith("-C") and len(t) > 2:
                targets.append(t[2:]); j += 1; continue
            if t in ("--git-dir", "--work-tree") and j + 1 < len(tokens):
                targets.append(tokens[j + 1]); j += 2; continue
            if t.startswith("--git-dir="):
                targets.append(t.split("=", 1)[1]); j += 1; continue
            if t.startswith("--work-tree="):
                targets.append(t.split("=", 1)[1]); j += 1; continue
            if t in git_val_flags and j + 1 < len(tokens):
                j += 2; continue
            if t.startswith("-"):
                j += 1; continue
            break
        i = j
    else:
        i += 1

for p in targets:
    resolved = os.path.realpath(p if os.path.isabs(p) else os.path.join(cwd, p))
    if resolved != real_root and not resolved.startswith(real_root + os.sep):
        print(f"jks policy: {role} must not run git against paths outside this worktree ({cmd}). Inspect only the current worktree and its task directory (.jks/tasks/<id>/).")
        sys.exit(1)
' "$cmd" "$cwd" "$real_root" "$role"); then
    deny "${reason:-jks policy: $role must not run git against paths outside this worktree ($cmd).}"
  fi
}

check_settings_allowlist() {
  local cmd=$1 settings=${JKS_SETTINGS:-} reason
  [ -n "$settings" ] || return 0
  if ! reason=$(python3 -c '
import fnmatch, json, re, sys

settings_path, role, cmd = sys.argv[1:4]
stripped = cmd.strip()
if not stripped:
    print(f"jks policy: refusing empty command for {role}.")
    sys.exit(1)

try:
    with open(settings_path, encoding="utf-8") as f:
        data = json.load(f)
except Exception as e:
    print(f"jks policy: could not read settings allowlist ({settings_path}): {e}")
    sys.exit(1)

perms = data.get("permissions") or {}
def extract(key):
    out = []
    for item in perms.get(key) or []:
        if isinstance(item, str) and item.startswith("command(") and item.endswith(")"):
            out.append(item[8:-1])
    return out

allow_cmds = extract("allow")
deny_cmds = extract("deny")

SQ = chr(39)
DQ = chr(34)
in_s = in_d = esc = False
for i, ch in enumerate(stripped):
    if esc:
        esc = False
        continue
    if in_s:
        if ch == SQ:
            in_s = False
        continue
    if ch == "\\":
        esc = True
        continue
    if in_d:
        if ch == DQ:
            in_d = False
        elif ch == "`" or stripped[i:i + 2] == "$(":
            print(f"jks policy: shell command substitution is not allowed for {role}. Run one plain allowed command per call. Command: {stripped}")
            sys.exit(1)
        continue
    if ch == SQ:
        in_s = True
    elif ch == DQ:
        in_d = True
    elif ch in ("\n", "\r", ";", "|"):
        print(f"jks policy: compound or piped shell commands are not allowed for {role}. Run one plain allowed command per call or use file tools. Command: {stripped}")
        sys.exit(1)
    elif stripped[i:i + 2] == "&&" or (ch == "&" and not (i > 0 and stripped[i - 1] == ">")):
        print(f"jks policy: chained or backgrounded shell commands are not allowed for {role}. Run one plain allowed command per call. Command: {stripped}")
        sys.exit(1)
    elif ch == "`" or stripped[i:i + 2] == "$(":
        print(f"jks policy: shell command substitution is not allowed for {role}. Run one plain allowed command per call. Command: {stripped}")
        sys.exit(1)

if in_s or in_d:
    print(f"jks policy: unclosed quote in shell command for {role}. Command: {stripped}")
    sys.exit(1)

def matches(rule, c):
    if rule.startswith("regex:"):
        try:
            return re.match(rule[6:], c) is not None
        except re.error:
            return False
    if any(ch in rule for ch in "*?["):
        return fnmatch.fnmatchcase(c, rule)
    return c == rule or c.startswith(rule + " ") or c.startswith(rule + "\t")

for rule in deny_cmds:
    if matches(rule, stripped):
        print(f"jks policy: command is denied by {role} settings ({rule}). Command: {stripped}")
        sys.exit(1)

if not allow_cmds:
    print(f"jks policy: no shell commands are allowed for {role}. Use your file tools instead. Command: {stripped}")
    sys.exit(1)

for rule in allow_cmds:
    if matches(rule, stripped):
        sys.exit(0)

summary = "; ".join(allow_cmds)
print(f"jks policy: command is not in the allowed list for {role} ({summary}). Use file tools or an allowed plain command without pipes/chaining. Command: {stripped}")
sys.exit(1)
' "$settings" "$role" "$cmd"); then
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
  if [ "$role" != "orchestrator" ] && [[ $cmd =~ (^|[;\&|][[:space:]]*)(herdr|jks)([[:space:]]|\$) ]]; then
    deny "Only the orchestrator role runs herdr and jks commands."
  fi
  check_git_worktree_bounds "$cmd"
  check_settings_allowlist "$cmd"
  exit 0
}

case "$role" in
  reviewer|planner|investigator)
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
  designer)
    case "$tool" in
      read_file|view_file|grep_search|find_by_name|list_dir|manage_task|update_steps|command_status|read_terminal|finish)
        exit 0 ;;
      write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content)
        check_write_bounds designer
        exit 0 ;;
      run_command)
        check_command_policy ;;
      *)
        deny "jks policy: designer may not call tool '$tool'." ;;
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
    [ "$tool" = run_command ] && check_command_policy
    exit 0 ;;
esac
