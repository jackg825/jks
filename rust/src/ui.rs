use crate::guard::resolve_realpath;
use crate::paths::RuntimeEnv;
use crate::state::CmdOutput;
use crate::timeutil::{local_date_window_14, local_midnight, now_epoch};
use rusqlite::types::Value as SqlVal;
use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

const HIST_WINDOW: &[(Option<i64>, &str)] = &[
    (Some(86400), "24h"),
    (Some(7 * 86400), "7d"),
    (Some(30 * 86400), "30d"),
    (None, "全部"),
];

const TASK_COLS: &[&str] = &[
    "id",
    "project",
    "task",
    "title",
    "status",
    "priority",
    "repo_dir",
    "note",
    "created_at",
    "updated_at",
    "seen_at",
];
const RUN_COLS: &[&str] = &[
    "id",
    "project",
    "task",
    "role",
    "kind",
    "round",
    "state",
    "pane",
    "worktree",
    "harness",
    "model",
    "started_at",
    "lease_until",
    "ended_at",
    "result",
    "cost_usd",
    "stage",
    "stage_at",
];
const ESC_COLS: &[&str] = &[
    "id",
    "at",
    "project",
    "task",
    "question",
    "answer",
    "answered_at",
    "kind",
    "diagnostic",
    "artifact_path",
];

const ROW_COLS: &str = "t.id, t.project, t.task, t.title, t.status, t.priority, t.repo_dir, t.note, \
    t.created_at, t.updated_at, t.seen_at, r.id AS run_id, r.stage, r.stage_at, r.round, \
    r.state AS run_state, r.result, r.harness, r.model, r.worktree, r.started_at AS run_started, \
    r.ended_at AS run_ended, r.lease_until, r.pane, \
    e.id AS esc_id, e.at AS esc_at, e.question, e.kind AS esc_kind, e.diagnostic AS esc_diagnostic, \
    e.artifact_path AS esc_artifact";

const REF_EXPR: &str = "t.project || '/' || t.task";

pub const USAGE: &str = "usage: jks ui snapshot [0|1|2|3] [--repo DIR] | jks ui detail <project/task>";

fn limit_for(key: &str) -> i64 {
    match key {
        "needs" | "review" | "running" => 50,
        "recent" => 5,
        "backlog" | "history" => 100,
        _ => 50,
    }
}

fn abbr_stage(stage: &str) -> &str {
    match stage {
        "starting" => "start",
        "prepare" => "prep",
        "worker" => "work",
        "checks" => "chk",
        "review" => "rev",
        "approved" => "appr",
        "needs_human" => "ask",
        other => other,
    }
}

fn round_text(round: Option<i64>, max_rounds: Option<i64>) -> String {
    match round {
        Some(n) if n > 0 => match max_rounds {
            Some(m) if m > 0 => format!("r{n}/{m}"),
            _ => format!("r{n}"),
        },
        _ => String::new(),
    }
}

fn stage_text(status: &str, stage: Option<&str>, run_state: Option<&str>, round: Option<i64>, max_rounds: Option<i64>) -> String {
    if status == "cancelled" {
        return "cncl".to_string();
    }
    let st = match stage.filter(|s| !s.is_empty()) {
        Some(s) => s,
        None if run_state == Some("interrupted") => "intr",
        None => "",
    };
    let s = abbr_stage(st);
    let r = round_text(round, max_rounds);
    match (s.is_empty(), r.is_empty()) {
        (true, true) => String::new(),
        (false, true) => s.to_string(),
        (true, false) => r,
        (false, false) => format!("{s} {r}"),
    }
}

fn first_nonzero(vals: &[Option<i64>]) -> Option<i64> {
    vals.iter().copied().flatten().find(|&v| v != 0)
}

fn age_of(row: &UiRow, now: i64) -> Option<i64> {
    let ts = match row.status.as_deref() {
        Some("running") => first_nonzero(&[row.stage_at, row.run_started, row.updated_at]),
        Some("needs_you") => first_nonzero(&[row.esc_at, row.updated_at]),
        Some("draft" | "queued") => first_nonzero(&[row.created_at, row.updated_at]),
        _ => first_nonzero(&[row.updated_at]),
    };
    ts.map(|t| now - t)
}

fn read_max_rounds(worktree: Option<&str>, task: Option<&str>) -> Option<i64> {
    let wt = worktree.filter(|s| !s.is_empty())?;
    let task = task.filter(|s| !s.is_empty())?;
    let path = Path::new(wt)
        .join(".jks")
        .join("tasks")
        .join(task)
        .join("task.json");
    let raw = fs::read_to_string(path).ok()?;
    let val: Value = serde_json::from_str(&raw).ok()?;
    let n = val.get("limits")?.get("max_rounds")?.as_i64()?;
    if n > 0 { Some(n) } else { None }
}

#[derive(Debug, Clone)]
struct UiRow {
    project: Option<String>,
    task: Option<String>,
    title: Option<String>,
    status: Option<String>,
    priority: Option<i64>,
    repo_dir: Option<String>,
    note: Option<String>,
    created_at: Option<i64>,
    updated_at: Option<i64>,
    stage: Option<String>,
    stage_at: Option<i64>,
    round: Option<i64>,
    run_state: Option<String>,
    result: Option<String>,
    harness: Option<String>,
    model: Option<String>,
    worktree: Option<String>,
    run_started: Option<i64>,
    pane: Option<String>,
    esc_id: Option<i64>,
    esc_at: Option<i64>,
    question: Option<String>,
    esc_kind: Option<String>,
    esc_diagnostic: Option<String>,
    esc_artifact: Option<String>,
    max_rounds: Option<i64>,
}

impl UiRow {
    fn from_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Self> {
        let project: Option<String> = r.get("project")?;
        let task: Option<String> = r.get("task")?;
        let worktree: Option<String> = r.get("worktree")?;
        let max_rounds = read_max_rounds(worktree.as_deref(), task.as_deref());
        Ok(Self {
            project,
            task,
            title: r.get("title")?,
            status: r.get("status")?,
            priority: r.get("priority")?,
            repo_dir: r.get("repo_dir")?,
            note: r.get("note")?,
            created_at: r.get("created_at")?,
            updated_at: r.get("updated_at")?,
            stage: r.get("stage")?,
            stage_at: r.get("stage_at")?,
            round: r.get("round")?,
            run_state: r.get("run_state")?,
            result: r.get("result")?,
            harness: r.get("harness")?,
            model: r.get("model")?,
            worktree,
            run_started: r.get("run_started")?,
            pane: r.get("pane")?,
            esc_id: r.get("esc_id")?,
            esc_at: r.get("esc_at")?,
            question: r.get("question")?,
            esc_kind: r.get("esc_kind")?,
            esc_diagnostic: r.get("esc_diagnostic")?,
            esc_artifact: r.get("esc_artifact")?,
            max_rounds,
        })
    }

    fn ref_str(&self) -> String {
        format!(
            "{}/{}",
            self.project.as_deref().unwrap_or("?"),
            self.task.as_deref().unwrap_or("?")
        )
    }

    fn to_slim(&self, now: i64) -> Map<String, Value> {
        let status_str = self.status.as_deref().unwrap_or("");
        let mut m = Map::new();
        m.insert("ref".into(), json!(self.ref_str()));
        m.insert("project".into(), json!(self.project));
        m.insert("task".into(), json!(self.task));
        m.insert("title".into(), json!(self.title.as_deref().unwrap_or("")));
        m.insert("status".into(), json!(self.status));
        m.insert(
            "priority".into(),
            json!(self.priority.filter(|&p| p != 0).unwrap_or(2)),
        );
        m.insert(
            "stage".into(),
            json!(stage_text(
                status_str,
                self.stage.as_deref(),
                self.run_state.as_deref(),
                self.round,
                self.max_rounds
            )),
        );
        m.insert("age".into(), json!(age_of(self, now)));
        m.insert("round".into(), json!(self.round));
        m.insert("max_rounds".into(), json!(self.max_rounds));
        m.insert("question".into(), json!(self.question));
        m.insert("esc_id".into(), json!(self.esc_id));
        m.insert("esc_kind".into(), json!(self.esc_kind));
        m.insert("note".into(), json!(self.note));
        m.insert("repo_dir".into(), json!(self.repo_dir));
        m.insert("result".into(), json!(self.result));
        m.insert("state".into(), json!(self.run_state));
        m.insert("pane".into(), json!(self.pane));
        m
    }
}

struct SectionSpec {
    key: &'static str,
    cond: String,
    args: Vec<SqlVal>,
    order: Vec<String>,
}

fn sections_for(now: i64) -> Vec<SectionSpec> {
    let unseen = "(t.seen_at IS NULL OR t.seen_at < COALESCE(t.updated_at, 0))";
    vec![
        SectionSpec {
            key: "needs",
            cond: "t.status = 'needs_you'".into(),
            args: vec![],
            order: vec!["COALESCE(e.at, t.updated_at, 0)".into(), REF_EXPR.into()],
        },
        SectionSpec {
            key: "review",
            cond: format!("t.status = 'review' AND {unseen}"),
            args: vec![],
            order: vec!["COALESCE(t.updated_at, 0)".into(), REF_EXPR.into()],
        },
        SectionSpec {
            key: "running",
            cond: "t.status = 'running'".into(),
            args: vec![],
            order: vec![
                "COALESCE(r.stage_at, r.started_at, t.updated_at, 0)".into(),
                REF_EXPR.into(),
            ],
        },
        SectionSpec {
            key: "recent",
            cond: format!(
                "((t.status IN ('done', 'cancelled') AND {unseen} AND COALESCE(t.updated_at, 0) >= ?) \
                 OR (t.status = 'review' AND NOT {unseen}))"
            ),
            args: vec![SqlVal::Integer(now - 86400)],
            order: vec!["-COALESCE(t.updated_at, 0)".into(), REF_EXPR.into()],
        },
        SectionSpec {
            key: "backlog",
            cond: "t.status IN ('draft', 'queued', 'paused')".into(),
            args: vec![],
            order: vec![
                "COALESCE(t.priority, 2)".into(),
                "CASE t.status WHEN 'queued' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END".into(),
                "COALESCE(t.created_at, 0)".into(),
                REF_EXPR.into(),
            ],
        },
        SectionSpec {
            key: "history",
            cond: "t.status IN ('done', 'cancelled')".into(),
            args: vec![],
            order: vec![
                "-COALESCE(t.updated_at, r.ended_at, 0)".into(),
                REF_EXPR.into(),
            ],
        },
    ]
}

struct ReadStore {
    db: Option<Connection>,
    mode: &'static str,
    cols: HashMap<String, HashSet<String>>,
    frm: String,
    error: Option<String>,
}

impl ReadStore {
    fn open(path: &Path) -> Self {
        let mut s = Self {
            db: None,
            mode: "none",
            cols: HashMap::new(),
            frm: String::new(),
            error: None,
        };
        if !path.exists() {
            s.mode = "missing";
            return s;
        }
        let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
        let db = match Connection::open_with_flags(path, flags) {
            Ok(d) => d,
            Err(e) => {
                s.error = Some(e.to_string());
                s.mode = "error";
                return s;
            }
        };
        let _ = db.busy_timeout(std::time::Duration::from_secs(1));
        let _ = db.execute_batch("PRAGMA temp_store=MEMORY");
        s.db = Some(db);
        s.reload();
        s
    }

    fn ready(&self) -> bool {
        self.db.is_some() && matches!(self.mode, "tasks" | "runs")
    }

    fn has(&self, table: &str, col: Option<&str>) -> bool {
        match self.cols.get(table) {
            Some(set) if !set.is_empty() => match col {
                None => true,
                Some(c) => set.contains(c),
            },
            _ => false,
        }
    }

    fn sel(&self, table: &str, wanted: &[&str]) -> String {
        let empty = HashSet::new();
        let have = self.cols.get(table).unwrap_or(&empty);
        wanted
            .iter()
            .map(|&c| {
                if have.contains(c) {
                    c.to_string()
                } else if c == "id" {
                    "rowid AS id".to_string()
                } else {
                    format!("NULL AS {c}")
                }
            })
            .collect::<Vec<_>>()
            .join(", ")
    }

    fn reload(&mut self) {
        let db = match self.db.take() {
            Some(d) => d,
            None => return,
        };
        self.cols.clear();
        let res = (|| -> rusqlite::Result<()> {
            for t in ["tasks", "runs", "escalations", "events"] {
                let mut stmt = db.prepare(&format!("PRAGMA main.table_info({t})"))?;
                let cols: HashSet<String> = stmt
                    .query_map([], |r| r.get::<_, String>(1))?
                    .filter_map(Result::ok)
                    .collect();
                if !cols.is_empty() {
                    self.cols.insert(t.to_string(), cols);
                }
            }
            db.execute_batch("DROP TABLE IF EXISTS temp.lr; DROP TABLE IF EXISTS temp.oe; DROP TABLE IF EXISTS temp.vt;")?;
            if self.has("runs", Some("project")) && self.has("runs", Some("task")) {
                db.execute(
                    &format!(
                        "CREATE TEMP TABLE lr AS SELECT {} FROM main.runs \
                         WHERE rowid IN (SELECT MAX(rowid) FROM main.runs GROUP BY project, task)",
                        self.sel("runs", RUN_COLS)
                    ),
                    [],
                )?;
            } else {
                db.execute(&format!("CREATE TEMP TABLE lr({})", RUN_COLS.join(", ")), [])?;
            }
            db.execute("CREATE INDEX temp.lr_pt ON lr(project, task)", [])?;

            if self.has("escalations", Some("project")) && self.has("escalations", Some("task")) {
                let mut conds = Vec::new();
                for c in ["answer", "answered_at"] {
                    if self.has("escalations", Some(c)) {
                        conds.push(format!("{c} IS NULL"));
                    }
                }
                let open_cond = if conds.is_empty() {
                    "1".to_string()
                } else {
                    conds.join(" AND ")
                };
                db.execute(
                    &format!(
                        "CREATE TEMP TABLE oe AS SELECT {} FROM main.escalations \
                         WHERE rowid IN (SELECT MAX(rowid) FROM main.escalations WHERE {open_cond} GROUP BY project, task)",
                        self.sel("escalations", ESC_COLS)
                    ),
                    [],
                )?;
            } else {
                db.execute(&format!("CREATE TEMP TABLE oe({})", ESC_COLS.join(", ")), [])?;
            }
            db.execute("CREATE INDEX temp.oe_pt ON oe(project, task)", [])?;

            let tsrc = if self.has("tasks", Some("project")) && self.has("tasks", Some("task")) {
                self.mode = "tasks";
                let sel = self
                    .sel("tasks", TASK_COLS)
                    .replace("NULL AS title", "task AS title");
                format!("(SELECT {sel} FROM main.tasks)")
            } else {
                self.mode = "runs";
                db.execute(
                    "CREATE TEMP TABLE vt AS SELECT lr.id AS id, lr.project AS project, lr.task AS task, lr.task AS title, \
                     CASE WHEN oe.id IS NOT NULL OR lr.result = 'needs_human' THEN 'needs_you' \
                          WHEN lr.state = 'active' THEN 'running' \
                          WHEN lr.result = 'approved' THEN 'review' ELSE 'done' END AS status, \
                     2 AS priority, NULL AS repo_dir, NULL AS note, lr.started_at AS created_at, \
                     COALESCE(lr.ended_at, lr.stage_at, lr.started_at) AS updated_at, NULL AS seen_at \
                     FROM lr LEFT JOIN oe ON oe.project = lr.project AND oe.task = lr.task",
                    [],
                )?;
                "temp.vt".to_string()
            };
            self.frm = format!(
                "{tsrc} t LEFT JOIN temp.lr r ON r.project = t.project AND r.task = t.task \
                 LEFT JOIN temp.oe e ON e.project = t.project AND e.task = t.task"
            );
            Ok(())
        })();
        match res {
            Ok(()) => self.db = Some(db),
            Err(e) => {
                self.error = Some(e.to_string());
                self.mode = "error";
            }
        }
    }

    fn counts(&self, now: i64) -> Value {
        if !self.ready() {
            return json!({"needs": 0, "running": 0, "today": 0, "cost": 0.0});
        }
        let db = self.db.as_ref().unwrap();
        let m = local_midnight(now);
        let (needs, running, today): (i64, i64, i64) = db
            .query_row(
                &format!(
                    "SELECT COALESCE(SUM(t.status = 'needs_you'), 0), \
                     COALESCE(SUM(t.status = 'running'), 0), \
                     COALESCE(SUM(r.result = 'approved' AND COALESCE(r.ended_at, t.updated_at, 0) >= ?), 0) \
                     FROM {}",
                    self.frm
                ),
                [m],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .unwrap_or((0, 0, 0));
        let mut cost = 0.0f64;
        if self.has("runs", Some("cost_usd"))
            && (self.has("runs", Some("started_at")) || self.has("runs", Some("ended_at")))
        {
            let tcol = if self.has("runs", Some("ended_at")) && self.has("runs", Some("started_at"))
            {
                "COALESCE(ended_at, started_at)"
            } else {
                "started_at"
            };
            cost = db
                .query_row(
                    &format!("SELECT COALESCE(SUM(cost_usd), 0.0) FROM main.runs WHERE {tcol} >= ?"),
                    [m],
                    |r| r.get(0),
                )
                .unwrap_or(0.0);
        }
        json!({"needs": needs, "running": running, "today": today, "cost": cost})
    }

    fn section_count(&self, s: &SectionSpec) -> i64 {
        if !self.ready() {
            return 0;
        }
        let db = self.db.as_ref().unwrap();
        let sql = format!("SELECT COUNT(*) FROM {} WHERE ({})", self.frm, s.cond);
        db.query_row(&sql, rusqlite::params_from_iter(s.args.iter()), |r| r.get(0))
            .unwrap_or(0)
    }

    fn section_rows(&self, s: &SectionSpec, limit: i64) -> Vec<UiRow> {
        if !self.ready() || limit <= 0 {
            return Vec::new();
        }
        let db = self.db.as_ref().unwrap();
        let sql = format!(
            "SELECT {ROW_COLS} FROM {} WHERE ({}) ORDER BY {} LIMIT ? OFFSET 0",
            self.frm,
            s.cond,
            s.order.join(", ")
        );
        let mut args = s.args.clone();
        args.push(SqlVal::Integer(limit));
        let mut stmt = match db.prepare(&sql) {
            Ok(st) => st,
            Err(_) => return Vec::new(),
        };
        stmt.query_map(rusqlite::params_from_iter(args.iter()), UiRow::from_row)
            .map(|iter| iter.filter_map(Result::ok).collect())
            .unwrap_or_default()
    }

    fn detail(&self, env: &RuntimeEnv, project: &str, task: &str, now: i64) -> Option<Value> {
        if !self.ready() {
            return None;
        }
        let db = self.db.as_ref().unwrap();
        let sql = format!(
            "SELECT {ROW_COLS} FROM {} WHERE t.project = ? AND t.task = ? LIMIT 1",
            self.frm
        );
        let row = db.query_row(&sql, [project, task], UiRow::from_row).ok()?;
        let cost_total: Option<f64> = if self.has("runs", Some("cost_usd")) {
            db.query_row(
                "SELECT SUM(cost_usd) FROM main.runs WHERE project = ? AND task = ?",
                [project, task],
                |r| r.get(0),
            )
            .ok()
            .flatten()
        } else {
            None
        };
        let mut events: Vec<Value> = Vec::new();
        if self.has("events", Some("project")) && self.has("events", Some("task")) {
            let sel = self.sel("events", &["id", "at", "type", "detail", "kind"]);
            let esql = format!(
                "SELECT {sel} FROM main.events WHERE project = ? AND task = ? ORDER BY rowid DESC LIMIT 8"
            );
            if let Ok(mut stmt) = db.prepare(&esql) {
                if let Ok(rows) = stmt.query_map([project, task], |r| {
                    Ok(json!({
                        "id": r.get::<_, Option<i64>>(0)?,
                        "at": r.get::<_, Option<i64>>(1)?,
                        "type": r.get::<_, Option<String>>(2)?,
                        "detail": r.get::<_, Option<String>>(3)?,
                        "kind": r.get::<_, Option<String>>(4)?,
                    }))
                }) {
                    events = rows.filter_map(Result::ok).collect();
                }
            }
        }
        let task_file = env
            .ticket_file(project, task, row.repo_dir.as_deref())
            .map(|p| p.to_string_lossy().into_owned());
        let mut out = row.to_slim(now);
        out.insert("cost".into(), json!(cost_total));
        out.insert("events".into(), Value::Array(events));
        out.insert("worktree".into(), json!(row.worktree));
        out.insert("model".into(), json!(row.model));
        out.insert("harness".into(), json!(row.harness));
        out.insert("task_file".into(), json!(task_file));
        out.insert("esc_diagnostic".into(), json!(row.esc_diagnostic));
        out.insert("esc_artifact".into(), json!(row.esc_artifact));
        Some(Value::Object(out))
    }

    fn review(&self, since: Option<i64>, now: i64) -> Value {
        let empty = json!({
            "tot": {},
            "durs": [],
            "projects": [],
            "rework": {},
            "failures": {},
            "triage": {},
            "recent": [],
            "lessons": [],
            "daily": [],
            "cancelled": 0,
            "asked": 0,
            "has_tokens": false,
            "repeats": {"checks": [], "files": []},
        });
        if !self.ready() || !self.has("runs", Some("result")) {
            return empty;
        }
        let db = self.db.as_ref().unwrap();
        let has = |c: &str| self.has("runs", Some(c));
        let end = if has("ended_at") {
            "COALESCE(ended_at, started_at)"
        } else {
            "started_at"
        };
        let dur = if has("ended_at") && has("started_at") {
            "(ended_at - started_at)"
        } else {
            "NULL"
        };
        let rnd = if has("round") { "round" } else { "1" };
        let cost = if has("cost_usd") { "cost_usd" } else { "NULL" };
        let tin = if has("tokens_in") { "tokens_in" } else { "NULL" };
        let tout = if has("tokens_out") { "tokens_out" } else { "NULL" };
        let has_tokens = has("tokens_in");
        let ended = if has("state") {
            "state <> 'active'"
        } else {
            "result IS NOT NULL"
        };
        let failed = if has("state") {
            "state = 'done' AND result <> 'approved'"
        } else {
            "result <> 'approved'"
        };
        let since_val = since.unwrap_or(0);
        let where_sql = format!("{ended} AND {end} >= ?");
        let agg = format!(
            "SUM(result = 'approved') AS done, SUM(result = 'approved' AND {rnd} = 1) AS first, \
             AVG(CASE WHEN result = 'approved' THEN {rnd} END) AS rounds, COUNT(*) AS runs, \
             SUM({failed}) AS failed, SUM({cost}) AS cost, SUM({dur}) AS secs, \
             SUM({tin}) AS tin, SUM({tout}) AS tout"
        );

        let tot = db
            .query_row(&format!("SELECT {agg} FROM main.runs WHERE {where_sql}"), [since_val], |r| {
                Ok(json!({
                    "done": r.get::<_, Option<i64>>(0)?,
                    "first": r.get::<_, Option<i64>>(1)?,
                    "rounds": r.get::<_, Option<f64>>(2)?,
                    "runs": r.get::<_, i64>(3)?,
                    "failed": r.get::<_, Option<i64>>(4)?,
                    "cost": r.get::<_, Option<f64>>(5)?,
                    "secs": r.get::<_, Option<i64>>(6)?,
                    "tin": r.get::<_, Option<i64>>(7)?,
                    "tout": r.get::<_, Option<i64>>(8)?,
                }))
            })
            .unwrap_or_else(|_| json!({}));

        let mut durs: Vec<i64> = db
            .prepare(&format!(
                "SELECT {dur} AS d FROM main.runs WHERE {where_sql} AND result = 'approved' AND {dur} IS NOT NULL"
            ))
            .ok()
            .and_then(|mut stmt| {
                stmt.query_map([since_val], |r| r.get::<_, i64>(0))
                    .ok()
                    .map(|it| it.filter_map(Result::ok).collect())
            })
            .unwrap_or_default();
        durs.sort_unstable();

        let projects: Vec<Value> = db
            .prepare(&format!(
                "SELECT project, {agg} FROM main.runs WHERE {where_sql} GROUP BY project ORDER BY done DESC, project"
            ))
            .ok()
            .and_then(|mut stmt| {
                stmt.query_map([since_val], |r| {
                    Ok(json!({
                        "project": r.get::<_, String>(0)?,
                        "done": r.get::<_, Option<i64>>(1)?,
                        "first": r.get::<_, Option<i64>>(2)?,
                        "rounds": r.get::<_, Option<f64>>(3)?,
                        "runs": r.get::<_, i64>(4)?,
                        "failed": r.get::<_, Option<i64>>(5)?,
                        "cost": r.get::<_, Option<f64>>(6)?,
                        "secs": r.get::<_, Option<i64>>(7)?,
                        "tin": r.get::<_, Option<i64>>(8)?,
                        "tout": r.get::<_, Option<i64>>(9)?,
                    }))
                })
                .ok()
                .map(|it| it.filter_map(Result::ok).collect())
            })
            .unwrap_or_default();

        let mut rework = Map::new();
        let mut triage = Map::new();
        let mut lessons: Vec<Value> = Vec::new();
        let mut repeat_checks: Vec<Value> = Vec::new();
        let mut repeat_files: Vec<Value> = Vec::new();

        if self.has("events", Some("type")) {
            if let Ok(mut stmt) = db.prepare(
                "SELECT type, COUNT(*) AS n FROM main.events WHERE at >= ? AND type IN \
                 ('checks-failed', 'changes-requested', 'harness-error', 'interrupted') GROUP BY type",
            ) {
                if let Ok(rows) = stmt.query_map([since_val], |r| {
                    Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))
                }) {
                    for (k, n) in rows.flatten() {
                        rework.insert(k, json!(n));
                    }
                }
            }
            if let Ok(mut stmt) = db.prepare(
                "SELECT type, COUNT(*) AS n FROM main.events WHERE at >= ? AND type IN \
                 ('triage-attempted', 'triage-resolved', 'triage-escalated') GROUP BY type",
            ) {
                if let Ok(rows) = stmt.query_map([since_val], |r| {
                    Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))
                }) {
                    for (k, n) in rows.flatten() {
                        triage.insert(k, json!(n));
                    }
                }
            }
            if let Ok(mut stmt) = db.prepare(
                "SELECT at, project, task, detail FROM main.events WHERE type = 'lesson' AND at >= ? \
                 ORDER BY at DESC, id DESC LIMIT 30",
            ) {
                if let Ok(rows) = stmt.query_map([since_val], |r| {
                    Ok(json!({
                        "at": r.get::<_, i64>(0)?,
                        "project": r.get::<_, String>(1)?,
                        "task": r.get::<_, Option<String>>(2)?,
                        "detail": r.get::<_, Option<String>>(3)?,
                    }))
                }) {
                    lessons = rows.filter_map(Result::ok).collect();
                }
            }
            let mut seen_checks: HashMap<String, HashSet<(String, Option<String>)>> = HashMap::new();
            let mut seen_files: HashMap<String, HashSet<(String, Option<String>)>> = HashMap::new();
            if let Ok(mut stmt) = db.prepare(
                "SELECT project, task, type, detail FROM main.events WHERE at >= ? AND type IN ('checks-failed', 'counted-findings')",
            ) {
                if let Ok(rows) = stmt.query_map([since_val], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, Option<String>>(1)?,
                        r.get::<_, String>(2)?,
                        r.get::<_, Option<String>>(3)?,
                    ))
                }) {
                    for (proj, task, etype, detail) in rows.flatten() {
                        let d = detail.unwrap_or_default();
                        let (map, text) = if etype == "checks-failed" {
                            let after = d.split_once(": ").map(|(_, r)| r).unwrap_or("");
                            (&mut seen_checks, after)
                        } else {
                            (&mut seen_files, d.as_str())
                        };
                        let unique_names: HashSet<&str> = text.split_whitespace().collect();
                        for name in unique_names {
                            map.entry(name.to_string())
                                .or_default()
                                .insert((proj.clone(), task.clone()));
                        }
                    }
                }
            }
            let to_sorted = |m: HashMap<String, HashSet<(String, Option<String>)>>| -> Vec<Value> {
                let mut pairs: Vec<(String, usize)> = m
                    .into_iter()
                    .filter(|(_, s)| s.len() >= 2)
                    .map(|(k, s)| (k, s.len()))
                    .collect();
                pairs.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
                pairs
                    .into_iter()
                    .map(|(name, tickets)| json!({"name": name, "tickets": tickets}))
                    .collect()
            };
            repeat_checks = to_sorted(seen_checks);
            repeat_files = to_sorted(seen_files);
        }

        let mut asked = 0i64;
        let mut failures = Map::new();
        if self.has("escalations", Some("at")) {
            asked = db
                .query_row(
                    "SELECT COUNT(*) FROM main.escalations WHERE at >= ?",
                    [since_val],
                    |r| r.get(0),
                )
                .unwrap_or(0);
            if self.has("escalations", Some("kind")) {
                if let Ok(mut stmt) = db.prepare(
                    "SELECT kind, COUNT(*) AS n FROM main.escalations WHERE at >= ? AND kind IS NOT NULL \
                     AND kind <> '' GROUP BY kind ORDER BY n DESC, kind",
                ) {
                    if let Ok(rows) = stmt.query_map([since_val], |r| {
                        Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))
                    }) {
                        for (k, n) in rows.flatten() {
                            failures.insert(k, json!(n));
                        }
                    }
                }
            }
        }

        let cancelled: i64 = if self.mode == "tasks" && self.has("tasks", Some("updated_at")) {
            db.query_row(
                "SELECT COUNT(*) FROM main.tasks WHERE status = 'cancelled' AND updated_at >= ?",
                [since_val],
                |r| r.get(0),
            )
            .unwrap_or(0)
        } else {
            0
        };

        let title_expr = if self.mode == "tasks" && self.has("tasks", Some("title")) {
            "(SELECT title FROM main.tasks t WHERE t.project = r.project AND t.task = r.task)"
        } else {
            "NULL"
        };
        let recent: Vec<Value> = db
            .prepare(&format!(
                "SELECT project, task, {title_expr} AS title, {rnd} AS round, {dur} AS secs, \
                 {cost} AS cost, {tin} AS tin, {tout} AS tout, {end} AS at \
                 FROM main.runs r WHERE {where_sql} AND result = 'approved' ORDER BY {end} DESC LIMIT 50"
            ))
            .ok()
            .and_then(|mut stmt| {
                stmt.query_map([since_val], |r| {
                    Ok(json!({
                        "project": r.get::<_, String>(0)?,
                        "task": r.get::<_, String>(1)?,
                        "title": r.get::<_, Option<String>>(2)?,
                        "round": r.get::<_, Option<i64>>(3)?,
                        "secs": r.get::<_, Option<i64>>(4)?,
                        "cost": r.get::<_, Option<f64>>(5)?,
                        "tin": r.get::<_, Option<i64>>(6)?,
                        "tout": r.get::<_, Option<i64>>(7)?,
                        "at": r.get::<_, Option<i64>>(8)?,
                    }))
                })
                .ok()
                .map(|it| it.filter_map(Result::ok).collect())
            })
            .unwrap_or_default();

        let (start_ts, dates) = local_date_window_14(now);
        let mut day_counts: HashMap<String, i64> = HashMap::new();
        if let Ok(mut stmt) = db.prepare(&format!(
            "SELECT date({end}, 'unixepoch', 'localtime') AS d, COUNT(*) AS n \
             FROM main.runs WHERE result = 'approved' AND {end} >= ? GROUP BY d"
        )) {
            if let Ok(rows) = stmt.query_map([start_ts], |r| {
                Ok((r.get::<_, Option<String>>(0)?, r.get::<_, i64>(1)?))
            }) {
                for (d, n) in rows.flatten() {
                    if let Some(day) = d {
                        day_counts.insert(day, n);
                    }
                }
            }
        }
        let daily: Vec<i64> = dates
            .iter()
            .map(|d| day_counts.get(d).copied().unwrap_or(0))
            .collect();

        json!({
            "tot": tot,
            "durs": durs,
            "projects": projects,
            "rework": Value::Object(rework),
            "failures": Value::Object(failures),
            "triage": Value::Object(triage),
            "recent": recent,
            "lessons": lessons,
            "daily": daily,
            "cancelled": cancelled,
            "asked": asked,
            "has_tokens": has_tokens,
            "repeats": {"checks": repeat_checks, "files": repeat_files},
        })
    }

    fn known_project_repos(&self) -> Vec<(String, String)> {
        if !self.ready() || self.mode != "tasks" || !self.has("tasks", Some("repo_dir")) {
            return Vec::new();
        }
        let db = self.db.as_ref().unwrap();
        let order = if self.has("tasks", Some("updated_at")) {
            "MAX(updated_at) DESC"
        } else {
            "MAX(id) DESC"
        };
        let sql = format!(
            "SELECT project, repo_dir FROM main.tasks WHERE project IS NOT NULL AND project <> '' \
             AND repo_dir IS NOT NULL AND repo_dir <> '' GROUP BY project, repo_dir ORDER BY {order}"
        );
        let mut stmt = match db.prepare(&sql) {
            Ok(s) => s,
            Err(_) => return Vec::new(),
        };
        stmt.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))
            .map(|it| it.filter_map(Result::ok).collect())
            .unwrap_or_default()
    }
}

fn project_of(repo: &str) -> (String, String) {
    let common = Command::new("git")
        .args(["-C", repo, "rev-parse", "--git-common-dir"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .unwrap_or_default();
    let main_path: PathBuf = if !common.is_empty() {
        let resolved = resolve_realpath(&common, Some(repo));
        resolved
            .parent()
            .map(Path::to_path_buf)
            .unwrap_or(resolved)
    } else {
        resolve_realpath(repo, None)
    };
    let name = main_path
        .file_name()
        .map(|s| s.to_string_lossy().into_owned())
        .unwrap_or_default();
    (name, main_path.to_string_lossy().into_owned())
}

fn discover_projects(store: &ReadStore, env: &RuntimeEnv, home_repo: Option<&str>) -> Vec<Value> {
    let mut found: BTreeMap<String, (String, bool)> = BTreeMap::new();
    let mut home_entry: Option<(String, String)> = None;

    if let Some(hr) = home_repo.filter(|s| !s.is_empty()) {
        let resolved_hr = env.resolve_path(hr);
        if resolved_hr.is_dir() {
            let hr_str = resolved_hr.to_string_lossy();
            let (name, repo) = project_of(&hr_str);
            found.insert(name.clone(), (repo.clone(), true));
            home_entry = Some((name, repo));
        }
    }
    for (proj, repo_dir) in store.known_project_repos() {
        if !found.contains_key(&proj) && Path::new(&repo_dir).is_dir() {
            found.insert(proj, (repo_dir, false));
        }
    }
    let pdir = env.home.join("projects");
    if pdir.is_dir() {
        if let Ok(entries) = fs::read_dir(&pdir) {
            let mut names: Vec<String> = entries
                .flatten()
                .filter_map(|e| e.file_name().into_string().ok())
                .collect();
            names.sort();
            for name in names {
                if found.contains_key(&name) || name.starts_with('.') {
                    continue;
                }
                let rp = pdir.join(&name).join("repo.path");
                if rp.is_file() {
                    if let Ok(raw) = fs::read_to_string(&rp) {
                        let repo = raw.trim();
                        if !repo.is_empty() && Path::new(repo).is_dir() {
                            let resolved = resolve_realpath(repo, None);
                            found.insert(name, (resolved.to_string_lossy().into_owned(), false));
                        }
                    }
                }
            }
        }
    }
    let mut out = Vec::with_capacity(found.len());
    if let Some((name, repo)) = home_entry {
        out.push(json!({"name": name, "repo": repo, "home": true}));
    }
    for (name, (repo, is_home)) in found {
        if !is_home {
            out.push(json!({"name": name, "repo": repo, "home": false}));
        }
    }
    out
}

pub fn run_ui_raw(env: &RuntimeEnv, args: &[String], out: &mut CmdOutput) -> i32 {
    let cmd = args.first().map(String::as_str).unwrap_or("snapshot");
    if cmd == "snapshot" {
        let mut home_repo: Option<String> = None;
        let mut win: usize = 1;
        let mut now_override: Option<i64> = None;
        let mut i = 1;
        while i < args.len() {
            match args[i].as_str() {
                "--repo" => {
                    if i + 1 >= args.len() {
                        out.eprintln(USAGE);
                        return 2;
                    }
                    home_repo = Some(args[i + 1].clone());
                    i += 2;
                }
                "--now" => {
                    if i + 1 >= args.len() {
                        out.eprintln(USAGE);
                        return 2;
                    }
                    match args[i + 1].parse::<i64>() {
                        Ok(v) => now_override = Some(v),
                        Err(_) => {
                            out.eprintln(USAGE);
                            return 2;
                        }
                    }
                    i += 2;
                }
                "0" => {
                    win = 0;
                    i += 1;
                }
                "1" => {
                    win = 1;
                    i += 1;
                }
                "2" => {
                    win = 2;
                    i += 1;
                }
                "3" => {
                    win = 3;
                    i += 1;
                }
                _ => {
                    i += 1;
                }
            }
        }
        let now = now_override.unwrap_or_else(now_epoch);
        let store = ReadStore::open(&env.db_path());
        let mut sections = Map::new();
        for s in sections_for(now) {
            let total = store.section_count(&s);
            let rows: Vec<Value> = store
                .section_rows(&s, limit_for(s.key))
                .into_iter()
                .map(|r| Value::Object(r.to_slim(now)))
                .collect();
            sections.insert(s.key.into(), json!({"total": total, "rows": rows}));
        }
        let (w_secs, w_label) = HIST_WINDOW[win];
        let since = w_secs.map(|w| now - w);
        let snap = json!({
            "at": now,
            "ready": store.ready(),
            "error": store.error,
            "counts": store.counts(now),
            "sections": Value::Object(sections),
            "review": store.review(since, now),
            "window": w_label,
            "projects": discover_projects(&store, env, home_repo.as_deref()),
        });
        out.println(&serde_json::to_string(&snap).unwrap());
        return 0;
    }
    if cmd == "detail" && args.len() > 1 {
        let task_ref = &args[1];
        let (project, task) = match task_ref.split_once('/') {
            Some((p, t)) => (p, t),
            None => (task_ref.as_str(), ""),
        };
        let store = ReadStore::open(&env.db_path());
        let now = now_epoch();
        match store.detail(env, project, task, now) {
            Some(d) => {
                out.println(&serde_json::to_string(&d).unwrap());
                return 0;
            }
            None => {
                out.eprintln(&format!("no task {task_ref}"));
                return 2;
            }
        }
    }
    out.eprintln(USAGE);
    2
}
