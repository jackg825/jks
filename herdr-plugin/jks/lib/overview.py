import base64
import os
import select
import shlex
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from overview_data import (LINE_SPACE, REF, Store, ago, char_width, clean, clock, fit, money, parse_filter,
                           parse_options, sanitize, trunc, width, wrap)

TTY = sys.stdout.isatty()
COLOR = TTY and not os.environ.get("NO_COLOR")
SGR = {"b": "1", "d": "2", "rev": "7", "red": "31", "green": "32", "yellow": "33", "grey": "90"}
COLORS = {"red", "green", "yellow", "grey"}
ESC_KEYS = {b"[A": "up", b"OA": "up", b"[B": "down", b"OB": "down", b"[C": "right", b"OC": "right",
            b"[D": "left", b"OD": "left", b"[5~": "pgup", b"[6~": "pgdn", b"[H": "home", b"OH": "home",
            b"[1~": "home", b"[7~": "home", b"[F": "end", b"OF": "end", b"[4~": "end", b"[8~": "end",
            b"[Z": "btab", b"[3~": "del"}
ABBR = {"starting": "start", "prepare": "prep", "worker": "work", "checks": "chk", "review": "rev", "approved": "appr", "needs_human": "ask"}
STATUS_ZH = {"needs_you": "待你", "running": "執行中", "paused": "已暫停", "review": "待審", "done": "完成", "cancelled": "已取消",
             "draft": "草稿", "queued": "已排隊"}
VIEWS = {1: "總覽", 2: "待辦", 3: "歷史", 4: "專案", 5: "回顧"}
REWORK = [("checks-failed", "檢查未通過"), ("changes-requested", "審查要求修改"), ("harness-error", "執行工具錯誤"),
          ("interrupted", "中斷")]
SPARK = "▁▂▃▄▅▆▇█"
HIST_RESULT = [("all", "全部"), ("approved", "通過"), ("failed", "未通過"), ("cancelled", "已取消")]
HIST_WINDOW = [(86400, "24h"), (7 * 86400, "7d"), (30 * 86400, "30d"), (None, "全部")]
SIDE_FRAC = [1 / 3, 1 / 2, 1.0]
OVER_FRAC = [1 / 2, 2 / 3, 1.0]
STUCK = 30 * 60
FAILED = ("interrupted", "error", "failed", "rejected", "aborted", "needs_human")
CMD_TIMEOUT = 20

HELP = [
    ("移動", "↑↓ / j k 上下 · PgUp PgDn 換頁 · Home End"),
    ("檢視", "1 總覽 · 2 待辦 · 3 歷史 · 4 專案 · 5 回顧"),
    ("詳情", "Space 開關側欄 · + 寬度 1/3→1/2→全寬 · Enter 全螢幕 · Esc 返回"),
    ("回答", "w 在「待你」列直接回答；題目有 [1] 1) (a) 選項時可直接按該鍵"),
    ("調整", "n 下次執行備註 · r 重試（可附備註）· p 循環優先度 · x 標為已讀"),
    ("", "c 合併後結案（review → done）· Ctrl-X 連按兩次取消 · y 複製 project/task"),
    ("待辦", "Q 排入佇列（draft）· g 依專案分組"),
    ("歷史", "f 切換結果篩選 · t 切換期間 24h/7d/30d/全部"),
    ("回顧", "t 切換期間 · ↑↓ 捲動；完成數、首輪通過率、花費、時間、token、重工原因、心得"),
    ("新增", "N 快速建立工單（標題、專案庫、優先度）"),
    ("篩選", "/ 輸入條件：s:<status> p:<project> 加上任意文字；空白送出即清除"),
    ("指令", ": answer [文字] · note <文字> · retry [文字] · prio 1|2|3 · cancel · close"),
    ("", "  seen · queue · new [標題] · tick · copy · filter <條件> · help · quit"),
    ("其他", "? 本說明 · q 離開"),
]


def paint(text, *styles):
    styles = [s for s in styles if s and (COLOR or s not in COLORS)]
    if not TTY or not styles or not text:
        return text
    return "\x1b[" + ";".join(SGR[s] for s in styles) + "m" + text + "\x1b[0m"


def emit(segs, w, pad_style=()):
    out, used = [], 0
    for seg in segs:
        text, styles = (seg, ()) if isinstance(seg, str) else (seg[0], tuple(seg[1:]))
        text = sanitize(text).translate(LINE_SPACE)
        if not text:
            continue
        tw = width(text)
        if used + tw > w:
            text = trunc(text, w - used)
            tw = width(text)
            if text:
                out.append(paint(text, *styles))
                used += tw
            break
        out.append(paint(text, *styles))
        used += tw
    if used < w:
        out.append(paint(" " * (w - used), *pad_style))
    return "".join(out)


def tail_fit(text, w):
    text = clean(text)
    if width(text) <= w:
        return text
    out, used = [], 1
    for ch in reversed(text):
        if used + char_width(ch) > w:
            break
        out.append(ch)
        used += char_width(ch)
    return "…" + "".join(reversed(out))


def ref_of(row):
    return f"{row.get('project') or '?'}/{row.get('task') or '?'}"


def ref_fit(row, w):
    ref = ref_of(row)
    if width(ref) <= w:
        return fit(ref, w)
    tail = "/" + str(row.get("task") or "?")
    room = w - width(tail)
    if room < 2:
        return fit(tail[1:], w)
    return fit(trunc(str(row.get("project") or "?"), room) + tail, w)


def tokens(n):
    if not n:
        return "—"
    if n >= 1e6:
        return f"{n / 1e6:.1f}M"
    if n >= 1e3:
        return f"{n / 1e3:.0f}k"
    return str(int(n))


def pct(a, b):
    return f"{round(100 * (a or 0) / b)}%" if b else "—"


def round_text(row):
    n = row.get("round")
    if not n:
        return ""
    m = row.get("max_rounds")
    return f"r{n}/{m}" if m else f"r{n}"


def glyph(row, now):
    st = row.get("status")
    if st == "needs_you":
        return "?", "yellow"
    if st == "running":
        if row.get("run_state") == "interrupted" or (row.get("lease_until") and row["lease_until"] < now):
            return "!", "red"
        return "▶", "b"
    if st == "paused":
        return "⏸", "yellow"
    if st == "review":
        return "✓", "green"
    if st == "done":
        if row.get("result") in FAILED or row.get("run_state") == "interrupted":
            return "!", "red"
        return "✓", "green"
    return "·", "grey"


def stage_text(row):
    st = row.get("status")
    if st == "cancelled":
        return "cncl"
    stage = row.get("stage")
    if not stage and row.get("run_state") == "interrupted":
        stage = "intr"
    s = ABBR.get(stage, stage or "")
    return " ".join(x for x in (s, round_text(row)) if x)


def age_of(row, now):
    st = row.get("status")
    if st == "running":
        ts = row.get("stage_at") or row.get("run_started") or row.get("updated_at")
    elif st == "needs_you":
        ts = row.get("esc_at") or row.get("updated_at")
    elif st in ("draft", "queued"):
        ts = row.get("created_at") or row.get("updated_at")
    else:
        ts = row.get("updated_at")
    return (now - ts) if ts else None


def jks_cmd():
    p = os.environ.get("JKS_BIN") or os.path.normpath(os.path.join(HERE, "..", "bin", "jks"))
    return p, ([p] if os.access(p, os.X_OK) else ["bash", p])


def run_jks(args, cwd=None):
    path, argv = jks_cmd()
    if not os.path.exists(path):
        return False, f"找不到 jks 指令：{path}"
    try:
        p = subprocess.run(argv + [str(a) for a in args], cwd=cwd if cwd and os.path.isdir(cwd) else None,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=CMD_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, f"jks {args[0]} 逾時（{CMD_TIMEOUT} 秒）"
    except OSError as e:
        return False, f"無法執行 jks：{e}"
    lines = [x.strip() for x in ((p.stdout or "") if p.returncode == 0 else (p.stderr or p.stdout or "")).splitlines() if x.strip()]
    if p.returncode == 0:
        return True, lines[0] if lines else f"jks {args[0]} 完成"
    return False, lines[-1] if lines else f"jks {args[0]} 失敗（代碼 {p.returncode}）"


class Section:
    def __init__(self, key, title, cond, args, order, cap=None, grouped=False):
        self.key, self.title, self.cond, self.args, self.order = key, title, cond, args, order
        self.cap, self.grouped = cap, grouped
        self.total, self.rows, self.offset, self.budget = 0, [], 0, 0


class App:
    def __init__(self, store, repo=None):
        self.store = store
        self.view = 1
        self.filter = ""
        self.offsets = {}
        self.secs = []
        self.sel = None
        self.pos = (0, 0)
        self.proj_rows, self.proj_total, self.proj_off, self.proj_idx = [], 0, 0, 0
        self.drawer = False
        self.size_idx = 0
        self.full = False
        self.prev_drawer = False
        self.detail = None
        self.mode = None
        self.inp = None
        self.status, self.status_style, self.status_until = None, "", 0
        self.ctrlx = (0, None)
        self.grouped = False
        self.hres, self.hwin = 0, 1
        self.rev, self.rev_off, self.rwin = None, 0, 1
        self.counts = {"needs": 0, "running": 0, "today": 0, "cost": 0.0}
        self.qkey = None
        self.repo = os.path.abspath(repo) if repo else None
        self.last_repo = self.repo
        self.running = True
        self.redraw = None
        self.query_ms = 0.0

    def reload(self):
        self.store.reload()
        self.qkey = None

    def flash(self, text, style="", secs=5):
        self.status, self.status_style, self.status_until = text, style, time.time() + secs

    def sections(self, now):
        if self.view == 1:
            unseen = "(t.seen_at IS NULL OR t.seen_at < COALESCE(t.updated_at, 0))"
            return [
                Section("needs", "待你", "t.status = 'needs_you'", [], ["COALESCE(e.at, t.updated_at, 0)", REF]),
                Section("review", "待審", f"t.status = 'review' AND {unseen}", [], ["COALESCE(t.updated_at, 0)", REF]),
                Section("running", "執行中", "t.status = 'running'", [],
                        ["COALESCE(r.stage_at, r.started_at, t.updated_at, 0)", REF]),
                Section("recent", "剛完成",
                        f"((t.status IN ('done', 'cancelled') AND {unseen} AND COALESCE(t.updated_at, 0) >= ?) "
                        f"OR (t.status = 'review' AND NOT {unseen}))", [now - 86400],
                        ["-COALESCE(t.updated_at, 0)", REF], cap=3),
            ]
        if self.view == 2:
            order = ["COALESCE(t.priority, 2)", "CASE t.status WHEN 'queued' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END", "COALESCE(t.created_at, 0)", REF]
            if self.grouped:
                order = ["t.project"] + order
            return [Section("backlog", "待辦", "t.status IN ('draft', 'queued', 'paused')", [], order, grouped=self.grouped)]
        if self.view == 3:
            cond, args = "t.status IN ('done', 'cancelled')", []
            win = HIST_WINDOW[self.hwin][0]
            if win:
                cond += " AND COALESCE(t.updated_at, r.ended_at, 0) >= ?"
                args.append(now - win)
            res = HIST_RESULT[self.hres][0]
            if res == "approved":
                cond += " AND t.status = 'done' AND COALESCE(r.result, 'approved') = 'approved' AND COALESCE(r.state, '') <> 'interrupted'"
            elif res == "failed":
                cond += " AND t.status = 'done' AND (COALESCE(r.result, 'approved') <> 'approved' OR r.state = 'interrupted')"
            elif res == "cancelled":
                cond += " AND t.status = 'cancelled'"
            return [Section("history", "歷史", cond, args, ["-COALESCE(t.updated_at, r.ended_at, 0)", REF])]
        return []

    def layout(self, cols, rows):
        uw = max(10, cols - 1)
        bottom = self.bottom_height(uw)
        body_top = 2 if rows >= 8 else 1
        body_h = max(1, rows - body_top - bottom)
        lay = {"uw": uw, "rows": rows, "bottom": bottom, "top": body_top, "bh": body_h,
               "lw": uw, "lh": body_h, "dw": 0, "dh": 0, "dmode": None}
        if self.drawer and self.view not in (4, 5) and self.mode != "help":
            if self.full or self.size_idx == 2:
                lay.update(lh=0, lw=0, dw=uw, dh=body_h, dmode="full")
            elif cols >= 110:
                dw = int(uw * SIDE_FRAC[self.size_idx])
                lw = uw - dw - 1
                if lw < 56:
                    lw = 56
                    dw = uw - lw - 1
                lay.update(lw=lw, dw=dw, dh=body_h, dmode="side")
            else:
                dh = max(3, int(body_h * OVER_FRAC[self.size_idx]))
                lay.update(lh=max(0, body_h - dh), dw=uw, dh=dh, dmode="over")
        return lay

    def bottom_height(self, uw):
        if self.mode == "capture":
            return 3
        if self.mode == "confirm":
            return min(3, len(wrap(self.inp["text"], uw)))
        return 1

    def requery(self, lay):
        t0 = time.perf_counter()
        now = int(time.time())
        st = self.store
        filt = parse_filter(self.filter)
        self.counts = st.counts(now)
        if self.view == 5:
            win = HIST_WINDOW[self.rwin][0]
            self.rev = st.review(now - win if win else None, now)
            self.secs = []
            self.detail = None
            self.query_ms = (time.perf_counter() - t0) * 1000
            return
        if self.view == 4:
            ph = max(1, lay["lh"] - 2)
            self.proj_total, self.proj_rows = st.projects(filt, ph, self.proj_off, now)
            if self.proj_off and not self.proj_rows and self.proj_total:
                self.proj_off = max(0, self.proj_total - ph)
                self.proj_total, self.proj_rows = st.projects(filt, ph, self.proj_off, now)
            self.proj_idx = min(self.proj_idx, max(0, len(self.proj_rows) - 1))
            self.secs = []
            self.detail = None
            self.query_ms = (time.perf_counter() - t0) * 1000
            return
        secs = self.sections(now)
        for s in secs:
            s.offset = self.offsets.get((self.view, s.key), 0)
            s.total = st.section_count(s.cond, s.args, filt)
        self.allocate(secs, lay["lh"] if lay["lh"] > 0 else lay["bh"])
        for s in secs:
            self.fetch(s, filt)
        self.secs = secs
        self.reconcile(filt)
        for s in secs:
            self.offsets[(self.view, s.key)] = s.offset
        row = self.current()
        self.detail = st.detail(row["project"], row["task"]) if row and self.drawer else None
        self.query_ms = (time.perf_counter() - t0) * 1000

    def allocate(self, secs, lh):
        groups = [s for s in secs if s.total > 0]
        for s in secs:
            s.budget = 0
        if not groups or lh <= 1:
            return

        def need(s, n):
            return n + (1 if s.total > n else 0)

        while groups:
            overhead = 2 * len(groups) - 1
            used = overhead + sum(need(s, 1) for s in groups)
            if used <= lh or len(groups) == 1:
                break
            groups.pop()
        for s in groups:
            s.budget = 1
        if len(groups) == 1 and used > lh:
            return
        grown = True
        while grown:
            grown = False
            for s in groups:
                if s.budget >= min(s.total, s.cap or s.total):
                    continue
                delta = need(s, s.budget + 1) - need(s, s.budget)
                if used + delta > lh:
                    continue
                s.budget += 1
                used += delta
                grown = True

    def fetch(self, s, filt):
        s.offset = max(0, min(s.offset, s.total - s.budget))
        s.rows = self.store.section_rows(s.cond, s.args, s.order, filt, s.budget, s.offset)
        if s.grouped:
            allowed = s.budget + (1 if s.total > s.budget else 0)
            while s.rows and len(s.rows) + self.headers(s.rows) + (1 if s.total > len(s.rows) else 0) > allowed:
                s.rows.pop()

    def headers(self, rows):
        return len({r.get("project") for r in rows})

    def visible(self):
        return [(si, i) for si, s in enumerate(self.secs) for i in range(len(s.rows))]

    def reconcile(self, filt):
        if self.sel:
            for si, s in enumerate(self.secs):
                for i, r in enumerate(s.rows):
                    if (r.get("project"), r.get("task")) == self.sel:
                        self.pos = (si, i)
                        return
            for si, s in enumerate(self.secs):
                if not s.budget:
                    continue
                rk = self.store.rank(s.cond, s.args, s.order, filt, *self.sel)
                if rk is None:
                    continue
                if rk < s.offset:
                    s.offset = rk
                elif rk >= s.offset + len(s.rows):
                    s.offset = rk - max(1, len(s.rows) or s.budget) + 1
                else:
                    continue
                self.fetch(s, filt)
                for i, r in enumerate(s.rows):
                    if (r.get("project"), r.get("task")) == self.sel:
                        self.pos = (si, i)
                        return
        vis = self.visible()
        if not vis:
            self.sel = None
            return
        si, i = self.pos
        cand = [p for p in vis if p[0] == si]
        if cand:
            self.pos = cand[min(i, len(cand) - 1)]
        else:
            after = [p for p in vis if p[0] > si]
            self.pos = after[0] if after else vis[-1]
        r = self.secs[self.pos[0]].rows[self.pos[1]]
        self.sel = (r.get("project"), r.get("task"))

    def current(self):
        if self.view in (4, 5) or not self.secs:
            return None
        si, i = self.pos
        if si < len(self.secs) and i < len(self.secs[si].rows):
            return self.secs[si].rows[i]
        return None

    def current_section(self):
        if self.view in (4, 5) or not self.secs or self.pos[0] >= len(self.secs):
            return None
        return self.secs[self.pos[0]].key

    def invalidate(self):
        self.qkey = None

    def move(self, delta):
        if self.view == 5:
            self.rev_off = max(0, self.rev_off + delta)
            return
        if self.view == 4:
            n = self.proj_idx + delta
            if n < 0 and self.proj_off > 0:
                self.proj_off -= 1
            elif n >= len(self.proj_rows) and self.proj_off + len(self.proj_rows) < self.proj_total:
                self.proj_off += 1
            else:
                self.proj_idx = max(0, min(len(self.proj_rows) - 1, n))
            self.invalidate()
            return
        vis = self.visible()
        if not vis:
            return
        si, i = self.pos
        s = self.secs[si]
        if delta > 0:
            if i == len(s.rows) - 1 and s.offset + len(s.rows) < s.total:
                s.offset += 1
                self.offsets[(self.view, s.key)] = s.offset
                self.sel = None
                self.invalidate()
                return
            k = vis.index(self.pos)
            if k + 1 < len(vis):
                self.pos = vis[k + 1]
        else:
            if i == 0 and s.offset > 0:
                s.offset -= 1
                self.offsets[(self.view, s.key)] = s.offset
                self.sel = None
                self.invalidate()
                return
            k = vis.index(self.pos)
            if k > 0:
                self.pos = vis[k - 1]
        r = self.secs[self.pos[0]].rows[self.pos[1]]
        self.sel = (r.get("project"), r.get("task"))
        if self.drawer:
            self.invalidate()

    def page(self, delta):
        if self.view == 5:
            self.move(delta * 10)
            return
        if self.view == 4:
            self.move(delta * max(1, len(self.proj_rows)))
            return
        vis = self.visible()
        if not vis:
            return
        si, i = self.pos
        s = self.secs[si]
        n = max(1, len(s.rows))
        if delta > 0 and s.offset + n < s.total:
            s.offset = min(s.total - n, s.offset + n)
        elif delta < 0 and s.offset > 0:
            s.offset = max(0, s.offset - n)
        else:
            others = [p for p in vis if (p[0] > si if delta > 0 else p[0] < si)]
            if others:
                self.pos = others[0] if delta > 0 else [p for p in others if p[0] == others[-1][0]][0]
                r = self.secs[self.pos[0]].rows[self.pos[1]]
                self.sel = (r.get("project"), r.get("task"))
                self.invalidate()
            return
        self.offsets[(self.view, s.key)] = s.offset
        self.sel = None
        self.invalidate()

    def home_end(self, end):
        if self.view == 5:
            self.rev_off = 10 ** 6 if end else 0
            return
        if self.view == 4:
            self.proj_off = 0 if not end else max(0, self.proj_total - len(self.proj_rows))
            self.proj_idx = 0 if not end else 10 ** 6
            self.invalidate()
            return
        if not self.secs:
            return
        if end:
            filled = [s for s in self.secs if s.rows]
            if not filled:
                return
            last = filled[-1]
            last.offset = max(0, last.total - max(1, last.budget))
            self.offsets[(self.view, last.key)] = last.offset
            self.pos = (self.secs.index(last), 10 ** 6)
        else:
            for s in self.secs:
                s.offset = 0
                self.offsets[(self.view, s.key)] = 0
            self.pos = (0, 0)
        self.sel = None
        self.invalidate()

    def frame(self, cols, rows):
        lay = self.layout(cols, rows)
        key = (cols, rows, self.view, self.filter, lay["lh"], lay["lw"], self.drawer, self.grouped, self.hres, self.hwin, self.rwin)
        if self.qkey != key:
            self.requery(lay)
            self.qkey = key
        now = int(time.time())
        uw = lay["uw"]
        lines = [self.top_line(uw)]
        if lay["top"] == 2:
            lines.append(" " * uw)
        if self.mode == "help":
            body = self.help_lines(uw, lay["bh"])
        else:
            listing = self.list_lines(lay["lw"], lay["lh"], now) if lay["lh"] > 0 and lay["lw"] > 0 else []
            drawer = self.drawer_lines(lay["dw"], lay["dh"], now, lay["dmode"]) if lay["dmode"] else []
            if lay["dmode"] == "side":
                rule = paint("│", "d")
                body = []
                for k in range(lay["bh"]):
                    left = listing[k] if k < len(listing) else " " * lay["lw"]
                    right = drawer[k] if k < len(drawer) else " " * lay["dw"]
                    body.append(left + rule + right)
            else:
                body = listing[:lay["lh"]] + [" " * uw] * max(0, lay["lh"] - len(listing)) + drawer
        body = body[:lay["bh"]] + [" " * uw] * max(0, lay["bh"] - len(body))
        lines.extend(body)
        lines.extend(self.bottom_lines(uw, lay["bottom"]))
        return lines[:rows]

    def top_line(self, uw):
        c = self.counts
        segs = [(" ? ", "yellow" if c["needs"] else "d"), (f"{c['needs']} 待你", "yellow" if c["needs"] else "d"),
                (" · ", "d"), ("▶ ", "b"), (f"{c['running']} 執行中", "b" if c["running"] else "d"), (" · ", "d"),
                ("✓ ", "green"), (f"{c['today']} 今日", "green" if c["today"] else "d"), (f"   {money(c['cost'])}", "d")]
        if self.filter:
            segs += [("   篩選 ", "yellow"), (self.filter, "yellow", "b")]
        left_w = sum(width(s[0]) for s in segs)
        tabs = []
        for n, name in VIEWS.items():
            tabs.append((f" [{n}]{name}", "b") if n == self.view else (f"  {n} {name}", "d"))
        tw = sum(width(t[0]) for t in tabs)
        if left_w + tw + 2 > uw:
            tabs = [(f" [{n}]", "b") if n == self.view else (f" {n}", "d") for n in VIEWS]
            tw = sum(width(t[0]) for t in tabs)
        if left_w + tw + 2 > uw:
            return emit(segs, uw)
        return emit(segs + [(" " * (uw - left_w - tw), )] + tabs, uw)

    def empty_lines(self, lw):
        st = self.store
        if st.mode == "missing":
            return [("尚無資料庫", "yellow"), (st.path, "d"), ("第一個工作開始後會自動建立；按 N 可建立新工單。", "d")]
        if st.mode == "error":
            return [("資料庫讀取失敗", "red"), (st.error or "", "d")]
        if self.filter:
            return [("沒有符合篩選條件的工作", "d"), ("Esc 清除篩選", "d")]
        if self.view == 1:
            return [("目前沒有需要你處理的工作。", "d"), ("按 2 看待辦、N 建立新工單。", "d")]
        if self.view == 2:
            return [("沒有草稿或已排隊的工作。按 N 建立新工單。", "d")]
        if self.view == 3:
            return [("這段期間沒有已結束的工作。按 t 切換期間、f 切換結果。", "d")]
        return [("沒有專案資料", "d")]

    def list_lines(self, lw, lh, now):
        if self.view == 5:
            return self.review_lines(lw, lh)
        if self.view == 4:
            return self.project_lines(lw, lh)
        out = []
        groups = [s for s in self.secs if s.budget and s.rows]
        if not groups:
            return [emit([(" " + t[0],) + tuple(t[1:])], lw) for t in self.empty_lines(lw)][:lh]
        allrows = [r for s in groups for r in s.rows]
        ref_w = max(8, min(max(width(ref_of(r)) for r in allrows), 24, max(8, lw // 3)))
        stage_w = 16 if lw >= 90 else (12 if lw >= 70 else 9)
        age_w = 6
        title_w = lw - 3 - ref_w - 1 - 1 - stage_w - 1 - age_w
        if title_w < 8:
            stage_w = max(6, stage_w - (8 - title_w))
            title_w = lw - 3 - ref_w - 1 - 1 - stage_w - 1 - age_w
        if title_w < 6:
            ref_w = max(6, ref_w - (6 - title_w))
            title_w = max(1, lw - 3 - ref_w - 1 - 1 - stage_w - 1 - age_w)
        cols = (ref_w, title_w, stage_w, age_w)
        for gi, s in enumerate(groups):
            si = self.secs.index(s)
            if gi:
                out.append(" " * lw)
            out.append(self.section_header(s, lw))
            last_proj = None
            for i, r in enumerate(s.rows):
                if s.grouped and r.get("project") != last_proj:
                    last_proj = r.get("project")
                    out.append(emit([(" " + (last_proj or "?"), "b")], lw))
                out.append(self.row_line(r, (si, i) == self.pos, cols, now, s.key))
            if s.total > len(s.rows):
                more = s.total - len(s.rows)
                text = f"   … 另有 {more} 筆"
                if s.offset:
                    text += f"（目前第 {s.offset + 1}–{s.offset + len(s.rows)} 筆）"
                out.append(emit([(text, "d")], lw))
        return out[:lh]

    def section_header(self, s, lw):
        style = {"needs": "yellow", "review": "green"}.get(s.key, "")
        segs = [(" " + s.title, style, "b"), (f" {s.total}", "d")]
        if s.key == "history":
            segs.append((f"   結果 {HIST_RESULT[self.hres][1]} · 期間 {HIST_WINDOW[self.hwin][1]}   f/t 切換", "d"))
        if s.key == "backlog":
            segs.append(("   依專案分組 · g 切換" if self.grouped else "   依優先度 · g 依專案分組", "d"))
        return emit(segs, lw)

    def row_line(self, r, selected, cols, now, skey):
        ref_w, title_w, stage_w, age_w = cols
        g, gs = glyph(r, now)
        st = r.get("status")
        age = age_of(r, now)
        warn = st == "running" and age is not None and age > STUCK
        if st == "needs_you" and r.get("question"):
            c4 = clean(r["question"])
        elif skey == "backlog":
            c4 = f"P{r.get('priority') or 2} {STATUS_ZH.get(st, st or '')}"
        elif skey == "history":
            c4 = "已取消" if st == "cancelled" else (("通過 " if g == "✓" else "未通過 ") + round_text(r)).strip()
        else:
            c4 = stage_text(r)
        rv = ("rev",) if selected else ()
        dim = ("d",) if not selected else ()
        segs = [("›" if selected else " ",) + rv, (g, gs) + rv, (" ",) + rv,
                (ref_fit(r, ref_w),) + dim + rv, (" ",) + rv,
                (fit(r.get("title") or r.get("task") or "", title_w),) + rv, (" ",) + rv,
                (fit(c4, stage_w), "yellow" if warn else "", *(dim if not warn else ())) + rv, (" ",) + rv,
                (fit(ago(age) if age is not None else "—", age_w, ">"), "yellow" if warn else "", *(dim if not warn else ())) + rv]
        return emit(segs, ref_w + title_w + stage_w + age_w + 6, rv)

    def project_lines(self, lw, lh):
        if not self.proj_rows:
            return [emit([(" " + t[0],) + tuple(t[1:])], lw) for t in self.empty_lines(lw)][:lh]
        name_w = max(8, min(22, max(width(r["project"]) for r in self.proj_rows)))
        heads = [("待你", 5), ("執行中", 7), ("待審", 5), ("待辦", 5), ("完成", 5), ("取消", 5), ("首輪通過", 10), ("7日成本", 9)]
        segs = [(" " + fit("專案", name_w + 2), "d", "b")] + [(fit(h, w, ">"), "d", "b") for h, w in heads]
        out = [emit(segs, lw), emit([(f" 共 {self.proj_total} 個專案" + (f"（第 {self.proj_off + 1} 起）" if self.proj_off else "") + "   Enter 以此專案篩選總覽", "d")], lw)]
        for i, r in enumerate(self.proj_rows):
            sel = i == self.proj_idx
            rv = ("rev",) if sel else ()
            rate = f"{r['first'] * 100 // r['ended']}% {r['first']}/{r['ended']}" if r.get("ended") else "—"
            vals = [(r["needs"] or 0, "yellow" if r["needs"] else "d"), (r["running"] or 0, "b" if r["running"] else "d"),
                    (r["review"] or 0, "green" if r["review"] else "d"), (r["backlog"] or 0, "d"), (r["done"] or 0, "d"),
                    (r["cancelled"] or 0, "d"), (rate, "d"), (money(r.get("cost7")) if r.get("cost7") else "—", "d")]
            segs = [("›" if sel else " ",) + rv, (fit(r["project"], name_w + 1),) + rv]
            for (v, stl), (_, w) in zip(vals, heads):
                segs.append((fit(str(v), w, ">"), stl) + rv)
            out.append(emit(segs, lw, rv))
        return out[:lh]

    def review_lines(self, lw, lh):
        rv = self.rev or {}
        t = rv.get("tot") or {}
        done, first, runs = t.get("done") or 0, t.get("first") or 0, t.get("runs") or 0
        durs = rv.get("durs") or []
        label = HIST_WINDOW[self.rwin][1]
        L = []
        add = lambda *segs: L.append(list(segs))
        add((" 回顧", "b"), (f" · 期間 {label}", "d"), ("   t 切換期間 · ↑↓ 捲動", "d"))
        if not runs:
            add()
            add((" 這段期間沒有結束的執行。按 t 換一個期間。", "d"))
            return [emit(x, lw) for x in L][:lh]
        add()

        def flow(pairs):
            line, used = [], 0
            for name, value, style in pairs:
                w = 3 + width(name) + 1 + width(value)
                if line and used + w > lw:
                    L.append(line)
                    line, used = [], 0
                line += [((" " if not line else "   ") + name + " ", "d"), (value,) + tuple(style)]
                used += w
            if line:
                L.append(line)

        failed, asked = t.get("failed") or 0, rv.get("asked") or 0
        flow([("完成", str(done), ("green", "b")), ("首輪通過", f"{first}/{done} {pct(first, done)}", ("b",)),
              ("平均", f"{t.get('rounds') or 0:.1f} 輪", ("b",)), ("未通過", str(failed), ("red",) if failed else ("d",)),
              ("問過你", str(asked), ("yellow",) if asked else ("d",)), ("取消", str(rv.get("cancelled") or 0), ("d",))])
        flow([("花費", money(t.get("cost") or 0), ("b",)), ("每張", money((t.get("cost") or 0) / done) if done else "—", ()),
              ("執行時間", ago(t.get("secs")), ("b",)), ("中位數", ago(durs[len(durs) // 2]) if durs else "—", ()),
              ("最長", ago(durs[-1]) if durs else "—", ())])
        if rv.get("has_tokens") and (t.get("tin") or t.get("tout")):
            flow([("Token 輸入（含快取）", tokens(t.get("tin")), ("b",)), ("輸出", tokens(t.get("tout")), ("b",))])
        else:
            add((" Token ", "d"), ("尚未記錄（新的執行才會有）", "d"))
        daily = rv.get("daily") or []
        if daily:
            top = max(daily) or 1
            bars = "".join(SPARK[min(7, (7 * n + top - 1) // top)] if n else "·" for n in daily)
            add((" 近 14 天完成 ", "d"), (bars, "green"), (f"  今日 {daily[-1]} · 單日最多 {max(daily)}", "d"))
        projs = rv.get("projects") or []
        if projs:
            add()
            nw = max(8, min(22, max(width(p["project"]) for p in projs)))
            heads = [("完成", 5), ("首輪通過", 10), ("平均輪", 7), ("未通過", 7), ("花費", 9), ("時間", 8), ("輸出token", 10)]
            add((" " + fit("依專案", nw + 1), "d", "b"), *[(fit(h, w, ">"), "d", "b") for h, w in heads])
            for p in projs:
                d = p.get("done") or 0
                vals = [str(d), pct(p.get("first"), d), f"{p['rounds']:.1f}" if p.get("rounds") else "—",
                        str(p.get("failed") or 0), money(p.get("cost") or 0), ago(p.get("secs")), tokens(p.get("tout"))]
                add((" " + fit(p["project"], nw + 1),), *[(fit(v, w, ">"),) for v, (_, w) in zip(vals, heads)])
        rw = rv.get("rework") or {}
        if rw:
            add()
            add((" 重工與失敗原因", "d", "b"))
            add((" " + " · ".join(f"{name} {rw[k]}" for k, name in REWORK if rw.get(k)), "yellow"))
        rp = rv.get("repeats") or {}
        if rp.get("checks") or rp.get("files"):
            add()
            add((" 重複出現", "d", "b"), ("   兩張以上工單", "d"))
            for key, name in (("checks", "檢查"), ("files", "檔案")):
                for r in rp.get(key) or []:
                    add((f" {name} ", "d"), (trunc(r["name"], max(10, lw - 14)), "yellow"), (f"  {r['tickets']} 張", "d"))
        les = rv.get("lessons") or []
        add()
        add((" 心得", "d", "b"), (f" {len(les)}", "d"), ("   工作者完成時提出", "d"))
        if not les:
            add((" 這段期間沒有提出心得。", "d"))
        for e in les:
            ref = f"{e.get('project')}/{e.get('task')}"
            body = wrap(clean(e.get("detail") or ""), max(10, lw - 4))
            add((" · ", "d"), (body[0] if body else "",))
            for ln in body[1:3]:
                add(("   " + ln,))
            add((f"   {ref} · {clock(e.get('at'))}", "d"))
        rec = rv.get("recent") or []
        if rec:
            add()
            add((" 完成的工單", "d", "b"), (f" {done}", "d"), ("（最近 50 筆）" if done > len(rec) else "", "d"))
            rw_ = max(8, min(24, max(width(ref_of(r)) for r in rec), max(8, lw // 3)))
            fixed = 3 + rw_ + 1 + 5 + 8 + 8 + 8 + 7
            tw = max(4, lw - fixed)
            add(("   " + fit("工單", rw_ + 1) + fit("標題", tw), "d"), (fit("輪", 5, ">") + fit("時間", 8, ">") + fit("花費", 8, ">")
                + fit("輸出", 8, ">") + fit("完成", 7, ">"), "d"))
            for r in rec:
                add((" ✓ ", "green"), (ref_fit(r, rw_) + " ", "d"), (fit(r.get("title") or "", tw),),
                    (fit(f"r{r.get('round') or 1}", 5, ">"), "yellow" if (r.get("round") or 1) > 1 else "d"),
                    (fit(ago(r.get("secs")), 8, ">"),), (fit(money(r.get("cost")), 8, ">"),),
                    (fit(tokens(r.get("tout")), 8, ">"), "d"), (fit(clock(r.get("at")), 7, ">"), "d"))
        self.rev_off = max(0, min(self.rev_off, len(L) - lh))
        return [emit(x, lw) for x in L[self.rev_off:self.rev_off + lh]]

    def drawer_lines(self, dw, dh, now, dmode):
        if dw <= 0 or dh <= 0:
            return []
        pad = 1
        w = max(4, dw - pad - 1)
        d = self.detail
        out = []

        def add(segs, extra=()):
            out.append(emit([(" " * pad,) + extra] + [s + extra for s in segs], dw, extra))

        if not d:
            add([("沒有選取的工作", "d")])
            return out + [" " * dw] * (dh - len(out))
        g, gs = glyph(d, now)
        st = d.get("status")
        head = [(g + " ", gs, "b"), (ref_of(d), "b"), (f"  P{d.get('priority') or 2}", "d"),
                (f"  {STATUS_ZH.get(st, st or '')}", gs)]
        add(head, ("rev",) if dmode == "over" else ())
        for ln in wrap(d.get("title") or d.get("task") or "", w)[:3]:
            add([(ln, "b")])
        parts = []
        stg = stage_text(d)
        if stg:
            parts.append(stg)
        if d.get("stage_at") and st == "running":
            parts.append(f"此階段 {ago(now - d['stage_at'])}")
        hm = "·".join(x for x in (d.get("harness"), d.get("model")) if x)
        if hm:
            parts.append(hm)
        if d.get("cost_total") is not None:
            parts.append(f"累計 {money(d['cost_total'])}")
        if parts:
            for ln in wrap(" · ".join(parts), w)[:2]:
                add([(ln, "d")])
        if d.get("question"):
            out.append(" " * dw)
            when = f"#{d.get('esc_id')} · {ago(now - d['esc_at'])} 前" if d.get("esc_at") else f"#{d.get('esc_id')}"
            add([("待你回答 ", "yellow", "b"), (when, "d")])
            qlines = wrap(d["question"], w)
            room = max(2, dh - len(out) - 3)
            for ln in qlines[:room]:
                add([(ln,)])
            if len(qlines) > room:
                add([(f"… 另有 {len(qlines) - room} 行（Enter 全螢幕）", "d")])
            opts = parse_options(d["question"])
            hint = "w 回答" + ("；直接按 " + " ".join(k for k, _ in opts) + " 選擇選項" if opts else "")
            add([(hint, "d")])
        out.append(" " * dw)
        if d.get("worktree") or d.get("run_id"):
            add([("分支 ", "d"), (f"jks/{d.get('task')}",)])
        if d.get("worktree"):
            add([("工作樹 ", "d"), (tail_fit(d["worktree"], w - 7),)])
        if d.get("repo_dir"):
            add([("專案庫 ", "d"), (tail_fit(d["repo_dir"], w - 7),)])
        if d.get("task_file"):
            add([("工單檔 ", "d"), (tail_fit(d["task_file"], w - 7),)])
        if d.get("note"):
            nl = wrap(d["note"], w - 9)
            add([("下次備註 ", "d"), (nl[0],)])
            for ln in nl[1:2]:
                add([(" " * 9 + ln,)])
        evs = d.get("events") or []
        if evs and len(out) < dh - 2:
            out.append(" " * dw)
            add([("最近事件", "d", "b")])
            for e in evs:
                if len(out) >= dh:
                    break
                kind = e.get("type") or ""
                stl = "red" if kind in ("checks-failed", "interrupted", "error", "failed") else (
                    "yellow" if kind in ("escalated", "changes-requested") else ("green" if kind == "done" else "d"))
                add([(clock(e.get("at")) + " ", "d"), (fit(kind, 17) + " ", stl), (clean(e.get("detail")), "d")])
        out = out[:dh]
        return out + [" " * dw] * (dh - len(out))

    def help_lines(self, uw, bh):
        out = [emit([(" 按鍵說明", "b"), ("   任意鍵關閉", "d")], uw), " " * uw]
        for k, v in HELP:
            for j, ln in enumerate(wrap(v, max(10, uw - 9))):
                out.append(emit([(" " + fit(k if j == 0 else "", 6), "b"), ("  " + ln,)], uw))
        out.append(" " * uw)
        info = {"tasks": "資料來源：tasks 表", "runs": "資料來源：由 runs 推導（尚無 tasks 表）",
                "missing": "尚無資料庫", "error": "資料庫讀取失敗"}.get(self.store.mode, "")
        out.append(emit([(f" {info} · {self.store.path}", "d")], uw))
        out.append(emit([(f" 上次查詢 {self.store.ms + self.query_ms:.1f} ms · jks 指令：{jks_cmd()[0]}", "d")], uw))
        return out[:bh]

    def bottom_lines(self, uw, h):
        if self.mode == "capture":
            c = self.inp
            repo = c["repos"][c["ri"]] if c["repos"] else "（無，請以 --repo 指定）"
            return [
                emit([(" 新工單 ", "yellow", "b"), ("標題：", "d"), (c["buf"] or "",), ("▏",)], uw),
                emit([(" 專案庫 ", "d"), (tail_fit(repo, max(10, uw - 40)),),
                      (f"  Tab 切換 {c['ri'] + 1}/{len(c['repos'])}" if len(c["repos"]) > 1 else "", "d"),
                      ("   優先 ", "d"), (f"P{c['prio']}", "b"), ("  ↑↓ 調整", "d")], uw),
                emit([(" Enter 建立草稿 · Esc 取消", "d")], uw),
            ]
        if self.mode == "confirm":
            lines = wrap(self.inp["text"], uw - 1)
            if len(lines) > h:
                lines = lines[:h - 1] + [trunc(" ".join(lines[h - 1:]), uw - 1)]
            return [emit([(" " + ln, "yellow")], uw) for ln in lines]
        if self.mode == "input":
            p = self.inp
            segs = [(" " + p["prompt"], "yellow", "b"), (" ",)]
            buf = p["buf"]
            room = uw - width(p["prompt"]) - 4
            if width(buf) > room:
                buf = tail_fit(buf, room)
            segs += [(buf,), ("▏",)]
            if p.get("hint") and not p["buf"]:
                segs.append(("  " + p["hint"], "d"))
            return [emit(segs, uw)]
        if self.status and time.time() < self.status_until:
            return [emit([(" " + self.status, self.status_style)], uw)]
        return [emit([(" " + self.hint(), "d")], uw)]

    def hint(self):
        if self.view == 5:
            return "t 期間 · ↑↓ PgUp PgDn 捲動 · 3 歷史可逐筆展開 · 1-4 其他檢視 · ? 說明 · q 離開"
        if self.view == 4:
            return "↑↓ 移動 · Enter 篩選此專案 · / 篩選 · 1-3 其他檢視 · ? 說明 · q 離開"
        r = self.current()
        if not r:
            return "N 新工單 · / 篩選 · : 指令 · 1-4 檢視 · ? 說明 · q 離開"
        st = r.get("status")
        common = "Space 詳情 · y 複製 · ? 說明"
        if st == "needs_you":
            return "w 回答 · n 備註 · r 重試 · " + common
        if st == "review":
            return "c 結案 · x 已讀 · r 重試 · " + common
        if st == "running":
            return "n 備註 · p 優先 · Ctrl-X×2 取消 · " + common
        if st in ("draft", "queued"):
            return ("Q 排入佇列 · " if st == "draft" else "") + "p 優先 · n 備註 · Ctrl-X×2 取消 · " + common
        return "x 已讀 · r 重試 · " + common

    def ask(self, kind, prompt, ctx=None, buf="", hint=""):
        self.mode = "input"
        self.inp = {"kind": kind, "prompt": prompt, "buf": buf, "ctx": ctx, "hint": hint}

    def confirm(self, args, cwd, label, after=None):
        shown = "jks " + " ".join(shlex.quote(str(a)) for a in args)
        self.mode = "confirm"
        self.inp = {"text": f"{label}：{shown}   Enter 確認 · Esc 取消", "args": args, "cwd": cwd, "after": after}

    def execute(self, args, cwd, after=None):
        self.flash(f"執行中：jks {args[0]} …", "d", 30)
        if self.redraw:
            self.redraw()
        ok, msg = run_jks(args, cwd)
        text = ("✓ " if ok else "✗ ") + msg
        if ok and after:
            text += " · " + after
        self.flash(text, "green" if ok else "red", 12 if after else 6)
        self.reload()

    def cwd_of(self, r):
        for p in ((r or {}).get("repo_dir"), self.repo):
            if p and os.path.isdir(p):
                return p
        return None

    def need_row(self):
        r = self.current()
        if not r:
            self.flash("沒有選取的工作", "yellow")
        return r

    def act(self, verb, arg=None, typed=False):
        if verb == "new":
            self.open_capture(arg or "")
            return
        if verb == "tick":
            self.execute(["tick"], self.repo)
            return
        r = self.need_row()
        if not r:
            return
        ref, st, cwd = ref_of(r), r.get("status"), self.cwd_of(r)
        if verb == "answer":
            if not r.get("esc_id"):
                self.flash(f"{ref} 沒有待回答的問題", "yellow")
                return
            opts = parse_options(r.get("question"))
            if arg:
                text = dict(opts).get(arg.strip().lower(), arg) if len(arg.strip()) == 1 else arg
                self.confirm(["answer", r["esc_id"], "--text", text], cwd, f"回答 {ref}")
                return
            hint = ("按 " + " ".join(k for k, _ in opts) + " 直接選擇，或輸入文字") if opts else "輸入回答後按 Enter"
            self.ask("answer", f"回答 #{r['esc_id']}：", r, hint=hint)
        elif verb == "note":
            if arg:
                self.execute(["note", ref, arg], cwd)
            else:
                self.ask("note", f"{ref} 下次執行備註：", r, buf=r.get("note") or "")
        elif verb == "retry":
            if st in ("running", "draft", "queued"):
                self.flash(f"{ref} 狀態為 {st}，不能重試", "yellow")
                return
            if typed:
                self.confirm(["retry", ref] + ([arg] if arg else []), cwd, f"重試 {ref}")
            else:
                self.ask("retry", f"重試 {ref}，附註（可留空）：", r)
        elif verb == "prio":
            if arg is None:
                arg = (int(r.get("priority") or 2) % 3) + 1
            if str(arg) not in ("1", "2", "3"):
                self.flash("優先度只能是 1、2、3", "yellow")
                return
            self.execute(["prio", ref, str(arg)], cwd)
        elif verb == "seen":
            if st not in ("review", "done", "cancelled"):
                self.flash("只有待審或已完成的工作可以標為已讀", "yellow")
                return
            self.execute(["task", "seen", ref], cwd)
        elif verb == "close":
            if st != "review":
                self.flash(f"{ref} 不是待審狀態，無法結案", "yellow")
                return
            self.confirm(["close", ref], cwd, f"結案 {ref}（review → done）")
        elif verb == "queue":
            if st != "draft":
                self.flash(f"{ref} 不是草稿（{st}）", "yellow")
                return
            self.confirm(["queue", ref], cwd, f"排入佇列 {ref}")
        elif verb == "cancel":
            if st in ("done", "cancelled"):
                self.flash(f"{ref} 已結束，無法取消", "yellow")
                return
            if typed:
                self.confirm(["cancel", ref], cwd, f"取消 {ref}")
                return
            t, k = self.ctrlx
            if k == ref and time.time() - t <= 2:
                self.ctrlx = (0, None)
                self.execute(["cancel", ref], cwd)
            else:
                self.ctrlx = (time.time(), ref)
                self.flash(f"2 秒內再按一次 Ctrl-X 取消 {ref}", "yellow", 2)
        elif verb == "copy":
            data = base64.b64encode(ref.encode()).decode()
            if TTY:
                sys.stdout.write(f"\x1b]52;c;{data}\x07")
                sys.stdout.flush()
            self.flash(f"已複製到剪貼簿：{ref}", "green")

    def open_capture(self, title=""):
        repos = []
        for p in [self.last_repo, self.repo] + self.store.repos():
            if p and p not in repos:
                repos.append(p)
        if not repos:
            repos = [os.getcwd()]
        self.mode = "capture"
        self.inp = {"buf": title, "repos": repos, "ri": 0, "prio": 2}

    def run_command(self, line):
        parts = line.strip().split(None, 1)
        if not parts:
            return
        verb, arg = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else None)
        alias = {"a": "answer", "n": "note", "r": "retry", "p": "prio", "priority": "prio", "x": "seen", "c": "close",
                 "yank": "copy", "y": "copy", "f": "filter", "h": "help", "q": "quit", "exit": "quit"}
        verb = alias.get(verb, verb)
        if verb == "quit":
            self.running = False
        elif verb == "help":
            self.mode = "help"
        elif verb == "filter":
            self.filter = arg or ""
            self.invalidate()
        elif verb == "view" and arg in ("1", "2", "3", "4"):
            self.set_view(int(arg))
        elif verb in ("1", "2", "3", "4"):
            self.set_view(int(verb))
        elif verb in ("answer", "note", "retry", "prio", "seen", "close", "queue", "cancel", "copy", "new", "tick"):
            self.act(verb, arg, typed=True)
        else:
            self.flash(f"未知指令：{verb}（按 ? 看說明）", "yellow")

    def set_view(self, n):
        if n != self.view:
            self.view = n
            self.sel = None
            self.pos = (0, 0)
            self.full = False
            self.invalidate()

    def handle(self, k):
        if self.mode == "help":
            self.mode = None
            self.invalidate()
            return
        if self.mode == "confirm":
            if k == "enter":
                c = self.inp
                self.mode, self.inp = None, None
                self.execute(c["args"], c["cwd"], c.get("after"))
            elif k in ("esc", "q", "n"):
                self.mode, self.inp = None, None
                self.flash("已取消，未送出", "d", 3)
            self.invalidate()
            return
        if self.mode == "capture":
            self.handle_capture(k)
            return
        if self.mode == "input":
            self.handle_input(k)
            return
        self.handle_normal(k)

    def edit(self, buf, k):
        if k == "back":
            return buf[:-1]
        if k == "\x15":
            return ""
        if k == "\x17":
            return buf.rstrip().rsplit(" ", 1)[0] + " " if " " in buf.rstrip() else ""
        if len(k) == 1 and (k >= " " and k != "\x7f"):
            return buf + k
        return buf

    def handle_capture(self, k):
        c = self.inp
        if k == "esc":
            self.mode, self.inp = None, None
            self.flash("已取消新工單", "d", 3)
        elif k in ("tab", "btab"):
            if c["repos"]:
                c["ri"] = (c["ri"] + (1 if k == "tab" else -1)) % len(c["repos"])
        elif k in ("up", "down"):
            c["prio"] = (c["prio"] - 1 + (-1 if k == "up" else 1)) % 3 + 1
        elif k == "enter":
            title = c["buf"].strip()
            if not title:
                self.flash("標題必填", "yellow", 3)
                return
            repo = c["repos"][c["ri"]] if c["repos"] else None
            if not repo:
                self.flash("沒有可用的專案庫", "yellow", 3)
                return
            self.mode, self.inp = None, None
            self.last_repo = repo
            self.execute(["new", title, "--repo", repo, "--priority", str(c["prio"])], repo,
                         after="排入佇列前需補齊驗收條件與範圍（交給協調者或編輯 task.json）")
        else:
            c["buf"] = self.edit(c["buf"], k)
        self.invalidate()

    def handle_input(self, k):
        p = self.inp
        if k == "esc":
            self.mode, self.inp = None, None
            self.invalidate()
            return
        if p["kind"] == "answer" and not p["buf"] and len(k) == 1:
            opts = dict(parse_options(p["ctx"].get("question")))
            if k.lower() in opts:
                r = p["ctx"]
                self.mode = None
                self.confirm(["answer", r["esc_id"], "--text", opts[k.lower()]], self.cwd_of(r), f"回答 {ref_of(r)}（選項 {k.lower()}）")
                return
        if k != "enter":
            p["buf"] = self.edit(p["buf"], k)
            return
        buf, kind, r = p["buf"].strip(), p["kind"], p["ctx"]
        self.mode, self.inp = None, None
        self.invalidate()
        if kind == "filter":
            self.filter = buf
            self.sel = None
            self.pos = (0, 0)
        elif kind == "cmd":
            self.run_command(buf)
        elif kind == "answer":
            if not buf:
                self.flash("沒有輸入內容，未送出", "yellow", 3)
                return
            self.confirm(["answer", r["esc_id"], "--text", buf], self.cwd_of(r), f"回答 {ref_of(r)}")
        elif kind == "note":
            if not buf:
                self.flash("備註是空的，未送出", "yellow", 3)
                return
            self.execute(["note", ref_of(r), buf, "--replace"], self.cwd_of(r))
        elif kind == "retry":
            self.confirm(["retry", ref_of(r)] + ([buf] if buf else []), self.cwd_of(r), f"重試 {ref_of(r)}")

    def handle_normal(self, k):
        if k == "q":
            self.running = False
        elif k in ("down", "j"):
            self.move(1)
        elif k in ("up", "k"):
            self.move(-1)
        elif k == "pgdn":
            self.page(1)
        elif k == "pgup":
            self.page(-1)
        elif k in ("home", "end"):
            self.home_end(k == "end")
        elif k in ("1", "2", "3", "4", "5"):
            self.set_view(int(k))
        elif k == "?":
            self.mode = "help"
        elif k == "/":
            self.ask("filter", "篩選：", buf=self.filter, hint="s:<status> p:<project> 文字；清空後 Enter 取消篩選")
        elif k == ":":
            self.ask("cmd", ":", hint="answer note retry prio cancel close seen queue new tick copy")
        elif k == " ":
            if self.view in (4, 5):
                return
            self.drawer = not self.drawer
            self.full = False
            self.invalidate()
        elif k == "+":
            if self.view not in (4, 5):
                self.drawer = True
                self.full = False
                self.size_idx = (self.size_idx + 1) % 3
                self.invalidate()
        elif k == "enter":
            if self.view == 4:
                if self.proj_rows:
                    self.filter = f"p:{self.proj_rows[self.proj_idx]['project']}"
                    self.set_view(1)
            elif self.current():
                self.prev_drawer = self.drawer
                self.drawer = True
                self.full = True
                self.invalidate()
        elif k == "esc":
            if self.full:
                self.full = False
                self.drawer = self.prev_drawer
                if self.size_idx == 2:
                    self.size_idx = 0
            elif self.drawer:
                self.drawer = False
                if self.size_idx == 2:
                    self.size_idx = 0
            elif self.filter:
                self.filter = ""
                self.flash("已清除篩選", "d", 2)
            self.invalidate()
        elif k == "g" and self.view == 2:
            self.grouped = not self.grouped
            self.invalidate()
        elif k == "f" and self.view == 3:
            self.hres = (self.hres + 1) % len(HIST_RESULT)
            self.invalidate()
        elif k == "t" and self.view == 5:
            self.rwin = (self.rwin + 1) % len(HIST_WINDOW)
            self.rev_off = 0
            self.invalidate()
        elif k == "t" and self.view == 3:
            self.hwin = (self.hwin + 1) % len(HIST_WINDOW)
            self.invalidate()
        elif k == "N":
            self.open_capture()
        elif k == "w":
            self.act("answer")
        elif k == "n":
            self.act("note")
        elif k == "r":
            self.act("retry")
        elif k == "p":
            self.act("prio")
        elif k == "x":
            self.act("seen")
        elif k == "c":
            self.act("close")
        elif k == "Q":
            self.act("queue")
        elif k == "\x18":
            self.act("cancel")
        elif k == "y":
            self.act("copy")


def term_size():
    try:
        s = os.get_terminal_size(sys.stdout.fileno())
        return max(20, s.columns), max(5, s.lines)
    except OSError:
        return 80, 24


def read_key(fd, timeout):
    try:
        ready, _, _ = select.select([fd], [], [], timeout)
    except InterruptedError:
        return None
    if fd not in ready:
        return None
    b = os.read(fd, 1)
    if not b:
        return "eof"
    if b == b"\x1b":
        seq = b""
        while select.select([fd], [], [], 0.03)[0]:
            seq += os.read(fd, 1)
            if len(seq) >= 2 and (seq[-1:].isalpha() or seq[-1:] == b"~") or len(seq) > 6:
                break
        if not seq:
            return "esc"
        return ESC_KEYS.get(seq)
    if b in (b"\r", b"\n"):
        return "enter"
    if b in (b"\x7f", b"\x08"):
        return "back"
    if b == b"\t":
        return "tab"
    if b[0] >= 0xC0:
        more = 1 if b[0] < 0xE0 else (2 if b[0] < 0xF0 else 3)
        while more and select.select([fd], [], [], 0.03)[0]:
            b += os.read(fd, 1)
            more -= 1
        return b.decode("utf-8", "replace")
    return b.decode("latin-1")


class Screen:
    def __init__(self):
        self.fd = sys.stdin.fileno()
        self.saved = None
        self.resized = False
        self.last = []
        self.size = None

    def __enter__(self):
        import termios
        import tty
        try:
            self.saved = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        except termios.error:
            self.saved = None
        signal.signal(signal.SIGWINCH, self._winch)
        signal.signal(signal.SIGTERM, self._term)
        signal.signal(signal.SIGHUP, self._term)
        signal.signal(signal.SIGINT, self._term)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[2J")
        sys.stdout.flush()
        return self

    def __exit__(self, *exc):
        import termios
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            sys.stdout.write("\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
        except OSError:
            pass
        if self.saved is not None:
            try:
                termios.tcsetattr(self.fd, termios.TCSAFLUSH, self.saved)
            except termios.error:
                pass
        return exc[0] in (KeyboardInterrupt, SystemExit)

    def _winch(self, *_):
        self.resized = True

    def _term(self, *_):
        raise SystemExit(0)

    def draw(self, lines):
        size = term_size()
        if size != self.size:
            self.size = size
            self.last = []
            sys.stdout.write("\x1b[2J")
        out = []
        for i, line in enumerate(lines):
            if i < len(self.last) and self.last[i] == line:
                continue
            out.append(f"\x1b[{i + 1};1H\x1b[0m{line}\x1b[0m\x1b[K")
        if len(lines) < len(self.last):
            out.append(f"\x1b[{len(lines) + 1};1H\x1b[J")
        self.last = list(lines)
        if out:
            sys.stdout.write("".join(out))
            sys.stdout.flush()

    def key(self, timeout):
        return read_key(self.fd, timeout)


def main(argv):
    repo = None
    if "--repo" in argv:
        i = argv.index("--repo")
        repo = argv[i + 1] if i + 1 < len(argv) else None
    if any(a in ("-h", "--help") for a in argv):
        print("usage: overview.py [--repo DIR]   (JKS_HOME 指定資料目錄，JKS_BIN 指定 jks 指令)")
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("overview.py 需要在終端機中執行", file=sys.stderr)
        return 2
    app = App(Store(), repo)
    with Screen() as scr:
        app.redraw = lambda: scr.draw(app.frame(*term_size()))
        app.reload()
        last = time.time()
        dirty = True
        while app.running:
            now = time.time()
            if now - last >= 2:
                app.reload()
                last = now
                dirty = True
            if app.status and now >= app.status_until:
                app.status = None
                dirty = True
            if scr.resized:
                scr.resized = False
                app.invalidate()
                dirty = True
            if dirty:
                scr.draw(app.frame(*term_size()))
                dirty = False
            k = scr.key(0.1)
            n = 0
            while k and n < 64:
                if k == "eof":
                    app.running = False
                    break
                app.handle(k)
                dirty = True
                n += 1
                if not app.running:
                    break
                k = scr.key(0)
    app.store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
