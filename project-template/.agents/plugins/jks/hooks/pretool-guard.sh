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
if [ -n "$role" ] && [ "$role" != "orchestrator" ] && [[ $cmd =~ (^|[;\&|][[:space:]]*)(herdr|jks)([[:space:]]|\$) ]]; then
  echo '{"decision":"deny","reason":"Only the orchestrator role runs herdr and jks commands."}'
  exit 0
fi

if [ -n "$role" ] && [ "$role" != "orchestrator" ] && [[ $cmd =~ (^|[^[:alnum:]_.-])git[[:space:]](.*[[:space:]])?(-C|--git-dir|--work-tree) ]]; then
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
fi

if [ -n "$role" ] && [ -n "${JKS_SETTINGS:-}" ]; then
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
' "$JKS_SETTINGS" "$role" "$cmd"); then
    deny "${reason:-jks policy: command is not allowed for $role ($cmd).}"
  fi
fi
