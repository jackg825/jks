#!/usr/bin/env bash
set -euo pipefail
repo=$(cd "${1:-$PWD}" && pwd)
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
jstack=$(cd "$here/../bin" && pwd)/jstack
H=${HERDR_BIN_PATH:-herdr}

field() {
  python3 -c '
import json, sys
key, want_tab = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None
def walk(o):
    if isinstance(o, dict):
        if key in o and (want_tab is None or o.get("tab_id") == want_tab):
            yield o[key]
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)
print(next(walk(json.load(sys.stdin)), ""))
' "$@"
}

tab=$("$H" tab create --cwd "$repo" --label "控制中心" --focus | field tab_id)
[ -n "$tab" ] || { echo "無法建立 herdr 分頁" >&2; exit 1; }
left=$("$H" pane list | field pane_id "$tab")
[ -n "$left" ] || { echo "找不到分頁 $tab 的窗格" >&2; exit 1; }
right=$("$H" pane split "$left" --direction right --ratio 0.45 --cwd "$repo" --no-focus | field pane_id)
[ -n "$right" ] || { echo "無法分割窗格 $left" >&2; exit 1; }

"$H" pane rename "$left" "總覽" >/dev/null || true
"$H" pane rename "$right" "協調者" >/dev/null || true
env=""
[ -n "${JSTACK_HOME:-}" ] && env="JSTACK_HOME=$(printf %q "$JSTACK_HOME") "
"$H" pane run "$left" "${env}python3 $(printf %q "$here/overview.py") --repo $(printf %q "$repo")" >/dev/null
"$H" pane run "$right" "${env}$(printf %q "$jstack") orch" >/dev/null
echo "tab=$tab overview=$left orch=$right"
