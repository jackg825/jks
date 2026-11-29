#!/usr/bin/env bash
# try-jks.sh [--home DIR] <jks args...>    Runs this checkout's jks CLI against a throwaway state directory.
set -euo pipefail
if [ "${1:-}" = --home ]; then TRY_JKS_HOME=${2:?--home needs a directory}; shift 2; fi
here=$(cd "$(dirname "$0")/.." && pwd)
export JKS_HOME=${TRY_JKS_HOME:-$(mktemp -d)} JKS_KB_DIR=${TRY_JKS_KB_DIR:-$(mktemp -d)}
echo "JKS_HOME=$JKS_HOME" >&2
exec bash "$here/herdr-plugin/jks/bin/jks" "$@"
