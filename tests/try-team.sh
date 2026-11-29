#!/usr/bin/env bash
# try-team.sh [--home DIR] <jstack args...>    Runs this checkout's jstack CLI against a throwaway state directory.
set -euo pipefail
if [ "${1:-}" = --home ]; then TRY_TEAM_HOME=${2:?--home needs a directory}; shift 2; fi
here=$(cd "$(dirname "$0")/.." && pwd)
export TEAM_HOME=${TRY_TEAM_HOME:-$(mktemp -d)} TEAM_KB_DIR=${TRY_TEAM_KB_DIR:-$(mktemp -d)}
echo "TEAM_HOME=$TEAM_HOME" >&2
exec bash "$here/herdr-plugin/agent-team/bin/jstack" "$@"
