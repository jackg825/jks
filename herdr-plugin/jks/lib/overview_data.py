import json
import os
import re
import sqlite3
import time
import unicodedata
from datetime import datetime, timedelta

from jks_paths import ticket_file

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
ESC_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|[P_^X][^\x1b]*\x1b\\|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
LINE_SPACE = {9: 32, 10: 32, 13: 32}
ELLIPSIS = "…"

TASK_COLS = ["id", "project", "task", "title", "status", "priority", "repo_dir", "note", "created_at", "updated_at", "seen_at"]
RUN_COLS = ["id", "project", "task", "role", "kind", "round", "state", "pane", "worktree", "harness", "model",
            "started_at", "lease_until", "ended_at", "result", "cost_usd", "stage", "stage_at"]
ESC_COLS = ["id", "at", "project", "task", "question", "answer", "answered_at", "kind", "diagnostic", "artifact_path"]

ROW_COLS = ("t.id, t.project, t.task, t.title, t.status, t.priority, t.repo_dir, t.note, t.created_at, t.updated_at, "
            "t.seen_at, r.id AS run_id, r.stage, r.stage_at, r.round, r.state AS run_state, r.result, r.harness, "
            "r.model, r.worktree, r.started_at AS run_started, r.ended_at AS run_ended, r.lease_until, "
            "e.id AS esc_id, e.at AS esc_at, e.question, e.kind AS esc_kind, e.diagnostic AS esc_diagnostic, "
            "e.artifact_path AS esc_artifact")
REF = "t.project || '/' || t.task"
FINISHED = ("done", "cancelled")


def char_width(ch):
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if ord(ch) < 32 or ord(ch) == 127:
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def width(text):
    return sum(char_width(c) for c in ANSI_RE.sub("", text))


def sanitize(text):
    return CTRL_RE.sub("", ESC_RE.sub("", str(text if text is not None else "")))


def clean(text):
    return " ".join(sanitize(text).split())


def trunc(text, w):
    text = sanitize(text).translate(LINE_SPACE)
    if w <= 0:
        return ""
    if width(text) <= w:
        return text
    out, used = [], 0
    for ch in text:
        cw = char_width(ch)
        if used + cw > w - 1:
            break
        out.append(ch)
        used += cw
    return "".join(out) + ELLIPSIS


def fit(text, w, align="<"):
    t = trunc(text, w)
    gap = max(0, w - width(t))
    return " " * gap + t if align == ">" else t + " " * gap


def wrap(text, w):
    w = max(1, w)
    out = []
    for para in sanitize(text).splitlines() or [""]:
        tokens = []
        for word in re.findall(r"\S+\s*", " ".join(para.split())):
            buf = ""
            for ch in word:
                if char_width(ch) == 2:
                    if buf:
                        tokens.append(buf)
                        buf = ""
                    tokens.append(ch)
                else:
                    buf += ch
            if buf:
                tokens.append(buf)
        cur = ""
        lines = []
        for tok in tokens:
            if width(cur + tok.rstrip()) <= w:
                cur += tok
                continue
            if cur.strip():
                lines.append(cur.rstrip())
            cur = ""
            while width(tok.rstrip()) > w:
                part, used = "", 0
                for ch in tok:
                    if used + char_width(ch) > w:
                        break
                    part += ch
                    used += char_width(ch)
                part = part or tok[0]
                lines.append(part)
                tok = tok[len(part):]
            cur = tok
        if cur.strip():
            lines.append(cur.rstrip())
        out.extend(lines or [""])
    return out or [""]


def ago(seconds):
    if seconds is None:
        return "—"
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    return f"{s // 86400}d{(s % 86400) // 3600}h"


def money(x):
    return "—" if x is None else f"${x:.2f}"


def clock(ts):
    if not ts:
        return "—"
    d = datetime.fromtimestamp(ts)
    return d.strftime("%H:%M") if time.time() - ts < 86400 else d.strftime("%m-%d")


def db_path():
    home = os.environ.get("JKS_HOME") or os.path.expanduser("~/.local/share/jks")
    return os.path.join(home, "state.db")


def midnight(now):
    return int(datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def parse_filter(text):
    status, project, words = [], [], []
    for tok in (text or "").split():
        low = tok.lower()
        if low.startswith("s:") and len(tok) > 2:
            status.append(tok[2:])
        elif low.startswith("p:") and len(tok) > 2:
            project.append(tok[2:])
        else:
            words.append(tok)
    conds, args = [], []
    for s in status:
        conds.append("t.status LIKE ? || '%'")
        args.append(s)
    for p in project:
        conds.append("t.project LIKE ? || '%'")
        args.append(p)
    for w in words:
        conds.append("(" + REF + " || ' ' || COALESCE(t.title, '') || ' ' || COALESCE(t.note, '')) LIKE '%' || ? || '%'")
        args.append(w)
    return " AND ".join(conds) or "1", args


def parse_options(question):
    q = sanitize(question)
    pats = [r"\[(\w{1,2})\]\s*", r"(?:(?<=\s)|^)\((\w)\)\s*", r"(?:(?<=\s)|^)(\d{1,2})[).]\s+"]
    for pat in pats:
        marks = list(re.finditer(pat, q, re.M))
        if len(marks) < 2:
            continue
        opts = []
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(q)
            text = clean(q[m.end():end]).rstrip(" ,;，；、")
            if text:
                opts.append((m.group(1).lower(), text))
        keys = [k for k, _ in opts]
        if len(opts) >= 2 and len(set(keys)) == len(keys) and all(len(k) == 1 for k in keys):
            return opts
    return []


class Store:
    def __init__(self, path=None):
        self.path = path or db_path()
        self.db = None
        self.mode = "none"
        self.cols = {}
        self.error = None
        self.rounds_cache = {}
        self.ms = 0.0

    def connect(self):
        if self.db is not None:
            return True
        if not os.path.exists(self.path):
            return False
        try:
            db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=1, check_same_thread=False)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA temp_store=MEMORY")
            self.db = db
            return True
        except sqlite3.Error as e:
            self.error = str(e)
            return False

    def close(self):
        if self.db is not None:
            try:
                self.db.close()
            except sqlite3.Error:
                pass
        self.db = None

    def has(self, table, col=None):
        c = self.cols.get(table)
        if not c:
            return False
        return col is None or col in c

    def sel(self, table, wanted, alias_id_rowid=True):
        have = self.cols.get(table, set())
        out = []
        for c in wanted:
            if c in have:
                out.append(c)
            elif c == "id" and alias_id_rowid:
                out.append("rowid AS id")
            else:
                out.append(f"NULL AS {c}")
        return ", ".join(out)

    def q(self, sql, args=()):
        if self.db is None:
            return []
        try:
            return [dict(r) for r in self.db.execute(sql, args)]
        except sqlite3.Error as e:
            self.error = str(e)
            return []

    def one(self, sql, args=()):
        r = self.q(sql, args)
        return r[0] if r else {}

    def reload(self):
        t0 = time.perf_counter()
        self.error = None
        if not self.connect():
            self.mode = "missing"
            return
        db = self.db
        try:
            self.cols = {}
            for t in ("tasks", "runs", "escalations", "events"):
                cols = {r[1] for r in db.execute(f"PRAGMA main.table_info({t})")}
                if cols:
                    self.cols[t] = cols
            db.execute("DROP TABLE IF EXISTS temp.lr")
            db.execute("DROP TABLE IF EXISTS temp.oe")
            db.execute("DROP TABLE IF EXISTS temp.vt")
            if self.has("runs", "project") and self.has("runs", "task"):
                db.execute(f"CREATE TEMP TABLE lr AS SELECT {self.sel('runs', RUN_COLS)} FROM main.runs "
                           "WHERE rowid IN (SELECT MAX(rowid) FROM main.runs GROUP BY project, task)")
            else:
                db.execute("CREATE TEMP TABLE lr(" + ", ".join(RUN_COLS) + ")")
            db.execute("CREATE INDEX temp.lr_pt ON lr(project, task)")
            if self.has("escalations", "project") and self.has("escalations", "task"):
                open_cond = " AND ".join(f"{c} IS NULL" for c in ("answer", "answered_at") if self.has("escalations", c)) or "1"
                db.execute(f"CREATE TEMP TABLE oe AS SELECT {self.sel('escalations', ESC_COLS)} FROM main.escalations "
                           f"WHERE rowid IN (SELECT MAX(rowid) FROM main.escalations WHERE {open_cond} GROUP BY project, task)")
            else:
                db.execute("CREATE TEMP TABLE oe(" + ", ".join(ESC_COLS) + ")")
            db.execute("CREATE INDEX temp.oe_pt ON oe(project, task)")
            if self.has("tasks", "project") and self.has("tasks", "task"):
                self.mode = "tasks"
                sel = self.sel("tasks", TASK_COLS).replace("NULL AS title", "task AS title")
                self.tsrc = f"(SELECT {sel} FROM main.tasks)"
            else:
                self.mode = "runs"
                db.execute(
                    "CREATE TEMP TABLE vt AS SELECT lr.id AS id, lr.project AS project, lr.task AS task, lr.task AS title, "
                    "CASE WHEN oe.id IS NOT NULL OR lr.result = 'needs_human' THEN 'needs_you' "
                    "WHEN lr.state = 'active' THEN 'running' WHEN lr.result = 'approved' THEN 'review' ELSE 'done' END AS status, "
                    "2 AS priority, NULL AS repo_dir, NULL AS note, lr.started_at AS created_at, "
                    "COALESCE(lr.ended_at, lr.stage_at, lr.started_at) AS updated_at, NULL AS seen_at "
                    "FROM lr LEFT JOIN oe ON oe.project = lr.project AND oe.task = lr.task")
                self.tsrc = "temp.vt"
            self.frm = (f"{self.tsrc} t LEFT JOIN temp.lr r ON r.project = t.project AND r.task = t.task "
                        "LEFT JOIN temp.oe e ON e.project = t.project AND e.task = t.task")
        except sqlite3.Error as e:
            self.error = str(e)
            self.close()
            self.mode = "error"
        self.ms = (time.perf_counter() - t0) * 1000

    @property
    def ready(self):
        return self.db is not None and self.mode in ("tasks", "runs")

    def counts(self, now):
        if not self.ready:
            return {"needs": 0, "running": 0, "today": 0, "cost": 0.0}
        m = midnight(now)
        r = self.one(f"SELECT SUM(t.status = 'needs_you') AS needs, SUM(t.status = 'running') AS running, "
                     f"SUM(r.result = 'approved' AND COALESCE(r.ended_at, t.updated_at, 0) >= ?) AS today FROM {self.frm}", (m,))
        cost = 0.0
        if self.has("runs", "cost_usd"):
            tcol = "COALESCE(ended_at, started_at)" if self.has("runs", "ended_at") and self.has("runs", "started_at") else "started_at"
            if self.has("runs", "started_at") or self.has("runs", "ended_at"):
                cost = self.one(f"SELECT SUM(cost_usd) AS c FROM main.runs WHERE {tcol} >= ?", (m,)).get("c") or 0.0
        return {"needs": r.get("needs") or 0, "running": r.get("running") or 0, "today": r.get("today") or 0, "cost": cost}

    def section_count(self, cond, cargs, filt):
        if not self.ready:
            return 0
        fsql, fargs = filt
        return self.one(f"SELECT COUNT(*) AS n FROM {self.frm} WHERE ({cond}) AND ({fsql})", list(cargs) + fargs).get("n") or 0

    def section_rows(self, cond, cargs, order, filt, limit, offset):
        if not self.ready or limit <= 0:
            return []
        fsql, fargs = filt
        sql = (f"SELECT {ROW_COLS} FROM {self.frm} WHERE ({cond}) AND ({fsql}) "
               f"ORDER BY {', '.join(order)} LIMIT ? OFFSET ?")
        rows = self.q(sql, list(cargs) + fargs + [limit, offset])
        for row in rows:
            row["max_rounds"] = self.max_rounds(row.get("worktree"), row.get("task"))
        return rows

    def rank(self, cond, cargs, order, filt, project, task):
        if not self.ready:
            return None
        fsql, fargs = filt
        base = f"FROM {self.frm} WHERE ({cond}) AND ({fsql})"
        aliased = ", ".join(f"{o} AS k{i}" for i, o in enumerate(order))
        keys = self.q(f"SELECT {aliased} {base} AND t.project = ? AND t.task = ? LIMIT 1",
                      list(cargs) + fargs + [project, task])
        if not keys:
            return None
        vals = [keys[0][f"k{i}"] for i in range(len(order))]
        ph = ", ".join("?" for _ in vals)
        return self.one(f"SELECT COUNT(*) AS n {base} AND ({', '.join(order)}) < ({ph})",
                        list(cargs) + fargs + vals).get("n") or 0

    def max_rounds(self, wt, task):
        if not wt or not task:
            return None
        key = (wt, task)
        hit = self.rounds_cache.get(key)
        now = time.time()
        if hit and hit[0] > now:
            return hit[1]
        val = None
        try:
            with open(os.path.join(wt, ".jks", "tasks", task, "task.json")) as f:
                val = int(json.load(f).get("limits", {}).get("max_rounds") or 0) or None
        except (OSError, ValueError, TypeError, AttributeError):
            val = None
        self.rounds_cache[key] = (now + 30, val)
        return val

    def detail(self, project, task):
        if not self.ready:
            return None
        row = self.one(f"SELECT {ROW_COLS} FROM {self.frm} WHERE t.project = ? AND t.task = ? LIMIT 1", (project, task))
        if not row:
            return None
        row["max_rounds"] = self.max_rounds(row.get("worktree"), task)
        row["task_file"] = ticket_file(project, task, row.get("repo_dir"))
        row["cost_total"] = None
        if self.has("runs", "cost_usd"):
            row["cost_total"] = self.one("SELECT SUM(cost_usd) AS c FROM main.runs WHERE project = ? AND task = ?",
                                         (project, task)).get("c")
        row["events"] = []
        if self.has("events", "project") and self.has("events", "task"):
            sel = self.sel("events", ["id", "at", "type", "detail", "kind"])
            row["events"] = self.q(f"SELECT {sel} FROM main.events WHERE project = ? AND task = ? "
                                   "ORDER BY rowid DESC LIMIT 8", (project, task))
        return row

    def projects(self, filt, limit, offset, now):
        if not self.ready:
            return 0, []
        fsql, fargs = filt
        total = self.one(f"SELECT COUNT(DISTINCT t.project) AS n FROM {self.frm} WHERE {fsql}", fargs).get("n") or 0
        rows = self.q(
            f"SELECT t.project AS project, COUNT(*) AS total, SUM(t.status = 'needs_you') AS needs, "
            f"SUM(t.status = 'running') AS running, SUM(t.status = 'review') AS review, "
            f"SUM(t.status IN ('draft', 'queued')) AS backlog, SUM(t.status = 'done') AS done, "
            f"SUM(t.status = 'cancelled') AS cancelled FROM {self.frm} WHERE {fsql} "
            f"GROUP BY t.project ORDER BY t.project LIMIT ? OFFSET ?", fargs + [limit, offset])
        if rows and self.has("runs", "result"):
            names = [r["project"] for r in rows]
            ph = ", ".join("?" for _ in names)
            ended = "state = 'done'" if self.has("runs", "state") else "result IS NOT NULL"
            rnd = "round" if self.has("runs", "round") else "1"
            tcol = "COALESCE(ended_at, started_at)" if self.has("runs", "ended_at") else "started_at"
            cost = f"SUM(CASE WHEN {tcol} >= ? THEN cost_usd END)" if self.has("runs", "cost_usd") else "NULL"
            stats = {s["project"]: s for s in self.q(
                f"SELECT project, COUNT(DISTINCT CASE WHEN result = 'approved' AND {rnd} = 1 THEN task END) AS first, "
                f"COUNT(DISTINCT CASE WHEN {ended} THEN task END) AS ended, {cost} AS cost7 "
                f"FROM main.runs WHERE project IN ({ph}) GROUP BY project", [now - 7 * 86400] + names)}
            for r in rows:
                s = stats.get(r["project"], {})
                r["first"], r["ended"], r["cost7"] = s.get("first") or 0, s.get("ended") or 0, s.get("cost7")
        return total, rows

    def review(self, since, now, recent=50, lessons=30):
        out = {"tot": {}, "durs": [], "projects": [], "rework": {}, "failures": {}, "triage": {},
               "recent": [], "lessons": [], "daily": [],
               "cancelled": 0, "asked": 0, "has_tokens": False, "repeats": {"checks": [], "files": []}}
        if not self.ready or not self.has("runs", "result"):
            return out
        has = lambda c: self.has("runs", c)
        end = "COALESCE(ended_at, started_at)" if has("ended_at") else "started_at"
        dur = "(ended_at - started_at)" if has("ended_at") and has("started_at") else "NULL"
        rnd = "round" if has("round") else "1"
        cost = "cost_usd" if has("cost_usd") else "NULL"
        tin = "tokens_in" if has("tokens_in") else "NULL"
        tout = "tokens_out" if has("tokens_out") else "NULL"
        out["has_tokens"] = has("tokens_in")
        ended = "state <> 'active'" if has("state") else "result IS NOT NULL"
        failed = "state = 'done' AND result <> 'approved'" if has("state") else "result <> 'approved'"
        where, args = f"{ended} AND {end} >= ?", [since or 0]
        agg = (f"SUM(result = 'approved') AS done, SUM(result = 'approved' AND {rnd} = 1) AS first, "
               f"AVG(CASE WHEN result = 'approved' THEN {rnd} END) AS rounds, COUNT(*) AS runs, "
               f"SUM({failed}) AS failed, SUM({cost}) AS cost, SUM({dur}) AS secs, "
               f"SUM({tin}) AS tin, SUM({tout}) AS tout")
        out["tot"] = self.one(f"SELECT {agg} FROM main.runs WHERE {where}", args)
        out["durs"] = sorted(r["d"] for r in self.q(
            f"SELECT {dur} AS d FROM main.runs WHERE {where} AND result = 'approved' AND {dur} IS NOT NULL", args))
        out["projects"] = self.q(f"SELECT project, {agg} FROM main.runs WHERE {where} GROUP BY project "
                                 f"ORDER BY done DESC, project", args)
        if self.has("events", "type"):
            for r in self.q("SELECT type, COUNT(*) AS n FROM main.events WHERE at >= ? AND type IN "
                            "('checks-failed', 'changes-requested', 'harness-error', 'interrupted') GROUP BY type", args):
                out["rework"][r["type"]] = r["n"]
            for r in self.q("SELECT type, COUNT(*) AS n FROM main.events WHERE at >= ? AND type IN "
                            "('triage-attempted', 'triage-resolved', 'triage-escalated') GROUP BY type", args):
                out["triage"][r["type"]] = r["n"]
            rows = self.q("SELECT at, project, task, detail FROM main.events WHERE type = 'lesson' AND at >= ? "
                          "ORDER BY at DESC, id DESC LIMIT ?", args + [lessons])
            out["lessons"] = rows[:lessons]
            seen = {"checks": {}, "files": {}}
            for e in self.q("SELECT project, task, type, detail FROM main.events WHERE at >= ? AND type IN "
                            "('checks-failed', 'counted-findings')", args):
                kind, text = ("checks", (e["detail"] or "").partition(": ")[2]) if e["type"] == "checks-failed" \
                    else ("files", e["detail"] or "")
                for name in set(text.split()):
                    seen[kind].setdefault(name, set()).add((e["project"], e["task"]))
            out["repeats"] = {k: sorted(({"name": n, "tickets": len(t)} for n, t in v.items() if len(t) >= 2),
                                        key=lambda r: (-r["tickets"], r["name"])) for k, v in seen.items()}
        if self.has("escalations", "at"):
            out["asked"] = self.one("SELECT COUNT(*) AS n FROM main.escalations WHERE at >= ?", args).get("n") or 0
            if self.has("escalations", "kind"):
                for r in self.q("SELECT kind, COUNT(*) AS n FROM main.escalations WHERE at >= ? AND kind IS NOT NULL "
                                "AND kind <> '' GROUP BY kind ORDER BY n DESC, kind", args):
                    out["failures"][r["kind"]] = r["n"]
        if self.mode == "tasks" and self.has("tasks", "updated_at"):
            out["cancelled"] = self.one("SELECT COUNT(*) AS n FROM main.tasks WHERE status = 'cancelled' "
                                        "AND updated_at >= ?", args).get("n") or 0
        title = "(SELECT title FROM main.tasks t WHERE t.project = r.project AND t.task = r.task)" \
            if self.mode == "tasks" and self.has("tasks", "title") else "NULL"
        out["recent"] = self.q(
            f"SELECT project, task, {title} AS title, {rnd} AS round, {dur} AS secs, {cost} AS cost, {tin} AS tin, "
            f"{tout} AS tout, {end} AS at FROM main.runs r WHERE {where} AND result = 'approved' "
            f"ORDER BY {end} DESC LIMIT ?", args + [recent])
        today = datetime.fromtimestamp(now).date()
        start_ts = int(datetime.combine(today - timedelta(days=13), datetime.min.time()).timestamp())
        days = {r["d"]: r["n"] for r in self.q(
            f"SELECT date({end}, 'unixepoch', 'localtime') AS d, COUNT(*) AS n FROM main.runs "
            f"WHERE result = 'approved' AND {end} >= ? GROUP BY d", [start_ts])}
        out["daily"] = [days.get((today + timedelta(days=i)).isoformat(), 0) for i in range(-13, 1)]
        return out

    def repos(self):
        if not self.ready or self.mode != "tasks" or not self.has("tasks", "repo_dir"):
            return []
        order = "MAX(updated_at) DESC" if self.has("tasks", "updated_at") else "repo_dir"
        return [r["repo_dir"] for r in self.q(
            f"SELECT repo_dir FROM main.tasks WHERE repo_dir IS NOT NULL AND repo_dir <> '' "
            f"GROUP BY repo_dir ORDER BY {order} LIMIT 20")]
