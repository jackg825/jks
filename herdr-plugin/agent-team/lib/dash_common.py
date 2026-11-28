import json
import os
import re
import select
import sqlite3
import sys
import time
import unicodedata
from datetime import datetime

COLOR = not os.environ.get("NO_COLOR") and sys.stdout.isatty()
CODES = {"b": "1", "d": "2", "u": "4", "rev": "7", "red": "31", "green": "32", "yellow": "33", "accent": "36"}
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
STAGES = ["prepare", "worker", "checks", "review"]
ELLIPSIS = "…"
ESC_KEYS = {b"[A": "up", b"OA": "up", b"[B": "down", b"OB": "down", b"[C": "right", b"OC": "right",
            b"[D": "left", b"OD": "left", b"[5~": "pgup", b"[6~": "pgdn", b"[H": "home", b"OH": "home",
            b"[1~": "home", b"[7~": "home", b"[F": "end", b"OF": "end", b"[4~": "end", b"[8~": "end"}


def char_width(ch):
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if ord(ch) < 32 or ord(ch) == 127:
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def width(text):
    return sum(char_width(c) for c in ANSI_RE.sub("", text))


def clean(text):
    return " ".join(str(text if text is not None else "").split())


def trunc(text, w):
    text = re.sub(r"[\r\n\t]", " ", str(text if text is not None else ""))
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
    tokens = []
    for word in re.findall(r"\S+\s*", clean(text)):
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
    lines, cur = [], ""
    for tok in tokens:
        if width(cur + tok.rstrip()) <= w:
            cur += tok
            continue
        if cur.strip():
            lines.append(cur.rstrip())
        cur = ""
        while width(tok.rstrip()) > w:
            part = trunc(tok, w + 1)[:-1] if w > 0 else tok
            part = part or tok[0]
            lines.append(part)
            tok = tok[len(part):]
        cur = tok
    if cur.strip():
        lines.append(cur.rstrip())
    return lines or [""]


def paint(text, *styles):
    styles = [s for s in styles if s]
    if not COLOR or not styles or not text:
        return text
    return "\x1b[" + ";".join(CODES[s] for s in styles) + "m" + text + "\x1b[0m"


def render(segs, w):
    out, used = [], 0
    for seg in segs:
        text, styles = (seg, ()) if isinstance(seg, str) else (seg[0], seg[1:])
        tw = width(text)
        if used + tw > w:
            text = trunc(text, w - used) if w - used > 0 else ""
            if text:
                out.append(paint(text, *styles))
                used += width(text)
            break
        out.append(paint(text, *styles))
        used += tw
    return "".join(out)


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
    return datetime.fromtimestamp(ts).strftime("%H:%M") if ts else "—"


def result_style(result, state=None):
    r = (result or state or "").lower()
    if r == "approved":
        return "green"
    if r in ("needs_human", "waiting", "blocked", "escalated"):
        return "yellow"
    if r in ("interrupted", "error", "failed", "rejected", "aborted"):
        return "red"
    return ""


def event_style(kind):
    k = (kind or "").lower()
    if k in ("done", "finished-approved"):
        return "green"
    if k in ("checks-failed", "interrupted", "error", "failed"):
        return "red"
    if k in ("escalated", "changes-requested", "needs_human"):
        return "yellow"
    return "d"


def db_path():
    home = os.environ.get("TEAM_HOME") or os.path.expanduser("~/.local/share/agent-team")
    return os.path.join(home, "state.db")


def rows(db, sql, args=()):
    if db is None:
        return []
    try:
        return [dict(r) for r in db.execute(sql, args)]
    except sqlite3.Error:
        return []


def max_rounds(run):
    wt, task = run.get("worktree"), run.get("task")
    if not wt or not task:
        return None
    try:
        with open(os.path.join(wt, ".team", "tasks", task, "task.json")) as f:
            return int(json.load(f).get("limits", {}).get("max_rounds") or 0) or None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def open_ro(path):
    if not os.path.exists(path):
        return None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)
        db.row_factory = sqlite3.Row
        return db
    except sqlite3.Error:
        return None


def load(now=None):
    now = int(now or time.time())
    path = db_path()
    db = open_ro(path)
    midnight = int(datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    runs = rows(db, "SELECT * FROM runs WHERE state='active' OR COALESCE(ended_at, started_at) >= ? ORDER BY id",
                (now - 7 * 86400,))
    events = rows(db, "SELECT * FROM events ORDER BY at DESC, id DESC LIMIT 200")
    escalations = rows(db, "SELECT * FROM escalations ORDER BY at ASC, id ASC")
    if db is not None:
        db.close()
    for r in runs:
        r.setdefault("stage", None)
        r.setdefault("stage_at", None)
    running = [r for r in runs if r.get("state") == "active"]
    for r in running:
        r["max_rounds"] = max_rounds(r)
        r["stale"] = bool(r.get("lease_until") and r["lease_until"] < now)
    ended = [r for r in runs if r.get("state") != "active"]
    finished = sorted([r for r in ended if (r.get("ended_at") or 0) >= now - 86400],
                      key=lambda r: -(r.get("ended_at") or 0))
    waiting = [e for e in escalations if not e.get("answer") and not e.get("answered_at")]
    today = [r for r in ended if (r.get("ended_at") or 0) >= midnight]
    projects = {}
    for r in ended:
        p = projects.setdefault(r.get("project") or "?", {"tasks": set(), "first": set(), "cost": 0.0})
        p["tasks"].add(r.get("task"))
        if r.get("result") == "approved" and (r.get("round") or 1) == 1:
            p["first"].add(r.get("task"))
        p["cost"] += r.get("cost_usd") or 0
    for r in running:
        projects.setdefault(r.get("project") or "?", {"tasks": set(), "first": set(), "cost": 0.0})
    return {
        "now": now,
        "path": path,
        "exists": db is not None,
        "running": running,
        "finished": finished,
        "waiting": waiting,
        "events": events,
        "done_today": sum(1 for r in today if r.get("result") == "approved"),
        "cost_today": sum(r.get("cost_usd") or 0 for r in today),
        "projects": projects,
        "capacity": int(os.environ.get("TEAM_MAX_ACTIVE") or 3),
    }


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
    if b == b"\x03":
        return "q"
    if b == b"\x15":
        return "half_up"
    if b == b"\x04":
        return "half_down"
    if b[0] >= 0xC0:
        more = 1 if b[0] < 0xE0 else (2 if b[0] < 0xF0 else 3)
        while more and select.select([fd], [], [], 0.03)[0]:
            b += os.read(fd, 1)
            more -= 1
        return b.decode("utf-8", "replace")
    return b.decode("latin-1")


def run_tag(r):
    return f"{r.get('project') or '?'}/{r.get('task') or '?'}"


def round_text(r):
    n = r.get("round") or 1
    m = r.get("max_rounds")
    return f"r{n}/{m}" if m else f"r{n}"


def harness_text(r):
    return " · ".join(x for x in (r.get("harness"), r.get("model")) if x)


class Screen:
    def __init__(self):
        self.fd = sys.stdin.fileno()
        self.saved = None
        self.resized = False

    def __enter__(self):
        import signal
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
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l")
        sys.stdout.flush()
        return self

    def __exit__(self, *exc):
        import termios
        sys.stdout.write("\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        if self.saved is not None:
            termios.tcsetattr(self.fd, termios.TCSAFLUSH, self.saved)
        return isinstance(exc[1], KeyboardInterrupt)

    def _winch(self, *_):
        self.resized = True

    def _term(self, *_):
        raise SystemExit(0)

    def draw(self, lines):
        cols, height = term_size()
        out = ["\x1b[H"]
        for i, line in enumerate(lines[:height]):
            out.append(line + "\x1b[0m\x1b[K")
            if i < min(len(lines), height) - 1:
                out.append("\r\n")
        out.append("\x1b[J")
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def key(self, timeout):
        return read_key(self.fd, timeout)
