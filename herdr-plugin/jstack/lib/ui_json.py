#!/usr/bin/env python3
import json
import sys
import time

from overview import App, HIST_WINDOW, ref_of, stage_text, age_of
from overview_data import Store, parse_filter

LIMITS = {"needs": 50, "review": 50, "running": 50, "recent": 5, "backlog": 100, "history": 100}


def slim(r, now):
    return {
        "ref": ref_of(r), "project": r.get("project"), "task": r.get("task"), "title": r.get("title") or "",
        "status": r.get("status"), "priority": r.get("priority") or 2, "stage": stage_text(r), "age": age_of(r, now),
        "round": r.get("round"), "max_rounds": r.get("max_rounds"), "question": r.get("question"),
        "esc_id": r.get("esc_id"), "note": r.get("note"), "repo_dir": r.get("repo_dir"), "result": r.get("result"),
        "state": r.get("state"), "pane": r.get("pane"),
    }


def snapshot(win):
    now = int(time.time())
    store = Store()
    store.reload()
    app = App(store)
    filt = parse_filter("")
    out = {"at": now, "ready": store.ready, "error": store.error, "counts": store.counts(now), "sections": {}}
    for view in (1, 2, 3):
        app.view = view
        app.hwin = 3
        for s in app.sections(now):
            rows = store.section_rows(s.cond, s.args, s.order, filt, LIMITS.get(s.key, 50), 0)
            out["sections"][s.key] = {"total": store.section_count(s.cond, s.args, filt),
                                      "rows": [slim(r, now) for r in rows]}
    w = HIST_WINDOW[win][0]
    out["review"] = store.review(now - w if w else None, now)
    out["window"] = HIST_WINDOW[win][1]
    return out


def detail(ref):
    project, _, task = ref.partition("/")
    store = Store()
    store.reload()
    d = store.detail(project, task)
    if not d:
        return None
    now = int(time.time())
    out = slim(d, now)
    out.update(cost=d.get("cost_total"), events=d.get("events") or [], worktree=d.get("worktree"),
               model=d.get("model"), harness=d.get("harness"))
    return out


def main(argv):
    cmd = argv[0] if argv else "snapshot"
    if cmd == "snapshot":
        win = int(argv[1]) if len(argv) > 1 and argv[1] in ("0", "1", "2", "3") else 1
        print(json.dumps(snapshot(win), ensure_ascii=False))
        return 0
    if cmd == "detail" and len(argv) > 1:
        d = detail(argv[1])
        if d is None:
            print(f"no task {argv[1]}", file=sys.stderr)
            return 2
        print(json.dumps(d, ensure_ascii=False))
        return 0
    print("usage: jstack ui snapshot [0|1|2|3] | jstack ui detail <project/task>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
