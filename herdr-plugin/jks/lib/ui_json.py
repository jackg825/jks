#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import time

from jks_paths import home as jks_home
from overview import App, HIST_WINDOW, ref_of, stage_text, age_of
from overview_data import Store, parse_filter

USAGE = "usage: jks ui snapshot [0|1|2|3] [--repo DIR] | jks ui detail <project/task>"
LIMITS = {"needs": 50, "review": 50, "running": 50, "recent": 5, "backlog": 100, "history": 100}


def slim(r, now):
    return {
        "ref": ref_of(r), "project": r.get("project"), "task": r.get("task"), "title": r.get("title") or "",
        "status": r.get("status"), "priority": r.get("priority") or 2, "stage": stage_text(r), "age": age_of(r, now),
        "round": r.get("round"), "max_rounds": r.get("max_rounds"), "question": r.get("question"),
        "esc_id": r.get("esc_id"), "esc_kind": r.get("esc_kind"), "note": r.get("note"), "repo_dir": r.get("repo_dir"),
        "result": r.get("result"), "state": r.get("state"), "pane": r.get("pane"),
    }


def project_of(repo):
    try:
        r = subprocess.run(["git", "-C", repo, "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                           timeout=10)
        common = r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        common = ""
    main = os.path.dirname(os.path.realpath(os.path.join(repo, common))) if common else os.path.realpath(repo)
    return os.path.basename(main), main


def projects(store, home_repo):
    found = {}
    if home_repo and os.path.isdir(home_repo):
        name, repo = project_of(home_repo)
        found[name] = {"name": name, "repo": repo, "home": True}
    if store.ready and store.mode == "tasks" and store.has("tasks", "repo_dir"):
        order = "MAX(updated_at) DESC" if store.has("tasks", "updated_at") else "MAX(id) DESC"
        for r in store.q("SELECT project, repo_dir FROM main.tasks WHERE project IS NOT NULL AND project <> '' "
                         f"AND repo_dir IS NOT NULL AND repo_dir <> '' GROUP BY project, repo_dir ORDER BY {order}"):
            if r["project"] not in found and os.path.isdir(r["repo_dir"]):
                found[r["project"]] = {"name": r["project"], "repo": r["repo_dir"], "home": False}
    pdir = os.path.join(jks_home(), "projects")
    if os.path.isdir(pdir):
        for name in sorted(os.listdir(pdir)):
            if name in found or name.startswith("."):
                continue
            rp = os.path.join(pdir, name, "repo.path")
            if os.path.isfile(rp):
                try:
                    with open(rp, encoding="utf-8") as f:
                        repo = f.read().strip()
                except OSError:
                    continue
                if repo and os.path.isdir(repo):
                    found[name] = {"name": name, "repo": os.path.realpath(repo), "home": False}
    rest = sorted((p for p in found.values() if not p["home"]), key=lambda p: p["name"])
    return [p for p in found.values() if p["home"]] + rest


def snapshot(win, home_repo=None):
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
    out["projects"] = projects(store, home_repo)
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
               model=d.get("model"), harness=d.get("harness"), task_file=d.get("task_file"),
               esc_diagnostic=d.get("esc_diagnostic"), esc_artifact=d.get("esc_artifact"))
    return out


def main(argv):
    cmd = argv[0] if argv else "snapshot"
    if cmd == "snapshot":
        rest = argv[1:]
        home_repo = None
        if "--repo" in rest:
            i = rest.index("--repo")
            if i + 1 >= len(rest):
                print(USAGE, file=sys.stderr)
                return 2
            home_repo = rest[i + 1]
            del rest[i:i + 2]
        win = int(rest[0]) if rest and rest[0] in ("0", "1", "2", "3") else 1
        print(json.dumps(snapshot(win, home_repo), ensure_ascii=False))
        return 0
    if cmd == "detail" and len(argv) > 1:
        d = detail(argv[1])
        if d is None:
            print(f"no task {argv[1]}", file=sys.stderr)
            return 2
        print(json.dumps(d, ensure_ascii=False))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
