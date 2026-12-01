#!/usr/bin/env python3
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

from jks_paths import ticket_file

HOME = os.environ.get("JKS_HOME") or os.path.expanduser("~/.local/share/jks")
DB = os.path.join(HOME, "state.db")
MAX_ACTIVE = int(os.environ.get("JKS_MAX_ACTIVE", "3"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project TEXT NOT NULL, task TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL,
  round INTEGER NOT NULL DEFAULT 1, state TEXT NOT NULL DEFAULT 'active',
  pane TEXT, worktree TEXT, harness TEXT, model TEXT,
  started_at INTEGER NOT NULL, lease_until INTEGER NOT NULL, ended_at INTEGER,
  result TEXT, cost_usd REAL, stage TEXT, stage_at INTEGER
);
CREATE INDEX IF NOT EXISTS runs_active ON runs(state, project, task);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
  project TEXT NOT NULL, task TEXT, type TEXT NOT NULL, detail TEXT, evidence TEXT,
  kind TEXT, diagnostic TEXT
);
CREATE TABLE IF NOT EXISTS escalations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
  project TEXT NOT NULL, task TEXT, question TEXT NOT NULL, answer TEXT, answered_at INTEGER,
  kind TEXT, diagnostic TEXT, artifact_path TEXT
);
CREATE TABLE IF NOT EXISTS orchestrators (
  project TEXT PRIMARY KEY,
  backend TEXT NOT NULL, target TEXT NOT NULL, pid INTEGER, updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project TEXT NOT NULL, task TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'draft', priority INTEGER NOT NULL DEFAULT 2,
  repo_dir TEXT, note TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, seen_at INTEGER,
  UNIQUE(project, task)
);
CREATE TABLE IF NOT EXISTS features (
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL DEFAULT '', closed INTEGER NOT NULL DEFAULT 0,
  hash TEXT, sources TEXT, snapshot_at INTEGER, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
"""
STATUSES = ("draft", "queued", "running", "paused", "needs_you", "review", "done", "cancelled")
TRANSITIONS = {
    "draft": {"queued", "cancelled"},
    "queued": {"draft", "paused", "cancelled", "running"},
    "running": {"needs_you", "review", "queued", "paused", "cancelled"},
    "paused": {"queued", "cancelled"},
    "needs_you": {"queued", "cancelled"},
    "review": {"done", "queued", "cancelled"},
    "done": {"cancelled"},
    "cancelled": {"draft"},
}
STATUS_EVENT = {"queued": "queued", "paused": "paused", "cancelled": "cancelled", "done": "closed"}
MIGRATE = {
    "runs": (("stage", "TEXT"), ("stage_at", "INTEGER"), ("tokens_in", "INTEGER"), ("tokens_out", "INTEGER"),
             ("pid", "INTEGER"), ("conversation_id", "TEXT")),
    "tasks": (("title", "TEXT NOT NULL DEFAULT ''"), ("status", "TEXT NOT NULL DEFAULT 'draft'"),
              ("priority", "INTEGER NOT NULL DEFAULT 2"), ("repo_dir", "TEXT"), ("note", "TEXT"),
              ("created_at", "INTEGER NOT NULL DEFAULT 0"), ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
              ("seen_at", "INTEGER"), ("resume_at", "TEXT"), ("feature", "TEXT"), ("approved_hash", "TEXT"),
              ("conv_id", "TEXT"), ("conv_harness", "TEXT"), ("conv_round", "INTEGER")),
    "events": (("kind", "TEXT"), ("diagnostic", "TEXT")),
    "escalations": (("kind", "TEXT"), ("diagnostic", "TEXT"), ("artifact_path", "TEXT")),
    "orchestrators": (("updated_ns", "INTEGER"),),
}


def connect():
    os.makedirs(HOME, exist_ok=True)
    db = sqlite3.connect(DB, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    for table, cols in MIGRATE.items():
        have = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
        for col, kind in cols:
            if col not in have:
                try:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e):
                        raise
    db.execute("CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status, priority, created_at)")
    db.execute(
        "INSERT OR IGNORE INTO tasks(project, task, title, status, priority, repo_dir, created_at, updated_at) "
        "SELECT r.project, r.task, '', CASE WHEN r.state = 'active' THEN 'running' WHEN r.result = 'approved' THEN 'review' "
        "WHEN r.result = 'needs_human' THEN 'needs_you' ELSE 'done' END, 2, NULL, r.started_at, "
        "COALESCE(r.ended_at, r.started_at) FROM runs r WHERE r.id IN (SELECT MAX(id) FROM runs GROUP BY project, task) "
        "AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.project = r.project AND t.task = r.task)")
    return db


def now():
    return int(time.time())


def ts(value):
    return time.strftime("%m-%d %H:%M", time.localtime(value)) if value else "-"


def ago(value):
    if not value:
        return "-"
    s = max(0, now() - value)
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def add_event(db, project, task, kind, detail, evidence=None, failure_kind=None, diagnostic=None):
    db.execute(
        "INSERT INTO events(at, project, task, type, detail, evidence, kind, diagnostic) VALUES (?,?,?,?,?,?,?,?)",
        (now(), project, task, kind, detail, evidence, failure_kind, diagnostic),
    )


def expire(db):
    rows = db.execute(
        "SELECT * FROM runs WHERE state='active' AND lease_until < ?", (now(),)
    ).fetchall()
    for r in rows:
        db.execute(
            "UPDATE runs SET state='interrupted', ended_at=?, result='lease expired' WHERE id=?",
            (now(), r["id"]),
        )
        add_event(db, r["project"], r["task"], "interrupted", f"run {r['id']} {r['role']} lease expired",
                  failure_kind="interrupted")
        t = db.execute("SELECT * FROM tasks WHERE project=? AND task=? AND status='running'",
                       (r["project"], r["task"])).fetchone()
        if t and not has_active_run(db, t):
            q = (f"run {r['id']} was interrupted (its lease ran out). Run 'jks retry {ref_of(t)}' to continue: "
                 "the worker picks up from the work on the branch.")
            db.execute("INSERT INTO escalations(at, project, task, question, kind) VALUES (?,?,?,?,?)",
                       (now(), t["project"], t["task"], q, "interrupted"))
            add_event(db, t["project"], t["task"], "escalated", q, failure_kind="interrupted")
            set_status(db, t, "needs_you", f"run {r['id']} interrupted")
    return rows


def pid_is_jks(pid):
    if not pid or pid <= 1 or pid == os.getpid():
        return False
    try:
        r = subprocess.run(["ps", "-p", str(pid), "-o", "stat=,command="], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    if r.returncode != 0:
        return False
    parts = r.stdout.strip().split(None, 1)
    if len(parts) < 2 or parts[0].startswith("Z"):
        return False
    return "run-task" in parts[1]


def cmd_run_start(db, a):
    db.execute("BEGIN IMMEDIATE")
    expire(db)
    t = db.execute("SELECT * FROM tasks WHERE project=? AND task=?", (a.project, a.task)).fetchone()
    if t and t["status"] == "paused":
        db.execute("ROLLBACK")
        print(f"PAUSED {a.project}/{a.task}; resume it with 'jks resume {a.project}/{a.task}' first", file=sys.stderr)
        return 7
    if t and t["status"] in ("cancelled", "done"):
        db.execute("ROLLBACK")
        print(f"{a.project}/{a.task} is {t['status']}; cannot start a run", file=sys.stderr)
        return 2
    busy = db.execute(
        "SELECT id, role FROM runs WHERE state='active' AND project=? AND task=?",
        (a.project, a.task),
    ).fetchone()
    if busy:
        db.execute("ROLLBACK")
        print(f"CLAIMED by run {busy['id']} ({busy['role']})", file=sys.stderr)
        return 5
    prev = db.execute(
        "SELECT id, state, pid FROM runs WHERE state IN ('paused', 'interrupted') AND project=? AND task=? ORDER BY id DESC LIMIT 1",
        (a.project, a.task),
    ).fetchone()
    if prev and prev["pid"] and pid_is_jks(prev["pid"]):
        db.execute("ROLLBACK")
        print(f"CLAIMED by stopping {prev['state']} run {prev['id']} (pid {prev['pid']}); retry in a moment", file=sys.stderr)
        return 5
    active = db.execute("SELECT COUNT(*) FROM runs WHERE state='active'").fetchone()[0]
    if active >= MAX_ACTIVE:
        db.execute("ROLLBACK")
        print(f"AT_CAPACITY {active}/{MAX_ACTIVE} runs active", file=sys.stderr)
        return 6
    t_now = now()
    stage = getattr(a, "stage", None)
    cur = db.execute(
        "INSERT INTO runs(project, task, role, kind, round, pane, worktree, harness, model, pid,"
        " started_at, lease_until, stage, stage_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (a.project, a.task, a.role, a.kind, a.round, a.pane, a.worktree, a.harness, a.model, a.pid,
         t_now, t_now + a.lease_sec, stage, t_now if stage else None),
    )
    rid = cur.lastrowid
    add_event(db, a.project, a.task, "started", f"{a.role} {a.kind} round {a.round}")
    if getattr(a, "claim_task", False) and t and t["status"] != "running":
        set_status(db, t, "running", f"starting run {rid}")
        close_escalations(db, t, "superseded by a new run")
    db.execute("COMMIT")
    print(rid)
    return 0


def cmd_run_adopt(db, a):
    db.execute("BEGIN IMMEDIATE")
    expire(db)
    r = db.execute("SELECT * FROM runs WHERE id=? AND project=? AND task=?",
                   (a.id, a.project, a.task)).fetchone()
    if not r:
        db.execute("ROLLBACK")
        print(f"no run {a.id} for {a.project}/{a.task}", file=sys.stderr)
        return 5
    t = db.execute("SELECT status FROM tasks WHERE project=? AND task=?", (a.project, a.task)).fetchone()
    if r["state"] == "paused" or (t and t["status"] == "paused"):
        db.execute("ROLLBACK")
        print(f"PAUSED {a.project}/{a.task} (run {a.id})", file=sys.stderr)
        return 7
    if t and t["status"] in ("cancelled", "done"):
        if r["state"] == "active":
            db.execute("UPDATE runs SET state='interrupted', ended_at=?, result=? WHERE id=?",
                       (now(), f"task {t['status']}", a.id))
            db.execute("COMMIT")
        else:
            db.execute("ROLLBACK")
        print(f"{a.project}/{a.task} is {t['status']}; cannot adopt run {a.id}", file=sys.stderr)
        return 2
    if r["state"] != "active":
        db.execute("ROLLBACK")
        print(f"RUN_NOT_ACTIVE {a.id} ({r['state']})", file=sys.stderr)
        return 5
    db.execute(
        "UPDATE runs SET pid=COALESCE(?, pid), pane=COALESCE(NULLIF(?, ''), pane),"
        " worktree=COALESCE(?, worktree), harness=COALESCE(?, harness),"
        " model=COALESCE(?, model), lease_until=? WHERE id=?",
        (a.pid, a.pane, a.worktree, a.harness, a.model, now() + a.lease_sec, a.id),
    )
    db.execute("COMMIT")
    print(a.id)
    return 0


def cmd_run_release(db, a):
    db.execute("BEGIN IMMEDIATE")
    r = db.execute("SELECT * FROM runs WHERE id=?", (a.id,)).fetchone()
    if not r:
        db.execute("ROLLBACK")
        return 2
    reason = a.reason or "spawn failed"
    if r["state"] == "active":
        db.execute("UPDATE runs SET state='interrupted', ended_at=?, result=? WHERE id=?", (now(), reason, a.id))
        add_event(db, r["project"], r["task"], "interrupted", f"run {a.id} {reason}", failure_kind="harness_config")
    if a.restore_status:
        t = db.execute("SELECT * FROM tasks WHERE project=? AND task=?", (r["project"], r["task"])).fetchone()
        if t and t["status"] == "running" and not has_active_run(db, t):
            set_status(db, t, a.restore_status, reason)
    db.execute("COMMIT")
    return 0


def cmd_run_checkpoint(db, a):
    db.execute("BEGIN IMMEDIATE")
    r = db.execute("SELECT * FROM runs WHERE id=?", (a.id,)).fetchone()
    if not r:
        db.execute("ROLLBACK")
        return 2
    db.execute("UPDATE runs SET conversation_id=?, round=COALESCE(?, round) WHERE id=?",
               (a.conversation, a.round, a.id))
    db.execute(
        "UPDATE tasks SET conv_id=?, conv_harness=COALESCE(?, conv_harness),"
        " conv_round=COALESCE(?, conv_round), updated_at=? WHERE project=? AND task=?",
        (a.conversation, a.harness or r["harness"], a.round or r["round"], now(), r["project"], r["task"]),
    )
    db.execute("COMMIT")
    return 0


def cmd_run_status(db, a):
    r = db.execute("SELECT state FROM runs WHERE id=?", (a.id,)).fetchone()
    if not r:
        return 2
    print(r["state"])
    return 0


def cmd_run_finish(db, a):
    db.execute("BEGIN IMMEDIATE")
    r = db.execute("SELECT * FROM runs WHERE id=?", (a.id,)).fetchone()
    if not r:
        db.execute("ROLLBACK")
        print(f"no run {a.id}", file=sys.stderr)
        return 2
    if r["state"] != "active":
        db.execute("ROLLBACK")
        print(f"run {a.id} is {r['state']}, not active", file=sys.stderr)
        return 2
    db.execute(
        "UPDATE runs SET state='done', ended_at=?, result=?, cost_usd=COALESCE(?, cost_usd),"
        " tokens_in=COALESCE(?, tokens_in), tokens_out=COALESCE(?, tokens_out) WHERE id=? AND state='active'",
        (now(), a.result, a.cost, a.tokens_in, a.tokens_out, a.id),
    )
    add_event(db, r["project"], r["task"], "finished", f"{r['role']} {r['kind']}: {a.result}", a.evidence)
    db.execute("COMMIT")
    return 0


def cmd_run_usage(db, a):
    n = db.execute(
        "UPDATE runs SET cost_usd=COALESCE(?, cost_usd), tokens_in=COALESCE(?, tokens_in),"
        " tokens_out=COALESCE(?, tokens_out) WHERE id=? AND state IN ('active', 'paused')",
        (a.cost, a.tokens_in, a.tokens_out, a.id),
    ).rowcount
    return 0 if n else 2


def cmd_run_prior_cost(db, a):
    r = db.execute("SELECT project, task FROM runs WHERE id=?", (a.id,)).fetchone()
    if not r:
        return 2
    total = 0.0
    for row in db.execute(
        "SELECT state, cost_usd FROM runs WHERE project=? AND task=? AND id < ? ORDER BY id DESC",
        (r["project"], r["task"], a.id),
    ):
        if row["state"] != "paused":
            break
        total += row["cost_usd"] or 0.0
    print(f"{total:.4f}")
    return 0


def cmd_run_heartbeat(db, a):
    n = db.execute(
        "UPDATE runs SET lease_until=? WHERE id=? AND state='active'", (now() + a.lease_sec, a.id)
    ).rowcount
    return 0 if n else 2


def cmd_run_stage(db, a):
    n = db.execute(
        "UPDATE runs SET stage=?, stage_at=?, round=COALESCE(?, round) WHERE id=? AND state='active'",
        (a.stage, now(), a.round, a.id),
    ).rowcount
    return 0 if n else 2


def cmd_event(db, a):
    diag = bound_diagnostic(a.diagnostic) if a.diagnostic else extract_diagnostic(a.artifact)
    kind = a.kind
    if kind == "auto":
        kind = classify_failure(a.detail, diag, context=a.context)
    add_event(db, a.project, a.task, a.type, a.detail, a.evidence or a.artifact,
              failure_kind=kind, diagnostic=diag)
    return 0


SECRET_PATTERNS = (
    (re.compile(r"AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,}"
                r"|xox[boaprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+"
                r"|-----BEGIN ([A-Z]+ )?PRIVATE KEY-----"), "[redacted]"),
    (re.compile(r"(?i)\b(authorization\s*:\s*(?:bearer|basic|token)?\s*)\S+"), r"\1[redacted]"),
    (re.compile(r"(?i)\b(bearer\s+)\S{8,}"), r"\1[redacted]"),
    (re.compile(r"(://[^/\s:@]+:)[^@\s/]+@"), r"\1[redacted]@"),
    (re.compile(r"(?i)(--?[a-z-]*(?:token|secret|password|passwd|api-?key|access-?key)[a-z-]*[= ]\s*)"
                r"(\"[^\"]*\"|'[^']*'|\S+)"), r"\1[redacted]"),
    (re.compile(r"(?i)\b([a-z0-9_]*(?:token|secret|password|passwd|api_?key|access_?key|credential)[a-z0-9_]*"
                r"\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"), r"\1[redacted]"),
    (re.compile(r"(?<![A-Za-z0-9+/_=-])(?=[A-Za-z0-9+/_=-]*[A-Z])(?=[A-Za-z0-9+/_=-]*[a-z])"
                r"(?=[A-Za-z0-9+/_=-]*[0-9])[A-Za-z0-9+/_=-]{32,}"), "[redacted]"),
)
REFUSED_MAX = 160
REFUSED_ARGS = ("command", "file_path", "notebook_path", "path", "url", "pattern", "query")


def redact(text):
    for rx, repl in SECRET_PATTERNS:
        text = rx.sub(repl, text)
    return text


DIAG_MAX_LINES = 20
DIAG_MAX_CHARS = 2000

QUOTA_RE = re.compile(
    r"(?i)(?:RESOURCE_EXHAUSTED|rate[ _-]?limit(?:ed| exceeded)?|quota[ _-]?exceeded|insufficient_quota"
    r"|too many requests|overloaded_error"
    r"|\b(?:http(?:/[0-9.]+)?\s*|status(?:[ _]?code)?[:=\s]+|code[\"']?\s*[:=]\s*|error\s+)429\b"
    r"|\b429\s+too\s+many\s+requests\b)"
)
HARNESS_CFG_RE = re.compile(
    r"(?i)(?:invalid model selection|unknown model|invalid model|model[_ ]not[_ ]found|not a valid model"
    r"|model ['\"]?[^\n'\"]+['\"]? (?:not found|does not exist|is not supported)"
    r"|unsupported[^\n]*(?:--effort|effort)|--effort[^\n]*(?:unsupported|not supported|invalid)"
    r"|invalid value [^\n]* for '--(?:model|effort|mode)'"
    r"|unrecognized (?:option|flag|argument)[^\n]*(?:--model|--effort|--mode)"
    r"|is not a mode the \S+ harness knows|no model for \w+)"
)
PERM_RE = re.compile(
    r"(?i)(?:auto-denied|last command the agent tried:|jks policy:|allow it in [^\n]*settings/|\bsettings/[^\s]*\.json\b|permission denied)"
)
GATE_FLAG_RE = re.compile(
    r"(?i)(?:command not found|unknown (?:flag|option|argument|command)"
    r"|unrecognized (?:flag|option|arguments?|command)"
    r"|invalid (?:flag|option)|no such option|flag provided but not defined"
    r"|error: unexpected argument|could not find an option named"
    r"|\.jks/checks\.json is missing)"
)
GATE_BLOCKED_RE = re.compile(
    r"(?i)(?:\bchecks\.json\b[^\n]*(?:flag|option|invalid|broken|misconfig|mismatch|not found|missing|unknown|fail)"
    r"|\bneed\s+(?:\.jks/)?checks\.json\b)"
)


def bound_diagnostic(text, max_lines=DIAG_MAX_LINES, max_chars=DIAG_MAX_CHARS, from_head=False):
    if not text:
        return None
    lines = [ln.rstrip() for ln in str(text).splitlines() if ln.strip()]
    if not lines:
        return None
    chosen = lines[:max_lines] if from_head else lines[-max_lines:]
    out = redact("\n".join(chosen))
    if len(out) > max_chars:
        out = out[:max_chars - 1] + "…" if from_head else "…" + out[-(max_chars - 1):]
    return out


def extract_diagnostic(artifact_path, max_lines=DIAG_MAX_LINES, max_chars=DIAG_MAX_CHARS):
    if not artifact_path:
        return None
    base = os.path.basename(artifact_path)
    text = ""
    try:
        with open(artifact_path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        text = ""
    if not text.strip() and artifact_path.endswith(".raw.err"):
        for suffix in (".raw.native", ".raw.json"):
            alt = artifact_path[:-len(".raw.err")] + suffix
            try:
                with open(alt, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                if text.strip():
                    break
            except OSError:
                pass
    if artifact_path.endswith(".raw.err") and "auto-denied" in text.lower():
        cmds_path = artifact_path[:-len(".raw.err")] + ".raw.cmds"
        try:
            with open(cmds_path, encoding="utf-8", errors="replace") as f:
                cmd_lines = [ln.strip() for ln in f if ln.strip()]
            if cmd_lines and "last command the agent tried:" not in text:
                text = text.rstrip() + "\n[cmds tail]\n" + "\n".join(cmd_lines[-5:])
        except OSError:
            pass
    if not text.strip():
        return None
    if base.startswith("impl-notes"):
        return bound_diagnostic(text, max_lines=max_lines, max_chars=max_chars, from_head=True)
    if base in ("checks.feedback.md", "feedback.md"):
        lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
        if len(lines) > max_lines and lines[0].startswith("# "):
            return bound_diagnostic("\n".join(lines[:2] + lines[-(max_lines - 2):]),
                                    max_lines=max_lines, max_chars=max_chars, from_head=True)
    return bound_diagnostic(text, max_lines=max_lines, max_chars=max_chars, from_head=False)


def classify_failure(question, diagnostic=None, context=None):
    q = question or ""
    d = diagnostic or ""
    combined = f"{q}\n{d}"
    is_checks = context == "checks" or "# Checks failed" in d or "checks-json" in q
    if is_checks:
        return "gate_misconfig" if GATE_FLAG_RE.search(combined) else "check_failed"
    if context == "cost_cap" or q.startswith("cost cap reached:"):
        return "cost_cap"
    if context == "interrupted" or "lease ran out" in q or "was interrupted" in q:
        return "interrupted"
    if context == "blocked" or q.startswith("worker: BLOCKED:"):
        if GATE_BLOCKED_RE.search(combined):
            return "gate_misconfig"
        if PERM_RE.search(combined):
            return "permission_denied"
        return "worker_blocked"
    ql = q.lower()
    if ql.startswith(("reviewer could not check", "the reviewer moved", "the reviewer changed", "the reviewer created")) or "# Review feedback" in d:
        return "review_failed"
    if QUOTA_RE.search(combined):
        return "quota_rate_limit"
    if HARNESS_CFG_RE.search(combined):
        return "harness_config"
    if PERM_RE.search(combined):
        return "permission_denied"
    if GATE_FLAG_RE.search(d):
        return "gate_misconfig"
    if context == "review" or ql.startswith("review run failed"):
        return "review_failed"
    if context == "harness_config":
        return "harness_config"
    if context == "worker":
        return "harness_error"
    return None


def refused_text(item):
    tool = str(item.get("tool_name") or "unknown tool")
    inp = item.get("tool_input") if isinstance(item.get("tool_input"), dict) else {}
    arg = next((inp[k] for k in REFUSED_ARGS if isinstance(inp.get(k), str) and inp[k].strip()), "")
    text = arg if tool == "Bash" and arg else f"{tool} {arg}".strip()
    text = redact(" ".join(text.split()))
    return text if len(text) <= REFUSED_MAX else text[:REFUSED_MAX - 1] + "…"


def cmd_refusals(db, a):
    try:
        with open(a.raw) as f:
            items = json.load(f).get("denials")
    except (OSError, ValueError, AttributeError):
        return 0
    if not isinstance(items, list):
        return 0
    items = [i for i in items if isinstance(i, dict)]
    for item in items:
        add_event(db, a.project, a.task, "refused", f"{a.role} round {a.round}: {refused_text(item)}", a.raw)
    if items:
        print(f"[{time.strftime('%H:%M:%S')}] {a.task} round {a.round}: {a.role} had {len(items)} refused tool "
              f"call{'s' if len(items) != 1 else ''} (jks show {a.task})")
    return 0


REFUSED_DETAIL = re.compile(r"^\S+ round \d+: (.*)$", re.S)


def refused_groups(rows):
    groups = {}
    for r in rows:
        m = REFUSED_DETAIL.match(r["detail"] or "")
        key = " ".join((m.group(1) if m else r["detail"] or "").split()[:2]) or "?"
        g = groups.setdefault(key, [0, set()])
        g[0] += 1
        g[1].add((r["project"], r["task"]))
    return sorted(((k, n, len(t)) for k, (n, t) in groups.items()), key=lambda x: (-x[1], -x[2], x[0]))


def cmd_escalate(db, a):
    diag = bound_diagnostic(a.diagnostic) if a.diagnostic else extract_diagnostic(a.artifact)
    kind = a.kind
    if not kind or kind == "auto":
        kind = classify_failure(a.question, diag, context=a.context)
    cur = db.execute(
        "INSERT INTO escalations(at, project, task, question, kind, diagnostic, artifact_path)"
        " VALUES (?,?,?,?,?,?,?)",
        (now(), a.project, a.task, a.question, kind, diag, a.artifact),
    )
    add_event(db, a.project, a.task, "escalated", a.question, a.artifact,
              failure_kind=kind, diagnostic=diag)
    if a.json:
        print(json.dumps({"id": cur.lastrowid, "kind": kind, "diagnostic": diag, "artifact_path": a.artifact}))
    else:
        print(cur.lastrowid)
    return 0


def cmd_answer(db, a):
    db.execute("BEGIN IMMEDIATE")
    n = db.execute(
        "UPDATE escalations SET answer=?, answered_at=? WHERE id=? AND answer IS NULL",
        (a.text, now(), a.id),
    ).rowcount
    if not n:
        db.execute("ROLLBACK")
        return 2
    e = db.execute("SELECT project, task FROM escalations WHERE id=?", (a.id,)).fetchone()
    t = e["task"] and db.execute(
        "SELECT * FROM tasks WHERE project=? AND task=?", (e["project"], e["task"])
    ).fetchone()
    if t:
        append_note(db, t, f"Answer to escalation #{a.id}: {a.text}")
        if t["status"] == "needs_you":
            set_status(db, t, "queued", f"answered escalation #{a.id}")
            print(f"{e['project']}/{e['task']} queued with your answer as a note")
    db.execute("COMMIT")
    return 0


def cmd_reconcile(db, a):
    db.execute("BEGIN IMMEDIATE")
    rows = expire(db)
    db.execute("COMMIT")
    print(json.dumps([dict(r) for r in rows]))
    return 0


def cmd_board(db, a):
    db.execute("BEGIN IMMEDIATE")
    expire(db)
    db.execute("COMMIT")
    runs = db.execute("SELECT * FROM runs WHERE state='active' ORDER BY project, task").fetchall()
    stuck = db.execute(
        "SELECT * FROM runs WHERE state='interrupted' AND ended_at > ? ORDER BY ended_at DESC",
        (now() - 86400,),
    ).fetchall()
    esc = db.execute("SELECT * FROM escalations WHERE answer IS NULL ORDER BY at").fetchall()
    if a.json:
        recent = db.execute(
            "SELECT * FROM runs WHERE state='done' ORDER BY ended_at DESC, id DESC LIMIT 10"
        ).fetchall()
        active = [dict(r, stage_age_sec=(now() - r["stage_at"]) if r["stage_at"] else None) for r in runs]
        print(json.dumps({
            "active": active,
            "interrupted": [dict(r) for r in stuck],
            "waiting": [dict(e) for e in esc],
            "recent": [dict(r) for r in recent],
            "counts": task_counts(db),
        }))
        return 0
    print(f"ACTIVE RUNS ({len(runs)}/{MAX_ACTIVE})")
    for r in runs:
        stage = f"  {r['stage']} for {ago(r['stage_at'])}" if r["stage"] else ""
        print(f"  {r['project']:<18} {r['task']:<10} {r['role']:<13} r{r['round']} "
              f"since {ts(r['started_at'])}  lease {ts(r['lease_until'])}  {r['pane'] or ''}{stage}")
    print(f"\nINTERRUPTED, LAST 24H ({len(stuck)})")
    for r in stuck:
        print(f"  {r['project']:<18} {r['task']:<10} {r['role']:<13} at {ts(r['ended_at'])}")
    print(f"\nWAITING FOR YOU ({len(esc)})")
    for e in esc:
        tag = f"[{e['kind']}] " if e["kind"] else ""
        print(f"  #{e['id']} {e['project']}/{e['task'] or '-'}: {tag}{e['question']}")
    return 0


def cmd_orch_register(db, a):
    db.execute(
        "INSERT INTO orchestrators(project, backend, target, pid, updated_at, updated_ns) VALUES (?,?,?,?,?,?)"
        " ON CONFLICT(project) DO UPDATE SET backend=excluded.backend, target=excluded.target,"
        " pid=excluded.pid, updated_at=excluded.updated_at, updated_ns=excluded.updated_ns",
        (a.project, a.backend, a.target, a.pid, now(), time.time_ns()),
    )
    print(f"{a.project} {a.backend} {a.target}")
    return 0


def normalize_feature(name):
    m = FEATURE_ID.match(name or "")
    return f"F-{int(m.group(1))}" if m else name


def cmd_orch_lookup(db, a):
    cond = " AND backend=?" if a.backend else ""
    extra = (a.backend,) if a.backend else ()
    order = "ORDER BY COALESCE(updated_ns, updated_at * 1000000000) DESC LIMIT 1"
    candidates = []
    if a.feature:
        candidates.append(f"feature:{normalize_feature(a.feature)}")
    if a.project:
        candidates.append(a.project)
    if candidates:
        candidates.append("*")
        ph = ",".join("?" * len(candidates))
        row = db.execute(
            f"SELECT * FROM orchestrators WHERE project IN ({ph}){cond} {order}", (*candidates, *extra)
        ).fetchone()
    else:
        row = None
    if not row:
        where = "WHERE project NOT LIKE 'feature:%'" + (" AND backend=?" if a.backend else "")
        row = db.execute(f"SELECT * FROM orchestrators {where} {order}", extra).fetchone()
    if not row:
        return 1
    print(json.dumps(dict(row)) if a.json else f"{row['backend']}\t{row['target']}")
    return 0


def registered_projects(db):
    found = {}
    pdir = os.path.join(HOME, "projects")
    if os.path.isdir(pdir):
        for name in sorted(os.listdir(pdir)):
            if name.startswith("."):
                continue
            cfg = os.path.join(pdir, name)
            if not os.path.isdir(cfg):
                continue
            rp = os.path.join(cfg, "repo.path")
            repo = ""
            if os.path.isfile(rp):
                try:
                    with open(rp, encoding="utf-8") as f:
                        repo = f.read().strip()
                except OSError:
                    repo = ""
            exists = bool(repo and os.path.isdir(repo))
            found[name] = {
                "name": name,
                "repo_dir": os.path.realpath(repo) if exists else (repo or None),
                "layout": "outside",
                "cfg_dir": cfg,
                "exists": exists,
            }
    for r in db.execute(
        "SELECT project, repo_dir FROM tasks WHERE project IS NOT NULL AND project <> ''"
        " AND repo_dir IS NOT NULL AND repo_dir <> ''"
        " GROUP BY project, repo_dir ORDER BY MAX(updated_at) DESC"
    ):
        name, repo = r["project"], r["repo_dir"]
        exists = os.path.isdir(repo)
        if name in found:
            if not found[name]["repo_dir"] and exists:
                found[name]["repo_dir"] = os.path.realpath(repo)
                found[name]["exists"] = True
            continue
        real = os.path.realpath(repo) if exists else repo
        found[name] = {
            "name": name,
            "repo_dir": real,
            "layout": "repo",
            "cfg_dir": os.path.join(real, ".jks"),
            "exists": exists,
        }
    return [found[k] for k in sorted(found)]


def cmd_projects(db, a):
    items = registered_projects(db)
    if a.json:
        print(json.dumps(items))
        return 0
    if not items:
        print("  no registered projects (run 'jks setup --repo <path>' or pass '--repo <path>' to 'jks new')")
        return 0
    for p in items:
        repo = p["repo_dir"] or "(repo.path unset)"
        flag = "" if p["exists"] else " [missing]"
        print(f"  {p['name']:<18} {p['layout']:<8} {repo}{flag}  (cfg: {p['cfg_dir']})")
    return 0


def cmd_watch(db, a):
    if a.since is not None:
        cursor = a.since
    elif a.once:
        cursor = 0
    else:
        cursor = db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
    types = [t.strip() for t in (a.types or "").split(",") if t.strip()]
    interval = max(0.05, a.interval)
    deadline = (time.monotonic() + a.timeout) if a.timeout is not None else None
    emitted = 0
    try:
        while True:
            if db.execute("SELECT 1 FROM runs WHERE state='active' AND lease_until < ? LIMIT 1", (now(),)).fetchone():
                db.execute("BEGIN IMMEDIATE")
                expire(db)
                db.execute("COMMIT")
            where, params = ["id > ?"], [cursor]
            if a.project:
                where.append("project = ?")
                params.append(a.project)
            if a.feature:
                where.append(
                    "EXISTS (SELECT 1 FROM tasks t WHERE t.project = events.project"
                    " AND t.task = events.task AND t.feature = ?)"
                )
                params.append(normalize_feature(a.feature))
            if types:
                where.append(f"type IN ({','.join('?' * len(types))})")
                params.extend(types)
            rows = db.execute(f"SELECT * FROM events WHERE {' AND '.join(where)} ORDER BY id ASC", params).fetchall()
            for r in rows:
                cursor = r["id"]
                emitted += 1
                if a.json:
                    print(json.dumps(dict(r), ensure_ascii=False), flush=True)
                else:
                    tag = f" [{r['kind']}]" if r["kind"] else ""
                    print(f"#{r['id']} {ts(r['at'])} {r['project']}/{r['task'] or '-'} {r['type']}{tag} {r['detail'] or ''}",
                          flush=True)
                if a.count is not None and emitted >= a.count:
                    return 0
            if a.once:
                return 0
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return 0
                time.sleep(min(interval, rem))
            else:
                time.sleep(interval)
    except (KeyboardInterrupt, BrokenPipeError):
        return 0


def cmd_report(db, a):
    since = now() - a.hours * 3600
    where, params = "at >= ?", [since]
    if a.project:
        where += " AND project = ?"
        params.append(a.project)

    def events(kind):
        return db.execute(
            f"SELECT * FROM events WHERE {where} AND type=? ORDER BY at", (*params, kind)
        ).fetchall()

    print(f"# jks report, last {a.hours}h\n")
    print("## Done (with evidence)")
    done = events("done")
    for e in done:
        print(f"- {e['project']}/{e['task']}: {e['detail']} [{e['evidence'] or 'NO EVIDENCE'}]")
    if not done:
        print("- none")
    print("\n## In progress")
    rows = db.execute("SELECT * FROM runs WHERE state='active' ORDER BY project, task").fetchall()
    for r in rows:
        print(f"- {r['project']}/{r['task']}: {r['role']} round {r['round']} since {ts(r['started_at'])}")
    for e in events("interrupted"):
        print(f"- {e['project']}/{e['task']}: INTERRUPTED, {e['detail']}")
    if not rows:
        print("- no active runs")
    print("\n## Waiting for you")
    esc = db.execute("SELECT * FROM escalations WHERE answer IS NULL ORDER BY at").fetchall()
    for e in esc:
        tag = f"[{e['kind']}] " if e["kind"] else ""
        print(f"- #{e['id']} {e['project']}/{e['task'] or '-'}: {tag}{e['question']}")
    if not esc:
        print("- nothing")
    print("\n## Decisions made for you")
    dec = events("decision")
    for e in dec:
        print(f"- {e['project']}/{e['task'] or '-'}: {e['detail']}")
    if not dec:
        print("- none")
    print("\n## Failures and triage")
    fkinds = db.execute(
        f"SELECT COALESCE(kind, 'unclassified') AS k, COUNT(*) AS n FROM escalations WHERE {where}"
        " GROUP BY k ORDER BY n DESC, k",
        params,
    ).fetchall()
    triage = db.execute(
        f"SELECT * FROM events WHERE {where} AND type IN ('triage-attempted', 'triage-resolved', 'triage-escalated')"
        " ORDER BY at",
        params,
    ).fetchall()
    for r in fkinds:
        print(f"- failure {r['k']}: {r['n']}")
    for e in triage:
        tag = f" [{e['kind']}]" if e["kind"] else ""
        print(f"- {e['type']}{tag} {e['project']}/{e['task'] or '-'}: {e['detail']}")
    if not fkinds and not triage:
        print("- none")
    print("\n## Runs and cost per task")
    cost = db.execute(
        "SELECT project, task, COUNT(*) AS n, MAX(round) AS rounds, SUM(cost_usd) AS usd"
        " FROM runs WHERE started_at >= ?" + (" AND project = ?" if a.project else "")
        + " GROUP BY project, task ORDER BY project, task",
        params,
    ).fetchall()
    for c in cost:
        usd = f"${c['usd']:.2f}" if c["usd"] is not None else "cost not recorded"
        print(f"- {c['project']}/{c['task']}: {c['n']} runs, {c['rounds']} rounds, {usd}")
    if not cost:
        print("- none")
    print("\n## Refused commands (by first two words)")
    groups = refused_groups(events("refused"))
    for key, n, tickets in groups:
        print(f"- {key}: {n} refusal{'s' if n != 1 else ''} in {tickets} ticket{'s' if tickets != 1 else ''}")
    if not groups:
        print("- none")
    return 0


def stamp():
    return time.strftime("%Y-%m-%d %H:%M", time.localtime())


def find_task(db, ref):
    if "/" in ref:
        project, task = ref.split("/", 1)
        r = db.execute("SELECT * FROM tasks WHERE project=? AND task=?", (project, task)).fetchone()
        if not r:
            print(f"no task {ref}", file=sys.stderr)
        return r
    rows = db.execute("SELECT * FROM tasks WHERE task=?", (ref,)).fetchall()
    if len(rows) == 1:
        return rows[0]
    print(f"no task {ref}" if not rows else f"{ref} is ambiguous: use <project>/{ref}", file=sys.stderr)
    return None


def ref_of(t):
    return f"{t['project']}/{t['task']}"


def task_file(t):
    return ticket_file(t["project"], t["task"], t["repo_dir"])


def scope_error(paths):
    bad = [p for p in paths if isinstance(p, str) and (
        not p.strip() or p.strip() in (".", "./") or p.strip().startswith("/") or ".." in p.split("/"))]
    if not bad:
        return None
    return (f"scope.paths entries {', '.join(json.dumps(p) for p in bad)} match every file or leave the repo: "
            "use repo-relative prefixes such as \"src/\", without \"..\"")


def not_ready(t):
    path = task_file(t)
    if not path:
        return None
    try:
        with open(path) as f:
            spec = json.load(f)
    except (OSError, ValueError) as e:
        return f"cannot read {path}: {e}"
    if not isinstance(spec, dict):
        return f"{ref_of(t)} is not ready: {path} must be a JSON object"
    scope = spec.get("scope")
    paths = scope.get("paths") if isinstance(scope, dict) else None
    if isinstance(paths, list) and scope_error(paths):
        return f"{ref_of(t)} is not ready: {path}: {scope_error(paths)}"
    if spec.get("acceptance") and paths:
        return None
    return (f"{ref_of(t)} is not ready: {path} needs at least one acceptance entry and one scope.paths "
            f"entry. Complete it, or ask the orchestrator (jks orch), then run 'jks queue {ref_of(t)}'.")


def set_status(db, t, status, detail=None):
    db.execute("UPDATE tasks SET status=?, updated_at=? WHERE id=?", (status, now(), t["id"]))
    add_event(db, t["project"], t["task"], STATUS_EVENT.get(status, "status"),
              f"{t['status']} -> {status}" + (f": {detail}" if detail else ""))


def append_note(db, t, text):
    cur = db.execute("SELECT note FROM tasks WHERE id=?", (t["id"],)).fetchone()["note"]
    note = (cur + "\n\n" if cur else "") + f"## {stamp()}\n{text.strip()}"
    db.execute("UPDATE tasks SET note=?, updated_at=? WHERE id=?", (note, now(), t["id"]))
    add_event(db, t["project"], t["task"], "note", text.strip()[:200])


def close_escalations(db, t, text):
    db.execute("UPDATE escalations SET answer=?, answered_at=? WHERE project=? AND task=? AND answer IS NULL",
               (text, now(), t["project"], t["task"]))


def has_active_run(db, t):
    return db.execute(
        "SELECT 1 FROM runs WHERE state='active' AND project=? AND task=?", (t["project"], t["task"])
    ).fetchone() is not None


def check_transition(db, t, status):
    cur = t["status"]
    if status == cur:
        return None
    if status in ("running", "needs_you", "review"):
        return f"{ref_of(t)}: {status} is set by the pipeline"
    if status not in TRANSITIONS.get(cur, ()):
        return f"{ref_of(t)}: cannot go from {cur} to {status}"
    if cur == "running" and has_active_run(db, t):
        return f"{ref_of(t)} is running; wait for it to finish"
    if status == "queued":
        err = no_snapshot(db, t)
        if err:
            return err
    if status == "queued" and cur == "draft":
        return not_ready(t)
    return None


def cmd_task_add(db, a):
    db.execute("BEGIN IMMEDIATE")
    t = db.execute("SELECT * FROM tasks WHERE project=? AND task=?", (a.project, a.task)).fetchone()
    repo = os.path.abspath(a.repo_dir) if a.repo_dir else None
    if t:
        title = a.title if a.title is not None else t["title"]
        repo = repo or t["repo_dir"]
        if (title, repo) != (t["title"], t["repo_dir"]):
            db.execute("UPDATE tasks SET title=?, repo_dir=?, updated_at=? WHERE id=?",
                       (title, repo, now(), t["id"]))
            add_event(db, a.project, a.task, "edited", f"title {title!r}, repo {repo}")
        db.execute("COMMIT")
        print(f"{a.project}/{a.task} {t['status']}")
        return 0
    cur = db.execute(
        "INSERT INTO tasks(project, task, title, status, priority, repo_dir, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (a.project, a.task, a.title or "", "draft", a.priority, repo, now(), now()),
    )
    add_event(db, a.project, a.task, "created", a.title or "")
    t = db.execute("SELECT * FROM tasks WHERE id=?", (cur.lastrowid,)).fetchone()
    if a.status == "queued":
        err = not_ready(t)
        if err:
            db.execute("COMMIT")
            print(f"{a.project}/{a.task} draft")
            print(err, file=sys.stderr)
            return 3
        set_status(db, t, "queued")
    db.execute("COMMIT")
    print(f"{a.project}/{a.task} {a.status}")
    return 0


def task_file_error(t):
    path = task_file(t)
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        return f"{path}: not readable JSON ({e})"
    if not isinstance(d, dict):
        return f"{path}: must be a JSON object"
    bad = []
    acc = d.get("acceptance")
    ok = isinstance(acc, list) and all(
        isinstance(c, dict) and isinstance(c.get("id"), str) and c["id"] and isinstance(c.get("text"), str) and c["text"].strip()
        for c in acc)
    if not ok:
        bad.append('acceptance must be a list of {"id": "A1", "text": "..."} objects')
    elif len({c["id"] for c in acc}) != len(acc):
        bad.append("acceptance ids must be unique")
    elif not all(isinstance(c.get("exercise", False), bool) for c in acc):
        bad.append("acceptance exercise must be true or false")
    paths = (d.get("scope") or {}).get("paths") if isinstance(d.get("scope"), dict) else None
    if not isinstance(paths, list) or not all(isinstance(x, str) for x in paths):
        bad.append("scope.paths must be a list of path strings")
    elif scope_error(paths):
        bad.append(scope_error(paths))
    if not isinstance(d.get("base_ref"), str) or not d["base_ref"]:
        bad.append("base_ref is missing")
    return f"{path}: " + "; ".join(bad) if bad else None


def cmd_task_set(db, a):
    db.execute("BEGIN IMMEDIATE")
    expire(db)
    t = find_task(db, a.ref)
    if not t:
        db.execute("ROLLBACK")
        return 2
    if a.status and a.status != t["status"]:
        err = None if a.force else check_transition(db, t, a.status)
        if not err and not a.force and a.status == "queued":
            err = task_file_error(t)
        if err:
            db.execute("ROLLBACK")
            print(err, file=sys.stderr)
            return 3
        set_status(db, t, a.status, a.detail)
        if a.status in ("cancelled", "done"):
            db.execute("UPDATE tasks SET conv_id=NULL, conv_harness=NULL, conv_round=NULL WHERE id=?", (t["id"],))
        if a.status in ("cancelled", "running", "review") or (a.status == "queued" and t["status"] == "needs_you"):
            close_escalations(db, t, {"cancelled": "cancelled", "running": "superseded by a new run",
                                      "review": "superseded by an approval"}.get(a.status, "queued again"))
    if a.priority is not None and a.priority != t["priority"]:
        db.execute("UPDATE tasks SET priority=?, updated_at=? WHERE id=?", (a.priority, now(), t["id"]))
        add_event(db, t["project"], t["task"], "priority", f"{t['priority']} -> {a.priority}")
    if a.title is not None and a.title != t["title"]:
        db.execute("UPDATE tasks SET title=?, updated_at=? WHERE id=?", (a.title, now(), t["id"]))
        add_event(db, t["project"], t["task"], "edited", f"title {a.title!r}")
    db.execute("COMMIT")
    r = db.execute("SELECT status, priority FROM tasks WHERE id=?", (t["id"],)).fetchone()
    print(f"{t['project']}/{t['task']}: {r['status']}, P{r['priority']}")
    return 0


def cmd_task_note(db, a):
    db.execute("BEGIN IMMEDIATE")
    t = find_task(db, a.ref)
    if not t:
        db.execute("ROLLBACK")
        return 2
    if a.clear:
        db.execute("UPDATE tasks SET note=NULL, updated_at=? WHERE id=?", (now(), t["id"]))
        add_event(db, t["project"], t["task"], "note", a.text or "note cleared")
    elif a.text and a.text.strip() and a.replace:
        db.execute("UPDATE tasks SET note=?, updated_at=? WHERE id=?", (a.text.strip(), now(), t["id"]))
        add_event(db, t["project"], t["task"], "note", a.text.strip()[:200])
    elif a.text and a.text.strip():
        append_note(db, t, a.text)
    else:
        db.execute("ROLLBACK")
        print("--text is empty", file=sys.stderr)
        return 2
    db.execute("COMMIT")
    print(f"{t['project']}/{t['task']}: note {'cleared' if a.clear else 'saved for the next run'}")
    return 0


def cmd_task_retry(db, a):
    db.execute("BEGIN IMMEDIATE")
    expire(db)
    t = find_task(db, a.ref)
    if not t:
        db.execute("ROLLBACK")
        return 2
    err = check_transition(db, t, "queued") if t["status"] != "queued" else None
    if err and a.review and t["status"] == "done" and stale_member(db, t):
        err = None
    if err:
        db.execute("ROLLBACK")
        print(err, file=sys.stderr)
        return 3
    if a.text and a.text.strip():
        append_note(db, t, a.text)
    resume = "review" if a.review else None
    if getattr(a, "fresh", False):
        db.execute("UPDATE tasks SET status='queued', resume_at=?, conv_id=NULL, conv_harness=NULL, conv_round=NULL,"
                   " updated_at=? WHERE id=?", (resume, now(), t["id"]))
    else:
        db.execute("UPDATE tasks SET status='queued', resume_at=?, updated_at=? WHERE id=?", (resume, now(), t["id"]))
    close_escalations(db, t, "re-review requested" if a.review else "retried")
    detail = f"{t['status']} -> queued" + (", review only" if a.review else "") + (", fresh session" if getattr(a, "fresh", False) else "")
    add_event(db, t["project"], t["task"], "retry", detail)
    db.execute("COMMIT")
    print(f"{t['project']}/{t['task']}: queued for " + ("review only" if a.review else "another run"))
    return 0


def cmd_task_checkpoint(db, a):
    db.execute("BEGIN IMMEDIATE")
    t = find_task(db, a.ref)
    if not t:
        db.execute("ROLLBACK")
        return 2
    out = {"conv_id": t["conv_id"], "conv_harness": t["conv_harness"], "conv_round": t["conv_round"]}
    if a.clear and (t["conv_id"] or t["conv_harness"] or t["conv_round"]):
        db.execute("UPDATE tasks SET conv_id=NULL, conv_harness=NULL, conv_round=NULL, updated_at=? WHERE id=?",
                   (now(), t["id"]))
    db.execute("COMMIT")
    print(json.dumps(out))
    return 0


def cmd_task_pause(db, a):
    db.execute("BEGIN IMMEDIATE")
    expire(db)
    t = find_task(db, a.ref)
    if not t:
        db.execute("ROLLBACK")
        return 2
    if t["status"] == "paused":
        db.execute("COMMIT")
        print(f"{ref_of(t)}: already paused")
        return 0
    if t["status"] not in ("running", "queued"):
        db.execute("ROLLBACK")
        print(f"{ref_of(t)}: cannot pause from {t['status']} (only running or queued tickets can be paused)", file=sys.stderr)
        return 3
    active = db.execute(
        "SELECT id, pid FROM runs WHERE state='active' AND project=? AND task=?",
        (t["project"], t["task"]),
    ).fetchall()
    for r in active:
        db.execute("UPDATE runs SET state='paused', ended_at=?, result='paused' WHERE id=?", (now(), r["id"]))
    set_status(db, t, "paused", a.reason or None)
    db.execute("COMMIT")
    signaled = []
    for r in active:
        pid = r["pid"]
        if pid_is_jks(pid):
            try:
                os.kill(pid, signal.SIGTERM)
                signaled.append(pid)
            except (ProcessLookupError, PermissionError):
                pass
    extra = f" (signaled pid {', '.join(str(p) for p in signaled)})" if signaled else ""
    print(f"{ref_of(t)}: paused{extra}")
    return 0


def cmd_task_unpause(db, a):
    db.execute("BEGIN IMMEDIATE")
    expire(db)
    t = find_task(db, a.ref)
    if not t:
        db.execute("ROLLBACK")
        return 2
    if t["status"] not in ("paused", "needs_you", "queued"):
        db.execute("ROLLBACK")
        print(f"{ref_of(t)}: cannot resume from {t['status']} (expected paused or needs_you)", file=sys.stderr)
        return 3
    err = no_snapshot(db, t) or task_file_error(t)
    if err:
        db.execute("ROLLBACK")
        print(err, file=sys.stderr)
        return 3
    if a.text and a.text.strip():
        append_note(db, t, a.text)
    if a.fresh:
        db.execute("UPDATE tasks SET status='queued', resume_at=NULL, conv_id=NULL, conv_harness=NULL, conv_round=NULL,"
                   " updated_at=? WHERE id=?", (now(), t["id"]))
    elif t["status"] == "needs_you":
        db.execute("UPDATE tasks SET status='queued', resume_at=NULL, updated_at=? WHERE id=?", (now(), t["id"]))
    else:
        db.execute("UPDATE tasks SET status='queued', updated_at=? WHERE id=?", (now(), t["id"]))
    close_escalations(db, t, "resumed")
    note = ", fresh session" if a.fresh else (", keeping saved session" if t["conv_id"] else "")
    add_event(db, t["project"], t["task"], "resumed", f"{t['status']} -> queued{note}")
    db.execute("COMMIT")
    print(f"{ref_of(t)}: queued to resume" + (" (fresh session)" if a.fresh else (" (with saved session)" if t["conv_id"] else "")))
    return 0


def cmd_task_resume(db, a):
    t = find_task(db, a.ref)
    if not t:
        return 2
    print(t["resume_at"] or "")
    if a.clear and t["resume_at"]:
        db.execute("UPDATE tasks SET resume_at=NULL WHERE id=?", (t["id"],))
    return 0


def cmd_task_seen(db, a):
    t = find_task(db, a.ref)
    if not t:
        return 2
    db.execute("UPDATE tasks SET seen_at=? WHERE id=?", (now(), t["id"]))
    add_event(db, t["project"], t["task"], "seen", t["status"])
    print(f"{t['project']}/{t['task']}: marked as seen")
    return 0


def cmd_task_list(db, a):
    where, params = [], []
    if a.status:
        st = [s.strip() for s in a.status.split(",") if s.strip()]
        where.append(f"status IN ({','.join('?' * len(st))})")
        params += st
    if a.project:
        where.append("project=?")
        params.append(a.project)
    if a.feature:
        where.append("feature=?")
        params.append(normalize_feature(a.feature))
    if a.query:
        where.append("(title LIKE ? OR task LIKE ? OR note LIKE ?)")
        params += [f"%{a.query}%"] * 3
    sql = "SELECT * FROM tasks" + (" WHERE " + " AND ".join(where) if where else "")
    sql += " ORDER BY priority, created_at, id LIMIT ? OFFSET ?"
    rows = db.execute(sql, (*params, a.limit, a.offset)).fetchall()
    if a.json:
        print(json.dumps([dict(r, ref=ref_of(r)) for r in rows]))
        return 0
    for r in rows:
        print(f"  P{r['priority']} {r['status']:<9} {ref_of(r):<28} {r['title']}  ({ago(r['updated_at'])} ago)")
    if not rows:
        print("  no tasks")
    return 0


def task_counts(db):
    out = {"status": {s: 0 for s in STATUSES}, "projects": {}}
    for r in db.execute("SELECT project, status, COUNT(*) AS n FROM tasks GROUP BY project, status"):
        out["status"][r["status"]] = out["status"].get(r["status"], 0) + r["n"]
        out["projects"].setdefault(r["project"], {})[r["status"]] = r["n"]
    return out


def cmd_task_counts(db, a):
    c = task_counts(db)
    if a.json:
        print(json.dumps(c))
        return 0
    print("  " + "  ".join(f"{s} {n}" for s, n in c["status"].items()))
    for p, by in sorted(c["projects"].items()):
        print(f"  {p:<18} " + "  ".join(f"{s} {n}" for s, n in by.items()))
    return 0


def cmd_task_next(db, a):
    db.execute("BEGIN IMMEDIATE")
    expire(db)
    db.execute("COMMIT")
    t = db.execute(
        "SELECT * FROM tasks t WHERE status='queued' AND NOT EXISTS (SELECT 1 FROM runs r"
        " WHERE r.state='active' AND r.project=t.project AND r.task=t.task)"
        " ORDER BY priority, created_at, id LIMIT 1"
    ).fetchone()
    if not t:
        print("nothing queued", file=sys.stderr)
        return 3
    active = db.execute("SELECT COUNT(*) FROM runs WHERE state='active'").fetchone()[0]
    if active >= MAX_ACTIVE:
        print(f"AT_CAPACITY {active}/{MAX_ACTIVE} runs active", file=sys.stderr)
        return 6
    print(json.dumps(dict(t, ref=ref_of(t))) if a.json else f"{ref_of(t)}\t{t['repo_dir'] or ''}")
    return 0


def cmd_task_show(db, a):
    t = find_task(db, a.ref)
    if not t:
        return 2
    key = (t["project"], t["task"])
    runs = db.execute("SELECT * FROM runs WHERE project=? AND task=? ORDER BY id DESC", key).fetchall()
    esc = db.execute(
        "SELECT * FROM escalations WHERE project=? AND task=? AND answer IS NULL ORDER BY id DESC LIMIT 1", key
    ).fetchone()
    ev = db.execute("SELECT * FROM events WHERE project=? AND task=? ORDER BY id DESC LIMIT 10", key).fetchall()
    refused = db.execute("SELECT * FROM events WHERE project=? AND task=? AND type='refused' ORDER BY id DESC LIMIT 50",
                         key).fetchall()
    if a.json:
        print(json.dumps({"task": dict(t, ref=ref_of(t), task_file=task_file(t)), "runs": [dict(r) for r in runs],
                          "escalation": dict(esc) if esc else None, "events": [dict(e) for e in ev],
                          "refused": [dict(e) for e in refused]}))
        return 0
    print(f"{ref_of(t)}  {t['status']}  P{t['priority']}  {t['title']}")
    print(f"  repo {t['repo_dir'] or '-'}  created {ts(t['created_at'])}  updated {ts(t['updated_at'])}")
    print(f"  ticket {task_file(t) or '-'}")
    if t["conv_id"]:
        print(f"  session {t['conv_id']} ({t['conv_harness'] or '?'}, r{t['conv_round'] or '?'})")
    if t["note"]:
        print("  pending note:\n" + "\n".join("    " + line for line in t["note"].splitlines()))
    if esc:
        tag = f"[{esc['kind']}] " if esc["kind"] else ""
        print(f"  waiting for you: #{esc['id']} {tag}{esc['question']}")
        if esc["artifact_path"]:
            print(f"  artifact: {esc['artifact_path']}")
        if esc["diagnostic"]:
            print("  diagnostic:\n" + "\n".join("    " + line for line in esc["diagnostic"].splitlines()))
    print(f"RUNS ({len(runs)})")
    for r in runs:
        print(f"  #{r['id']} {r['state']:<11} r{r['round']} {r['stage'] or '-':<12} {ts(r['started_at'])}  {r['result'] or ''}")
    print("EVENTS")
    for e in ev:
        tag = f"[{e['kind']}] " if e["kind"] else ""
        print(f"  {ts(e['at'])} {e['type']:<17} {tag}{e['detail'] or ''}")
    if refused:
        print(f"REFUSED TOOL CALLS ({len(refused)})")
        for e in refused:
            print(f"  {ts(e['at'])} {e['detail'] or ''}")
    return 0


FEATURE_ID = re.compile(r"^F-([0-9]+)$")


def feature_name(f):
    return f"F-{f['id']}"


def contract_dir(f):
    return os.path.join(HOME, "features", feature_name(f), "contract")


@contextmanager
def feature_lock(parent, exclusive=True):
    os.makedirs(parent, exist_ok=True)
    with open(os.path.join(parent, ".lock"), "a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def copy_contract_readonly(src, dst):
    if os.path.exists(dst):
        for root, dirs, files in os.walk(dst):
            os.chmod(root, os.stat(root).st_mode | 0o200)
            for name in files:
                p = os.path.join(root, name)
                if not os.path.islink(p):
                    os.chmod(p, os.stat(p).st_mode | 0o200)
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    for root, _, files in os.walk(dst):
        for name in files:
            p = os.path.join(root, name)
            if not os.path.islink(p):
                os.chmod(p, os.stat(p).st_mode & ~0o222)


def contract_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs.sort()
        for name in files:
            p = os.path.join(d, name)
            if os.path.isfile(p):
                out.append(os.path.relpath(p, root).replace(os.sep, "/"))
    return sorted(out)


def contract_hash(root):
    """sha256 over each file's relative path and contents, in path order; nothing else counts."""
    h = hashlib.sha256()
    for rel in contract_files(root):
        with open(os.path.join(root, *rel.split("/")), "rb") as f:
            data = f.read()
        name = rel.encode()
        for part in (name, data):
            h.update(len(part).to_bytes(8, "big"))
            h.update(part)
    return h.hexdigest()


def find_feature(db, name):
    m = FEATURE_ID.match(name or "")
    f = m and db.execute("SELECT * FROM features WHERE id=?", (int(m.group(1)),)).fetchone()
    if not f:
        print(f"no feature {name}" + ("" if m else ": feature ids look like F-1"), file=sys.stderr)
    return f


def feature_members(db, f):
    return db.execute("SELECT * FROM tasks WHERE feature=? ORDER BY project, task", (feature_name(f),)).fetchall()


def member_state(f, t):
    """approved, stale (approved against an older contract) or the ticket status."""
    if t["status"] in ("review", "done") and t["approved_hash"]:
        return "approved" if t["approved_hash"] == f["hash"] else "stale"
    return t["status"]


def feature_status(f, members):
    if f["closed"]:
        return "done"
    if not members or not f["hash"]:
        return "draft"
    if any(t["status"] == "needs_you" for t in members):
        return "needs_you"
    if all(member_state(f, t) == "approved" for t in members):
        return "ready"
    return "building"


def stale_member(db, t):
    """A closed or approved ticket whose approval was against an older contract of its feature."""
    if not t["feature"]:
        return False
    f = db.execute("SELECT * FROM features WHERE id=?", (int(t["feature"][2:]),)).fetchone()
    return bool(f and f["hash"]) and member_state(f, t) == "stale"


def snapshot_hint(f):
    return f"jks feature snapshot {feature_name(f)} <file or directory>..."


def no_snapshot(db, t):
    if not t["feature"]:
        return None
    f = db.execute("SELECT * FROM features WHERE id=?", (int(t["feature"][2:]),)).fetchone()
    if f and f["hash"]:
        return None
    return (f"{ref_of(t)} belongs to feature {t['feature']}, which has no contract snapshot yet; "
            f"take one first: {snapshot_hint(f) if f else 'jks feature snapshot ' + t['feature'] + ' <file or directory>...'}")


def cmd_feature_new(db, a):
    if not a.title.strip():
        print("the title is empty", file=sys.stderr)
        return 2
    cur = db.execute("INSERT INTO features(title, created_at, updated_at) VALUES (?,?,?)",
                     (a.title.strip(), now(), now()))
    print(f"F-{cur.lastrowid}")
    return 0


def cmd_feature_add(db, a):
    db.execute("BEGIN IMMEDIATE")
    f = find_feature(db, a.feature)
    t = f and find_task(db, a.ref)
    if not t:
        db.execute("ROLLBACK")
        return 2
    name = feature_name(f)
    err = None
    if f["closed"]:
        err = f"{name} is closed; open a new feature with 'jks feature new'"
    elif t["feature"] and t["feature"] != name:
        err = f"{ref_of(t)} already belongs to feature {t['feature']}; a ticket belongs to at most one feature"
    if err:
        db.execute("ROLLBACK")
        print(err, file=sys.stderr)
        return 3
    if t["feature"] != name:
        db.execute("UPDATE tasks SET feature=?, approved_hash=NULL, updated_at=? WHERE id=?", (name, now(), t["id"]))
        db.execute("UPDATE features SET updated_at=? WHERE id=?", (now(), f["id"]))
        add_event(db, t["project"], t["task"], "feature", f"added to {name}")
    db.execute("COMMIT")
    print(f"{ref_of(t)} in {name}")
    if not f["hash"]:
        print(f"{name} has no contract snapshot yet; its tickets cannot be queued until you take one: {snapshot_hint(f)}")
    return 0


def cmd_feature_snapshot(db, a):
    f = find_feature(db, a.feature)
    if not f:
        return 2
    name = feature_name(f)
    if f["closed"]:
        print(f"{name} is closed", file=sys.stderr)
        return 3
    srcs, seen = [], {}
    for p in a.paths:
        src = os.path.abspath(p)
        if not os.path.exists(src):
            print(f"{p}: no such file or directory", file=sys.stderr)
            return 2
        base = os.path.basename(src.rstrip(os.sep)) or src
        if base in seen:
            print(f"{p} and {seen[base]} would both be stored as {base} in the contract", file=sys.stderr)
            return 2
        seen[base] = p
        srcs.append((src, base))
    dest = contract_dir(f)
    parent = os.path.dirname(dest)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="contract.", dir=parent)
    try:
        for src, base in srcs:
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(tmp, base))
            else:
                shutil.copyfile(src, os.path.join(tmp, base))
        files = contract_files(tmp)
        if not files:
            print("no files to snapshot", file=sys.stderr)
            return 2
        digest = contract_hash(tmp)
        old = dest + ".old"
        with feature_lock(parent, exclusive=True):
            cur_f = db.execute("SELECT closed, hash FROM features WHERE id=?", (f["id"],)).fetchone()
            if cur_f["closed"]:
                print(f"{name} is closed", file=sys.stderr)
                return 3
            shutil.rmtree(old, ignore_errors=True)
            if os.path.exists(dest):
                os.rename(dest, old)
            os.rename(tmp, dest)
            shutil.rmtree(old, ignore_errors=True)
            db.execute("BEGIN IMMEDIATE")
            prev_hash = cur_f["hash"]
            db.execute("UPDATE features SET hash=?, sources=?, snapshot_at=?, updated_at=? WHERE id=?",
                       (digest, json.dumps([s for s, _ in srcs]), now(), now(), f["id"]))
            members = feature_members(db, f)
            unchanged = digest == prev_hash
            if not unchanged:
                for t in members:
                    add_event(db, t["project"], t["task"], "contract", f"{name} snapshot {digest[:12]}")
            db.execute("COMMIT")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    f = db.execute("SELECT * FROM features WHERE id=?", (f["id"],)).fetchone()
    print(f"{name} contract {digest}" + (" (unchanged)" if unchanged else ""))
    for rel in files:
        print(f"  {rel}")
    stale = [ref_of(t) for t in members if member_state(f, t) == "stale"]
    if stale:
        print(f"approved against an older contract, now stale: {', '.join(stale)}; "
              f"re-review each with 'jks review <ref>'")
    return 0


def feature_json(db, f):
    members = feature_members(db, f)
    return {"id": feature_name(f), "title": f["title"], "status": feature_status(f, members), "hash": f["hash"],
            "snapshot_at": f["snapshot_at"], "sources": json.loads(f["sources"]) if f["sources"] else [],
            "contract_dir": contract_dir(f) if f["hash"] else None,
            "files": contract_files(contract_dir(f)) if f["hash"] else [],
            "members": [{"ref": ref_of(t), "status": t["status"], "state": member_state(f, t),
                         "approved_hash": t["approved_hash"]} for t in members]}


def cmd_feature_show(db, a):
    f = find_feature(db, a.feature)
    if not f:
        return 2
    d = feature_json(db, f)
    if a.json:
        print(json.dumps(d))
        return 0
    print(f"{d['id']}  {d['status']}  {d['title']}")
    if d["hash"]:
        print(f"  contract {d['hash']}  taken {ts(d['snapshot_at'])}  in {d['contract_dir']}")
        for rel in d["files"]:
            print(f"    {rel}")
    else:
        print(f"  no contract snapshot: {snapshot_hint(f)}")
    print(f"MEMBERS ({len(d['members'])})")
    for m in d["members"]:
        if m["state"] == "approved":
            note = f"approved against {m['approved_hash'][:12]}"
        elif m["state"] == "stale":
            note = f"STALE: approved against {m['approved_hash'][:12]}, contract is now {d['hash'][:12]}; jks review {m['ref']}"
        else:
            note = ""
        print(f"  {m['ref']:<28} {m['status']:<9} {note}".rstrip())
    if not d["members"]:
        print(f"  none: jks feature add {d['id']} <project>/<task>")
    return 0


def cmd_feature_list(db, a):
    rows = db.execute("SELECT * FROM features ORDER BY id").fetchall()
    out = [feature_json(db, f) for f in rows]
    if a.json:
        print(json.dumps(out))
        return 0
    for d in out:
        print(f"  {d['id']:<6} {d['status']:<9} {(d['hash'] or '-')[:12]:<12} {len(d['members'])} tickets  {d['title']}")
    if not out:
        print("  no features")
    return 0


def cmd_feature_close(db, a):
    db.execute("BEGIN IMMEDIATE")
    f = find_feature(db, a.feature)
    if not f:
        db.execute("ROLLBACK")
        return 2
    status = feature_status(f, feature_members(db, f))
    if status != "ready":
        db.execute("ROLLBACK")
        print(f"{feature_name(f)} is {status}, not ready: every member ticket must be approved against the "
              f"current contract (jks feature show {feature_name(f)})", file=sys.stderr)
        return 3
    db.execute("UPDATE features SET closed=1, updated_at=? WHERE id=?", (now(), f["id"]))
    db.execute("COMMIT")
    print(f"{feature_name(f)} done")
    return 0


def cmd_feature_contract(db, a):
    """The contract a ticket's run is held to, as JSON; {} when the ticket is in no feature."""
    project, _, task = a.ref.partition("/")
    t = db.execute("SELECT * FROM tasks WHERE project=? AND task=?", (project, task)).fetchone()
    if not t or not t["feature"]:
        print("{}")
        return 0
    err = no_snapshot(db, t)
    if err:
        print(err, file=sys.stderr)
        return 3
    fid = int(t["feature"][2:])
    f = db.execute("SELECT * FROM features WHERE id=?", (fid,)).fetchone()
    dest = contract_dir(f)
    if a.copy:
        try:
            with feature_lock(os.path.dirname(dest), exclusive=False):
                f = db.execute("SELECT * FROM features WHERE id=?", (fid,)).fetchone()
                copy_contract_readonly(dest, a.copy)
        except OSError as e:
            print(f"cannot copy contract {feature_name(f)}: {e}", file=sys.stderr)
            return 1
    print(json.dumps({"feature": feature_name(f), "hash": f["hash"], "dir": dest}))
    return 0


def cmd_feature_approved(db, a):
    project, _, task = a.ref.partition("/")
    n = db.execute("UPDATE tasks SET approved_hash=? WHERE project=? AND task=? AND feature IS NOT NULL",
                   (a.hash, project, task)).rowcount
    if n:
        add_event(db, project, task, "contract", f"approved against {a.hash[:12]}")
    return 0


def cmd_feature_hash(db, a):
    print(contract_hash(a.dir))
    return 0


def main():
    p = argparse.ArgumentParser(prog="jks state")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run").add_subparsers(dest="run_cmd", required=True)
    s = run.add_parser("start")
    for name in ("project", "task", "role", "kind"):
        s.add_argument(f"--{name}", required=True)
    s.add_argument("--round", type=int, default=1)
    for name in ("pane", "worktree", "harness", "model", "stage"):
        s.add_argument(f"--{name}")
    s.add_argument("--pid", type=int)
    s.add_argument("--lease-sec", type=int, default=900)
    s.add_argument("--claim-task", action="store_true")
    s.set_defaults(fn=cmd_run_start)
    s = run.add_parser("adopt")
    s.add_argument("id", type=int)
    s.add_argument("--project", required=True)
    s.add_argument("--task", required=True)
    for name in ("pane", "worktree", "harness", "model"):
        s.add_argument(f"--{name}")
    s.add_argument("--pid", type=int)
    s.add_argument("--lease-sec", type=int, default=900)
    s.set_defaults(fn=cmd_run_adopt)
    s = run.add_parser("release")
    s.add_argument("id", type=int)
    s.add_argument("--restore-status", choices=STATUSES)
    s.add_argument("--reason")
    s.set_defaults(fn=cmd_run_release)
    s = run.add_parser("checkpoint")
    s.add_argument("id", type=int)
    s.add_argument("--conversation", required=True)
    s.add_argument("--harness")
    s.add_argument("--round", type=int)
    s.set_defaults(fn=cmd_run_checkpoint)
    s = run.add_parser("status")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_run_status)
    s = run.add_parser("finish")
    s.add_argument("id", type=int)
    s.add_argument("--result", required=True)
    s.add_argument("--evidence")
    s.add_argument("--cost", type=float)
    s.add_argument("--tokens-in", type=int)
    s.add_argument("--tokens-out", type=int)
    s.set_defaults(fn=cmd_run_finish)
    s = run.add_parser("usage")
    s.add_argument("id", type=int)
    s.add_argument("--cost", type=float)
    s.add_argument("--tokens-in", type=int)
    s.add_argument("--tokens-out", type=int)
    s.set_defaults(fn=cmd_run_usage)
    s = run.add_parser("prior-cost")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_run_prior_cost)
    s = run.add_parser("heartbeat")
    s.add_argument("id", type=int)
    s.add_argument("--lease-sec", type=int, default=900)
    s.set_defaults(fn=cmd_run_heartbeat)
    s = run.add_parser("stage")
    s.add_argument("id", type=int)
    s.add_argument("--stage", required=True)
    s.add_argument("--round", type=int)
    s.set_defaults(fn=cmd_run_stage)

    s = sub.add_parser("event")
    s.add_argument("--project", required=True)
    s.add_argument("--task")
    s.add_argument("--type", required=True)
    s.add_argument("--detail", required=True)
    s.add_argument("--evidence")
    s.add_argument("--kind")
    s.add_argument("--diagnostic")
    s.add_argument("--artifact")
    s.add_argument("--context")
    s.set_defaults(fn=cmd_event)

    s = sub.add_parser("refusals")
    for name in ("project", "task", "role", "round", "raw"):
        s.add_argument(f"--{name}", required=True)
    s.set_defaults(fn=cmd_refusals)

    s = sub.add_parser("escalate")
    s.add_argument("--project", required=True)
    s.add_argument("--task")
    s.add_argument("--question", required=True)
    s.add_argument("--kind")
    s.add_argument("--diagnostic")
    s.add_argument("--artifact")
    s.add_argument("--context")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_escalate)
    s = sub.add_parser("answer")
    s.add_argument("id", type=int)
    s.add_argument("--text", required=True)
    s.set_defaults(fn=cmd_answer)

    sub.add_parser("reconcile").set_defaults(fn=cmd_reconcile)
    s = sub.add_parser("board")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_board)
    s = sub.add_parser("report")
    s.add_argument("--hours", type=int, default=24)
    s.add_argument("--project")
    s.set_defaults(fn=cmd_report)
    s = sub.add_parser("watch")
    s.add_argument("--since", type=int, default=None)
    s.add_argument("--project")
    s.add_argument("--feature")
    s.add_argument("--types")
    s.add_argument("--json", action="store_true")
    s.add_argument("--once", action="store_true")
    s.add_argument("--interval", type=float, default=0.5)
    s.add_argument("--timeout", type=float, default=None)
    s.add_argument("--count", type=int, default=None)
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("projects")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_projects)

    orch = sub.add_parser("orch").add_subparsers(dest="orch_cmd", required=True)
    s = orch.add_parser("register")
    s.add_argument("--project", required=True)
    s.add_argument("--backend", choices=["hc", "herdr"], required=True)
    s.add_argument("--target", required=True)
    s.add_argument("--pid", type=int)
    s.set_defaults(fn=cmd_orch_register)
    s = orch.add_parser("lookup")
    s.add_argument("--project")
    s.add_argument("--feature")
    s.add_argument("--backend", choices=["hc", "herdr"])
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_orch_lookup)

    task = sub.add_parser("task").add_subparsers(dest="task_cmd", required=True)
    s = task.add_parser("add")
    s.add_argument("--project", required=True)
    s.add_argument("--task", required=True)
    s.add_argument("--title")
    s.add_argument("--status", choices=["draft", "queued"], default="draft")
    s.add_argument("--priority", type=int, choices=[1, 2, 3], default=2)
    s.add_argument("--repo-dir")
    s.set_defaults(fn=cmd_task_add)
    s = task.add_parser("set")
    s.add_argument("ref")
    s.add_argument("--status", choices=STATUSES)
    s.add_argument("--priority", type=int, choices=[1, 2, 3])
    s.add_argument("--title")
    s.add_argument("--detail")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_task_set)
    s = task.add_parser("note")
    s.add_argument("ref")
    s.add_argument("--text")
    s.add_argument("--clear", action="store_true")
    s.add_argument("--replace", action="store_true")
    s.set_defaults(fn=cmd_task_note)
    s = task.add_parser("retry")
    s.add_argument("ref")
    s.add_argument("--text")
    s.add_argument("--review", action="store_true")
    s.add_argument("--fresh", action="store_true")
    s.set_defaults(fn=cmd_task_retry)
    s = task.add_parser("checkpoint")
    s.add_argument("ref")
    s.add_argument("--clear", action="store_true")
    s.set_defaults(fn=cmd_task_checkpoint)
    s = task.add_parser("pause")
    s.add_argument("ref")
    s.add_argument("--reason")
    s.set_defaults(fn=cmd_task_pause)
    s = task.add_parser("unpause")
    s.add_argument("ref")
    s.add_argument("--text")
    s.add_argument("--fresh", action="store_true")
    s.set_defaults(fn=cmd_task_unpause)
    s = task.add_parser("resume")
    s.add_argument("ref")
    s.add_argument("--clear", action="store_true")
    s.set_defaults(fn=cmd_task_resume)
    s = task.add_parser("seen")
    s.add_argument("ref")
    s.set_defaults(fn=cmd_task_seen)
    s = task.add_parser("list")
    s.add_argument("--status")
    s.add_argument("--project")
    s.add_argument("--feature")
    s.add_argument("--query")
    s.add_argument("--limit", type=int, default=200)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_task_list)
    s = task.add_parser("counts")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_task_counts)
    s = task.add_parser("next")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_task_next)
    s = task.add_parser("show")
    s.add_argument("ref")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_task_show)

    feature = sub.add_parser("feature").add_subparsers(dest="feature_cmd", required=True)
    s = feature.add_parser("new")
    s.add_argument("title")
    s.set_defaults(fn=cmd_feature_new)
    s = feature.add_parser("add")
    s.add_argument("feature")
    s.add_argument("ref")
    s.set_defaults(fn=cmd_feature_add)
    s = feature.add_parser("snapshot")
    s.add_argument("feature")
    s.add_argument("paths", nargs="+")
    s.set_defaults(fn=cmd_feature_snapshot)
    for name, fn in (("show", cmd_feature_show), ("close", cmd_feature_close)):
        s = feature.add_parser(name)
        s.add_argument("feature")
        if name == "show":
            s.add_argument("--json", action="store_true")
        s.set_defaults(fn=fn)
    s = feature.add_parser("list")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_feature_list)
    s = feature.add_parser("contract")
    s.add_argument("ref")
    s.add_argument("--copy")
    s.set_defaults(fn=cmd_feature_contract)
    s = feature.add_parser("approved")
    s.add_argument("ref")
    s.add_argument("--hash", required=True)
    s.set_defaults(fn=cmd_feature_approved)
    s = feature.add_parser("hash")
    s.add_argument("dir")
    s.set_defaults(fn=cmd_feature_hash)

    a = p.parse_args()
    sys.exit(a.fn(connect(), a))


if __name__ == "__main__":
    main()
