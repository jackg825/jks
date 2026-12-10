use crate::classify::{
    bound_diagnostic, classify_failure, extract_diagnostic, refused_groups, refused_text,
};
use crate::db::{
    add_event, expire, has_active_run, pid_is_jks, set_status, signal_jks_pid, transition_allowed,
    EscalationRow, EventRow, RunRow, TaskRow, STATUSES,
};
use crate::feature::{no_snapshot, normalize_feature, run_feature_cmd, stale_member};
use crate::paths::RuntimeEnv;
use crate::timeutil::{fmt_ago, fmt_hhmmss, fmt_stamp, fmt_ts, now_epoch};
use clap::Subcommand;
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::io::Write;
use std::path::{Component, Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

#[derive(Default, Debug, Clone, Serialize, Deserialize)]
pub struct CmdOutput {
    pub exit_code: i32,
    pub stdout: String,
    pub stderr: String,
}

impl CmdOutput {
    pub fn println(&mut self, s: &str) {
        self.stdout.push_str(s);
        self.stdout.push('\n');
    }

    pub fn eprintln(&mut self, s: &str) {
        self.stderr.push_str(s);
        self.stderr.push('\n');
    }
}

#[derive(Subcommand, Debug, Clone)]
pub enum StateCmd {
    Run {
        #[command(subcommand)]
        cmd: RunCmd,
    },
    Event {
        #[arg(long)]
        project: String,
        #[arg(long)]
        task: Option<String>,
        #[arg(long = "type")]
        event_type: String,
        #[arg(long, allow_hyphen_values = true)]
        detail: String,
        #[arg(long)]
        evidence: Option<String>,
        #[arg(long)]
        kind: Option<String>,
        #[arg(long, allow_hyphen_values = true)]
        diagnostic: Option<String>,
        #[arg(long)]
        artifact: Option<String>,
        #[arg(long)]
        context: Option<String>,
    },
    Refusals {
        #[arg(long)]
        project: String,
        #[arg(long)]
        task: String,
        #[arg(long)]
        role: String,
        #[arg(long)]
        round: String,
        #[arg(long)]
        raw: String,
    },
    Escalate {
        #[arg(long)]
        project: String,
        #[arg(long)]
        task: Option<String>,
        #[arg(long, allow_hyphen_values = true)]
        question: String,
        #[arg(long)]
        kind: Option<String>,
        #[arg(long, allow_hyphen_values = true)]
        diagnostic: Option<String>,
        #[arg(long)]
        artifact: Option<String>,
        #[arg(long)]
        context: Option<String>,
        #[arg(long)]
        json: bool,
    },
    Answer {
        id: i64,
        #[arg(long, allow_hyphen_values = true)]
        text: String,
    },
    Reconcile,
    Board {
        #[arg(long)]
        json: bool,
        /// Show recorded state without reconciling expired leases.
        #[arg(long)]
        snapshot: bool,
    },
    Report {
        #[arg(long, default_value_t = 24)]
        hours: i64,
        #[arg(long)]
        project: Option<String>,
    },
    Watch(WatchArgs),
    Projects {
        #[arg(long)]
        json: bool,
    },
    Orch {
        #[command(subcommand)]
        cmd: OrchCmd,
    },
    Task {
        #[command(subcommand)]
        cmd: TaskCmd,
    },
    Feature {
        #[command(subcommand)]
        cmd: FeatureCmd,
    },
}

#[derive(clap::Args, Debug, Clone)]
pub struct WatchArgs {
    #[arg(long, allow_hyphen_values = true)]
    pub since: Option<i64>,
    #[arg(long)]
    pub project: Option<String>,
    #[arg(long)]
    pub feature: Option<String>,
    #[arg(long)]
    pub types: Option<String>,
    #[arg(long)]
    pub json: bool,
    #[arg(long)]
    pub once: bool,
    #[arg(long, default_value_t = 0.5)]
    pub interval: f64,
    #[arg(long)]
    pub timeout: Option<f64>,
    #[arg(long)]
    pub count: Option<usize>,
}

#[derive(Subcommand, Debug, Clone)]
pub enum RunCmd {
    Start {
        #[arg(long)]
        project: String,
        #[arg(long)]
        task: String,
        #[arg(long)]
        role: String,
        #[arg(long)]
        kind: String,
        #[arg(long, default_value_t = 1)]
        round: i64,
        #[arg(long)]
        pane: Option<String>,
        #[arg(long)]
        worktree: Option<String>,
        #[arg(long)]
        harness: Option<String>,
        #[arg(long)]
        model: Option<String>,
        #[arg(long)]
        stage: Option<String>,
        #[arg(long)]
        pid: Option<i64>,
        #[arg(long, default_value_t = 900, allow_hyphen_values = true)]
        lease_sec: i64,
        #[arg(long)]
        claim_task: bool,
    },
    Adopt {
        id: i64,
        #[arg(long)]
        project: String,
        #[arg(long)]
        task: String,
        #[arg(long)]
        pane: Option<String>,
        #[arg(long)]
        worktree: Option<String>,
        #[arg(long)]
        harness: Option<String>,
        #[arg(long)]
        model: Option<String>,
        #[arg(long)]
        pid: Option<i64>,
        #[arg(long, default_value_t = 900, allow_hyphen_values = true)]
        lease_sec: i64,
    },
    Release {
        id: i64,
        #[arg(long, value_parser = clap::builder::PossibleValuesParser::new(STATUSES))]
        restore_status: Option<String>,
        #[arg(long, allow_hyphen_values = true)]
        reason: Option<String>,
    },
    Checkpoint {
        id: i64,
        #[arg(long)]
        conversation: String,
        #[arg(long)]
        harness: Option<String>,
        #[arg(long)]
        round: Option<i64>,
    },
    Status {
        id: i64,
    },
    Finish {
        id: i64,
        #[arg(long)]
        result: String,
        #[arg(long)]
        evidence: Option<String>,
        #[arg(long)]
        cost: Option<f64>,
        #[arg(long)]
        tokens_in: Option<i64>,
        #[arg(long)]
        tokens_out: Option<i64>,
    },
    Usage {
        id: i64,
        #[arg(long)]
        cost: Option<f64>,
        #[arg(long)]
        tokens_in: Option<i64>,
        #[arg(long)]
        tokens_out: Option<i64>,
    },
    PriorCost {
        id: i64,
    },
    Heartbeat {
        id: i64,
        #[arg(long, default_value_t = 900, allow_hyphen_values = true)]
        lease_sec: i64,
    },
    Stage {
        id: i64,
        #[arg(long)]
        stage: String,
        #[arg(long)]
        round: Option<i64>,
    },
}

#[derive(Subcommand, Debug, Clone)]
pub enum OrchCmd {
    Register {
        #[arg(long)]
        project: String,
        #[arg(long, value_parser = ["hc", "herdr"])]
        backend: String,
        #[arg(long)]
        target: String,
        #[arg(long)]
        pid: Option<i64>,
    },
    Lookup {
        #[arg(long)]
        project: Option<String>,
        #[arg(long)]
        feature: Option<String>,
        #[arg(long, value_parser = ["hc", "herdr"])]
        backend: Option<String>,
        #[arg(long)]
        json: bool,
    },
}

#[derive(Subcommand, Debug, Clone)]
pub enum TaskCmd {
    Add {
        #[arg(long)]
        project: String,
        #[arg(long)]
        task: String,
        #[arg(long, allow_hyphen_values = true)]
        title: Option<String>,
        #[arg(long, default_value = "draft", value_parser = ["draft", "queued"])]
        status: String,
        #[arg(long, default_value_t = 2, value_parser = clap::value_parser!(i64).range(1..=3))]
        priority: i64,
        #[arg(long)]
        repo_dir: Option<String>,
    },
    Set {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long, value_parser = clap::builder::PossibleValuesParser::new(STATUSES))]
        status: Option<String>,
        #[arg(long, value_parser = clap::value_parser!(i64).range(1..=3))]
        priority: Option<i64>,
        #[arg(long, allow_hyphen_values = true)]
        title: Option<String>,
        #[arg(long, allow_hyphen_values = true)]
        detail: Option<String>,
        #[arg(long)]
        force: bool,
    },
    Note {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long, allow_hyphen_values = true)]
        text: Option<String>,
        #[arg(long)]
        clear: bool,
        #[arg(long)]
        replace: bool,
    },
    Retry {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long, allow_hyphen_values = true)]
        text: Option<String>,
        #[arg(long)]
        review: bool,
        #[arg(long)]
        fresh: bool,
    },
    Checkpoint {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long)]
        clear: bool,
    },
    Pause {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long, allow_hyphen_values = true)]
        reason: Option<String>,
    },
    Unpause {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long, allow_hyphen_values = true)]
        text: Option<String>,
        #[arg(long)]
        fresh: bool,
    },
    Resume {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long)]
        clear: bool,
    },
    Seen {
        #[arg(value_name = "REF")]
        task_ref: String,
    },
    List {
        #[arg(long)]
        status: Option<String>,
        #[arg(long)]
        project: Option<String>,
        #[arg(long)]
        feature: Option<String>,
        #[arg(long)]
        query: Option<String>,
        #[arg(long, default_value_t = 200)]
        limit: i64,
        #[arg(long, default_value_t = 0)]
        offset: i64,
        #[arg(long)]
        json: bool,
    },
    Counts {
        #[arg(long)]
        json: bool,
    },
    Next {
        #[arg(long)]
        json: bool,
    },
    Show {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long)]
        json: bool,
    },
}

#[derive(Subcommand, Debug, Clone)]
pub enum FeatureCmd {
    New {
        #[arg(allow_hyphen_values = true)]
        title: String,
    },
    Add {
        feature: String,
        #[arg(value_name = "REF")]
        task_ref: String,
    },
    Snapshot {
        feature: String,
        #[arg(required = true, num_args = 1..)]
        paths: Vec<String>,
    },
    Show {
        feature: String,
        #[arg(long)]
        json: bool,
    },
    List {
        #[arg(long)]
        json: bool,
    },
    Close {
        feature: String,
    },
    Contract {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long)]
        copy: Option<String>,
    },
    Approved {
        #[arg(value_name = "REF")]
        task_ref: String,
        #[arg(long)]
        hash: String,
    },
    Hash {
        dir: String,
    },
}

pub fn should_wake_dispatch(cmd: &StateCmd) -> bool {
    matches!(
        cmd,
        StateCmd::Answer { .. }
            | StateCmd::Reconcile
            | StateCmd::Run {
                cmd: RunCmd::Finish { .. } | RunCmd::Release { .. }
            }
            | StateCmd::Task {
                cmd: TaskCmd::Add { .. }
                    | TaskCmd::Set { .. }
                    | TaskCmd::Retry { .. }
                    | TaskCmd::Pause { .. }
                    | TaskCmd::Unpause { .. }
            }
    )
}

pub fn find_task(
    db: &Connection,
    task_ref: &str,
    out: &mut CmdOutput,
) -> rusqlite::Result<Option<TaskRow>> {
    if let Some((project, task)) = task_ref.split_once('/') {
        let row = db
            .query_row(
                &format!(
                    "SELECT {} FROM tasks WHERE project=? AND task=?",
                    TaskRow::SELECT_COLS
                ),
                params![project, task],
                TaskRow::from_row,
            )
            .optional()?;
        if row.is_none() {
            out.eprintln(&format!("no task {task_ref}"));
        }
        return Ok(row);
    }
    let mut stmt = db.prepare(&format!(
        "SELECT {} FROM tasks WHERE task=?",
        TaskRow::SELECT_COLS
    ))?;
    let rows: Vec<TaskRow> = stmt
        .query_map(params![task_ref], TaskRow::from_row)?
        .collect::<Result<_, _>>()?;
    if rows.len() == 1 {
        return Ok(rows.into_iter().next());
    }
    if rows.is_empty() {
        out.eprintln(&format!("no task {task_ref}"));
    } else {
        out.eprintln(&format!("{task_ref} is ambiguous: use <project>/{task_ref}"));
    }
    Ok(None)
}

fn close_escalations(db: &Connection, t: &TaskRow, text: &str) -> rusqlite::Result<()> {
    db.execute(
        "UPDATE escalations SET answer=?, answered_at=? WHERE project=? AND task=? AND answer IS NULL",
        params![text, now_epoch(), t.project, t.task],
    )?;
    Ok(())
}

fn append_note(db: &Connection, t: &TaskRow, text: &str) -> rusqlite::Result<()> {
    let cur: Option<String> = db.query_row(
        "SELECT note FROM tasks WHERE id=?",
        params![t.id],
        |r| r.get(0),
    )?;
    let trimmed = text.trim();
    let stamp = fmt_stamp(now_epoch());
    let note = match cur.filter(|c| !c.is_empty()) {
        Some(c) => format!("{c}\n\n## {stamp}\n{trimmed}"),
        None => format!("## {stamp}\n{trimmed}"),
    };
    db.execute(
        "UPDATE tasks SET note=?, updated_at=? WHERE id=?",
        params![note, now_epoch(), t.id],
    )?;
    let short: String = trimmed.chars().take(200).collect();
    add_event(
        db,
        &t.project,
        Some(&t.task),
        "note",
        &short,
        None,
        None,
        None,
    )
}

fn scope_error(paths: &[Value]) -> Option<String> {
    let mut bad = Vec::new();
    for v in paths {
        if let Some(p) = v.as_str() {
            let trimmed = p.trim();
            if trimmed.is_empty()
                || trimmed == "."
                || trimmed == "./"
                || trimmed.starts_with('/')
                || p.split('/').any(|seg| seg == "..")
            {
                bad.push(serde_json::to_string(p).unwrap_or_else(|_| format!("\"{p}\"")));
            }
        }
    }
    if bad.is_empty() {
        None
    } else {
        Some(format!(
            "scope.paths entries {} match every file or leave the repo: use repo-relative prefixes such as \"src/\", without \"..\"",
            bad.join(", ")
        ))
    }
}

fn not_ready(env: &RuntimeEnv, t: &TaskRow) -> Option<String> {
    let path = env.ticket_file(&t.project, &t.task, t.repo_dir.as_deref())?;
    let path_str = path.to_string_lossy();
    let raw = match fs::read_to_string(&path) {
        Ok(s) => s,
        Err(e) => return Some(format!("cannot read {path_str}: {e}")),
    };
    let spec: Value = match serde_json::from_str(&raw) {
        Ok(v) => v,
        Err(e) => return Some(format!("cannot read {path_str}: {e}")),
    };
    let obj = match spec.as_object() {
        Some(o) => o,
        None => return Some(format!("{} is not ready: {path_str} must be a JSON object", t.ref_str())),
    };
    let paths = obj
        .get("scope")
        .and_then(|s| s.as_object())
        .and_then(|s| s.get("paths"))
        .and_then(|p| p.as_array());
    if let Some(arr) = paths {
        if let Some(err) = scope_error(arr) {
            return Some(format!("{} is not ready: {path_str}: {err}", t.ref_str()));
        }
    }
    let has_acc = match obj.get("acceptance") {
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().map(|x| x != 0.0).unwrap_or(false),
        _ => false,
    };
    let has_paths = paths.map(|a| !a.is_empty()).unwrap_or(false);
    if has_acc && has_paths {
        None
    } else {
        Some(format!(
            "{} is not ready: {path_str} needs at least one acceptance entry and one scope.paths entry. Complete it, or ask the orchestrator (jks orch), then run 'jks queue {}'.",
            t.ref_str(),
            t.ref_str()
        ))
    }
}

fn task_file_error(env: &RuntimeEnv, t: &TaskRow) -> Option<String> {
    let path = env.ticket_file(&t.project, &t.task, t.repo_dir.as_deref())?;
    let path_str = path.to_string_lossy();
    let raw = match fs::read_to_string(&path) {
        Ok(s) => s,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return None,
        Err(e) => return Some(format!("{path_str}: not readable JSON ({e})")),
    };
    let val: Value = match serde_json::from_str(&raw) {
        Ok(v) => v,
        Err(e) => return Some(format!("{path_str}: not readable JSON ({e})")),
    };
    let d = match val.as_object() {
        Some(o) => o,
        None => return Some(format!("{path_str}: must be a JSON object")),
    };
    let mut bad: Vec<String> = Vec::new();
    let acc = d.get("acceptance").and_then(|v| v.as_array());
    let acc_ok = acc.map(|arr| {
        arr.iter().all(|c| {
            c.as_object().map_or(false, |o| {
                o.get("id")
                    .and_then(|v| v.as_str())
                    .map_or(false, |s| !s.is_empty())
                    && o.get("text")
                        .and_then(|v| v.as_str())
                        .map_or(false, |s| !s.trim().is_empty())
            })
        })
    });
    if acc_ok != Some(true) {
        bad.push("acceptance must be a list of {\"id\": \"A1\", \"text\": \"...\"} objects".into());
    } else if let Some(arr) = acc {
        let ids: HashSet<&str> = arr
            .iter()
            .filter_map(|c| c.get("id").and_then(|v| v.as_str()))
            .collect();
        if ids.len() != arr.len() {
            bad.push("acceptance ids must be unique".into());
        } else if !arr.iter().all(|c| match c.get("exercise") {
            None => true,
            Some(Value::Bool(_)) => true,
            _ => false,
        }) {
            bad.push("acceptance exercise must be true or false".into());
        }
    }
    let paths = d
        .get("scope")
        .and_then(|v| v.as_object())
        .and_then(|o| o.get("paths"))
        .and_then(|v| v.as_array());
    match paths {
        Some(arr) if arr.iter().all(|x| x.is_string()) => {
            if let Some(err) = scope_error(arr) {
                bad.push(err);
            }
        }
        _ => bad.push("scope.paths must be a list of path strings".into()),
    }
    let base_ok = d
        .get("base_ref")
        .and_then(|v| v.as_str())
        .map_or(false, |s| !s.is_empty());
    if !base_ok {
        bad.push("base_ref is missing".into());
    }
    if bad.is_empty() {
        None
    } else {
        Some(format!("{path_str}: {}", bad.join("; ")))
    }
}

fn check_transition(
    db: &Connection,
    env: &RuntimeEnv,
    t: &TaskRow,
    status: &str,
) -> rusqlite::Result<Option<String>> {
    if status == t.status {
        return Ok(None);
    }
    if matches!(status, "running" | "needs_you" | "review") {
        return Ok(Some(format!(
            "{}: {status} is set by the pipeline",
            t.ref_str()
        )));
    }
    if !transition_allowed(&t.status, status) {
        return Ok(Some(format!(
            "{}: cannot go from {} to {status}",
            t.ref_str(),
            t.status
        )));
    }
    if t.status == "running" && has_active_run(db, &t.project, &t.task)? {
        return Ok(Some(format!("{} is running; wait for it to finish", t.ref_str())));
    }
    if status == "queued" {
        if let Some(err) = no_snapshot(db, t)? {
            return Ok(Some(err));
        }
    }
    if status == "queued" && t.status == "draft" {
        return Ok(not_ready(env, t));
    }
    Ok(None)
}

fn task_counts(db: &Connection) -> rusqlite::Result<(BTreeMap<String, i64>, BTreeMap<String, BTreeMap<String, i64>>)> {
    let mut by_status: BTreeMap<String, i64> = BTreeMap::new();
    for s in STATUSES {
        by_status.insert((*s).to_string(), 0);
    }
    let mut by_project: BTreeMap<String, BTreeMap<String, i64>> = BTreeMap::new();
    let mut stmt =
        db.prepare("SELECT project, status, COUNT(*) AS n FROM tasks GROUP BY project, status")?;
    let rows = stmt.query_map([], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, i64>(2)?,
        ))
    })?;
    for row in rows {
        let (proj, st, n) = row?;
        *by_status.entry(st.clone()).or_insert(0) += n;
        by_project.entry(proj).or_default().insert(st, n);
    }
    Ok((by_status, by_project))
}

fn task_counts_json(db: &Connection) -> rusqlite::Result<Value> {
    let (by_status, by_project) = task_counts(db)?;
    let mut status_map = Map::new();
    for s in STATUSES {
        status_map.insert((*s).to_string(), json!(by_status.get(*s).copied().unwrap_or(0)));
    }
    for (k, v) in &by_status {
        if !status_map.contains_key(k) {
            status_map.insert(k.clone(), json!(v));
        }
    }
    Ok(json!({
        "status": Value::Object(status_map),
        "projects": by_project,
    }))
}

fn normalize_abspath(cwd: &Path, raw: &str) -> String {
    let p = Path::new(raw);
    let joined = if p.is_absolute() {
        p.to_path_buf()
    } else {
        cwd.join(p)
    };
    let mut out = PathBuf::new();
    for comp in joined.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            c => out.push(c.as_os_str()),
        }
    }
    if out.as_os_str().is_empty() {
        "/".to_string()
    } else {
        out.to_string_lossy().into_owned()
    }
}

fn task_to_json_with_ref(t: &TaskRow, task_file: Option<Option<String>>) -> Value {
    let mut v = serde_json::to_value(t).unwrap();
    if let Some(obj) = v.as_object_mut() {
        obj.insert("ref".into(), json!(t.ref_str()));
        if let Some(tf) = task_file {
            obj.insert("task_file".into(), json!(tf));
        }
    }
    v
}

#[derive(Debug, Serialize)]
struct RegisteredProject {
    name: String,
    repo_dir: Option<String>,
    layout: &'static str,
    cfg_dir: String,
    exists: bool,
}

fn registered_projects(
    db: &Connection,
    env: &RuntimeEnv,
) -> rusqlite::Result<Vec<RegisteredProject>> {
    let mut found: BTreeMap<String, RegisteredProject> = BTreeMap::new();
    let pdir = env.home.join("projects");
    if pdir.is_dir() {
        if let Ok(rd) = fs::read_dir(&pdir) {
            let mut names: Vec<String> = rd
                .filter_map(Result::ok)
                .filter_map(|e| e.file_name().into_string().ok())
                .filter(|n| !n.starts_with('.'))
                .collect();
            names.sort();
            for name in names {
                let cfg = pdir.join(&name);
                if !cfg.is_dir() {
                    continue;
                }
                let rp = cfg.join("repo.path");
                let repo = if rp.is_file() {
                    fs::read_to_string(&rp)
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default()
                } else {
                    String::new()
                };
                let exists = !repo.is_empty() && Path::new(&repo).is_dir();
                let repo_dir = if exists {
                    Some(
                        fs::canonicalize(&repo)
                            .unwrap_or_else(|_| PathBuf::from(&repo))
                            .to_string_lossy()
                            .into_owned(),
                    )
                } else if !repo.is_empty() {
                    Some(repo)
                } else {
                    None
                };
                found.insert(
                    name.clone(),
                    RegisteredProject {
                        name,
                        repo_dir,
                        layout: "outside",
                        cfg_dir: cfg.to_string_lossy().into_owned(),
                        exists,
                    },
                );
            }
        }
    }
    let mut stmt = db.prepare(
        "SELECT project, repo_dir FROM tasks WHERE project IS NOT NULL AND project <> '' \
         AND repo_dir IS NOT NULL AND repo_dir <> '' \
         GROUP BY project, repo_dir ORDER BY MAX(updated_at) DESC",
    )?;
    let rows = stmt.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))?;
    for row in rows {
        let (name, repo) = row?;
        let exists = Path::new(&repo).is_dir();
        if let Some(existing) = found.get_mut(&name) {
            if existing.repo_dir.is_none() && exists {
                existing.repo_dir = Some(
                    fs::canonicalize(&repo)
                        .unwrap_or_else(|_| PathBuf::from(&repo))
                        .to_string_lossy()
                        .into_owned(),
                );
                existing.exists = true;
            }
            continue;
        }
        let real = if exists {
            fs::canonicalize(&repo)
                .unwrap_or_else(|_| PathBuf::from(&repo))
                .to_string_lossy()
                .into_owned()
        } else {
            repo
        };
        let cfg_dir = Path::new(&real).join(".jks").to_string_lossy().into_owned();
        found.insert(
            name.clone(),
            RegisteredProject {
                name,
                repo_dir: Some(real),
                layout: "repo",
                cfg_dir,
                exists,
            },
        );
    }
    Ok(found.into_values().collect())
}

pub fn format_watch_event(e: &EventRow, as_json: bool) -> String {
    if as_json {
        serde_json::to_string(e).unwrap()
    } else {
        let tag = match e.kind.as_deref().filter(|s| !s.is_empty()) {
            Some(k) => format!(" [{k}]"),
            None => String::new(),
        };
        format!(
            "#{} {} {}/{} {}{} {}",
            e.id,
            fmt_ts(Some(e.at)),
            e.project,
            e.task.as_deref().unwrap_or("-"),
            e.event_type,
            tag,
            e.detail.as_deref().unwrap_or("")
        )
    }
}

pub fn query_watch_events(
    db: &Connection,
    cursor: i64,
    project: Option<&str>,
    feature: Option<&str>,
    types: &[String],
) -> rusqlite::Result<Vec<EventRow>> {
    let mut where_clauses = vec!["id > ?".to_string()];
    let mut dyn_params: Vec<rusqlite::types::Value> = vec![rusqlite::types::Value::Integer(cursor)];
    if let Some(p) = project.filter(|s| !s.is_empty()) {
        where_clauses.push("project = ?".to_string());
        dyn_params.push(rusqlite::types::Value::Text(p.to_string()));
    }
    if let Some(f) = feature.filter(|s| !s.is_empty()) {
        where_clauses.push(
            "EXISTS (SELECT 1 FROM tasks t WHERE t.project = events.project \
             AND t.task = events.task AND t.feature = ?)"
                .to_string(),
        );
        dyn_params.push(rusqlite::types::Value::Text(normalize_feature(f)));
    }
    if !types.is_empty() {
        let ph = vec!["?"; types.len()].join(",");
        where_clauses.push(format!("type IN ({ph})"));
        for t in types {
            dyn_params.push(rusqlite::types::Value::Text(t.clone()));
        }
    }
    let sql = format!(
        "SELECT {} FROM events WHERE {} ORDER BY id ASC",
        EventRow::SELECT_COLS,
        where_clauses.join(" AND ")
    );
    let mut stmt = db.prepare(&sql)?;
    let rows = stmt
        .query_map(rusqlite::params_from_iter(dyn_params.iter()), EventRow::from_row)?
        .collect::<Result<Vec<_>, _>>()?;
    Ok(rows)
}

pub fn expire_if_needed(db: &Connection) -> rusqlite::Result<bool> {
    let needs: Option<i64> = db
        .query_row(
            "SELECT 1 FROM runs WHERE state='active' AND lease_until < ? LIMIT 1",
            params![now_epoch()],
            |r| r.get(0),
        )
        .optional()?;
    if needs.is_some() {
        db.execute_batch("BEGIN IMMEDIATE")?;
        let expired = expire(db)?;
        db.execute_batch("COMMIT")?;
        return Ok(!expired.is_empty());
    }
    Ok(false)
}

pub fn run_watch_direct<W: Write>(
    db: &Connection,
    a: &WatchArgs,
    writer: &mut W,
) -> rusqlite::Result<i32> {
    let mut cursor = match a.since {
        Some(s) => s,
        None if a.once => 0,
        None => db.query_row("SELECT COALESCE(MAX(id), 0) FROM events", [], |r| r.get(0))?,
    };
    let types: Vec<String> = a
        .types
        .as_deref()
        .unwrap_or("")
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    let interval = Duration::from_secs_f64(a.interval.max(0.05));
    let deadline = a
        .timeout
        .map(|t| Instant::now() + Duration::from_secs_f64(t.max(0.0)));
    let mut emitted = 0usize;

    loop {
        expire_if_needed(db)?;
        let rows = query_watch_events(db, cursor, a.project.as_deref(), a.feature.as_deref(), &types)?;
        for r in rows {
            cursor = r.id;
            emitted += 1;
            let line = format_watch_event(&r, a.json);
            if writeln!(writer, "{line}").is_err() || writer.flush().is_err() {
                return Ok(0);
            }
            if let Some(max_c) = a.count {
                if emitted >= max_c {
                    return Ok(0);
                }
            }
        }
        if a.once {
            return Ok(0);
        }
        if let Some(dl) = deadline {
            let now_inst = Instant::now();
            if now_inst >= dl {
                return Ok(0);
            }
            let rem = dl - now_inst;
            thread::sleep(interval.min(rem));
        } else {
            thread::sleep(interval);
        }
    }
}

pub fn run_state_cmd(
    db: &Connection,
    env: &RuntimeEnv,
    cmd: StateCmd,
    out: &mut CmdOutput,
) -> rusqlite::Result<i32> {
    match cmd {
        StateCmd::Run { cmd } => run_run_cmd(db, env, cmd, out),
        StateCmd::Event {
            project,
            task,
            event_type,
            detail,
            evidence,
            kind,
            diagnostic,
            artifact,
            context,
        } => {
            let resolved_artifact = artifact
                .as_deref()
                .filter(|s| !s.is_empty())
                .map(|a| env.resolve_path(a).to_string_lossy().into_owned());
            let diag = match diagnostic.as_deref().filter(|s| !s.is_empty()) {
                Some(d) => bound_diagnostic(d, 20, 2000, false),
                None => extract_diagnostic(resolved_artifact.as_deref()),
            };
            let resolved_kind = match kind.as_deref() {
                Some("auto") => classify_failure(Some(&detail), diag.as_deref(), context.as_deref())
                    .map(str::to_string),
                other => other.map(str::to_string),
            };
            if event_type == "triage-attempted"
                && db
                    .query_row(
                        "SELECT 1 FROM events WHERE project=? AND task IS ? AND type='triage-attempted' AND kind IS ?",
                        params![project, task, resolved_kind],
                        |_| Ok(()),
                    )
                    .optional()?
                    .is_some()
            {
                out.eprintln(&format!(
                    "triage already attempted for {}/{} kind {}; escalate to the human instead",
                    project,
                    task.as_deref().unwrap_or("None"),
                    resolved_kind.as_deref().unwrap_or("None")
                ));
                return Ok(2);
            }
            let ev = evidence.as_deref().or(artifact.as_deref());
            add_event(
                db,
                &project,
                task.as_deref(),
                &event_type,
                &detail,
                ev,
                resolved_kind.as_deref(),
                diag.as_deref(),
            )?;
            Ok(0)
        }
        StateCmd::Refusals {
            project,
            task,
            role,
            round,
            raw,
        } => {
            let raw_path = env.resolve_path(&raw);
            let content = match fs::read_to_string(&raw_path) {
                Ok(s) => s,
                Err(_) => return Ok(0),
            };
            let val: Value = match serde_json::from_str(&content) {
                Ok(v) => v,
                Err(_) => return Ok(0),
            };
            let items = match val.as_object().and_then(|o| o.get("denials")).and_then(|v| v.as_array()) {
                Some(arr) => arr,
                None => return Ok(0),
            };
            let dicts: Vec<&Map<String, Value>> =
                items.iter().filter_map(|v| v.as_object()).collect();
            for item in &dicts {
                let text = refused_text(item);
                add_event(
                    db,
                    &project,
                    Some(&task),
                    "refused",
                    &format!("{role} round {round}: {text}"),
                    Some(&raw),
                    None,
                    None,
                )?;
            }
            if !dicts.is_empty() {
                let plural = if dicts.len() != 1 { "s" } else { "" };
                out.println(&format!(
                    "[{}] {task} round {round}: {role} had {} refused tool call{plural} (jks show {task})",
                    fmt_hhmmss(now_epoch()),
                    dicts.len()
                ));
            }
            Ok(0)
        }
        StateCmd::Escalate {
            project,
            task,
            question,
            kind,
            diagnostic,
            artifact,
            context,
            json,
        } => {
            let resolved_artifact = artifact
                .as_deref()
                .filter(|s| !s.is_empty())
                .map(|a| env.resolve_path(a).to_string_lossy().into_owned());
            let diag = match diagnostic.as_deref().filter(|s| !s.is_empty()) {
                Some(d) => bound_diagnostic(d, 20, 2000, false),
                None => extract_diagnostic(resolved_artifact.as_deref()),
            };
            let resolved_kind = match kind.as_deref() {
                None | Some("") | Some("auto") => {
                    classify_failure(Some(&question), diag.as_deref(), context.as_deref())
                        .map(str::to_string)
                }
                Some(k) => Some(k.to_string()),
            };
            db.execute(
                "INSERT INTO escalations(at, project, task, question, kind, diagnostic, artifact_path) VALUES (?,?,?,?,?,?,?)",
                params![
                    now_epoch(),
                    project,
                    task,
                    question,
                    resolved_kind,
                    diag,
                    artifact
                ],
            )?;
            let id = db.last_insert_rowid();
            add_event(
                db,
                &project,
                task.as_deref(),
                "escalated",
                &question,
                artifact.as_deref(),
                resolved_kind.as_deref(),
                diag.as_deref(),
            )?;
            if json {
                out.println(
                    &serde_json::to_string(&json!({
                        "id": id,
                        "kind": resolved_kind,
                        "diagnostic": diag,
                        "artifact_path": artifact,
                    }))
                    .unwrap(),
                );
            } else {
                out.println(&id.to_string());
            }
            Ok(0)
        }
        StateCmd::Answer { id, text } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let n = db.execute(
                "UPDATE escalations SET answer=?, answered_at=? WHERE id=? AND answer IS NULL",
                params![text, now_epoch(), id],
            )?;
            if n == 0 {
                let _ = db.execute_batch("ROLLBACK");
                return Ok(2);
            }
            let (e_proj, e_task): (String, Option<String>) = db.query_row(
                "SELECT project, task FROM escalations WHERE id=?",
                params![id],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )?;
            if let Some(ref task_id) = e_task {
                if !task_id.is_empty() {
                    let t = db
                        .query_row(
                            &format!(
                                "SELECT {} FROM tasks WHERE project=? AND task=?",
                                TaskRow::SELECT_COLS
                            ),
                            params![e_proj, task_id],
                            TaskRow::from_row,
                        )
                        .optional()?;
                    if let Some(t) = t {
                        append_note(db, &t, &format!("Answer to escalation #{id}: {text}"))?;
                        if t.status == "needs_you" {
                            set_status(
                                db,
                                &t,
                                "queued",
                                Some(&format!("answered escalation #{id}")),
                            )?;
                            out.println(&format!(
                                "{e_proj}/{task_id} queued with your answer as a note"
                            ));
                        }
                    }
                }
            }
            db.execute_batch("COMMIT")?;
            Ok(0)
        }
        StateCmd::Reconcile => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let rows = expire(db)?;
            db.execute_batch("COMMIT")?;
            out.println(&serde_json::to_string(&rows).unwrap());
            Ok(0)
        }
        StateCmd::Board { json, snapshot } => {
            if !snapshot {
                db.execute_batch("BEGIN IMMEDIATE")?;
                let _ = expire(db)?;
                db.execute_batch("COMMIT")?;
            }
            let t_now = now_epoch();
            let mut stmt = db.prepare(&format!(
                "SELECT {} FROM runs WHERE state='active' ORDER BY project, task",
                RunRow::SELECT_COLS
            ))?;
            let runs: Vec<RunRow> = stmt
                .query_map([], RunRow::from_row)?
                .collect::<Result<_, _>>()?;
            let mut stmt = db.prepare(&format!(
                "SELECT {} FROM runs WHERE state='interrupted' AND ended_at > ? ORDER BY ended_at DESC",
                RunRow::SELECT_COLS
            ))?;
            let stuck: Vec<RunRow> = stmt
                .query_map(params![t_now - 86400], RunRow::from_row)?
                .collect::<Result<_, _>>()?;
            let mut stmt = db.prepare(&format!(
                "SELECT {} FROM escalations WHERE answer IS NULL ORDER BY at",
                EscalationRow::SELECT_COLS
            ))?;
            let esc: Vec<EscalationRow> = stmt
                .query_map([], EscalationRow::from_row)?
                .collect::<Result<_, _>>()?;
            if json {
                let mut stmt = db.prepare(&format!(
                    "SELECT {} FROM runs WHERE state='done' ORDER BY ended_at DESC, id DESC LIMIT 10",
                    RunRow::SELECT_COLS
                ))?;
                let recent: Vec<RunRow> = stmt
                    .query_map([], RunRow::from_row)?
                    .collect::<Result<_, _>>()?;
                let active: Vec<Value> = runs
                    .iter()
                    .map(|r| {
                        let mut v = serde_json::to_value(r).unwrap();
                        let age = r.stage_at.filter(|&sa| sa != 0).map(|sa| t_now - sa);
                        if let Some(o) = v.as_object_mut() {
                            o.insert("stage_age_sec".into(), json!(age));
                        }
                        v
                    })
                    .collect();
                out.println(
                    &serde_json::to_string(&json!({
                        "active": active,
                        "interrupted": stuck,
                        "waiting": esc,
                        "recent": recent,
                        "counts": task_counts_json(db)?,
                    }))
                    .unwrap(),
                );
                return Ok(0);
            }
            out.println(&format!("ACTIVE RUNS ({}/{})", runs.len(), env.max_active));
            for r in &runs {
                let stage = match r.stage.as_deref().filter(|s| !s.is_empty()) {
                    Some(s) => format!("  {s} for {}", fmt_ago(r.stage_at, t_now)),
                    None => String::new(),
                };
                out.println(&format!(
                    "  {:<18} {:<10} {:<13} r{} since {}  lease {}  {}{}",
                    r.project,
                    r.task,
                    r.role,
                    r.round,
                    fmt_ts(Some(r.started_at)),
                    fmt_ts(Some(r.lease_until)),
                    r.pane.as_deref().unwrap_or(""),
                    stage
                ));
            }
            out.println(&format!("\nINTERRUPTED, LAST 24H ({})", stuck.len()));
            for r in &stuck {
                out.println(&format!(
                    "  {:<18} {:<10} {:<13} at {}",
                    r.project,
                    r.task,
                    r.role,
                    fmt_ts(r.ended_at)
                ));
            }
            out.println(&format!("\nWAITING FOR YOU ({})", esc.len()));
            for e in &esc {
                let tag = match e.kind.as_deref().filter(|s| !s.is_empty()) {
                    Some(k) => format!("[{k}] "),
                    None => String::new(),
                };
                out.println(&format!(
                    "  #{} {}/{}: {}{}",
                    e.id,
                    e.project,
                    e.task.as_deref().unwrap_or("-"),
                    tag,
                    e.question
                ));
            }
            Ok(0)
        }
        StateCmd::Report { hours, project } => {
            let since = now_epoch() - hours * 3600;
            let where_sql = if project.is_some() {
                "at >= ? AND project = ?"
            } else {
                "at >= ?"
            };
            let fetch_events = |kind: &str| -> rusqlite::Result<Vec<EventRow>> {
                let sql = format!(
                    "SELECT {} FROM events WHERE {where_sql} AND type=? ORDER BY at",
                    EventRow::SELECT_COLS
                );
                let mut stmt = db.prepare(&sql)?;
                let rows = if let Some(ref p) = project {
                    stmt.query_map(params![since, p, kind], EventRow::from_row)?
                        .collect::<Result<Vec<_>, _>>()?
                } else {
                    stmt.query_map(params![since, kind], EventRow::from_row)?
                        .collect::<Result<Vec<_>, _>>()?
                };
                Ok(rows)
            };

            out.println(&format!("# jks report, last {hours}h\n"));
            out.println("## Done (with evidence)");
            let done = fetch_events("done")?;
            for e in &done {
                out.println(&format!(
                    "- {}/{}: {} [{}]",
                    e.project,
                    e.task.as_deref().unwrap_or(""),
                    e.detail.as_deref().unwrap_or(""),
                    e.evidence.as_deref().filter(|s| !s.is_empty()).unwrap_or("NO EVIDENCE")
                ));
            }
            if done.is_empty() {
                out.println("- none");
            }

            out.println("\n## In progress");
            let mut stmt = db.prepare(&format!(
                "SELECT {} FROM runs WHERE state='active' ORDER BY project, task",
                RunRow::SELECT_COLS
            ))?;
            let active: Vec<RunRow> = stmt
                .query_map([], RunRow::from_row)?
                .collect::<Result<_, _>>()?;
            for r in &active {
                out.println(&format!(
                    "- {}/{}: {} round {} since {}",
                    r.project,
                    r.task,
                    r.role,
                    r.round,
                    fmt_ts(Some(r.started_at))
                ));
            }
            for e in fetch_events("interrupted")? {
                out.println(&format!(
                    "- {}/{}: INTERRUPTED, {}",
                    e.project,
                    e.task.as_deref().unwrap_or(""),
                    e.detail.as_deref().unwrap_or("")
                ));
            }
            if active.is_empty() {
                out.println("- no active runs");
            }

            out.println("\n## Waiting for you");
            let mut stmt = db.prepare(&format!(
                "SELECT {} FROM escalations WHERE answer IS NULL ORDER BY at",
                EscalationRow::SELECT_COLS
            ))?;
            let esc: Vec<EscalationRow> = stmt
                .query_map([], EscalationRow::from_row)?
                .collect::<Result<_, _>>()?;
            for e in &esc {
                let tag = match e.kind.as_deref().filter(|s| !s.is_empty()) {
                    Some(k) => format!("[{k}] "),
                    None => String::new(),
                };
                out.println(&format!(
                    "- #{} {}/{}: {}{}",
                    e.id,
                    e.project,
                    e.task.as_deref().unwrap_or("-"),
                    tag,
                    e.question
                ));
            }
            if esc.is_empty() {
                out.println("- nothing");
            }

            out.println("\n## Decisions made for you");
            let dec = fetch_events("decision")?;
            for e in &dec {
                out.println(&format!(
                    "- {}/{}: {}",
                    e.project,
                    e.task.as_deref().unwrap_or("-"),
                    e.detail.as_deref().unwrap_or("")
                ));
            }
            if dec.is_empty() {
                out.println("- none");
            }

            out.println("\n## Failures and triage");
            let fsql = format!(
                "SELECT COALESCE(kind, 'unclassified') AS k, COUNT(*) AS n FROM escalations WHERE {where_sql} GROUP BY k ORDER BY n DESC, k"
            );
            let mut stmt = db.prepare(&fsql)?;
            let fkinds: Vec<(String, i64)> = if let Some(ref p) = project {
                stmt.query_map(params![since, p], |r| Ok((r.get(0)?, r.get(1)?)))?
                    .collect::<Result<_, _>>()?
            } else {
                stmt.query_map(params![since], |r| Ok((r.get(0)?, r.get(1)?)))?
                    .collect::<Result<_, _>>()?
            };
            let tsql = format!(
                "SELECT {} FROM events WHERE {where_sql} AND type IN ('triage-attempted', 'triage-resolved', 'triage-escalated') ORDER BY at",
                EventRow::SELECT_COLS
            );
            let mut stmt = db.prepare(&tsql)?;
            let triage: Vec<EventRow> = if let Some(ref p) = project {
                stmt.query_map(params![since, p], EventRow::from_row)?
                    .collect::<Result<_, _>>()?
            } else {
                stmt.query_map(params![since], EventRow::from_row)?
                    .collect::<Result<_, _>>()?
            };
            for (k, n) in &fkinds {
                out.println(&format!("- failure {k}: {n}"));
            }
            for e in &triage {
                let tag = match e.kind.as_deref().filter(|s| !s.is_empty()) {
                    Some(k) => format!(" [{k}]"),
                    None => String::new(),
                };
                out.println(&format!(
                    "- {}{} {}/{}: {}",
                    e.event_type,
                    tag,
                    e.project,
                    e.task.as_deref().unwrap_or("-"),
                    e.detail.as_deref().unwrap_or("")
                ));
            }
            if fkinds.is_empty() && triage.is_empty() {
                out.println("- none");
            }

            out.println("\n## Runs and cost per task");
            let csql = if project.is_some() {
                "SELECT project, task, COUNT(*) AS n, MAX(round) AS rounds, SUM(cost_usd) AS usd \
                 FROM runs WHERE started_at >= ? AND project = ? GROUP BY project, task ORDER BY project, task"
            } else {
                "SELECT project, task, COUNT(*) AS n, MAX(round) AS rounds, SUM(cost_usd) AS usd \
                 FROM runs WHERE started_at >= ? GROUP BY project, task ORDER BY project, task"
            };
            let mut stmt = db.prepare(csql)?;
            let costs: Vec<(String, String, i64, i64, Option<f64>)> = if let Some(ref p) = project {
                stmt.query_map(params![since, p], |r| {
                    Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?))
                })?
                .collect::<Result<_, _>>()?
            } else {
                stmt.query_map(params![since], |r| {
                    Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?))
                })?
                .collect::<Result<_, _>>()?
            };
            for (proj, task, n, rounds, usd) in &costs {
                let usd_str = match usd {
                    Some(u) => format!("${u:.2}"),
                    None => "cost not recorded".to_string(),
                };
                out.println(&format!("- {proj}/{task}: {n} runs, {rounds} rounds, {usd_str}"));
            }
            if costs.is_empty() {
                out.println("- none");
            }

            out.println("\n## Refused commands (by first two words)");
            let refused_rows: Vec<(String, Option<String>, Option<String>)> = fetch_events("refused")?
                .into_iter()
                .map(|e| (e.project, e.task, e.detail))
                .collect();
            let groups = refused_groups(&refused_rows);
            for (key, n, tickets) in &groups {
                let rs = if *n != 1 { "s" } else { "" };
                let ts = if *tickets != 1 { "s" } else { "" };
                out.println(&format!("- {key}: {n} refusal{rs} in {tickets} ticket{ts}"));
            }
            if groups.is_empty() {
                out.println("- none");
            }
            Ok(0)
        }
        StateCmd::Watch(args) => {
            let mut buf = Vec::new();
            let rc = run_watch_direct(db, &args, &mut buf)?;
            out.stdout.push_str(&String::from_utf8_lossy(&buf));
            Ok(rc)
        }
        StateCmd::Projects { json } => {
            let items = registered_projects(db, env)?;
            if json {
                out.println(&serde_json::to_string(&items).unwrap());
                return Ok(0);
            }
            if items.is_empty() {
                out.println("  no registered projects (run 'jks setup --repo <path>' or pass '--repo <path>' to 'jks new')");
                return Ok(0);
            }
            for p in &items {
                let repo = p.repo_dir.as_deref().unwrap_or("(repo.path unset)");
                let flag = if p.exists { "" } else { " [missing]" };
                out.println(&format!(
                    "  {:<18} {:<8} {}{}  (cfg: {})",
                    p.name, p.layout, repo, flag, p.cfg_dir
                ));
            }
            Ok(0)
        }
        StateCmd::Orch { cmd } => match cmd {
            OrchCmd::Register {
                project,
                backend,
                target,
                pid,
            } => {
                let ns = std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map(|d| d.as_nanos() as i64)
                    .unwrap_or_else(|_| now_epoch() * 1_000_000_000);
                db.execute(
                    "INSERT INTO orchestrators(project, backend, target, pid, updated_at, updated_ns) VALUES (?,?,?,?,?,?) \
                     ON CONFLICT(project) DO UPDATE SET backend=excluded.backend, target=excluded.target, \
                     pid=excluded.pid, updated_at=excluded.updated_at, updated_ns=excluded.updated_ns",
                    params![project, backend, target, pid, now_epoch(), ns],
                )?;
                out.println(&format!("{project} {backend} {target}"));
                Ok(0)
            }
            OrchCmd::Lookup {
                project,
                feature,
                backend,
                json,
            } => {
                type OrchRow = (String, String, String, Option<i64>, i64, Option<i64>);
                let row_from = |r: &rusqlite::Row<'_>| -> rusqlite::Result<OrchRow> {
                    Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?, r.get(5)?))
                };
                let order = "ORDER BY COALESCE(updated_ns, updated_at * 1000000000) DESC LIMIT 1";
                let mut candidates: Vec<String> = Vec::new();
                if let Some(ref f) = feature {
                    if !f.is_empty() {
                        candidates.push(format!("feature:{}", normalize_feature(f)));
                    }
                }
                if let Some(ref p) = project {
                    if !p.is_empty() {
                        candidates.push(p.clone());
                    }
                }
                let mut row = None;
                if !candidates.is_empty() {
                    candidates.push("*".to_string());
                    let ph = vec!["?"; candidates.len()].join(",");
                    let cond = if backend.is_some() { " AND backend=?" } else { "" };
                    let sql = format!(
                        "SELECT project, backend, target, pid, updated_at, updated_ns FROM orchestrators WHERE project IN ({ph}){cond} {order}"
                    );
                    let mut dyn_params: Vec<rusqlite::types::Value> = candidates
                        .into_iter()
                        .map(rusqlite::types::Value::Text)
                        .collect();
                    if let Some(ref b) = backend {
                        dyn_params.push(rusqlite::types::Value::Text(b.clone()));
                    }
                    row = db
                        .query_row(&sql, rusqlite::params_from_iter(dyn_params.iter()), row_from)
                        .optional()?;
                }
                if row.is_none() {
                    let where_sql = if backend.is_some() {
                        "WHERE project NOT LIKE 'feature:%' AND backend=?"
                    } else {
                        "WHERE project NOT LIKE 'feature:%'"
                    };
                    let sql = format!(
                        "SELECT project, backend, target, pid, updated_at, updated_ns FROM orchestrators {where_sql} {order}"
                    );
                    row = match backend.as_deref() {
                        Some(b) => db.query_row(&sql, params![b], row_from).optional()?,
                        None => db.query_row(&sql, [], row_from).optional()?,
                    };
                }
                let (p, b, t, pid, updated_at, updated_ns) = match row {
                    Some(r) => r,
                    None => return Ok(1),
                };
                if json {
                    out.println(
                        &serde_json::to_string(&json!({
                            "project": p,
                            "backend": b,
                            "target": t,
                            "pid": pid,
                            "updated_at": updated_at,
                            "updated_ns": updated_ns,
                        }))
                        .unwrap(),
                    );
                } else {
                    out.println(&format!("{b}\t{t}"));
                }
                Ok(0)
            }
        },
        StateCmd::Task { cmd } => run_task_cmd(db, env, cmd, out),
        StateCmd::Feature { cmd } => run_feature_cmd(db, env, cmd, out),
    }
}

fn run_run_cmd(
    db: &Connection,
    env: &RuntimeEnv,
    cmd: RunCmd,
    out: &mut CmdOutput,
) -> rusqlite::Result<i32> {
    match cmd {
        RunCmd::Start {
            project,
            task,
            role,
            kind,
            round,
            pane,
            worktree,
            harness,
            model,
            stage,
            pid,
            lease_sec,
            claim_task,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let _ = expire(db)?;
            let t = db
                .query_row(
                    &format!(
                        "SELECT {} FROM tasks WHERE project=? AND task=?",
                        TaskRow::SELECT_COLS
                    ),
                    params![project, task],
                    TaskRow::from_row,
                )
                .optional()?;
            if let Some(ref t) = t {
                if t.status == "paused" {
                    let _ = db.execute_batch("ROLLBACK");
                    out.eprintln(&format!(
                        "PAUSED {project}/{task}; resume it with 'jks resume {project}/{task}' first"
                    ));
                    return Ok(7);
                }
                if matches!(t.status.as_str(), "cancelled" | "done") {
                    let _ = db.execute_batch("ROLLBACK");
                    out.eprintln(&format!(
                        "{project}/{task} is {}; cannot start a run",
                        t.status
                    ));
                    return Ok(2);
                }
            }
            let busy: Option<(i64, String)> = db
                .query_row(
                    "SELECT id, role FROM runs WHERE state='active' AND project=? AND task=?",
                    params![project, task],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()?;
            if let Some((bid, brole)) = busy {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&format!("CLAIMED by run {bid} ({brole})"));
                return Ok(5);
            }
            let prev: Option<(i64, String, Option<i64>)> = db
                .query_row(
                    "SELECT id, state, pid FROM runs WHERE state IN ('paused', 'interrupted') AND project=? AND task=? ORDER BY id DESC LIMIT 1",
                    params![project, task],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                )
                .optional()?;
            if let Some((prev_id, prev_state, Some(prev_pid))) = prev {
                if pid_is_jks(prev_pid) {
                    let _ = db.execute_batch("ROLLBACK");
                    out.eprintln(&format!(
                        "CLAIMED by stopping {prev_state} run {prev_id} (pid {prev_pid}); retry in a moment"
                    ));
                    return Ok(5);
                }
            }
            let active: i64 = db.query_row(
                "SELECT COUNT(*) FROM runs WHERE state='active'",
                [],
                |r| r.get(0),
            )?;
            if active >= env.max_active {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&format!("AT_CAPACITY {active}/{} runs active", env.max_active));
                return Ok(6);
            }
            let t_now = now_epoch();
            let stage_at = stage.as_deref().filter(|s| !s.is_empty()).map(|_| t_now);
            db.execute(
                "INSERT INTO runs(project, task, role, kind, round, pane, worktree, harness, model, pid, \
                 started_at, lease_until, stage, stage_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                params![
                    project,
                    task,
                    role,
                    kind,
                    round,
                    pane,
                    worktree,
                    harness,
                    model,
                    pid,
                    t_now,
                    t_now + lease_sec,
                    stage,
                    stage_at
                ],
            )?;
            let rid = db.last_insert_rowid();
            add_event(
                db,
                &project,
                Some(&task),
                "started",
                &format!("{role} {kind} round {round}"),
                None,
                None,
                None,
            )?;
            if claim_task {
                if let Some(ref t) = t {
                    if t.status != "running" {
                        set_status(db, t, "running", Some(&format!("starting run {rid}")))?;
                        close_escalations(db, t, "superseded by a new run")?;
                    }
                } else {
                    db.execute(
                        "INSERT OR IGNORE INTO tasks(project, task, title, status, priority, repo_dir, created_at, updated_at) \
                         VALUES (?, ?, '', 'running', 2, NULL, ?, ?)",
                        params![project, task, t_now, t_now],
                    )?;
                }
            } else if t.is_none() {
                // Mirror connect()'s legacy backfill so daemon-backed views stay consistent with direct mode.
                db.execute(
                    "INSERT OR IGNORE INTO tasks(project, task, title, status, priority, repo_dir, created_at, updated_at) \
                     VALUES (?, ?, '', 'running', 2, NULL, ?, ?)",
                    params![project, task, t_now, t_now],
                )?;
            }
            db.execute_batch("COMMIT")?;
            out.println(&rid.to_string());
            Ok(0)
        }
        RunCmd::Adopt {
            id,
            project,
            task,
            pane,
            worktree,
            harness,
            model,
            pid,
            lease_sec,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let _ = expire(db)?;
            let r = db
                .query_row(
                    &format!(
                        "SELECT {} FROM runs WHERE id=? AND project=? AND task=?",
                        RunRow::SELECT_COLS
                    ),
                    params![id, project, task],
                    RunRow::from_row,
                )
                .optional()?;
            let r = match r {
                Some(r) => r,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    out.eprintln(&format!("no run {id} for {project}/{task}"));
                    return Ok(5);
                }
            };
            let t_status: Option<String> = db
                .query_row(
                    "SELECT status FROM tasks WHERE project=? AND task=?",
                    params![project, task],
                    |row| row.get(0),
                )
                .optional()?;
            if r.state == "paused" || t_status.as_deref() == Some("paused") {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&format!("PAUSED {project}/{task} (run {id})"));
                return Ok(7);
            }
            if let Some(ref st) = t_status {
                if matches!(st.as_str(), "cancelled" | "done") {
                    if r.state == "active" {
                        db.execute(
                            "UPDATE runs SET state='interrupted', ended_at=?, result=? WHERE id=?",
                            params![now_epoch(), format!("task {st}"), id],
                        )?;
                        db.execute_batch("COMMIT")?;
                    } else {
                        let _ = db.execute_batch("ROLLBACK");
                    }
                    out.eprintln(&format!("{project}/{task} is {st}; cannot adopt run {id}"));
                    return Ok(2);
                }
            }
            if r.state != "active" {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&format!("RUN_NOT_ACTIVE {id} ({})", r.state));
                return Ok(5);
            }
            db.execute(
                "UPDATE runs SET pid=COALESCE(?, pid), pane=COALESCE(NULLIF(?, ''), pane), \
                 worktree=COALESCE(?, worktree), harness=COALESCE(?, harness), \
                 model=COALESCE(?, model), lease_until=? WHERE id=?",
                params![pid, pane, worktree, harness, model, now_epoch() + lease_sec, id],
            )?;
            db.execute_batch("COMMIT")?;
            out.println(&id.to_string());
            Ok(0)
        }
        RunCmd::Release {
            id,
            restore_status,
            reason,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let r = db
                .query_row(
                    &format!("SELECT {} FROM runs WHERE id=?", RunRow::SELECT_COLS),
                    params![id],
                    RunRow::from_row,
                )
                .optional()?;
            let r = match r {
                Some(r) => r,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            let reason_str = reason.as_deref().filter(|s| !s.is_empty()).unwrap_or("spawn failed");
            if r.state == "active" {
                db.execute(
                    "UPDATE runs SET state='interrupted', ended_at=?, result=? WHERE id=?",
                    params![now_epoch(), reason_str, id],
                )?;
                add_event(
                    db,
                    &r.project,
                    Some(&r.task),
                    "interrupted",
                    &format!("run {id} {reason_str}"),
                    None,
                    Some("harness_config"),
                    None,
                )?;
            }
            if let Some(ref restore) = restore_status {
                let t = db
                    .query_row(
                        &format!(
                            "SELECT {} FROM tasks WHERE project=? AND task=?",
                            TaskRow::SELECT_COLS
                        ),
                        params![r.project, r.task],
                        TaskRow::from_row,
                    )
                    .optional()?;
                if let Some(t) = t {
                    if t.status == "running" && !has_active_run(db, &t.project, &t.task)? {
                        set_status(db, &t, restore, Some(reason_str))?;
                    }
                }
            }
            db.execute_batch("COMMIT")?;
            Ok(0)
        }
        RunCmd::Checkpoint {
            id,
            conversation,
            harness,
            round,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let r = db
                .query_row(
                    &format!("SELECT {} FROM runs WHERE id=?", RunRow::SELECT_COLS),
                    params![id],
                    RunRow::from_row,
                )
                .optional()?;
            let r = match r {
                Some(r) => r,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            db.execute(
                "UPDATE runs SET conversation_id=?, round=COALESCE(?, round) WHERE id=?",
                params![conversation, round, id],
            )?;
            let eff_harness = harness.as_deref().or(r.harness.as_deref());
            let eff_round = round.unwrap_or(r.round);
            db.execute(
                "UPDATE tasks SET conv_id=?, conv_harness=COALESCE(?, conv_harness), \
                 conv_round=COALESCE(?, conv_round), updated_at=? WHERE project=? AND task=?",
                params![
                    conversation,
                    eff_harness,
                    eff_round,
                    now_epoch(),
                    r.project,
                    r.task
                ],
            )?;
            db.execute_batch("COMMIT")?;
            Ok(0)
        }
        RunCmd::Status { id } => {
            let state: Option<String> = db
                .query_row("SELECT state FROM runs WHERE id=?", params![id], |r| r.get(0))
                .optional()?;
            match state {
                Some(s) => {
                    out.println(&s);
                    Ok(0)
                }
                None => Ok(2),
            }
        }
        RunCmd::Finish {
            id,
            result,
            evidence,
            cost,
            tokens_in,
            tokens_out,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let r = db
                .query_row(
                    &format!("SELECT {} FROM runs WHERE id=?", RunRow::SELECT_COLS),
                    params![id],
                    RunRow::from_row,
                )
                .optional()?;
            let r = match r {
                Some(r) => r,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    out.eprintln(&format!("no run {id}"));
                    return Ok(2);
                }
            };
            if r.state != "active" {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&format!("run {id} is {}, not active", r.state));
                return Ok(2);
            }
            db.execute(
                "UPDATE runs SET state='done', ended_at=?, result=?, cost_usd=COALESCE(?, cost_usd), \
                 tokens_in=COALESCE(?, tokens_in), tokens_out=COALESCE(?, tokens_out) WHERE id=? AND state='active'",
                params![now_epoch(), result, cost, tokens_in, tokens_out, id],
            )?;
            add_event(
                db,
                &r.project,
                Some(&r.task),
                "finished",
                &format!("{} {}: {result}", r.role, r.kind),
                evidence.as_deref(),
                None,
                None,
            )?;
            db.execute_batch("COMMIT")?;
            Ok(0)
        }
        RunCmd::Usage {
            id,
            cost,
            tokens_in,
            tokens_out,
        } => {
            let n = db.execute(
                "UPDATE runs SET cost_usd=COALESCE(?, cost_usd), tokens_in=COALESCE(?, tokens_in), \
                 tokens_out=COALESCE(?, tokens_out) WHERE id=? AND state IN ('active', 'paused')",
                params![cost, tokens_in, tokens_out, id],
            )?;
            Ok(if n > 0 { 0 } else { 2 })
        }
        RunCmd::PriorCost { id } => {
            let row: Option<(String, String)> = db
                .query_row(
                    "SELECT project, task FROM runs WHERE id=?",
                    params![id],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()?;
            let (project, task) = match row {
                Some(r) => r,
                None => return Ok(2),
            };
            let mut stmt = db.prepare(
                "SELECT state, cost_usd FROM runs WHERE project=? AND task=? AND id < ? ORDER BY id DESC",
            )?;
            let rows = stmt.query_map(params![project, task, id], |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, Option<f64>>(1)?))
            })?;
            let mut total = 0.0f64;
            for row in rows {
                let (state, cost) = row?;
                if state != "paused" {
                    break;
                }
                total += cost.unwrap_or(0.0);
            }
            out.println(&format!("{total:.4}"));
            Ok(0)
        }
        RunCmd::Heartbeat { id, lease_sec } => {
            let n = db.execute(
                "UPDATE runs SET lease_until=? WHERE id=? AND state='active'",
                params![now_epoch() + lease_sec, id],
            )?;
            Ok(if n > 0 { 0 } else { 2 })
        }
        RunCmd::Stage { id, stage, round } => {
            let n = db.execute(
                "UPDATE runs SET stage=?, stage_at=?, round=COALESCE(?, round) WHERE id=? AND state='active'",
                params![stage, now_epoch(), round, id],
            )?;
            Ok(if n > 0 { 0 } else { 2 })
        }
    }
}

fn run_task_cmd(
    db: &Connection,
    env: &RuntimeEnv,
    cmd: TaskCmd,
    out: &mut CmdOutput,
) -> rusqlite::Result<i32> {
    match cmd {
        TaskCmd::Add {
            project,
            task,
            title,
            status,
            priority,
            repo_dir,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let existing = db
                .query_row(
                    &format!(
                        "SELECT {} FROM tasks WHERE project=? AND task=?",
                        TaskRow::SELECT_COLS
                    ),
                    params![project, task],
                    TaskRow::from_row,
                )
                .optional()?;
            let abs_repo = repo_dir
                .as_deref()
                .filter(|s| !s.is_empty())
                .map(|r| normalize_abspath(&env.cwd, r));
            if let Some(t) = existing {
                let new_title = title.as_deref().unwrap_or(&t.title).to_string();
                let new_repo = abs_repo.or_else(|| t.repo_dir.clone());
                if new_title != t.title || new_repo != t.repo_dir {
                    db.execute(
                        "UPDATE tasks SET title=?, repo_dir=?, updated_at=? WHERE id=?",
                        params![new_title, new_repo, now_epoch(), t.id],
                    )?;
                    add_event(
                        db,
                        &project,
                        Some(&task),
                        "edited",
                        &format!(
                            "title '{}', repo {}",
                            new_title,
                            new_repo.as_deref().unwrap_or("None")
                        ),
                        None,
                        None,
                        None,
                    )?;
                }
                db.execute_batch("COMMIT")?;
                out.println(&format!("{project}/{task} {}", t.status));
                return Ok(0);
            }
            let t_now = now_epoch();
            let title_str = title.as_deref().unwrap_or("");
            db.execute(
                "INSERT INTO tasks(project, task, title, status, priority, repo_dir, created_at, updated_at) \
                 VALUES (?,?,?,?,?,?,?,?)",
                params![project, task, title_str, "draft", priority, abs_repo, t_now, t_now],
            )?;
            let id = db.last_insert_rowid();
            add_event(
                db,
                &project,
                Some(&task),
                "created",
                title_str,
                None,
                None,
                None,
            )?;
            let t = db.query_row(
                &format!("SELECT {} FROM tasks WHERE id=?", TaskRow::SELECT_COLS),
                params![id],
                TaskRow::from_row,
            )?;
            if status == "queued" {
                if let Some(err) = not_ready(env, &t) {
                    db.execute_batch("COMMIT")?;
                    out.println(&format!("{project}/{task} draft"));
                    out.eprintln(&err);
                    return Ok(3);
                }
                set_status(db, &t, "queued", None)?;
            }
            db.execute_batch("COMMIT")?;
            out.println(&format!("{project}/{task} {status}"));
            Ok(0)
        }
        TaskCmd::Set {
            task_ref,
            status,
            priority,
            title,
            detail,
            force,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let _ = expire(db)?;
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            if let Some(ref st) = status {
                if st != &t.status {
                    let mut err = if force {
                        None
                    } else {
                        check_transition(db, env, &t, st)?
                    };
                    if err.is_none() && !force && st == "queued" {
                        err = task_file_error(env, &t);
                    }
                    if let Some(err) = err {
                        let _ = db.execute_batch("ROLLBACK");
                        out.eprintln(&err);
                        return Ok(3);
                    }
                    set_status(db, &t, st, detail.as_deref())?;
                    if matches!(st.as_str(), "cancelled" | "done") {
                        db.execute(
                            "UPDATE tasks SET conv_id=NULL, conv_harness=NULL, conv_round=NULL WHERE id=?",
                            params![t.id],
                        )?;
                    }
                    if matches!(st.as_str(), "cancelled" | "running" | "review")
                        || (st == "queued" && t.status == "needs_you")
                    {
                        let close_msg = match st.as_str() {
                            "cancelled" => "cancelled",
                            "running" => "superseded by a new run",
                            "review" => "superseded by an approval",
                            _ => "queued again",
                        };
                        close_escalations(db, &t, close_msg)?;
                    }
                }
            }
            if let Some(p) = priority {
                if p != t.priority {
                    db.execute(
                        "UPDATE tasks SET priority=?, updated_at=? WHERE id=?",
                        params![p, now_epoch(), t.id],
                    )?;
                    add_event(
                        db,
                        &t.project,
                        Some(&t.task),
                        "priority",
                        &format!("{} -> {p}", t.priority),
                        None,
                        None,
                        None,
                    )?;
                }
            }
            if let Some(ref new_title) = title {
                if new_title != &t.title {
                    db.execute(
                        "UPDATE tasks SET title=?, updated_at=? WHERE id=?",
                        params![new_title, now_epoch(), t.id],
                    )?;
                    add_event(
                        db,
                        &t.project,
                        Some(&t.task),
                        "edited",
                        &format!("title '{new_title}'"),
                        None,
                        None,
                        None,
                    )?;
                }
            }
            db.execute_batch("COMMIT")?;
            let (cur_status, cur_prio): (String, i64) = db.query_row(
                "SELECT status, priority FROM tasks WHERE id=?",
                params![t.id],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )?;
            out.println(&format!("{}/{}: {cur_status}, P{cur_prio}", t.project, t.task));
            Ok(0)
        }
        TaskCmd::Note {
            task_ref,
            text,
            clear,
            replace,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            if clear {
                db.execute(
                    "UPDATE tasks SET note=NULL, updated_at=? WHERE id=?",
                    params![now_epoch(), t.id],
                )?;
                let msg = text.as_deref().filter(|s| !s.is_empty()).unwrap_or("note cleared");
                add_event(
                    db,
                    &t.project,
                    Some(&t.task),
                    "note",
                    msg,
                    None,
                    None,
                    None,
                )?;
            } else if let Some(trimmed) = text.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                if replace {
                    db.execute(
                        "UPDATE tasks SET note=?, updated_at=? WHERE id=?",
                        params![trimmed, now_epoch(), t.id],
                    )?;
                    let short: String = trimmed.chars().take(200).collect();
                    add_event(
                        db,
                        &t.project,
                        Some(&t.task),
                        "note",
                        &short,
                        None,
                        None,
                        None,
                    )?;
                } else {
                    append_note(db, &t, trimmed)?;
                }
            } else {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln("--text is empty");
                return Ok(2);
            }
            db.execute_batch("COMMIT")?;
            out.println(&format!(
                "{}/{}: note {}",
                t.project,
                t.task,
                if clear { "cleared" } else { "saved for the next run" }
            ));
            Ok(0)
        }
        TaskCmd::Retry {
            task_ref,
            text,
            review,
            fresh,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let _ = expire(db)?;
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            let mut err = if t.status != "queued" {
                check_transition(db, env, &t, "queued")?
            } else {
                None
            };
            if err.is_some() && review && t.status == "done" && stale_member(db, &t)? {
                err = None;
            }
            if let Some(err) = err {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&err);
                return Ok(3);
            }
            if let Some(trimmed) = text.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                append_note(db, &t, trimmed)?;
            }
            let resume = if review { Some("review") } else { None };
            if fresh {
                db.execute(
                    "UPDATE tasks SET status='queued', resume_at=?, conv_id=NULL, conv_harness=NULL, conv_round=NULL, \
                     updated_at=? WHERE id=?",
                    params![resume, now_epoch(), t.id],
                )?;
            } else {
                db.execute(
                    "UPDATE tasks SET status='queued', resume_at=?, updated_at=? WHERE id=?",
                    params![resume, now_epoch(), t.id],
                )?;
            }
            close_escalations(
                db,
                &t,
                if review { "re-review requested" } else { "retried" },
            )?;
            let detail = format!(
                "{} -> queued{}{}",
                t.status,
                if review { ", review only" } else { "" },
                if fresh { ", fresh session" } else { "" }
            );
            add_event(
                db,
                &t.project,
                Some(&t.task),
                "retry",
                &detail,
                None,
                None,
                None,
            )?;
            db.execute_batch("COMMIT")?;
            out.println(&format!(
                "{}/{}: queued for {}",
                t.project,
                t.task,
                if review { "review only" } else { "another run" }
            ));
            Ok(0)
        }
        TaskCmd::Checkpoint { task_ref, clear } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            let payload = json!({
                "conv_id": t.conv_id,
                "conv_harness": t.conv_harness,
                "conv_round": t.conv_round,
            });
            if clear && (t.conv_id.is_some() || t.conv_harness.is_some() || t.conv_round.is_some()) {
                db.execute(
                    "UPDATE tasks SET conv_id=NULL, conv_harness=NULL, conv_round=NULL, updated_at=? WHERE id=?",
                    params![now_epoch(), t.id],
                )?;
            }
            db.execute_batch("COMMIT")?;
            out.println(&serde_json::to_string(&payload).unwrap());
            Ok(0)
        }
        TaskCmd::Pause { task_ref, reason } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let _ = expire(db)?;
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            if t.status == "paused" {
                db.execute_batch("COMMIT")?;
                out.println(&format!("{}: already paused", t.ref_str()));
                return Ok(0);
            }
            if !matches!(t.status.as_str(), "running" | "queued") {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&format!(
                    "{}: cannot pause from {} (only running or queued tickets can be paused)",
                    t.ref_str(),
                    t.status
                ));
                return Ok(3);
            }
            let mut stmt = db.prepare(
                "SELECT id, pid FROM runs WHERE state='active' AND project=? AND task=?",
            )?;
            let active: Vec<(i64, Option<i64>)> = stmt
                .query_map(params![t.project, t.task], |r| Ok((r.get(0)?, r.get(1)?)))?
                .collect::<Result<_, _>>()?;
            for (rid, _) in &active {
                db.execute(
                    "UPDATE runs SET state='paused', ended_at=?, result='paused' WHERE id=?",
                    params![now_epoch(), rid],
                )?;
            }
            set_status(
                db,
                &t,
                "paused",
                reason.as_deref().filter(|s| !s.is_empty()),
            )?;
            db.execute_batch("COMMIT")?;
            let mut signaled = Vec::new();
            for (_, pid) in active {
                if let Some(pid) = pid {
                    if signal_jks_pid(pid) {
                        signaled.push(pid.to_string());
                    }
                }
            }
            let extra = if signaled.is_empty() {
                String::new()
            } else {
                format!(" (signaled pid {})", signaled.join(", "))
            };
            out.println(&format!("{}: paused{extra}", t.ref_str()));
            Ok(0)
        }
        TaskCmd::Unpause {
            task_ref,
            text,
            fresh,
        } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let _ = expire(db)?;
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            if !matches!(t.status.as_str(), "paused" | "needs_you" | "queued") {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&format!(
                    "{}: cannot resume from {} (expected paused or needs_you)",
                    t.ref_str(),
                    t.status
                ));
                return Ok(3);
            }
            let err = match no_snapshot(db, &t)? {
                Some(e) => Some(e),
                None => task_file_error(env, &t),
            };
            if let Some(err) = err {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&err);
                return Ok(3);
            }
            if let Some(trimmed) = text.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                append_note(db, &t, trimmed)?;
            }
            if fresh {
                db.execute(
                    "UPDATE tasks SET status='queued', resume_at=NULL, conv_id=NULL, conv_harness=NULL, conv_round=NULL, \
                     updated_at=? WHERE id=?",
                    params![now_epoch(), t.id],
                )?;
            } else if t.status == "needs_you" {
                db.execute(
                    "UPDATE tasks SET status='queued', resume_at=NULL, updated_at=? WHERE id=?",
                    params![now_epoch(), t.id],
                )?;
            } else {
                db.execute(
                    "UPDATE tasks SET status='queued', updated_at=? WHERE id=?",
                    params![now_epoch(), t.id],
                )?;
            }
            close_escalations(db, &t, "resumed")?;
            let has_conv = t.conv_id.as_deref().map(|s| !s.is_empty()).unwrap_or(false);
            let note = if fresh {
                ", fresh session"
            } else if has_conv {
                ", keeping saved session"
            } else {
                ""
            };
            add_event(
                db,
                &t.project,
                Some(&t.task),
                "resumed",
                &format!("{} -> queued{note}", t.status),
                None,
                None,
                None,
            )?;
            db.execute_batch("COMMIT")?;
            let suffix = if fresh {
                " (fresh session)"
            } else if has_conv {
                " (with saved session)"
            } else {
                ""
            };
            out.println(&format!("{}: queued to resume{suffix}", t.ref_str()));
            Ok(0)
        }
        TaskCmd::Resume { task_ref, clear } => {
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => return Ok(2),
            };
            out.println(t.resume_at.as_deref().unwrap_or(""));
            if clear && t.resume_at.as_deref().map(|s| !s.is_empty()).unwrap_or(false) {
                db.execute("UPDATE tasks SET resume_at=NULL WHERE id=?", params![t.id])?;
            }
            Ok(0)
        }
        TaskCmd::Seen { task_ref } => {
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => return Ok(2),
            };
            db.execute(
                "UPDATE tasks SET seen_at=? WHERE id=?",
                params![now_epoch(), t.id],
            )?;
            add_event(
                db,
                &t.project,
                Some(&t.task),
                "seen",
                &t.status,
                None,
                None,
                None,
            )?;
            out.println(&format!("{}/{}: marked as seen", t.project, t.task));
            Ok(0)
        }
        TaskCmd::List {
            status,
            project,
            feature,
            query,
            limit,
            offset,
            json,
        } => {
            let mut where_clauses = Vec::new();
            let mut dyn_params: Vec<rusqlite::types::Value> = Vec::new();
            if let Some(ref st_str) = status {
                let sts: Vec<&str> = st_str
                    .split(',')
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .collect();
                if !sts.is_empty() {
                    let ph = vec!["?"; sts.len()].join(",");
                    where_clauses.push(format!("status IN ({ph})"));
                    for s in sts {
                        dyn_params.push(rusqlite::types::Value::Text(s.to_string()));
                    }
                }
            }
            if let Some(ref proj) = project {
                if !proj.is_empty() {
                    where_clauses.push("project=?".to_string());
                    dyn_params.push(rusqlite::types::Value::Text(proj.clone()));
                }
            }
            if let Some(ref feat) = feature {
                if !feat.is_empty() {
                    where_clauses.push("feature=?".to_string());
                    dyn_params.push(rusqlite::types::Value::Text(normalize_feature(feat)));
                }
            }
            if let Some(ref q) = query {
                if !q.is_empty() {
                    where_clauses.push("(title LIKE ? OR task LIKE ? OR note LIKE ?)".to_string());
                    let pat = format!("%{q}%");
                    dyn_params.push(rusqlite::types::Value::Text(pat.clone()));
                    dyn_params.push(rusqlite::types::Value::Text(pat.clone()));
                    dyn_params.push(rusqlite::types::Value::Text(pat));
                }
            }
            let mut sql = format!("SELECT {} FROM tasks", TaskRow::SELECT_COLS);
            if !where_clauses.is_empty() {
                sql.push_str(" WHERE ");
                sql.push_str(&where_clauses.join(" AND "));
            }
            sql.push_str(" ORDER BY priority, created_at, id LIMIT ? OFFSET ?");
            dyn_params.push(rusqlite::types::Value::Integer(limit));
            dyn_params.push(rusqlite::types::Value::Integer(offset));
            let mut stmt = db.prepare(&sql)?;
            let rows: Vec<TaskRow> = stmt
                .query_map(rusqlite::params_from_iter(dyn_params.iter()), TaskRow::from_row)?
                .collect::<Result<_, _>>()?;
            if json {
                let vals: Vec<Value> = rows
                    .iter()
                    .map(|r| task_to_json_with_ref(r, None))
                    .collect();
                out.println(&serde_json::to_string(&vals).unwrap());
                return Ok(0);
            }
            let t_now = now_epoch();
            for r in &rows {
                out.println(&format!(
                    "  P{} {:<9} {:<28} {}  ({} ago)",
                    r.priority,
                    r.status,
                    r.ref_str(),
                    r.title,
                    fmt_ago(Some(r.updated_at), t_now)
                ));
            }
            if rows.is_empty() {
                out.println("  no tasks");
            }
            Ok(0)
        }
        TaskCmd::Counts { json } => {
            if json {
                out.println(&serde_json::to_string(&task_counts_json(db)?).unwrap());
                return Ok(0);
            }
            let (by_status, by_project) = task_counts(db)?;
            let mut parts = Vec::new();
            for s in STATUSES {
                parts.push(format!("{s} {}", by_status.get(*s).copied().unwrap_or(0)));
            }
            out.println(&format!("  {}", parts.join("  ")));
            for (proj, map) in by_project {
                let p_parts: Vec<String> = map.iter().map(|(s, n)| format!("{s} {n}")).collect();
                out.println(&format!("  {proj:<18} {}", p_parts.join("  ")));
            }
            Ok(0)
        }
        TaskCmd::Next { json } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let _ = expire(db)?;
            db.execute_batch("COMMIT")?;
            let t = db
                .query_row(
                    &format!(
                        "SELECT {} FROM tasks t WHERE status='queued' \
                         AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.state='active' AND r.project=t.project AND r.task=t.task) \
                         ORDER BY priority, created_at, id LIMIT 1",
                        TaskRow::SELECT_COLS
                            .split(", ")
                            .map(|c| format!("t.{c}"))
                            .collect::<Vec<_>>()
                            .join(", ")
                    ),
                    [],
                    TaskRow::from_row,
                )
                .optional()?;
            let t = match t {
                Some(t) => t,
                None => {
                    out.eprintln("nothing queued");
                    return Ok(3);
                }
            };
            let active: i64 = db.query_row(
                "SELECT COUNT(*) FROM runs WHERE state='active'",
                [],
                |r| r.get(0),
            )?;
            if active >= env.max_active {
                out.eprintln(&format!("AT_CAPACITY {active}/{} runs active", env.max_active));
                return Ok(6);
            }
            if json {
                out.println(&serde_json::to_string(&task_to_json_with_ref(&t, None)).unwrap());
            } else {
                out.println(&format!("{}\t{}", t.ref_str(), t.repo_dir.as_deref().unwrap_or("")));
            }
            Ok(0)
        }
        TaskCmd::Show { task_ref, json } => {
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => return Ok(2),
            };
            let mut stmt = db.prepare(&format!(
                "SELECT {} FROM runs WHERE project=? AND task=? ORDER BY id DESC",
                RunRow::SELECT_COLS
            ))?;
            let runs: Vec<RunRow> = stmt
                .query_map(params![t.project, t.task], RunRow::from_row)?
                .collect::<Result<_, _>>()?;
            let esc = db
                .query_row(
                    &format!(
                        "SELECT {} FROM escalations WHERE project=? AND task=? AND answer IS NULL ORDER BY id DESC LIMIT 1",
                        EscalationRow::SELECT_COLS
                    ),
                    params![t.project, t.task],
                    EscalationRow::from_row,
                )
                .optional()?;
            let mut stmt = db.prepare(&format!(
                "SELECT {} FROM events WHERE project=? AND task=? ORDER BY id DESC LIMIT 10",
                EventRow::SELECT_COLS
            ))?;
            let ev: Vec<EventRow> = stmt
                .query_map(params![t.project, t.task], EventRow::from_row)?
                .collect::<Result<_, _>>()?;
            let mut stmt = db.prepare(&format!(
                "SELECT {} FROM events WHERE project=? AND task=? AND type='refused' ORDER BY id DESC LIMIT 50",
                EventRow::SELECT_COLS
            ))?;
            let refused: Vec<EventRow> = stmt
                .query_map(params![t.project, t.task], EventRow::from_row)?
                .collect::<Result<_, _>>()?;
            let tf = env
                .ticket_file(&t.project, &t.task, t.repo_dir.as_deref())
                .map(|p| p.to_string_lossy().into_owned());
            if json {
                out.println(
                    &serde_json::to_string(&json!({
                        "task": task_to_json_with_ref(&t, Some(tf)),
                        "runs": runs,
                        "escalation": esc,
                        "events": ev,
                        "refused": refused,
                    }))
                    .unwrap(),
                );
                return Ok(0);
            }
            out.println(&format!("{}  {}  P{}  {}", t.ref_str(), t.status, t.priority, t.title));
            out.println(&format!(
                "  repo {}  created {}  updated {}",
                t.repo_dir.as_deref().unwrap_or("-"),
                fmt_ts(Some(t.created_at)),
                fmt_ts(Some(t.updated_at))
            ));
            out.println(&format!("  ticket {}", tf.as_deref().unwrap_or("-")));
            if let Some(ref cid) = t.conv_id {
                if !cid.is_empty() {
                    let h = t.conv_harness.as_deref().unwrap_or("?");
                    let r_str = t
                        .conv_round
                        .map(|n| n.to_string())
                        .unwrap_or_else(|| "?".to_string());
                    out.println(&format!("  session {cid} ({h}, r{r_str})"));
                }
            }
            if let Some(ref note) = t.note {
                if !note.is_empty() {
                    let indented = note
                        .lines()
                        .map(|ln| format!("    {ln}"))
                        .collect::<Vec<_>>()
                        .join("\n");
                    out.println(&format!("  pending note:\n{indented}"));
                }
            }
            if let Some(ref e) = esc {
                let tag = match e.kind.as_deref().filter(|s| !s.is_empty()) {
                    Some(k) => format!("[{k}] "),
                    None => String::new(),
                };
                out.println(&format!("  waiting for you: #{} {}{}", e.id, tag, e.question));
                if let Some(ref ap) = e.artifact_path {
                    if !ap.is_empty() {
                        out.println(&format!("  artifact: {ap}"));
                    }
                }
                if let Some(ref diag) = e.diagnostic {
                    if !diag.is_empty() {
                        let indented = diag
                            .lines()
                            .map(|ln| format!("    {ln}"))
                            .collect::<Vec<_>>()
                            .join("\n");
                        out.println(&format!("  diagnostic:\n{indented}"));
                    }
                }
            }
            out.println(&format!("RUNS ({})", runs.len()));
            for r in &runs {
                out.println(&format!(
                    "  #{} {:<11} r{} {:<12} {}  {}",
                    r.id,
                    r.state,
                    r.round,
                    r.stage.as_deref().filter(|s| !s.is_empty()).unwrap_or("-"),
                    fmt_ts(Some(r.started_at)),
                    r.result.as_deref().unwrap_or("")
                ));
            }
            out.println("EVENTS");
            for e in &ev {
                let tag = match e.kind.as_deref().filter(|s| !s.is_empty()) {
                    Some(k) => format!("[{k}] "),
                    None => String::new(),
                };
                out.println(&format!(
                    "  {} {:<17} {}{}",
                    fmt_ts(Some(e.at)),
                    e.event_type,
                    tag,
                    e.detail.as_deref().unwrap_or("")
                ));
            }
            if !refused.is_empty() {
                out.println(&format!("REFUSED TOOL CALLS ({})", refused.len()));
                for e in &refused {
                    out.println(&format!(
                        "  {} {}",
                        fmt_ts(Some(e.at)),
                        e.detail.as_deref().unwrap_or("")
                    ));
                }
            }
            Ok(0)
        }
    }
}
