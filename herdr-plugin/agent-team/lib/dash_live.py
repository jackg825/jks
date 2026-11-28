import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_common as c

PAD = " "
SEP = ("  ·  ", "d")
DOT = (" · ", "d")
SECTIONS = ["waiting", "running", "finished", "activity", "projects"]
TITLES = {"waiting": "Waiting for you", "running": "Running", "finished": "Finished", "activity": "Activity",
          "projects": "Projects"}
EMPTY = {"waiting": "nothing waiting", "running": "nothing running", "finished": "nothing finished in this window",
         "activity": "no events", "projects": "no projects"}
DEFAULT_COLLAPSED = ("finished", "activity", "projects")
GROUPABLE = ("waiting", "running", "finished")
PRIORITY = ("waiting", "running")
RESULTS = [None, "needs_human", "interrupted", "approved"]
WINDOWS = [("24h", 86400), ("7d", 7 * 86400), ("30d", 30 * 86400), ("all", None)]
DEFAULT_WINDOW = 1
STUCK = 30 * 60
OPEN = "answer IS NULL AND answered_at IS NULL"
CAT = ("CASE WHEN state='interrupted' OR result IN ('interrupted', 'lease expired') THEN 'interrupted' "
       "WHEN result IN ('approved', 'needs_human') THEN result ELSE COALESCE(result, state, '?') END")
ENDED = "COALESCE(ended_at, started_at)"
MAX_GROUPS = 2000


def state_path():
    return os.path.join(os.path.dirname(c.db_path()), "dash-state.json")


def lc(text):
    return "".join(ch.lower() if ch.isascii() else ch for ch in text)


class UI:
    def __init__(self, path):
        self.path = path
        self.collapsed = set(DEFAULT_COLLAPSED)
        self.grouped = False
        self.groups = {s: {} for s in GROUPABLE}
        self.text = ""
        self.editing = None
        self.result = 0
        self.window = DEFAULT_WINDOW
        self.scope = None
        self.cur = ("waiting", -1)
        self.off = {s: 0 for s in SECTIONS}
        self.top = 0
        self.lens = {s: 0 for s in SECTIONS}
        self.entries = {}
        self.act_cache = None
        self.detail = None
        self.help = False
        self.page = 5
        self.load()

    def load(self):
        try:
            with open(self.path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        if isinstance(data.get("collapsed"), list):
            self.collapsed = {s for s in data["collapsed"] if s in SECTIONS}
        if isinstance(data.get("grouped"), bool):
            self.grouped = data["grouped"]
        groups = data.get("groups")
        if isinstance(groups, dict):
            for s in GROUPABLE:
                g = groups.get(s)
                if isinstance(g, dict):
                    self.groups[s] = {str(k): v for k, v in g.items() if isinstance(v, bool)}

    def save(self):
        for s in GROUPABLE:
            g = self.groups[s]
            while len(g) > 500:
                g.pop(next(iter(g)))
        data = {"collapsed": sorted(self.collapsed), "grouped": self.grouped, "groups": self.groups}
        tmp = f"{self.path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(data, f)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass


class Q:
    def __init__(self, path):
        self.db = c.open_ro(path)

    def all(self, sql, args=()):
        return c.rows(self.db, sql, args)

    def one(self, sql, args=()):
        r = self.all(sql, args)
        return r[0] if r else {}

    def close(self):
        if self.db is not None:
            self.db.close()


def tfilter(ui):
    if not ui.text:
        return "", []
    return " AND instr(lower(project || '/' || COALESCE(task, '')), ?) > 0", [lc(ui.text)]


def since(ui, now):
    secs = WINDOWS[ui.window][1]
    return 0 if secs is None else now - secs


def rfilter(ui):
    want = RESULTS[ui.result]
    return (f" AND {CAT} = ?", [want]) if want else ("", [])


def proj_sql(ui, now):
    tf, ta = tfilter(ui)
    sql = (f"WITH r AS (SELECT project, task, state, round, cost_usd, {ENDED} t, {CAT} cat FROM runs "
           f"WHERE (state='active' OR {ENDED} >= ?){tf}), "
           f"w AS (SELECT project, COUNT(*) n, MAX(at) t FROM escalations WHERE {OPEN}{tf} GROUP BY project), "
           "a AS (SELECT project, COUNT(DISTINCT task) tasks, SUM(state='active') running, SUM(state!='active') done, "
           "SUM(cat='approved') ok, SUM(cat='approved' AND round=1) first, SUM(cat='needs_human') nh, "
           "SUM(cat='interrupted') intr, SUM(COALESCE(cost_usd, 0)) cost, MAX(t) t FROM r GROUP BY project) "
           "SELECT p.project, COALESCE(a.tasks, 0) tasks, COALESCE(a.running, 0) running, COALESCE(a.done, 0) done, "
           "COALESCE(a.ok, 0) ok, COALESCE(a.first, 0) first, COALESCE(a.nh, 0) nh, COALESCE(a.intr, 0) intr, "
           "COALESCE(a.cost, 0) cost, COALESCE(w.n, 0) waiting, MAX(COALESCE(a.t, 0), COALESCE(w.t, 0)) last "
           "FROM (SELECT project FROM a UNION SELECT project FROM w) p "
           "LEFT JOIN a ON a.project = p.project LEFT JOIN w ON w.project = p.project")
    return sql, [since(ui, now)] + ta + ta


def rollups(q, ui, now):
    tf, ta = tfilter(ui)
    s0 = since(ui, now)
    midnight = int(datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    m = {"head": q.one(
        f"SELECT (SELECT COUNT(*) FROM runs WHERE state='active') running, "
        f"(SELECT COUNT(*) FROM escalations WHERE {OPEN}) waiting, "
        "(SELECT COUNT(*) FROM runs WHERE state!='active' AND result='approved' AND ended_at >= ?) ok, "
        "(SELECT SUM(COALESCE(cost_usd, 0)) FROM runs WHERE state!='active' AND ended_at >= ?) cost",
        (midnight, midnight))}
    m["waiting"] = q.one(f"SELECT COUNT(*) n, MIN(at) oldest, COUNT(DISTINCT project) p FROM escalations "
                         f"WHERE {OPEN}{tf}", ta)
    st = q.all(f"SELECT COALESCE(stage, '—') stage, COUNT(*) n, SUM(COALESCE(stage_at, started_at) < ?) stuck "
               f"FROM runs WHERE state='active'{tf} GROUP BY 1 ORDER BY 2 DESC, 1", [now - STUCK] + ta)
    m["running"] = {"n": sum(r["n"] for r in st), "stuck": sum(r["stuck"] or 0 for r in st), "stages": st}
    fin = q.all(f"SELECT {CAT} cat, COUNT(*) n, SUM(COALESCE(cost_usd, 0)) cost FROM runs "
                f"WHERE state!='active' AND {ENDED} >= ?{tf} GROUP BY 1", [s0] + ta)
    want = RESULTS[ui.result]
    sel = [r for r in fin if want in (None, r["cat"])]
    m["finished"] = {"cats": {r["cat"]: r["n"] for r in fin}, "n": sum(r["n"] for r in sel),
                     "cost": sum(r["cost"] or 0 for r in sel)}
    if ui.scope:
        a = q.one("SELECT COUNT(*) n FROM events WHERE project=? AND task IS ?", ui.scope)
        last = q.one("SELECT * FROM events WHERE project=? AND task IS ? ORDER BY id DESC LIMIT 1", ui.scope)
    else:
        a = q.one(f"SELECT COUNT(*) n FROM events WHERE at >= ?{tf}", [s0] + ta)
        last = q.one(f"SELECT * FROM events WHERE at >= ?{tf} ORDER BY id DESC LIMIT 1", [s0] + ta)
    m["activity"] = {"n": a.get("n") or 0, "last": last}
    sql, args = proj_sql(ui, now)
    top = q.all(f"SELECT project, tasks, COUNT(*) OVER () total FROM ({sql}) ORDER BY tasks DESC, project LIMIT 3", args)
    m["projects"] = {"n": top[0]["total"] if top else 0, "top": top}
    return m


def hot_projects(q, ui):
    tf, ta = tfilter(ui)
    return {r["project"] for r in q.all(f"SELECT project FROM escalations WHERE {OPEN}{tf} "
                                        f"UNION SELECT project FROM runs WHERE state='active'{tf}", ta + ta)}


def group_list(q, ui, s, now, hot):
    tf, ta = tfilter(ui)
    if s == "waiting":
        gl = q.all(f"SELECT project, COUNT(*) n, MIN(at) k FROM escalations WHERE {OPEN}{tf} "
                   f"GROUP BY project ORDER BY k, project LIMIT {MAX_GROUPS}", ta)
    elif s == "running":
        gl = q.all(f"SELECT project, COUNT(*) n, SUM(COALESCE(stage_at, started_at) < ?) stuck, "
                   f"MIN(COALESCE(stage_at, started_at)) k FROM runs WHERE state='active'{tf} "
                   f"GROUP BY project ORDER BY k, project LIMIT {MAX_GROUPS}", [now - STUCK] + ta)
    else:
        rf, ra = rfilter(ui)
        gl = q.all(f"SELECT project, COUNT(*) n, MAX(t) k, SUM(cat='approved') ok, SUM(cat='needs_human') nh, "
                   f"SUM(cat='interrupted') intr, SUM(COALESCE(cost_usd, 0)) cost FROM "
                   f"(SELECT project, cost_usd, {ENDED} t, {CAT} cat FROM runs "
                   f"WHERE state!='active' AND {ENDED} >= ?{tf}{rf}) GROUP BY project ORDER BY k DESC, project "
                   f"LIMIT {MAX_GROUPS}", [since(ui, now)] + ta + ra)
    for g in gl:
        g["open"] = ui.groups[s].get(g["project"], len(gl) <= 3 or g["project"] in hot)
    return gl


def fetch(q, ui, s, now, off, limit, project=None):
    tf, ta = tfilter(ui)
    pf, pa = (" AND project = ?", [project]) if project is not None else ("", [])
    tail = [limit, off]
    if s == "waiting":
        return q.all(f"SELECT * FROM escalations WHERE {OPEN}{tf}{pf} ORDER BY at, id LIMIT ? OFFSET ?", ta + pa + tail)
    if s == "running":
        return q.all(f"SELECT * FROM runs WHERE state='active'{tf}{pf} "
                     f"ORDER BY COALESCE(stage_at, started_at), id LIMIT ? OFFSET ?", ta + pa + tail)
    if s == "finished":
        rf, ra = rfilter(ui)
        return q.all(f"SELECT *, {CAT} cat FROM runs WHERE state!='active' AND {ENDED} >= ?{tf}{rf}{pf} "
                     f"ORDER BY {ENDED} DESC, id DESC LIMIT ? OFFSET ?", [since(ui, now)] + ta + ra + pa + tail)
    if s == "projects":
        sql, args = proj_sql(ui, now)
        return q.all(f"SELECT * FROM ({sql}) ORDER BY (waiting + running > 0) DESC, last DESC, project "
                     f"LIMIT ? OFFSET ?", args + tail)
    if ui.scope:
        return q.all("SELECT *, 1 n FROM events WHERE project=? AND task IS ? ORDER BY id DESC "
                     "LIMIT ? OFFSET ?", list(ui.scope) + tail)
    groups = activity_groups(q, ui, now)
    page = groups[off:off + limit]
    if not page:
        return []
    ids = [g[0] for g in page]
    by_id = {r["id"]: r for r in q.all(f"SELECT * FROM events WHERE id IN ({','.join('?' * len(ids))})", ids)}
    out = []
    for gid, n in page:
        r = dict(by_id.get(gid) or {"id": gid})
        r["n"] = n
        out.append(r)
    return out


def activity_groups(q, ui, now):
    tf, ta = tfilter(ui)
    s0 = since(ui, now)
    head = q.one(f"SELECT MAX(id) mx, COUNT(*) n FROM events WHERE at >= ?{tf}", [s0] + ta)
    key = (ui.text, ui.window, s0 // 60, head.get("mx"), head.get("n"))
    if ui.act_cache and ui.act_cache[0] == key:
        return ui.act_cache[1]
    groups, prev = [], None
    for r in q.all(f"SELECT id, project, task FROM events WHERE at >= ?{tf} ORDER BY id DESC", [s0] + ta):
        cur = (r["project"], r["task"])
        if cur == prev:
            groups[-1][1] += 1
        else:
            groups.append([r["id"], 1])
            prev = cur
    ui.act_cache = (key, groups)
    return groups


def allocate(avail, needs):
    alloc = {x: 0 for x in needs}
    left = [max(0, avail)]

    def fill(names, pool):
        progress = True
        while pool > 0 and left[0] > 0 and progress:
            progress = False
            for x in names:
                if alloc[x] < needs[x] and pool > 0 and left[0] > 0:
                    alloc[x] += 1
                    left[0] -= 1
                    pool -= 1
                    progress = True

    for x in needs:
        add = min(needs[x], 2, left[0])
        alloc[x] += add
        left[0] -= add
    pri = [x for x in PRIORITY if x in needs]
    others = [x for x in needs if x not in PRIORITY]
    fill(pri, max(3, avail // 2) - sum(alloc[x] for x in pri) if others else left[0])
    fill(others, left[0])
    fill(pri, left[0])
    for x in needs:
        alloc[x] = max(alloc[x], min(needs[x], 2))
    return alloc


def mark(sel):
    return ("›", "accent") if sel else " "


def num(n):
    return f"{n:,}"


def plural(n, word):
    return f"{num(n)} {word}" + ("" if n == 1 else "s")


def clock_or_day(ts, now):
    if not ts:
        return "  —  "
    if now - ts < 20 * 3600:
        return c.clock(ts)
    return time.strftime("%b%d", time.localtime(ts))[:5]


def timeline(r, wide):
    stage = r.get("stage")
    idx = c.STAGES.index(stage) if stage in c.STAGES else (len(c.STAGES) if stage in ("approved", "needs_human") else -1)
    if not wide:
        marks = "".join("●" if i < idx else ("◉" if i == idx else "○") for i in range(len(c.STAGES)))
        return [(marks, "d"), " ", (c.fit(stage or "—", 11), "yellow" if stage == "needs_human" else "b")], 4 + 1 + 11
    segs, used = [], 0
    for i, name in enumerate(c.STAGES):
        if i:
            segs.append((" › ", "d"))
            used += 3
        if i == idx and not c.COLOR:
            name = f"[{name}]"
        segs.append((name, "b") if i == idx else ((name, "") if i < idx else (name, "d")))
        used += len(name)
    if idx == len(c.STAGES) or idx < 0:
        tail = stage or "—"
        segs += ["  ", (tail, "yellow" if stage == "needs_human" else ("green" if stage == "approved" else "d"))]
        used += 2 + len(tail)
    return segs, used


def filter_tags(ui):
    tags = []
    if ui.text:
        tags.append((f"/{ui.text}", "accent", "b"))
    if RESULTS[ui.result]:
        tags.append((RESULTS[ui.result], "yellow", "b"))
    name = WINDOWS[ui.window][0]
    tags.append((name, "accent", "b") if ui.window != DEFAULT_WINDOW else (name, "d"))
    if ui.scope:
        tags.append((f"@{ui.scope[0]}/{ui.scope[1] or '?'}", "accent", "b"))
    return tags


def header(ui, m, cols, now):
    h = m["head"]
    run, wait, ok, cost, nproj = h.get("running") or 0, h.get("waiting") or 0, h.get("ok") or 0, h.get("cost") or 0, \
        m["projects"]["n"]
    cap = int(os.environ.get("TEAM_MAX_ACTIVE") or 3)
    wstyle = ("b", "yellow" if wait else "")
    long_ = [(f"{run}/{cap}", "b"), (" running", "d"), SEP, (str(wait),) + wstyle, (" waiting", "d"), SEP,
             (str(ok), "b"), (" approved today", "d"), SEP, (c.money(cost), "b"), (" today", "d"), SEP,
             (str(nproj), "b"), (" project" if nproj == 1 else " projects", "d")]
    short = [(f"{run}/{cap}", "b"), (" run", "d"), DOT, (str(wait),) + wstyle, (" wait", "d"), DOT,
             (str(ok), "b"), (" ok", "d"), DOT, (c.money(cost), "b"), DOT, (str(nproj), "b"), (" proj", "d")]
    tags = []
    for i, t in enumerate(filter_tags(ui)):
        tags += ([" "] if i else []) + [t]
    filtered = bool(ui.text or RESULTS[ui.result] or ui.scope or ui.window != DEFAULT_WINDOW)
    tseg = ["   ", ("filter ", "yellow") if filtered else ("window ", "d")] + tags
    stamp = time.strftime("%H:%M:%S", time.localtime(now))
    for stats, clock in ((long_, True), (long_, False), (short, True), (short, False)):
        segs = [PAD] + stats + tseg
        w = sum(c.width(x if isinstance(x, str) else x[0]) for x in segs)
        room = cols - w - len(stamp)
        if clock and room >= 3:
            return c.render(segs, cols) + " " * room + c.paint(stamp, "d")
        if not clock and w <= cols:
            return c.render(segs, cols)
    return c.render([PAD] + short + tseg, cols)


def rollup(ui, s, m, now, cap):
    if s == "waiting":
        w = m["waiting"]
        n = w.get("n") or 0
        if not n:
            return [("0", "d")]
        age = now - (w.get("oldest") or now)
        return [(str(n), "b", "yellow"), "   ", ("oldest ", "d"), (c.ago(age), "yellow" if age > 3600 else ""),
                DOT, (plural(w.get("p") or 0, "project"), "d")]
    if s == "running":
        r = m["running"]
        segs = [(f"{r['n']}/{cap}", "b")]
        if not r["n"]:
            return segs + ["   ", ("idle", "d")]
        segs.append("   ")
        if r["stuck"]:
            segs += [(f"{r['stuck']} stuck >30m", "yellow"), DOT]
        for i, st in enumerate(r["stages"]):
            segs += ([DOT] if i else []) + [(f"{st['stage']} {st['n']}", "d")]
        return segs
    if s == "finished":
        f = m["finished"]
        segs = [(num(f["n"]), "b")]
        if RESULTS[ui.result]:
            segs += [(f" of {num(sum(f['cats'].values()))}", "d"), ("  " + RESULTS[ui.result] + " only", "yellow")]
        segs.append("   ")
        cats = dict(f["cats"])
        parts = []
        for name, style in (("approved", "green"), ("needs_human", "yellow"), ("interrupted", "red")):
            if cats.get(name):
                parts.append((f"{num(cats.pop(name))} {name}", style))
        other = sum(cats.values())
        if other:
            parts.append((f"{num(other)} other", "d"))
        for i, p in enumerate(parts):
            segs += ([DOT] if i else []) + [p]
        return segs + ["   ", (c.money(f["cost"]), "b")] if f["cats"] else segs + [("none", "d")]
    if s == "activity":
        a = m["activity"]
        segs = [(num(a["n"]), "b"), (" events" if a["n"] != 1 else " event", "d"), "   "]
        if ui.scope:
            segs += [(f"@{ui.scope[0]}/{ui.scope[1] or '?'}", "accent"), "  "]
        ev = a["last"]
        if ev:
            segs += [("last ", "d"), (clock_or_day(ev.get("at"), now), "d"), " ", c.run_tag(ev), " ",
                     (ev.get("type") or "?", c.event_style(ev.get("type")))]
        return segs
    p = m["projects"]
    segs = [(str(p["n"]), "b"), "   "]
    for i, r in enumerate(p["top"]):
        segs += ([DOT] if i else []) + [(f"{r['project']} {r['tasks']}", "d")]
    return segs


def section_line(ui, s, m, sel, cols, now, cap):
    tri = "▸" if s in ui.collapsed else "▾"
    segs = [PAD, mark(sel), (tri, "accent" if sel else "d"), " ",
            (TITLES[s], "accent", "b") if sel else (TITLES[s], "b"), "  "]
    return c.render(segs + rollup(ui, s, m, now, cap), cols)


def group_line(s, g, sel, cols, now):
    tri = "▾" if g["open"] else "▸"
    segs = [PAD, mark(sel), "  ", (tri, "accent" if sel else "d"), " ",
            (g["project"], "accent", "b") if sel else (g["project"], "b"), "  ", (num(g["n"]), "b"), "   "]
    if s == "waiting":
        segs += [("oldest ", "d"), (c.ago(now - (g["k"] or now)), "yellow")]
    elif s == "running":
        if g.get("stuck"):
            segs.append((f"{g['stuck']} stuck", "yellow"))
    else:
        parts = [(f"{g[k]} {name}", style) for k, name, style in
                 (("ok", "approved", "green"), ("nh", "needs_human", "yellow"), ("intr", "interrupted", "red")) if g.get(k)]
        for i, p in enumerate(parts):
            segs += ([DOT] if i else []) + [p]
        segs += ["   ", (c.money(g.get("cost") or 0), "d")]
    return c.render(segs, cols)


def row_line(s, r, sel, ind, cols, now, pw, wide, tl_w, scoped):
    tag = (lambda t: (t, "accent", "b")) if sel else (lambda t: (t,))
    head = [PAD, mark(sel), ind]
    if s == "waiting":
        return c.render(head + [(c.fit(c.ago(now - r["at"]), 6, ">"), "yellow"), "  ", tag(c.fit(c.run_tag(r), pw)),
                                "  ", c.clean(r.get("question"))], cols)
    if s == "running":
        segs, used = timeline(r, wide)
        stage_t = r.get("stage_at") or r.get("started_at")
        age = now - stage_t if stage_t else None
        stuck = age is not None and age > STUCK
        age_text = (c.ago(age) if age is not None else "—") + ("!" if stuck else "")
        segs = head + [tag(c.fit(c.run_tag(r), pw)), "  ", (c.fit(c.round_text(r), 5), "d"), "  "] + segs
        segs.append(" " * max(0, tl_w - used))
        segs += ["  ", (c.fit(age_text, 8, ">"), "yellow", "b") if stuck else c.fit(age_text, 8, ">"), "  ",
                 (c.fit(c.ago(now - (r.get("started_at") or now)), 6, ">"), "d")]
        if r.get("lease_until") and r["lease_until"] < now:
            segs += ["  ", ("lease expired", "red")]
        elif wide:
            segs += ["  ", (c.harness_text(r), "d")]
        return c.render(segs, cols)
    if s == "finished":
        cat = r.get("cat") or "?"
        dur = (r.get("ended_at") or 0) - (r.get("started_at") or 0)
        segs = head + [(clock_or_day(r.get("ended_at"), now), "d"), "  ", tag(c.fit(c.run_tag(r), pw)), "  ",
                       (c.fit(cat, 11), c.result_style(cat)), "  ", (c.fit(f"r{r.get('round') or 1}", 3), "d"), "  ",
                       c.fit(c.money(r.get("cost_usd")), 7, ">"), "  ", (c.fit(c.ago(dur) if dur > 0 else "—", 6, ">"), "d")]
        if wide:
            segs += ["  ", (c.harness_text(r), "d")]
        return c.render(segs, cols)
    if s == "activity":
        kind = r.get("type") or "?"
        segs = head + [(clock_or_day(r.get("at"), now), "d"), "  "]
        if not scoped:
            n = r.get("n") or 1
            segs += [(c.fit(f"×{n}" if n > 1 else "", 4), "b"), " "]
        segs += [tag(c.fit(c.run_tag(r), pw)), "  ", (c.fit(kind, 17), c.event_style(kind)), "  ", c.clean(r.get("detail"))]
        return c.render(segs, cols)
    rate = f"{round(100 * r['first'] / r['done'])}%" if r["done"] else "—"
    return c.render(head + [tag(c.fit(r["project"], pw)), "  ",
                            (c.fit(str(r["waiting"] or "·"), 4, ">"), "yellow" if r["waiting"] else "d"), " ",
                            (c.fit(str(r["running"] or "·"), 3, ">"), "b" if r["running"] else "d"), " ",
                            c.fit(str(r["tasks"]), 5, ">"), " ", c.fit(rate, 5, ">"), " ",
                            (c.fit(str(r["nh"] or "·"), 3, ">"), "yellow" if r["nh"] else "d"), " ",
                            (c.fit(str(r["intr"] or "·"), 3, ">"), "red" if r["intr"] else "d"), " ",
                            c.fit(c.money(r["cost"]), 9, ">"), "  ", (clock_or_day(r["last"], now), "d")], cols)


def col_header(s, ind, cols, pw, wide, tl_w):
    if s == "running":
        text = (c.fit("task", pw) + "  " + c.fit("round", 5) + "  " + c.fit("stage", tl_w) + "  "
                + c.fit("in stage", 8, ">") + "  " + c.fit("total", 6, ">") + ("  agent" if wide else ""))
    else:
        text = (c.fit("project", pw) + "  " + c.fit("wait", 4, ">") + " " + c.fit("run", 3, ">") + " "
                + c.fit("tasks", 5, ">") + " " + c.fit("1st", 5, ">") + " " + c.fit("nh", 3, ">") + " "
                + c.fit("int", 3, ">") + " " + c.fit("cost", 9, ">") + "  last")
    return c.render([PAD, " ", ind, (text, "d")], cols)


def compose(q, ui, cols, height, now):
    m = rollups(q, ui, now)
    cap = int(os.environ.get("TEAM_MAX_ACTIVE") or 3)
    top = [header(ui, m, cols, now)]
    if q.db is None:
        top.append(c.render([PAD, (f"no database at {c.db_path()}", "d")], cols))
    top.append("")
    body_h = max(1, height - 1 - len(top))
    counts = {"waiting": m["waiting"].get("n") or 0, "running": m["running"]["n"], "finished": m["finished"]["n"],
              "projects": m["projects"]["n"]}
    hot = hot_projects(q, ui) if ui.grouped else set()
    lens, glists = {}, {}
    for s in SECTIONS:
        if s in ui.collapsed:
            lens[s] = 0
        elif ui.grouped and s in GROUPABLE:
            glists[s] = group_list(q, ui, s, now, hot)
            lens[s] = sum(1 + (g["n"] if g["open"] else 0) for g in glists[s])
        elif s == "activity":
            lens[s] = m["activity"]["n"] if ui.scope else len(activity_groups(q, ui, now))
        else:
            lens[s] = counts[s]
    fixed, needs = len(SECTIONS), {}
    for s in SECTIONS:
        if s in ui.collapsed:
            continue
        fixed += 1
        if not lens[s]:
            fixed += 1
        else:
            needs[s] = lens[s]
            fixed += s in ("running", "projects")
    budgets = allocate(body_h - fixed, needs)
    s, p = ui.cur
    if s not in SECTIONS:
        s, p = "waiting", -1
    ui.cur = (s, -1 if s in ui.collapsed else max(-1, min(p, lens[s] - 1)))
    windows = {}
    for s in needs:
        windows[s] = window(q, ui, s, now, lens, budgets[s], glists.get(s))
    if ui.cur[0] in lens:
        ui.cur = (ui.cur[0], max(-1, min(ui.cur[1], lens[ui.cur[0]] - 1)))
    ui.lens = lens
    ui.entries = {}
    vis_rows = [e[1] for w in windows.values() for _, e in w[0] if e[0] == "row"]
    tags = [c.run_tag(r) if "task" in r else r.get("project") or "" for r in vis_rows]
    pw = min(max([c.width(t) for t in tags] + [8]), 24, max(10, cols // 4))
    wide = cols >= 112
    tl_w = (34 if c.COLOR else 36) if wide else 16
    lines = []
    for s in SECTIONS:
        lines.append((section_line(ui, s, m, ui.cur == (s, -1), cols, now, cap), (s, -1)))
        ui.entries[(s, -1)] = ("section", s)
        if s in ui.collapsed:
            continue
        if not lens[s]:
            lines.append((c.render([PAD, "   ", (EMPTY[s], "d")], cols), None))
        else:
            ents, off, v = windows[s]
            grouped = s in glists
            ind = "    " if grouped else "  "
            if s in ("running", "projects"):
                lines.append((col_header(s, ind, cols, pw, wide, tl_w), None))
            for pos, e in ents:
                sel = ui.cur == (s, pos)
                ui.entries[(s, pos)] = e
                if e[0] == "group":
                    lines.append((group_line(s, e[1], sel, cols, now), (s, pos)))
                else:
                    lines.append((row_line(s, e[1], sel, ind, cols, now, pw, wide, tl_w, bool(ui.scope)), (s, pos)))
            below = lens[s] - off - v
            if off or below > 0:
                parts = ([f"{num(off)} above"] if off else []) + ([f"{num(below)} more"] if below > 0 else [])
                lines.append((c.render([PAD, "  ", ind, ("… " + " · ".join(parts), "d")], cols), None))
        lines.append(("", None))
    while lines and lines[-1][0] == "":
        lines.pop()
    ci = next((i for i, (_, k) in enumerate(lines) if k == ui.cur), 0)
    L = len(lines)
    ui.page = max(1, body_h // 2)
    if L <= body_h:
        ui.top = 0
        shown = [t for t, _ in lines]
    else:
        t0 = max(0, min(ui.top, L - body_h))
        margin = 1 if body_h >= 3 else 0
        for _ in range(4):
            up, down = t0 > 0, t0 + body_h < L
            lo = t0 + (margin if up else 0)
            hi = t0 + body_h - 1 - (margin if down else 0)
            if ci < lo:
                t0 = max(0, ci - margin)
            elif ci > hi:
                t0 = min(L - body_h, ci - body_h + 1 + margin)
            else:
                break
        ui.top = t0
        shown = [t for t, _ in lines[t0:t0 + body_h]]
        if margin and t0 > 0:
            shown[0] = c.render([PAD, "  ", (f"↑ {t0 + 1} more", "d")], cols)
        if margin and t0 + body_h < L:
            shown[-1] = c.render([PAD, "  ", (f"↓ {L - t0 - body_h + 1} more", "d")], cols)
    return top + shown + [""] * (body_h - len(shown))


def window(q, ui, s, now, lens, budget, gl):
    n = lens[s]
    v = n if n <= budget else max(1, budget - 1)
    off = ui.off[s]
    cs, cp = ui.cur
    if cs == s and cp >= 0:
        if cp < off:
            off = cp
        elif cp >= off + v:
            off = cp - v + 1
    off = max(0, min(off, n - v))
    ents = []
    if gl is not None:
        pos = 0
        for g in gl:
            if pos >= off + v:
                break
            gpos = pos
            if off <= pos < off + v:
                ents.append((pos, ("group", g)))
            pos += 1
            if g["open"]:
                lo, hi = max(off, pos), min(off + v, pos + g["n"])
                if lo < hi:
                    for i, r in enumerate(fetch(q, ui, s, now, lo - pos, hi - lo, g["project"])):
                        ents.append((lo + i, ("row", r, gpos)))
                pos += g["n"]
    else:
        rows = fetch(q, ui, s, now, off, v)
        ents = [(off + i, ("row", r, -1)) for i, r in enumerate(rows)]
        v = len(rows) if len(rows) < v and off + len(rows) >= n else v
    ui.off[s] = off
    return ents, off, v


def details(q, item, cols, now):
    kind = item[0]
    x, run = None, None
    if kind == "esc":
        x = q.one("SELECT * FROM escalations WHERE id=?", (item[1],))
    elif kind == "run":
        x = run = q.one("SELECT * FROM runs WHERE id=?", (item[1],))
    else:
        x = {"project": item[1], "task": item[2]}
    if not x:
        return None
    if run is None:
        run = q.one("SELECT * FROM runs WHERE project=? AND task IS ? ORDER BY state='active' DESC, "
                    f"{ENDED} DESC, id DESC LIMIT 1", (x.get("project"), x.get("task"))) or None
    if kind == "esc":
        label = ("  waiting for you", "yellow") if not x.get("answer") else ("  answered", "d")
    elif run and run.get("state") == "active":
        label = ("  running", "d")
    elif run:
        res = run.get("result") or run.get("state")
        label = (f"  {res}", c.result_style(run.get("result"), run.get("state")))
    else:
        label = ("", "d")
    out = [c.render([PAD, ("‹ ", "accent"), (c.run_tag(x), "accent", "b"), label], cols), ""]
    lw = 10
    vw = max(10, cols - 2 - lw - 1)

    def kv(lab, value, style=""):
        for i, part in enumerate(c.wrap(value, vw) if value else ["—"]):
            out.append(c.render([PAD, ("" if i else lab).ljust(lw), " ", (part, style)], cols))

    if kind == "esc":
        kv("asked", f"{c.clock(x.get('at'))}  ({c.ago(now - x['at'])} ago)", "yellow" if not x.get("answer") else "")
        out.append("")
        kv("question", x.get("question"))
        if x.get("answer"):
            kv("answer", x.get("answer"))
        out.append("")
    if run:
        status = "running" if run.get("state") == "active" else (run.get("result") or run.get("state"))
        kv("status", status, c.result_style(run.get("result"), run.get("state")))
        run["max_rounds"] = c.max_rounds(run)
        kv("round", c.round_text(run))
        if run.get("stage"):
            kv("stage", f"{run['stage']}  for {c.ago(now - run['stage_at'])}" if run.get("stage_at") else run["stage"])
        kv("started", f"{c.clock(run.get('started_at'))}  ({c.ago(now - (run.get('started_at') or now))} ago)")
        if run.get("ended_at"):
            kv("ended", f"{c.clock(run.get('ended_at'))}  ({c.ago(now - run['ended_at'])} ago)")
        if run.get("state") == "active" and run.get("lease_until"):
            left = run["lease_until"] - now
            kv("lease", f"expired {c.ago(-left)} ago" if left < 0 else f"{c.ago(left)} left", "red" if left < 0 else "")
        kv("agent", c.harness_text(run))
        if run.get("pane"):
            kv("pane", run.get("pane"))
        if run.get("cost_usd") is not None:
            kv("cost", c.money(run.get("cost_usd")))
        kv("worktree", run.get("worktree"), "d")
    out.append("")
    out.append(c.render([PAD, ("Recent events", "b")], cols))
    evs = q.all("SELECT * FROM events WHERE project=? AND task IS ? ORDER BY at DESC, id DESC LIMIT 10",
                (x.get("project"), x.get("task")))
    if not evs:
        out.append(c.render([PAD, "  ", ("no events", "d")], cols))
    for ev in evs:
        k = ev.get("type") or "?"
        out.append(c.render([PAD, "  ", (clock_or_day(ev.get("at"), now), "d"), "  ",
                             (c.fit(k, 17), c.event_style(k)), "  ", c.clean(ev.get("detail"))], cols))
    return out


HELP = [
    ("Move", [("j k  ↑ ↓", "move the cursor over headers and rows"), ("g G  Home End", "top / bottom"),
              ("^u ^d  PgUp PgDn", "half a page up / down"), ("1-5", "jump to a section")]),
    ("Sections", [("space enter", "toggle the section or project under the cursor"), ("h l  ← →", "collapse / expand"),
                  ("z Z", "collapse all / expand all"), ("p", "group Waiting, Running, Finished by project")]),
    ("Rows", [("enter", "details (on a project: filter to it)"), ("a", "scope Activity to this task (toggle)"),
              ("h  ←", "jump to the header above")]),
    ("Filters", [("/", "filter by project or task (enter apply, esc clear)"),
                 ("f", "Finished result: all › needs_human › interrupted › approved"),
                 ("t", "time window: 24h › 7d › 30d › all"), ("esc", "clear Activity scope, then the text filter")]),
    ("Other", [("r", "refresh now"), ("?", "this help"), ("q", "quit")]),
]


def help_lines(cols):
    out = [c.render([PAD, ("Keys", "b")], cols), ""]
    for title, keys in HELP:
        out.append(c.render([PAD, (title, "accent", "b")], cols))
        for k, d in keys:
            out.append(c.render([PAD, "  ", (c.fit(k, 18), "b"), "  ", (d, "d")], cols))
        out.append("")
    return out


def hint(segs_list, cols=10 ** 6):
    items = list(segs_list)
    while len(items) > 2 and 1 + sum(len(k) + 1 + len(d) + 2 for k, d in items) - 2 > cols:
        items.pop(len(items) - 3)
    segs = [PAD]
    for i, (k, d) in enumerate(items):
        segs += (["  "] if i else []) + [(k, "b"), (" " + d, "d")]
    return segs


def footer(ui, cols):
    if ui.editing is not None:
        return c.render([PAD, ("/", "accent", "b"), " ", ui.editing, ("▏", "accent"), "   ",
                         ("enter", "b"), (" apply  ", "d"), ("esc", "b"), (" clear", "d")], cols)
    if ui.help:
        return c.render(hint([("esc", "back"), ("q", "quit")]), cols)
    if ui.detail:
        return c.render(hint([("esc", "back"), ("q", "quit")]), cols)
    e = ui.entries.get(ui.cur, ("section",))
    if e[0] == "section":
        keys = [("space", "fold"), ("j/k", "move"), ("1-5", "jump"), ("z/Z", "all"), ("p", "group"), ("/", "filter"),
                ("t", "time"), ("?", "help"), ("q", "quit")]
    elif e[0] == "group":
        keys = [("space", "fold project"), ("j/k", "move"), ("p", "ungroup"), ("/", "filter"), ("?", "help"),
                ("q", "quit")]
    elif ui.cur[0] == "projects":
        keys = [("enter", "filter to project"), ("h", "header"), ("/", "filter"), ("t", "time"), ("?", "help"),
                ("q", "quit")]
    else:
        keys = [("enter", "details"), ("a", "activity"), ("h", "header"), ("/", "filter")]
        keys += [("f", "result")] if ui.cur[0] == "finished" else []
        keys += [("t", "time"), ("?", "help"), ("q", "quit")]
    return c.render(hint(keys, cols), cols)


def frame(ui, cols, height, now):
    q = Q(c.db_path())
    try:
        if ui.detail:
            lines = details(q, ui.detail, cols, now)
            if lines is None:
                ui.detail = None
        if ui.help:
            lines = help_lines(cols)
        elif not ui.detail:
            lines = compose(q, ui, cols, height, now)
    finally:
        q.close()
    lines = lines[:height - 1]
    lines += [""] * (height - 1 - len(lines))
    return lines + [footer(ui, cols)]


def step(ui, d):
    s, p = ui.cur
    i = SECTIONS.index(s)
    n = 0 if s in ui.collapsed else ui.lens.get(s, 0)
    if d > 0:
        if p + 1 < n:
            ui.cur = (s, p + 1)
        elif i + 1 < len(SECTIONS):
            ui.cur = (SECTIONS[i + 1], -1)
    elif p >= 0:
        ui.cur = (s, p - 1)
    elif i > 0:
        t = SECTIONS[i - 1]
        ui.cur = (t, (0 if t in ui.collapsed else ui.lens.get(t, 0)) - 1)


def set_text(ui, text):
    if text != ui.text:
        ui.text = text
        ui.off = {s: 0 for s in SECTIONS}
        ui.top = 0


def fold(ui, s, value):
    if value is None:
        value = s not in ui.collapsed
    if value:
        ui.collapsed.add(s)
    else:
        ui.collapsed.discard(s)
    ui.save()


def handle(ui, key):
    if ui.editing is not None:
        if key == "esc":
            ui.editing = None
            set_text(ui, "")
        elif key == "enter":
            set_text(ui, ui.editing.strip())
            ui.editing = None
        elif key == "back":
            ui.editing = ui.editing[:-1]
        elif key and len(key) == 1 and key.isprintable() and len(ui.editing) < 60:
            ui.editing += key
        return None
    if key in ("q", "Q", "eof"):
        return "quit"
    if ui.help:
        if key in ("esc", "enter", "back", "?", "h", "left"):
            ui.help = False
        return None
    if ui.detail:
        if key in ("esc", "enter", "back", "h", "left"):
            ui.detail = None
        return None
    e = ui.entries.get(ui.cur, ("section", ui.cur[0]))
    s = ui.cur[0]
    if key in ("j", "down"):
        step(ui, 1)
    elif key in ("k", "up"):
        step(ui, -1)
    elif key in ("g", "home"):
        ui.cur = ("waiting", -1)
    elif key in ("G", "end"):
        last = SECTIONS[-1]
        ui.cur = (last, (0 if last in ui.collapsed else ui.lens.get(last, 0)) - 1)
    elif key in ("pgdn", "half_down", "pgup", "half_up"):
        for _ in range(ui.page):
            step(ui, 1 if key in ("pgdn", "half_down") else -1)
    elif key in ("1", "2", "3", "4", "5"):
        ui.cur = (SECTIONS[int(key) - 1], -1)
    elif key == "z":
        ui.collapsed = set(SECTIONS)
        ui.cur = (s, -1)
        ui.save()
    elif key == "Z":
        ui.collapsed = set()
        ui.save()
    elif key == "p":
        ui.grouped = not ui.grouped
        for g in GROUPABLE:
            ui.off[g] = 0
        if s in GROUPABLE:
            ui.cur = (s, -1)
        ui.save()
    elif key == "/":
        ui.editing = ui.text
    elif key == "f":
        ui.result = (ui.result + 1) % len(RESULTS)
        ui.off["finished"] = 0
    elif key == "t":
        ui.window = (ui.window + 1) % len(WINDOWS)
        for g in ("finished", "activity", "projects"):
            ui.off[g] = 0
    elif key == "?":
        ui.help = True
    elif key == "a":
        if e[0] == "row" and s != "projects":
            scope = (e[1].get("project"), e[1].get("task"))
            ui.scope = None if ui.scope == scope else scope
            ui.off["activity"] = 0
            if ui.scope and "activity" in ui.collapsed:
                fold(ui, "activity", False)
        elif ui.scope:
            ui.scope = None
    elif key == "esc":
        if ui.scope:
            ui.scope = None
        else:
            set_text(ui, "")
    elif e[0] == "section":
        if key in (" ", "enter"):
            fold(ui, s, None)
        elif key in ("h", "left"):
            fold(ui, s, True)
        elif key in ("l", "right"):
            fold(ui, s, False)
    elif e[0] == "group":
        g = e[1]
        new = {" ": not g["open"], "enter": not g["open"], "h": False, "left": False, "l": True, "right": True}.get(key)
        if new is not None:
            ui.groups[s].pop(g["project"], None)
            ui.groups[s][g["project"]] = new
            ui.save()
    elif e[0] == "row":
        if key == "enter":
            r = e[1]
            if s == "projects":
                set_text(ui, "" if ui.text == r["project"] else r["project"])
                ui.cur = ("projects", -1)
            elif s == "waiting":
                ui.detail = ("esc", r["id"])
            elif s == "activity":
                ui.detail = ("task", r.get("project"), r.get("task"))
            else:
                ui.detail = ("run", r["id"])
        elif key in ("h", "left"):
            ui.cur = (s, e[2])
    return None


def main():
    ui = UI(state_path())
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        cols, height = c.term_size()
        print("\n".join(frame(ui, cols - 1, max(height, 40), int(time.time()))[:-1]).rstrip("\n"))
        return
    with c.Screen() as scr:
        next_load = time.time() + 2
        while True:
            cols, height = c.term_size()
            scr.draw(frame(ui, cols - 1, height, int(time.time())))
            scr.resized = False
            key = None
            while key is None and not scr.resized and time.time() < next_load:
                key = scr.key(min(0.25, max(0.01, next_load - time.time())))
            if key is None:
                if not scr.resized:
                    next_load = time.time() + 2
                continue
            if key in ("r", "R"):
                next_load = time.time() + 2
            if handle(ui, key) == "quit":
                break


if __name__ == "__main__":
    main()
