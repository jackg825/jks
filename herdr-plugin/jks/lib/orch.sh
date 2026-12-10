#!/usr/bin/env bash
# jks orch [--feature <F-id> | --global] [--mode accept-edits|auto|plan] [--dangerously-skip-permissions]
# Interactive orchestrator agent (agy, claude, or codex).
set -euo pipefail
usage='usage: jks orch [--feature <F-id> | --global] [--mode accept-edits|auto|plan] [--dangerously-skip-permissions]'
feature="" global=0 cli_mode="" cli_skip=0
while [ $# -gt 0 ]; do
  case $1 in
    --feature)
      [ $# -ge 2 ] && [ -n "$2" ] || { echo "$usage" >&2; exit 2; }
      case $2 in -*) echo "$usage" >&2; exit 2 ;; esac
      [ -z "$feature" ] || { echo "$usage" >&2; exit 2; }
      feature=$2; shift ;;
    --global) global=1 ;;
    --mode)
      [ $# -ge 2 ] && [ -n "$2" ] || { echo "$usage" >&2; exit 2; }
      case $2 in -*) echo "$usage" >&2; exit 2 ;; esac
      [ -z "$cli_mode" ] || { echo "$usage" >&2; exit 2; }
      cli_mode=$2; shift ;;
    --mode=*)
      val=${1#--mode=}
      [ -n "$val" ] || { echo "$usage" >&2; exit 2; }
      case $val in -*) echo "$usage" >&2; exit 2 ;; esac
      [ -z "$cli_mode" ] || { echo "$usage" >&2; exit 2; }
      cli_mode=$val ;;
    --dangerously-skip-permissions) cli_skip=1 ;;
    -h|--help) echo "$usage" >&2; exit 2 ;;
    *) echo "$usage" >&2; exit 2 ;;
  esac
  shift
done
if [ -n "$feature" ] && [ "$global" = 1 ]; then
  echo "jks orch: --feature and --global cannot be combined" >&2
  exit 2
fi
if [ -n "$cli_mode" ] && [ "$cli_skip" = 1 ]; then
  echo "jks orch: --mode and --dangerously-skip-permissions cannot be combined" >&2
  exit 2
fi

raw_mode=""
if [ "$cli_skip" = 1 ]; then
  raw_mode="bypass"
elif [ -n "$cli_mode" ]; then
  case "$cli_mode" in
    accept-edits|acceptEdits) raw_mode="accept-edits" ;;
    auto|plan) raw_mode="$cli_mode" ;;
    *)
      echo "jks orch: unknown --mode '$cli_mode' (expected accept-edits, auto, or plan; use --dangerously-skip-permissions for bypass)" >&2
      exit 2 ;;
  esac
elif [ -n "${JKS_ORCHESTRATOR_MODE:-}" ]; then
  case "$JKS_ORCHESTRATOR_MODE" in
    accept-edits|acceptEdits) raw_mode="accept-edits" ;;
    auto|plan) raw_mode="$JKS_ORCHESTRATOR_MODE" ;;
    bypass|bypassPermissions|dangerously-skip-permissions) raw_mode="bypass" ;;
    *)
      echo "jks orch: unknown JKS_ORCHESTRATOR_MODE '$JKS_ORCHESTRATOR_MODE' (expected accept-edits, auto, plan, or bypass)" >&2
      exit 2 ;;
  esac
fi

harness=${JKS_ORCHESTRATOR_HARNESS:-${JKS_HARNESS:-agy}}

if [ -n "$feature" ] || [ "$global" = 1 ]; then
  . "$JKS_PLUGIN_ROOT/lib/core.sh"
  jks_home=${JKS_HOME:-$HOME/.local/share/jks}
  tpl=${JKS_TEMPLATE:-$JKS_PLUGIN_ROOT/../../project-template}
  [ -d "$tpl" ] || { echo "jks orch: no project template; set JKS_TEMPLATE to the project-template directory" >&2; exit 2; }
  tpl=$(cd "$tpl" && pwd)
  plugin_dir=$tpl/.agents/plugins/jks
  role=$plugin_dir/agents/orchestrator.md
  [ -f "$role" ] || { echo "missing $role: check JKS_TEMPLATE or your jks installation" >&2; exit 2; }
  rules_file=$plugin_dir/rules/AGENTS.md
  layout=global

  if [ -n "$feature" ]; then
    feat_json=$(st feature show "$feature" --json) || exit 2
    feature=$(jq -r '.id' <<<"$feat_json")
    feat_info=$(st feature show "$feature") || exit 2
    orch_scope="feature:$feature"
  else
    feat_list=$(st feature list)
    orch_scope="*"
  fi
  proj_info=$(st projects)

  resolve_settings() {
    if [ -f "$jks_home/settings/$1" ]; then
      printf '%s' "$jks_home/settings/$1"
    elif [ -f "$tpl/.jks/settings/$1" ]; then
      printf '%s' "$tpl/.jks/settings/$1"
    else
      echo "missing $jks_home/settings/$1 and template fallback $tpl/.jks/settings/$1" >&2
      return 2
    fi
  }
else
  top=$(git rev-parse --show-toplevel 2>/dev/null) || {
    echo "jks orch: not inside a git repository; pass --feature <F-id> or --global to coordinate across repos" >&2
    exit 2
  }
  cd "$top"
  . "$JKS_PLUGIN_ROOT/lib/common.sh"
  role=$(plugin_file agents/orchestrator.md)
  [ -f "$role" ] || { echo "missing $role: copy the jks project template into this repo, or run 'jks setup'" >&2; exit 2; }
  rules_file=$(plugin_file rules/AGENTS.md)
  orch_scope=$project
  resolve_settings() {
    local s
    s=$(cfg_file "settings/$1")
    [ -f "$s" ] || { echo "missing $s: copy it from the jks project template" >&2; exit 2; }
    printf '%s' "$s"
  }
fi

body=$(awk 'f >= 2 { print } /^---$/ { f++ }' "$role")
rules=""
[ -f "$rules_file" ] && rules="$(cat "$rules_file")"$'\n\n'

board_refresh=""
if [ "$harness/$raw_mode" = codex/plan ]; then
  board_info=$(st board --snapshot)
elif [ "$layout" = global ]; then
  board_info=$(st board)
  board_refresh=$'\n\n'"Re-run 'jks board'${feature:+ and 'jks feature show $feature'} at the start of each turn. Ask what to work on or triage any waiting items."
fi

if [ -n "${HC_TERMINAL_ID:-}" ] && [ "${HERDR_ENV:-}" != 1 ]; then
  st orch register --project "$orch_scope" --backend hc --target "$HC_TERMINAL_ID" --pid "$$" >/dev/null 2>&1 || true
  export JKS_ORCH_TERMINAL="$HC_TERMINAL_ID"
elif [ "${HERDR_ENV:-}" = 1 ] && [ -n "${HERDR_PANE_ID:-}" ]; then
  st orch register --project "$orch_scope" --backend herdr --target "$HERDR_PANE_ID" --pid "$$" >/dev/null 2>&1 || true
  export JKS_ORCH_PANE="$HERDR_PANE_ID"
fi

context=""
if [ -n "$feature" ]; then
  context="Mode: feature ($feature). You are coordinating across repositories (no single cwd repo). Always use <project>/<task> refs, pass '--repo <path>' to 'jks new', attach tickets with 'jks feature add $feature <project>/<task>', and start specific tickets with 'jks start <project>/<task>' or 'jks tick'. Never edit repository source files or contract snapshots under \$JKS_HOME/features/*/contract/.

## Feature ($feature)
$feat_info

## Registered repositories
$proj_info

## Current board
$board_info$board_refresh"
elif [ "$global" = 1 ]; then
  context="Mode: global. You are coordinating across all registered repositories under $jks_home/projects/. Always use <project>/<task> refs, pass '--repo <path>' to 'jks new', and start specific tickets with 'jks start <project>/<task>' or 'jks tick'. Never edit repository source files or contract snapshots under \$JKS_HOME/features/*/contract/.

## Registered repositories
$proj_info

## Features
$feat_list

## Current board
$board_info$board_refresh"
fi

export JKS_ROLE=orchestrator JKS_LAYOUT=$layout
export JKS_PLUGIN_ROOT=${JKS_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
[ -n "$feature" ] && export JKS_FEATURE=$feature

case "$harness" in
  claude)
    settings=$(resolve_settings claude-orchestrator.json) || exit 2
    sys_prompt=$body
    [ -n "$context" ] && sys_prompt="$body"$'\n\n'"${rules}${context}"
    args=(--model "${JKS_ORCHESTRATOR_MODEL:-claude-opus-5-5}" --append-system-prompt "$sys_prompt" --settings "$settings")
    case "$raw_mode" in
      "") ;;
      accept-edits) args+=(--permission-mode acceptEdits) ;;
      auto) args+=(--permission-mode auto) ;;
      plan) args+=(--permission-mode plan) ;;
      bypass)
        echo "jks orch: warning: claude --dangerously-skip-permissions bypasses permission prompts (write bounds and settings permissions.deny remain active; prefer --mode auto)" >&2
        args+=(--dangerously-skip-permissions) ;;
    esac
    [ -n "${JKS_ORCHESTRATOR_EFFORT:-}" ] && args+=(--effort "$JKS_ORCHESTRATOR_EFFORT")
    exec claude "${args[@]}" ;;
  agy)
    settings=$(resolve_settings orchestrator.json) || exit 2
    args=(--model "${JKS_ORCHESTRATOR_MODEL:-gemini-4-neon-medium}" --settings "$settings")
    case "$raw_mode" in
      ""|accept-edits) args+=(--mode accept-edits) ;;
      auto)
        export JKS_SETTINGS=$settings
        args+=(--mode auto) ;;
      plan) args+=(--mode plan) ;;
      bypass)
        export JKS_SETTINGS=$settings
        args+=(--mode accept-edits --dangerously-skip-permissions) ;;
    esac
    [ -n "${JKS_ORCHESTRATOR_EFFORT:-}" ] && args+=(--effort "$JKS_ORCHESTRATOR_EFFORT")
    if [ -n "$context" ]; then
      prompt="$body"$'\n\n'"${rules}${context}"
      exec agy "${args[@]}" -i "$prompt"
    elif [ "$layout" = outside ] || [ "${JKS_AGY_DEFAULT_AGENT:-}" = 1 ]; then
      prompt="$body"$'\n\n'"${rules}Project $project uses outside layout ($cfg_dir). Run 'jks board' first and ask what to work on."
      exec agy "${args[@]}" -i "$prompt"
    else
      exec agy --agent orchestrator "${args[@]}"
    fi ;;
  codex)
    args=(-m "${JKS_ORCHESTRATOR_MODEL:-gpt-6.2-astra}")
    codex_dir=""
    if [ "$layout" = global ]; then
      codex_dir="$jks_home/projects"
    else
      codex_dir="$cfg_dir"
    fi
    case "$raw_mode" in
      ""|accept-edits)
        mkdir -p "$codex_dir"
        args+=(-C "$codex_dir" -s workspace-write -a on-request) ;;
      auto)
        mkdir -p "$codex_dir"
        args+=(-C "$codex_dir" --approve-for-me) ;;
      plan)
        args+=(-s read-only -a on-request) ;;
      bypass)
        echo "jks orch: warning: codex --dangerously-bypass-approvals-and-sandbox disables both approval prompts and sandboxing; prefer --mode auto unless externally sandboxed" >&2
        args+=(--dangerously-bypass-approvals-and-sandbox) ;;
    esac
    [ -n "${JKS_ORCHESTRATOR_EFFORT:-}" ] && args+=(-c "model_reasoning_effort=\"$JKS_ORCHESTRATOR_EFFORT\"")
    if [ -n "$context" ]; then
      prompt="$body"$'\n\n'"${rules}${context}"
      if [ "$raw_mode" = plan ]; then
        prompt="$prompt"$'\n\n'"Mode: plan (read-only). Do not modify files or run state-mutating commands. Use the board snapshot, tickets and relevant failure artifacts to propose a plan."
      fi
    elif [ "$raw_mode" = plan ]; then
      prompt="$body"$'\n\n'"${rules}Mode: plan (read-only) for project $project (repo: $top, $layout layout: $cfg_dir). Do not modify files or run state-mutating commands. Use the board snapshot, tickets and relevant failure artifacts to propose a plan.

## Current board
$board_info"
    elif [ "$layout" = outside ]; then
      prompt="$body"$'\n\n'"${rules}Project $project (repo: $top) uses outside layout ($cfg_dir). Pass '--repo $top' to 'jks new' and use '$project/<task>' refs. Never edit source files under $top. Run 'jks board' first and ask what to work on."
    else
      prompt="$body"$'\n\n'"${rules}Project $project (repo: $top) uses repo layout ($cfg_dir). Never edit source files outside $cfg_dir. Run 'jks board' first and ask what to work on."
    fi
    exec codex "${args[@]}" "$prompt" ;;
  *)
    echo "jks orch: unsupported harness '$harness' (set JKS_ORCHESTRATOR_HARNESS or JKS_HARNESS to agy, claude, or codex)" >&2
    exit 2 ;;
esac
