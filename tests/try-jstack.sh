#!/usr/bin/env bash
# try-jstack.sh [--home DIR] <jstack args...>    Runs this checkout's jstack CLI against a throwaway state directory.
set -euo pipefail
if [ "${1:-}" = --home ]; then TRY_JSTACK_HOME=${2:?--home needs a directory}; shift 2; fi
here=$(cd "$(dirname "$0")/.." && pwd)
export JSTACK_HOME=${TRY_JSTACK_HOME:-$(mktemp -d)} JSTACK_KB_DIR=${TRY_JSTACK_KB_DIR:-$(mktemp -d)}
echo "JSTACK_HOME=$JSTACK_HOME" >&2
exec bash "$here/herdr-plugin/jstack/bin/jstack" "$@"
