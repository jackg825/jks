#!/usr/bin/env bash
# Claude Code PreToolUse write-boundary guard for jks orch.
# Dormant unless JKS_ROLE=orchestrator. Enforces the same write bounds as plugins/jks-guard:
# allows .jks/ (in non-global layouts), $JKS_HOME/projects/, and $JKS_HOME/features/ (excluding contract snapshots).
set -uo pipefail
[ "${JKS_ROLE:-}" = orchestrator ] || exit 0

in=$(cat)
tool=$(jq -r '.tool_name // ""' <<<"$in")
target=$(jq -r '.tool_input.file_path // .tool_input.notebook_path // .tool_input.path // ""' <<<"$in")
cwd=$(jq -r '.cwd // ""' <<<"$in")

deny() {
  echo "$1" >&2
  exit 2
}

if [ -z "$target" ] || [ -z "$cwd" ]; then
  deny "jks policy: refusing write tool '$tool' without a verifiable target path and cwd."
fi

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/core.sh"
core=$(jks_core_bin 2>/dev/null) || deny "jks policy: missing jks-core binary for orchestrator write guard; build it with herdr-plugin/jks/build.sh --install."

real_target=$("$core" guard realpath "$target" "$cwd" 2>/dev/null) || \
  deny "jks policy: could not resolve write target ($target)."

if [ "${JKS_LAYOUT:-}" != global ]; then
  git_root=$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null || true)
  if [ -n "$git_root" ]; then
    real_root=$(cd "$git_root" 2>/dev/null && pwd -P || printf '%s' "$git_root")
    case "$real_target" in "$real_root"/.jks/*) exit 0 ;; esac
  fi
fi

proj_root="${JKS_HOME:-$HOME/.local/share/jks}/projects"
real_proj=$("$core" guard realpath "$proj_root" 2>/dev/null || printf '%s' "$proj_root")
case "$real_target" in "$real_proj"/*) exit 0 ;; esac

feat_root="${JKS_HOME:-$HOME/.local/share/jks}/features"
real_feat=$("$core" guard realpath "$feat_root" 2>/dev/null || printf '%s' "$feat_root")
case "$real_target" in
  "$real_feat"/*/contract|"$real_feat"/*/contract/*|"$real_feat"/*/contract.*|"$real_feat"/*/contract.*/*|"$real_feat"/*/.lock)
    deny "jks policy: contract snapshots under $feat_root/*/contract are immutable; update the source file and run 'jks feature snapshot' ($target)." ;;
  "$real_feat"/*)
    exit 0 ;;
esac

deny "jks policy: orchestrator may write only under .jks/, $proj_root, or $feat_root ($target)."
