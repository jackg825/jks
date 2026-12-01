use crate::paths::RuntimeEnv;
use crate::timeutil::now_epoch;
use rusqlite::{params, Connection, OptionalExtension};
use serde::Serialize;
use std::collections::HashSet;
use std::fs;
use std::process::Command;
use std::time::Duration;

pub const STATUSES: &[&str] = &[
    "draft",
    "queued",
    "running",
    "paused",
    "needs_you",
    "review",
    "done",
    "cancelled",
];

const SCHEMA: &str = r#"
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
  backend TEXT NOT NULL, target TEXT NOT NULL, pid INTEGER, updated_at INTEGER NOT NULL,
  updated_ns INTEGER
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
"#;

const MIGRATE: &[(&str, &[(&str, &str)])] = &[
    (
        "runs",
        &[
            ("stage", "TEXT"),
            ("stage_at", "INTEGER"),
            ("tokens_in", "INTEGER"),
            ("tokens_out", "INTEGER"),
            ("pid", "INTEGER"),
            ("conversation_id", "TEXT"),
        ],
    ),
    (
        "tasks",
        &[
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("status", "TEXT NOT NULL DEFAULT 'draft'"),
            ("priority", "INTEGER NOT NULL DEFAULT 2"),
            ("repo_dir", "TEXT"),
            ("note", "TEXT"),
            ("created_at", "INTEGER NOT NULL DEFAULT 0"),
            ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
            ("seen_at", "INTEGER"),
            ("resume_at", "TEXT"),
            ("feature", "TEXT"),
            ("approved_hash", "TEXT"),
            ("conv_id", "TEXT"),
            ("conv_harness", "TEXT"),
            ("conv_round", "INTEGER"),
        ],
    ),
    ("events", &[("kind", "TEXT"), ("diagnostic", "TEXT")]),
    (
        "escalations",
        &[
            ("kind", "TEXT"),
            ("diagnostic", "TEXT"),
            ("artifact_path", "TEXT"),
        ],
    ),
    ("orchestrators", &[("updated_ns", "INTEGER")]),
];

pub fn connect(env: &RuntimeEnv) -> rusqlite::Result<Connection> {
    if let Err(e) = fs::create_dir_all(&env.home) {
        return Err(rusqlite::Error::ToSqlConversionFailure(Box::new(e)));
    }
    let db = Connection::open(env.db_path())?;
    db.busy_timeout(Duration::from_secs(30))?;
    let _: String = db.query_row("PRAGMA journal_mode=WAL", [], |r| r.get(0))?;
    db.execute_batch(SCHEMA)?;
    for (table, cols) in MIGRATE {
        let mut stmt = db.prepare(&format!("PRAGMA table_info({table})"))?;
        let have: HashSet<String> = stmt
            .query_map([], |r| r.get::<_, String>(1))?
            .filter_map(Result::ok)
            .collect();
        for (col, kind) in *cols {
            if !have.contains(*col) {
                let res = db.execute(&format!("ALTER TABLE {table} ADD COLUMN {col} {kind}"), []);
                if let Err(e) = res {
                    if !e.to_string().contains("duplicate column") {
                        return Err(e);
                    }
                }
            }
        }
    }
    db.execute(
        "CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status, priority, created_at)",
        [],
    )?;
    db.execute(
        "INSERT OR IGNORE INTO tasks(project, task, title, status, priority, repo_dir, created_at, updated_at) \
         SELECT r.project, r.task, '', \
         CASE WHEN r.state = 'active' THEN 'running' \
              WHEN r.result = 'approved' THEN 'review' \
              WHEN r.result = 'needs_human' THEN 'needs_you' \
              ELSE 'done' END, \
         2, NULL, r.started_at, COALESCE(r.ended_at, r.started_at) \
         FROM runs r WHERE r.id IN (SELECT MAX(id) FROM runs GROUP BY project, task) \
         AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.project = r.project AND t.task = r.task)",
        [],
    )?;
    Ok(db)
}

#[derive(Clone, Debug, Serialize)]
pub struct RunRow {
    pub id: i64,
    pub project: String,
    pub task: String,
    pub role: String,
    pub kind: String,
    pub round: i64,
    pub state: String,
    pub pane: Option<String>,
    pub worktree: Option<String>,
    pub harness: Option<String>,
    pub model: Option<String>,
    pub started_at: i64,
    pub lease_until: i64,
    pub ended_at: Option<i64>,
    pub result: Option<String>,
    pub cost_usd: Option<f64>,
    pub stage: Option<String>,
    pub stage_at: Option<i64>,
    pub tokens_in: Option<i64>,
    pub tokens_out: Option<i64>,
    pub pid: Option<i64>,
    pub conversation_id: Option<String>,
}

impl RunRow {
    pub const SELECT_COLS: &'static str =
        "id, project, task, role, kind, round, state, pane, worktree, harness, model, \
         started_at, lease_until, ended_at, result, cost_usd, stage, stage_at, \
         tokens_in, tokens_out, pid, conversation_id";

    pub fn from_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            id: r.get(0)?,
            project: r.get(1)?,
            task: r.get(2)?,
            role: r.get(3)?,
            kind: r.get(4)?,
            round: r.get(5)?,
            state: r.get(6)?,
            pane: r.get(7)?,
            worktree: r.get(8)?,
            harness: r.get(9)?,
            model: r.get(10)?,
            started_at: r.get(11)?,
            lease_until: r.get(12)?,
            ended_at: r.get(13)?,
            result: r.get(14)?,
            cost_usd: r.get(15)?,
            stage: r.get(16)?,
            stage_at: r.get(17)?,
            tokens_in: r.get(18)?,
            tokens_out: r.get(19)?,
            pid: r.get(20)?,
            conversation_id: r.get(21)?,
        })
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct TaskRow {
    pub id: i64,
    pub project: String,
    pub task: String,
    pub title: String,
    pub status: String,
    pub priority: i64,
    pub repo_dir: Option<String>,
    pub note: Option<String>,
    pub created_at: i64,
    pub updated_at: i64,
    pub seen_at: Option<i64>,
    pub resume_at: Option<String>,
    pub feature: Option<String>,
    pub approved_hash: Option<String>,
    pub conv_id: Option<String>,
    pub conv_harness: Option<String>,
    pub conv_round: Option<i64>,
}

impl TaskRow {
    pub const SELECT_COLS: &'static str =
        "id, project, task, title, status, priority, repo_dir, note, created_at, updated_at, \
         seen_at, resume_at, feature, approved_hash, conv_id, conv_harness, conv_round";

    pub fn from_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            id: r.get(0)?,
            project: r.get(1)?,
            task: r.get(2)?,
            title: r.get(3)?,
            status: r.get(4)?,
            priority: r.get(5)?,
            repo_dir: r.get(6)?,
            note: r.get(7)?,
            created_at: r.get(8)?,
            updated_at: r.get(9)?,
            seen_at: r.get(10)?,
            resume_at: r.get(11)?,
            feature: r.get(12)?,
            approved_hash: r.get(13)?,
            conv_id: r.get(14)?,
            conv_harness: r.get(15)?,
            conv_round: r.get(16)?,
        })
    }

    pub fn ref_str(&self) -> String {
        format!("{}/{}", self.project, self.task)
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct EventRow {
    pub id: i64,
    pub at: i64,
    pub project: String,
    pub task: Option<String>,
    #[serde(rename = "type")]
    pub event_type: String,
    pub detail: Option<String>,
    pub evidence: Option<String>,
    pub kind: Option<String>,
    pub diagnostic: Option<String>,
}

impl EventRow {
    pub const SELECT_COLS: &'static str =
        "id, at, project, task, type, detail, evidence, kind, diagnostic";

    pub fn from_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            id: r.get(0)?,
            at: r.get(1)?,
            project: r.get(2)?,
            task: r.get(3)?,
            event_type: r.get(4)?,
            detail: r.get(5)?,
            evidence: r.get(6)?,
            kind: r.get(7)?,
            diagnostic: r.get(8)?,
        })
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct EscalationRow {
    pub id: i64,
    pub at: i64,
    pub project: String,
    pub task: Option<String>,
    pub question: String,
    pub answer: Option<String>,
    pub answered_at: Option<i64>,
    pub kind: Option<String>,
    pub diagnostic: Option<String>,
    pub artifact_path: Option<String>,
}

impl EscalationRow {
    pub const SELECT_COLS: &'static str =
        "id, at, project, task, question, answer, answered_at, kind, diagnostic, artifact_path";

    pub fn from_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            id: r.get(0)?,
            at: r.get(1)?,
            project: r.get(2)?,
            task: r.get(3)?,
            question: r.get(4)?,
            answer: r.get(5)?,
            answered_at: r.get(6)?,
            kind: r.get(7)?,
            diagnostic: r.get(8)?,
            artifact_path: r.get(9)?,
        })
    }
}

pub fn status_event(status: &str) -> &'static str {
    match status {
        "queued" => "queued",
        "paused" => "paused",
        "cancelled" => "cancelled",
        "done" => "closed",
        _ => "status",
    }
}

pub fn transition_allowed(from: &str, to: &str) -> bool {
    match from {
        "draft" => matches!(to, "queued" | "cancelled"),
        "queued" => matches!(to, "draft" | "paused" | "cancelled" | "running"),
        "running" => matches!(to, "needs_you" | "review" | "queued" | "paused" | "cancelled"),
        "paused" => matches!(to, "queued" | "cancelled"),
        "needs_you" => matches!(to, "queued" | "cancelled"),
        "review" => matches!(to, "done" | "queued" | "cancelled"),
        "done" => matches!(to, "cancelled"),
        "cancelled" => matches!(to, "draft"),
        _ => false,
    }
}

pub fn add_event(
    db: &Connection,
    project: &str,
    task: Option<&str>,
    kind: &str,
    detail: &str,
    evidence: Option<&str>,
    failure_kind: Option<&str>,
    diagnostic: Option<&str>,
) -> rusqlite::Result<()> {
    db.execute(
        "INSERT INTO events(at, project, task, type, detail, evidence, kind, diagnostic) VALUES (?,?,?,?,?,?,?,?)",
        params![
            now_epoch(),
            project,
            task,
            kind,
            detail,
            evidence,
            failure_kind,
            diagnostic
        ],
    )?;
    Ok(())
}

pub fn set_status(
    db: &Connection,
    t: &TaskRow,
    status: &str,
    detail: Option<&str>,
) -> rusqlite::Result<()> {
    db.execute(
        "UPDATE tasks SET status=?, updated_at=? WHERE id=?",
        params![status, now_epoch(), t.id],
    )?;
    let msg = match detail.filter(|d| !d.is_empty()) {
        Some(d) => format!("{} -> {status}: {d}", t.status),
        None => format!("{} -> {status}", t.status),
    };
    add_event(
        db,
        &t.project,
        Some(&t.task),
        status_event(status),
        &msg,
        None,
        None,
        None,
    )
}

pub fn has_active_run(db: &Connection, project: &str, task: &str) -> rusqlite::Result<bool> {
    let found: Option<i64> = db
        .query_row(
            "SELECT 1 FROM runs WHERE state='active' AND project=? AND task=?",
            params![project, task],
            |r| r.get(0),
        )
        .optional()?;
    Ok(found.is_some())
}

pub fn expire(db: &Connection) -> rusqlite::Result<Vec<RunRow>> {
    let now = now_epoch();
    let mut stmt = db.prepare(&format!(
        "SELECT {} FROM runs WHERE state='active' AND lease_until < ?",
        RunRow::SELECT_COLS
    ))?;
    let rows: Vec<RunRow> = stmt
        .query_map(params![now], RunRow::from_row)?
        .collect::<Result<_, _>>()?;
    for r in &rows {
        let t_now = now_epoch();
        db.execute(
            "UPDATE runs SET state='interrupted', ended_at=?, result='lease expired' WHERE id=?",
            params![t_now, r.id],
        )?;
        add_event(
            db,
            &r.project,
            Some(&r.task),
            "interrupted",
            &format!("run {} {} lease expired", r.id, r.role),
            None,
            Some("interrupted"),
            None,
        )?;
        let t = db
            .query_row(
                &format!(
                    "SELECT {} FROM tasks WHERE project=? AND task=? AND status='running'",
                    TaskRow::SELECT_COLS
                ),
                params![r.project, r.task],
                TaskRow::from_row,
            )
            .optional()?;
        if let Some(t) = t {
            if !has_active_run(db, &t.project, &t.task)? {
                let q = format!(
                    "run {} was interrupted (its lease ran out). Run 'jks retry {}' to continue: the worker picks up from the work on the branch.",
                    r.id,
                    t.ref_str()
                );
                db.execute(
                    "INSERT INTO escalations(at, project, task, question, kind) VALUES (?,?,?,?,?)",
                    params![now_epoch(), t.project, t.task, q, "interrupted"],
                )?;
                add_event(
                    db,
                    &t.project,
                    Some(&t.task),
                    "escalated",
                    &q,
                    None,
                    Some("interrupted"),
                    None,
                )?;
                set_status(db, &t, "needs_you", Some(&format!("run {} interrupted", r.id)))?;
            }
        }
    }
    Ok(rows)
}

#[derive(Debug)]
pub struct JksProcInfo {
    pub pgid: Option<i32>,
}

#[cfg(target_os = "macos")]
fn inspect_pid_argv_native(pid: i32) -> Option<Option<(Option<i32>, Vec<String>)>> {
    // Check process existence first.
    if unsafe { libc::kill(pid, 0) } != 0 {
        let err = std::io::Error::last_os_error();
        if err.raw_os_error() == Some(libc::ESRCH) {
            return Some(None);
        }
        return None;
    }
    let mut mib: [libc::c_int; 3] = [libc::CTL_KERN, libc::KERN_PROCARGS2, pid];
    let mut size: libc::size_t = 0;
    let rc = unsafe {
        libc::sysctl(
            mib.as_mut_ptr(),
            3,
            std::ptr::null_mut(),
            &mut size,
            std::ptr::null_mut(),
            0,
        )
    };
    if rc != 0 || size < 4 {
        // Zombies and exited processes fail KERN_PROCARGS2 with EINVAL/ESRCH.
        return Some(None);
    }
    let mut buf = vec![0u8; size];
    let rc2 = unsafe {
        libc::sysctl(
            mib.as_mut_ptr(),
            3,
            buf.as_mut_ptr() as *mut libc::c_void,
            &mut size,
            std::ptr::null_mut(),
            0,
        )
    };
    if rc2 != 0 || size < 4 {
        return Some(None);
    }
    buf.truncate(size);
    let argc = i32::from_ne_bytes([buf[0], buf[1], buf[2], buf[3]]);
    if argc <= 0 {
        return Some(None);
    }
    let mut pos = 4usize;
    while pos < buf.len() && buf[pos] != 0 {
        pos += 1;
    }
    while pos < buf.len() && buf[pos] == 0 {
        pos += 1;
    }
    let mut argv = Vec::new();
    for _ in 0..argc {
        if pos >= buf.len() {
            break;
        }
        let start = pos;
        while pos < buf.len() && buf[pos] != 0 {
            pos += 1;
        }
        if let Ok(arg) = std::str::from_utf8(&buf[start..pos]) {
            argv.push(arg.to_string());
        }
        pos += 1;
    }
    let pgid_raw = unsafe { libc::getpgid(pid) };
    let pgid = if pgid_raw > 0 { Some(pgid_raw) } else { None };
    Some(Some((pgid, argv)))
}

#[cfg(target_os = "linux")]
fn inspect_pid_argv_native(pid: i32) -> Option<Option<(Option<i32>, Vec<String>)>> {
    let stat = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let rparen = stat.rfind(')')?;
    let after = stat[rparen + 1..].trim_start();
    let mut fields = after.split_whitespace();
    let state = fields.next()?;
    if state.starts_with('Z') {
        return Some(None);
    }
    let _ppid = fields.next();
    let pgid = fields.next().and_then(|s| s.parse::<i32>().ok());
    let cmdline = fs::read(format!("/proc/{pid}/cmdline")).ok()?;
    let argv: Vec<String> = cmdline
        .split(|&b| b == 0)
        .filter(|s| !s.is_empty())
        .filter_map(|s| std::str::from_utf8(s).ok().map(str::to_string))
        .collect();
    Some(Some((pgid, argv)))
}

#[cfg(not(any(target_os = "macos", target_os = "linux")))]
fn inspect_pid_argv_native(_pid: i32) -> Option<Option<(Option<i32>, Vec<String>)>> {
    None
}

fn inspect_pid_matching<F>(pid: i64, matches_argv: F, matches_cmd: impl Fn(&str) -> bool) -> Option<JksProcInfo>
where
    F: Fn(&[String]) -> bool,
{
    if pid <= 1 || pid == std::process::id() as i64 {
        return None;
    }
    if let Ok(pid_i32) = i32::try_from(pid) {
        if let Some(res) = inspect_pid_argv_native(pid_i32) {
            return res.and_then(|(pgid, argv)| {
                if matches_argv(&argv) {
                    Some(JksProcInfo { pgid })
                } else {
                    None
                }
            });
        }
    }
    let out = Command::new("ps")
        .args(["-p", &pid.to_string(), "-o", "pgid=,stat=,command="])
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let s = text.trim();
    let pgid_end = s.find(char::is_whitespace)?;
    let pgid_str = &s[..pgid_end];
    let s = s[pgid_end..].trim_start();
    let stat_end = s.find(char::is_whitespace)?;
    let stat = &s[..stat_end];
    let cmd = s[stat_end..].trim_start();
    if stat.starts_with('Z') || !matches_cmd(cmd) {
        return None;
    }
    let pgid = pgid_str.parse::<i32>().ok();
    Some(JksProcInfo { pgid })
}

/// Returns `Some(info)` if `pid` is a live, non-zombie jks `run-task` process.
pub fn inspect_jks_pid(pid: i64) -> Option<JksProcInfo> {
    inspect_pid_matching(
        pid,
        |argv| argv.iter().any(|a| a.contains("run-task")),
        |cmd| cmd.contains("run-task"),
    )
}

/// Returns `true` if `pid` is a live, non-zombie `jks-core daemon` process.
pub fn pid_is_jksd(pid: i64) -> bool {
    inspect_pid_matching(
        pid,
        |argv| {
            let has_bin = argv.first().map(|a| a.contains("jks-core")).unwrap_or(false);
            let has_daemon = argv.iter().any(|a| a == "daemon");
            has_bin && has_daemon
        },
        |cmd| cmd.contains("jks-core") && cmd.contains("daemon"),
    )
    .is_some()
}

pub fn pid_is_jks(pid: i64) -> bool {
    inspect_jks_pid(pid).is_some()
}

/// Signals a jks run-task process. When `pid` is the leader of its own process group (`pgid == pid`),
/// uses `killpg` to cleanly terminate the whole process group (Issue #7) so children do not orphan.
pub fn signal_jks_pid(pid: i64) -> bool {
    let info = match inspect_jks_pid(pid) {
        Some(i) => i,
        None => return false,
    };
    let pid_i32 = match i32::try_from(pid) {
        Ok(p) => p,
        Err(_) => return false,
    };
    let my_pgid = unsafe { libc::getpgrp() };
    let rc = if info.pgid == Some(pid_i32) && pid_i32 != my_pgid {
        unsafe { libc::killpg(pid_i32, libc::SIGTERM) }
    } else {
        unsafe { libc::kill(pid_i32, libc::SIGTERM) }
    };
    rc == 0
}
