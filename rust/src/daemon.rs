use crate::db::{connect, expire, pid_is_jksd, set_status, signal_jks_pid, TaskRow};
use crate::guard::resolve_realpath;
use crate::paths::RuntimeEnv;
use crate::state::{
    expire_if_needed, format_watch_event, query_watch_events, run_state_cmd, should_wake_dispatch,
    CmdOutput, StateCmd, WatchArgs,
};
use crate::timeutil::now_epoch;
use crate::ui::run_ui_raw;
use clap::{Parser, Subcommand};
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::io::AsRawFd;
use std::os::unix::net::{UnixListener, UnixStream};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};

static SHUTDOWN: AtomicBool = AtomicBool::new(false);

extern "C" fn handle_shutdown_signal(_sig: libc::c_int) {
    SHUTDOWN.store(true, Ordering::SeqCst);
}

fn lock_unpoisoned<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

#[derive(Subcommand, Debug, Clone)]
pub enum DaemonCmd {
    /// Run the resident scheduler and IPC server in the foreground.
    Run {
        /// Seconds between automatic queue dispatch & lease-expiration ticks.
        #[arg(long, default_value_t = 2.0)]
        dispatch_interval: f64,
        /// Disable automatic queue dispatch (IPC + lease reaper only).
        #[arg(long)]
        no_dispatch: bool,
    },
    /// Start the resident daemon in the background and wait until ready.
    Start {
        #[arg(long, default_value_t = 2.0)]
        dispatch_interval: f64,
        #[arg(long)]
        no_dispatch: bool,
    },
    /// Stop the running daemon cleanly.
    Stop,
    /// Show daemon status (exit 0 if running, 1 if stopped).
    Status {
        #[arg(long)]
        json: bool,
    },
}

#[derive(Serialize, Deserialize, Debug)]
#[serde(tag = "op", rename_all = "lowercase")]
pub enum IpcRequest {
    Exec {
        args: Vec<String>,
        cwd: Option<String>,
        env: HashMap<String, String>,
    },
    Watch {
        args: Vec<String>,
        cwd: Option<String>,
        env: HashMap<String, String>,
    },
    Status,
    Shutdown,
}

pub enum IpcExecResult {
    /// Safe to fall back to direct local SQLite (request was never transmitted).
    Fallback,
    /// Request was executed by the daemon and exited with the returned code.
    Handled(i32),
    /// Request was transmitted, but reading the response failed (do NOT replay).
    Error(String),
}

pub enum WatchIpcResult {
    /// Safe to fall back directly to SQLite from the original cursor.
    Fallback,
    /// Watch completed normally on the daemon.
    Done(i32),
    /// Daemon disconnected mid-stream; resume locally from the last emitted event id.
    Interrupted { last_id: Option<i64>, emitted: usize },
}

#[derive(Parser, Debug)]
struct DaemonExecCli {
    #[command(subcommand)]
    cmd: DaemonExecSub,
}

#[derive(Subcommand, Debug)]
enum DaemonExecSub {
    State {
        #[command(subcommand)]
        cmd: StateCmd,
    },
    Ui {
        #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
        args: Vec<String>,
    },
}

struct NotifyHub {
    seq: Mutex<u64>,
    cv: Condvar,
}

impl NotifyHub {
    fn new() -> Self {
        Self {
            seq: Mutex::new(0),
            cv: Condvar::new(),
        }
    }

    fn notify_all(&self) {
        let mut g = lock_unpoisoned(&self.seq);
        *g = g.wrapping_add(1);
        self.cv.notify_all();
    }

    fn current(&self) -> u64 {
        *lock_unpoisoned(&self.seq)
    }

    fn wait_change(&self, seen: u64, timeout: Duration) -> u64 {
        let g = lock_unpoisoned(&self.seq);
        if *g != seen || SHUTDOWN.load(Ordering::SeqCst) {
            return *g;
        }
        let (g2, _) = self
            .cv
            .wait_timeout(g, timeout)
            .unwrap_or_else(|e| e.into_inner());
        *g2
    }
}

struct DaemonLock {
    file: File,
}

impl DaemonLock {
    fn try_acquire(path: &Path) -> io::Result<Option<Self>> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .open(path)?;
        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc != 0 {
            let err = io::Error::last_os_error();
            if err.raw_os_error() == Some(libc::EWOULDBLOCK)
                || err.raw_os_error() == Some(libc::EAGAIN)
            {
                return Ok(None);
            }
            return Err(err);
        }
        Ok(Some(Self { file }))
    }

    fn is_held(path: &Path) -> bool {
        if !path.exists() {
            return false;
        }
        matches!(Self::try_acquire(path), Ok(None))
    }
}

impl Drop for DaemonLock {
    fn drop(&mut self) {
        unsafe {
            libc::flock(self.file.as_raw_fd(), libc::LOCK_UN);
        }
    }
}

struct DaemonState {
    db: Mutex<Connection>,
    base_env: RuntimeEnv,
    started_at: i64,
    dispatch_enabled: bool,
    dispatch_interval: Duration,
    requests_served: AtomicU64,
    events_hub: NotifyHub,
    dispatch_hub: NotifyHub,
}

impl DaemonState {
    fn max_event_id(db: &Connection) -> i64 {
        db.query_row("SELECT COALESCE(MAX(id), 0) FROM events", [], |r| r.get(0))
            .unwrap_or(0)
    }

    fn exec_args(
        &self,
        args: Vec<String>,
        cwd: Option<&str>,
        env_map: &HashMap<String, String>,
    ) -> CmdOutput {
        self.requests_served.fetch_add(1, Ordering::Relaxed);
        let mut argv = Vec::with_capacity(args.len() + 1);
        argv.push("jks-core".to_string());
        argv.extend(args);
        let parsed = match DaemonExecCli::try_parse_from(&argv) {
            Ok(p) => p,
            Err(e) => {
                let code = e.exit_code();
                let rendered = e.to_string();
                return if code == 0 {
                    CmdOutput {
                        exit_code: 0,
                        stdout: rendered,
                        stderr: String::new(),
                    }
                } else {
                    CmdOutput {
                        exit_code: code,
                        stdout: String::new(),
                        stderr: rendered,
                    }
                };
            }
        };
        let req_env = RuntimeEnv::from_override(
            &self.base_env.home,
            self.base_env.max_active,
            cwd,
            env_map,
        );
        let mut out = CmdOutput::default();
        match parsed.cmd {
            DaemonExecSub::State { cmd } => {
                let wake_dispatch = should_wake_dispatch(&cmd);
                let (rc, events_changed) = {
                    let db = lock_unpoisoned(&self.db);
                    let before_ev = Self::max_event_id(&db);
                    let rc = match run_state_cmd(&db, &req_env, cmd, &mut out) {
                        Ok(c) => c,
                        Err(e) => {
                            out.eprintln(&format!("state error: {e}"));
                            1
                        }
                    };
                    if !db.is_autocommit() {
                        let _ = db.execute_batch("ROLLBACK");
                    }
                    let after_ev = Self::max_event_id(&db);
                    (rc, after_ev > before_ev)
                };
                out.exit_code = rc;
                if events_changed {
                    self.events_hub.notify_all();
                }
                if wake_dispatch {
                    self.dispatch_hub.notify_all();
                }
            }
            DaemonExecSub::Ui { args } => {
                out.exit_code = run_ui_raw(&req_env, &args, &mut out);
            }
        }
        out
    }

    fn status_json(&self) -> Value {
        let (active_runs, queued_tasks) = {
            let db = lock_unpoisoned(&self.db);
            let active: i64 = db
                .query_row("SELECT COUNT(*) FROM runs WHERE state='active'", [], |r| r.get(0))
                .unwrap_or(0);
            let queued: i64 = db
                .query_row("SELECT COUNT(*) FROM tasks WHERE status='queued'", [], |r| r.get(0))
                .unwrap_or(0);
            (active, queued)
        };
        json!({
            "running": true,
            "pid": std::process::id(),
            "home": self.base_env.home.to_string_lossy(),
            "socket": self.base_env.socket_path().to_string_lossy(),
            "uptime_sec": (now_epoch() - self.started_at).max(0),
            "dispatch_enabled": self.dispatch_enabled,
            "dispatch_interval_sec": self.dispatch_interval.as_secs_f64(),
            "max_active": self.base_env.max_active,
            "requests_served": self.requests_served.load(Ordering::Relaxed),
            "active_runs": active_runs,
            "queued_tasks": queued_tasks,
        })
    }
}

fn resolve_jks_bin(env: &RuntimeEnv) -> Option<PathBuf> {
    if let Some(ref root) = env.jks_plugin_root {
        let p = root.join("bin").join("jks");
        if p.is_file() {
            return Some(p);
        }
    }
    if let Ok(exe) = env::current_exe() {
        if let Some(dir) = exe.parent() {
            let sibling = dir.join("jks");
            if sibling.is_file() {
                return Some(sibling);
            }
            if let Some(repo) = dir.parent().and_then(Path::parent).and_then(Path::parent) {
                let candidate = repo.join("herdr-plugin").join("jks").join("bin").join("jks");
                if candidate.is_file() {
                    return Some(candidate);
                }
            }
        }
    }
    None
}

fn repo_project_name(repo: &str) -> Option<String> {
    let common = Command::new("git")
        .args(["-C", repo, "rev-parse", "--git-common-dir"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())?;
    if common.is_empty() {
        return None;
    }
    let resolved = resolve_realpath(&common, Some(repo));
    resolved
        .parent()
        .and_then(Path::file_name)
        .map(|s| s.to_string_lossy().into_owned())
}

fn park_if_still_queued(db: &Connection, project: &str, task: &str, detail: &str) -> bool {
    if db.execute_batch("BEGIN IMMEDIATE").is_err() {
        return false;
    }
    let res = (|| -> rusqlite::Result<bool> {
        let t = db
            .query_row(
                &format!(
                    "SELECT {} FROM tasks WHERE project=? AND task=? AND status='queued'",
                    TaskRow::SELECT_COLS
                ),
                params![project, task],
                TaskRow::from_row,
            )
            .optional()?;
        if let Some(t) = t {
            set_status(db, &t, "draft", Some(detail))?;
            Ok(true)
        } else {
            Ok(false)
        }
    })();
    match res {
        Ok(changed) => {
            if db.execute_batch("COMMIT").is_ok() {
                changed
            } else {
                let _ = db.execute_batch("ROLLBACK");
                false
            }
        }
        Err(_) => {
            let _ = db.execute_batch("ROLLBACK");
            false
        }
    }
}

struct DispatchedChild {
    task_ref: String,
    child: Child,
}

fn dispatch_loop(state: Arc<DaemonState>) {
    let mut running: Vec<DispatchedChild> = Vec::new();
    let mut in_flight: HashSet<String> = HashSet::new();
    let jks_bin = resolve_jks_bin(&state.base_env);

    while !SHUTDOWN.load(Ordering::SeqCst) {
        let seq = state.dispatch_hub.current();

        // Reap finished children and park broken tickets that failed without claiming.
        let mut still_running = Vec::with_capacity(running.len());
        for mut dc in running.drain(..) {
            match dc.child.try_wait() {
                Ok(Some(status)) => {
                    in_flight.remove(&dc.task_ref);
                    let code = status.code().unwrap_or(1);
                    // 0=approved/started, 4=needs_human, 5=claimed, 6=at_capacity, 7=paused.
                    // Any other exit code (e.g. 1, 2, 128) while still queued indicates a broken ticket
                    // or repo config; park back to draft so it cannot starve healthy tickets behind it.
                    if !matches!(code, 0 | 4 | 5 | 6 | 7) {
                        if let Some((proj, task)) = dc.task_ref.split_once('/') {
                            let changed = {
                                let db = lock_unpoisoned(&state.db);
                                park_if_still_queued(
                                    &db,
                                    proj,
                                    task,
                                    &format!("daemon: jks start failed (exit {code})"),
                                )
                            };
                            if changed {
                                state.events_hub.notify_all();
                            }
                        }
                    }
                }
                Ok(None) => still_running.push(dc),
                Err(_) => {
                    in_flight.remove(&dc.task_ref);
                }
            }
        }
        running = still_running;

        // Expire stale leases transactionally and collect any live PIDs to signal after COMMIT.
        let (expired_pids, expired_any, candidates): (Vec<i64>, bool, Vec<TaskRow>) = {
            let db = lock_unpoisoned(&state.db);
            let mut expired_pids = Vec::new();
            let mut expired_any = false;
            if db.execute_batch("BEGIN IMMEDIATE").is_ok() {
                match expire(&db) {
                    Ok(rows) => {
                        if db.execute_batch("COMMIT").is_ok() {
                            expired_any = !rows.is_empty();
                            for r in rows {
                                if let Some(pid) = r.pid {
                                    expired_pids.push(pid);
                                }
                            }
                        } else {
                            let _ = db.execute_batch("ROLLBACK");
                        }
                    }
                    Err(_) => {
                        let _ = db.execute_batch("ROLLBACK");
                    }
                }
            }

            let candidates = if !state.dispatch_enabled || jks_bin.is_none() {
                Vec::new()
            } else {
                let active_refs: HashSet<String> = db
                    .prepare("SELECT project, task FROM runs WHERE state='active'")
                    .ok()
                    .and_then(|mut stmt| {
                        stmt.query_map([], |r| {
                            Ok(format!("{}/{}", r.get::<_, String>(0)?, r.get::<_, String>(1)?))
                        })
                        .ok()
                        .map(|it| it.filter_map(Result::ok).collect())
                    })
                    .unwrap_or_default();
                let active = active_refs.len() as i64;
                let pending_unclaimed = in_flight
                    .iter()
                    .filter(|r| !active_refs.contains(*r))
                    .count() as i64;
                let free = state.base_env.max_active - active - pending_unclaimed;
                if free <= 0 {
                    Vec::new()
                } else {
                    let sql = format!(
                        "SELECT {} FROM tasks t WHERE status='queued' \
                         AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.state='active' AND r.project=t.project AND r.task=t.task) \
                         ORDER BY priority, created_at, id LIMIT ?",
                        TaskRow::SELECT_COLS
                            .split(", ")
                            .map(|c| format!("t.{c}"))
                            .collect::<Vec<_>>()
                            .join(", ")
                    );
                    db.prepare(&sql)
                        .ok()
                        .and_then(|mut stmt| {
                            stmt.query_map([free], TaskRow::from_row)
                                .ok()
                                .map(|it| it.filter_map(Result::ok).collect())
                        })
                        .unwrap_or_default()
                }
            };
            (expired_pids, expired_any, candidates)
        };

        if expired_any {
            state.events_hub.notify_all();
        }
        // Cleanly signal expired process groups outside the DB lock so hung workers do not block retries.
        for pid in expired_pids {
            let _ = signal_jks_pid(pid);
        }

        if let Some(ref jks) = jks_bin {
            for t in candidates {
                let tref = t.ref_str();
                if in_flight.contains(&tref) {
                    continue;
                }
                let repo = match t
                    .repo_dir
                    .as_deref()
                    .filter(|r| !r.is_empty() && Path::new(r).is_dir())
                {
                    Some(r) => r,
                    None => {
                        let changed = {
                            let db = lock_unpoisoned(&state.db);
                            park_if_still_queued(
                                &db,
                                &t.project,
                                &t.task,
                                &format!(
                                    "daemon: repo_dir '{}' is missing",
                                    t.repo_dir.as_deref().unwrap_or("unset")
                                ),
                            )
                        };
                        if changed {
                            state.events_hub.notify_all();
                        }
                        continue;
                    }
                };
                // Verify checkout project matches the queued task's project to avoid mis-targeting.
                if let Some(detected) = repo_project_name(repo) {
                    if detected != t.project {
                        let changed = {
                            let db = lock_unpoisoned(&state.db);
                            park_if_still_queued(
                                &db,
                                &t.project,
                                &t.task,
                                &format!(
                                    "daemon: repo_dir '{repo}' belongs to '{detected}', not '{}'",
                                    t.project
                                ),
                            )
                        };
                        if changed {
                            state.events_hub.notify_all();
                        }
                        continue;
                    }
                }
                // Re-verify the ticket is still queued right before spawn to avoid racing draft/cancel.
                let still_queued: bool = {
                    let db = lock_unpoisoned(&state.db);
                    db.query_row(
                        "SELECT 1 FROM tasks WHERE id=? AND status='queued'",
                        params![t.id],
                        |r| r.get::<_, i64>(0),
                    )
                    .optional()
                    .ok()
                    .flatten()
                    .is_some()
                };
                if !still_queued {
                    continue;
                }

                let mut cmd = Command::new("bash");
                cmd.arg(jks)
                    .arg("start")
                    .arg(&t.task)
                    .current_dir(repo)
                    .env("JKS_HOME", &state.base_env.home)
                    .stdin(Stdio::null())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null());
                unsafe {
                    cmd.pre_exec(|| {
                        libc::setsid();
                        Ok(())
                    });
                }
                if let Ok(child) = cmd.spawn() {
                    in_flight.insert(tref.clone());
                    running.push(DispatchedChild {
                        task_ref: tref,
                        child,
                    });
                }
            }
        }

        let _ = state.dispatch_hub.wait_change(seq, state.dispatch_interval);
    }

    for mut dc in running {
        let _ = dc.child.try_wait();
    }
}

fn peer_disconnected(stream: &UnixStream) -> bool {
    let mut buf = [0u8; 1];
    let n = unsafe {
        libc::recv(
            stream.as_raw_fd(),
            buf.as_mut_ptr() as *mut libc::c_void,
            1,
            libc::MSG_PEEK | libc::MSG_DONTWAIT,
        )
    };
    if n == 0 {
        return true;
    }
    if n < 0 {
        let err = io::Error::last_os_error();
        let raw = err.raw_os_error();
        return raw != Some(libc::EAGAIN) && raw != Some(libc::EWOULDBLOCK) && raw != Some(libc::EINTR);
    }
    false
}

fn handle_watch_stream(state: Arc<DaemonState>, args: Vec<String>, mut stream: UnixStream) {
    let mut argv = Vec::with_capacity(args.len() + 1);
    argv.push("jks-core".to_string());
    argv.extend(args);
    let watch_args: WatchArgs = match DaemonExecCli::try_parse_from(&argv) {
        Ok(DaemonExecCli {
            cmd: DaemonExecSub::State {
                cmd: StateCmd::Watch(w),
            },
        }) => w,
        _ => return,
    };
    let mut cursor = match watch_args.since {
        Some(s) => s,
        None if watch_args.once => 0,
        None => {
            let db = lock_unpoisoned(&state.db);
            DaemonState::max_event_id(&db)
        }
    };
    let types: Vec<String> = watch_args
        .types
        .as_deref()
        .unwrap_or("")
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    // Cap condvar sleep to 500ms so peer disconnect is detected promptly even on quiet projects.
    let poll_cap = Duration::from_secs_f64(watch_args.interval.max(0.05)).min(Duration::from_millis(500));
    let deadline = watch_args
        .timeout
        .map(|t| Instant::now() + Duration::from_secs_f64(t.max(0.0)));
    let mut emitted = 0usize;

    loop {
        if SHUTDOWN.load(Ordering::SeqCst) || peer_disconnected(&stream) {
            return;
        }
        let seq = state.events_hub.current();
        let rows = {
            let db = lock_unpoisoned(&state.db);
            let _ = expire_if_needed(&db);
            query_watch_events(
                &db,
                cursor,
                watch_args.project.as_deref(),
                watch_args.feature.as_deref(),
                &types,
            )
                .unwrap_or_default()
        };
        for r in rows {
            cursor = r.id;
            emitted += 1;
            let formatted = format_watch_event(&r, watch_args.json);
            if writeln!(stream, "E:{}:{formatted}", r.id).is_err() || stream.flush().is_err() {
                return;
            }
            if let Some(max_c) = watch_args.count {
                if emitted >= max_c {
                    let _ = writeln!(stream, "DONE");
                    let _ = stream.flush();
                    return;
                }
            }
        }
        if watch_args.once {
            let _ = writeln!(stream, "DONE");
            let _ = stream.flush();
            return;
        }
        let wait_dur = if let Some(dl) = deadline {
            let now_inst = Instant::now();
            if now_inst >= dl {
                let _ = writeln!(stream, "DONE");
                let _ = stream.flush();
                return;
            }
            poll_cap.min(dl - now_inst)
        } else {
            poll_cap
        };
        let _ = state.events_hub.wait_change(seq, wait_dur);
    }
}

fn handle_client(state: Arc<DaemonState>, stream: UnixStream) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
    let mut reader = BufReader::new(match stream.try_clone() {
        Ok(s) => s,
        Err(_) => return,
    });
    let mut line = String::new();
    if reader.read_line(&mut line).unwrap_or(0) == 0 {
        return;
    }
    let req: IpcRequest = match serde_json::from_str(&line) {
        Ok(r) => r,
        Err(e) => {
            let resp = CmdOutput {
                exit_code: 2,
                stdout: String::new(),
                stderr: format!("invalid ipc request: {e}\n"),
            };
            let mut w = stream;
            let _ = writeln!(w, "{}", serde_json::to_string(&resp).unwrap());
            return;
        }
    };
    match req {
        IpcRequest::Exec { args, cwd, env } => {
            let resp = state.exec_args(args, cwd.as_deref(), &env);
            let mut w = stream;
            let _ = writeln!(w, "{}", serde_json::to_string(&resp).unwrap());
            let _ = w.flush();
        }
        IpcRequest::Watch { args, .. } => {
            let _ = stream.set_read_timeout(None);
            handle_watch_stream(state, args, stream);
        }
        IpcRequest::Status => {
            let val = state.status_json();
            let mut w = stream;
            let _ = writeln!(w, "{}", serde_json::to_string(&val).unwrap());
            let _ = w.flush();
        }
        IpcRequest::Shutdown => {
            SHUTDOWN.store(true, Ordering::SeqCst);
            state.events_hub.notify_all();
            state.dispatch_hub.notify_all();
            let mut w = stream;
            let _ = writeln!(w, "{{\"ok\":true}}");
            let _ = w.flush();
        }
    }
}

struct SocketCleanup {
    sock: PathBuf,
    pid: PathBuf,
}

impl Drop for SocketCleanup {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.sock);
        let _ = fs::remove_file(&self.pid);
    }
}

fn poll_readable(fd: libc::c_int, timeout_ms: libc::c_int) -> bool {
    let mut pfd = libc::pollfd {
        fd,
        events: libc::POLLIN,
        revents: 0,
    };
    let rc = unsafe { libc::poll(&mut pfd, 1, timeout_ms) };
    rc > 0 && (pfd.revents & libc::POLLIN) != 0
}

fn daemon_run(env: &RuntimeEnv, dispatch_interval: f64, no_dispatch: bool) -> i32 {
    SHUTDOWN.store(false, Ordering::SeqCst);
    unsafe {
        libc::signal(libc::SIGTERM, handle_shutdown_signal as libc::sighandler_t);
        libc::signal(libc::SIGINT, handle_shutdown_signal as libc::sighandler_t);
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
    }
    if let Err(e) = fs::create_dir_all(&env.home) {
        eprintln!("jksd: cannot create {}: {e}", env.home.display());
        return 1;
    }
    // Hold an exclusive ownership lock across stale cleanup, socket bind, and shutdown teardown.
    let _owner_lock = match DaemonLock::try_acquire(&env.lock_path()) {
        Ok(Some(lock)) => lock,
        Ok(None) => {
            eprintln!("jksd: already running for {}", env.home.display());
            return 1;
        }
        Err(e) => {
            eprintln!("jksd: cannot lock {}: {e}", env.lock_path().display());
            return 1;
        }
    };
    let sock_path = env.socket_path();
    if sock_path.exists() {
        let _ = fs::remove_file(&sock_path);
    }
    let db = match connect(env) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("jksd: cannot open state.db: {e}");
            return 1;
        }
    };
    let listener = match UnixListener::bind(&sock_path) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("jksd: cannot bind {}: {e}", sock_path.display());
            return 1;
        }
    };
    let _ = fs::set_permissions(&sock_path, fs::Permissions::from_mode(0o600));
    let _ = listener.set_nonblocking(true);

    let pid_path = env.pid_path();
    let _ = fs::write(&pid_path, format!("{}\n", std::process::id()));
    // Declared AFTER `_owner_lock` so Rust drops `_cleanup` BEFORE releasing `_owner_lock`.
    let _cleanup = SocketCleanup {
        sock: sock_path.clone(),
        pid: pid_path,
    };

    let state = Arc::new(DaemonState {
        db: Mutex::new(db),
        base_env: env.clone(),
        started_at: now_epoch(),
        dispatch_enabled: !no_dispatch,
        dispatch_interval: Duration::from_secs_f64(dispatch_interval.max(0.1)),
        requests_served: AtomicU64::new(0),
        events_hub: NotifyHub::new(),
        dispatch_hub: NotifyHub::new(),
    });

    let disp_state = Arc::clone(&state);
    let disp_handle = thread::spawn(move || dispatch_loop(disp_state));

    let listen_fd = listener.as_raw_fd();
    while !SHUTDOWN.load(Ordering::SeqCst) {
        if !poll_readable(listen_fd, 100) {
            continue;
        }
        loop {
            match listener.accept() {
                Ok((stream, _)) => {
                    let _ = stream.set_nonblocking(false);
                    let st = Arc::clone(&state);
                    thread::spawn(move || handle_client(st, stream));
                }
                Err(ref e) if e.kind() == io::ErrorKind::WouldBlock => break,
                Err(_) => break,
            }
        }
    }

    state.events_hub.notify_all();
    state.dispatch_hub.notify_all();
    let _ = disp_handle.join();
    0
}

pub fn query_daemon_status(env: &RuntimeEnv) -> Option<Value> {
    let mut stream = UnixStream::connect(env.socket_path()).ok()?;
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    writeln!(stream, "{}", serde_json::to_string(&IpcRequest::Status).unwrap()).ok()?;
    stream.flush().ok()?;
    let mut line = String::new();
    BufReader::new(stream).read_line(&mut line).ok()?;
    serde_json::from_str(&line).ok()
}

fn daemon_start(env: &RuntimeEnv, dispatch_interval: f64, no_dispatch: bool) -> i32 {
    if let Some(st) = query_daemon_status(env) {
        let pid = st["pid"].as_i64().unwrap_or(0);
        println!(
            "jksd already running (pid {pid}, socket {})",
            env.socket_path().display()
        );
        return 0;
    }
    if let Err(e) = fs::create_dir_all(&env.home) {
        eprintln!("jksd: cannot create {}: {e}", env.home.display());
        return 1;
    }
    let exe = match env::current_exe() {
        Ok(e) => e,
        Err(e) => {
            eprintln!("jksd: cannot resolve executable path: {e}");
            return 1;
        }
    };
    let log_file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(env.home.join("jksd.log"));
    let (stdout_cfg, stderr_cfg) = match log_file {
        Ok(f) => match f.try_clone() {
            Ok(f2) => (Stdio::from(f), Stdio::from(f2)),
            Err(_) => (Stdio::null(), Stdio::null()),
        },
        Err(_) => (Stdio::null(), Stdio::null()),
    };
    let mut cmd = Command::new(exe);
    cmd.arg("daemon")
        .arg("run")
        .arg("--dispatch-interval")
        .arg(dispatch_interval.to_string())
        .env("JKS_HOME", &env.home);
    if no_dispatch {
        cmd.arg("--no-dispatch");
    }
    cmd.stdin(Stdio::null())
        .stdout(stdout_cfg)
        .stderr(stderr_cfg);
    unsafe {
        cmd.pre_exec(|| {
            libc::setsid();
            Ok(())
        });
    }
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("jksd: failed to spawn daemon: {e}");
            return 1;
        }
    };
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if let Some(st) = query_daemon_status(env) {
            let pid = st["pid"].as_i64().unwrap_or(child.id() as i64);
            println!(
                "jksd started (pid {pid}, socket {})",
                env.socket_path().display()
            );
            return 0;
        }
        if let Ok(Some(exit)) = child.try_wait() {
            // Another concurrent starter may have won the ownership lock.
            if let Some(st) = query_daemon_status(env) {
                let pid = st["pid"].as_i64().unwrap_or(0);
                println!(
                    "jksd already running (pid {pid}, socket {})",
                    env.socket_path().display()
                );
                return 0;
            }
            eprintln!(
                "jksd exited early ({exit}); see {}",
                env.home.join("jksd.log").display()
            );
            return 1;
        }
        thread::sleep(Duration::from_millis(25));
    }
    eprintln!("jksd timed out waiting for {}", env.socket_path().display());
    1
}

fn daemon_stop(env: &RuntimeEnv) -> i32 {
    let sock = env.socket_path();
    let pid_file = env.pid_path();
    let lock_file = env.lock_path();
    let mut signaled = false;

    if let Ok(mut stream) = UnixStream::connect(&sock) {
        let _ = stream.set_write_timeout(Some(Duration::from_secs(3)));
        let _ = stream.set_read_timeout(Some(Duration::from_secs(3)));
        let _ = writeln!(stream, "{}", serde_json::to_string(&IpcRequest::Shutdown).unwrap());
        let _ = stream.flush();
        let mut resp = String::new();
        let _ = BufReader::new(stream).read_line(&mut resp);
        signaled = true;
    } else if !DaemonLock::is_held(&lock_file) {
        // Lock is not held: daemon is definitely dead; clean stale artifacts without signaling any PID.
        let _ = fs::remove_file(&sock);
        let _ = fs::remove_file(&pid_file);
        println!("jksd is not running");
        return 0;
    } else if let Ok(raw) = fs::read_to_string(&pid_file) {
        if let Ok(pid) = raw.trim().parse::<i64>() {
            if pid_is_jksd(pid) {
                if let Ok(pid_i32) = i32::try_from(pid) {
                    if unsafe { libc::kill(pid_i32, libc::SIGTERM) } == 0 {
                        signaled = true;
                    }
                }
            }
        }
    }

    if !signaled {
        eprintln!("jksd: lock is held but could not verify or signal daemon process");
        return 1;
    }

    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if !DaemonLock::is_held(&lock_file) && !sock.exists() {
            println!("jksd stopped");
            return 0;
        }
        thread::sleep(Duration::from_millis(25));
    }
    eprintln!("jksd: timed out waiting for daemon to stop");
    1
}

pub fn run_daemon_cmd(env: &RuntimeEnv, cmd: DaemonCmd) -> i32 {
    match cmd {
        DaemonCmd::Run {
            dispatch_interval,
            no_dispatch,
        } => daemon_run(env, dispatch_interval, no_dispatch),
        DaemonCmd::Start {
            dispatch_interval,
            no_dispatch,
        } => daemon_start(env, dispatch_interval, no_dispatch),
        DaemonCmd::Stop => daemon_stop(env),
        DaemonCmd::Status { json } => match query_daemon_status(env) {
            Some(st) => {
                if json {
                    println!("{}", serde_json::to_string(&st).unwrap());
                } else {
                    println!(
                        "jksd running (pid {}, uptime {}s, active {}/{}, queued {}, served {})",
                        st["pid"].as_i64().unwrap_or(0),
                        st["uptime_sec"].as_i64().unwrap_or(0),
                        st["active_runs"].as_i64().unwrap_or(0),
                        st["max_active"].as_i64().unwrap_or(0),
                        st["queued_tasks"].as_i64().unwrap_or(0),
                        st["requests_served"].as_i64().unwrap_or(0),
                    );
                }
                0
            }
            None => {
                if json {
                    println!(
                        "{}",
                        serde_json::to_string(&json!({
                            "running": false,
                            "socket": env.socket_path().to_string_lossy(),
                        }))
                        .unwrap()
                    );
                } else {
                    println!("jksd stopped");
                }
                1
            }
        },
    }
}

fn collect_client_env() -> HashMap<String, String> {
    let mut m = HashMap::new();
    for k in ["JKS_MAX_ACTIVE", "JKS_PLUGIN_ROOT"] {
        if let Ok(v) = env::var(k) {
            if !v.is_empty() {
                m.insert(k.to_string(), v);
            }
        }
    }
    m
}

/// Attempts to forward a CLI invocation to a running local daemon over Unix socket IPC.
/// Falls back to local SQLite ONLY if the connection could not be established; once a request
/// has been sent over the socket, read/EOF errors surface explicitly instead of replaying.
pub fn try_ipc_exec(env: &RuntimeEnv, raw_args: &[String]) -> IpcExecResult {
    if env::var("JKS_NO_DAEMON").ok().as_deref() == Some("1") {
        return IpcExecResult::Fallback;
    }
    let sock = env.socket_path();
    if !sock.exists() {
        return IpcExecResult::Fallback;
    }
    if raw_args.first().map(String::as_str) == Some("ui") && env::var("TZ").is_ok() {
        return IpcExecResult::Fallback;
    }
    let mut stream = match UnixStream::connect(&sock) {
        Ok(s) => s,
        Err(_) => return IpcExecResult::Fallback,
    };
    let _ = stream.set_write_timeout(Some(Duration::from_secs(10)));
    let _ = stream.set_read_timeout(Some(Duration::from_secs(60)));
    let req = IpcRequest::Exec {
        args: raw_args.to_vec(),
        cwd: Some(env.cwd.to_string_lossy().into_owned()),
        env: collect_client_env(),
    };
    let payload = format!("{}\n", serde_json::to_string(&req).unwrap());
    if stream.write_all(payload.as_bytes()).is_err() || stream.flush().is_err() {
        return IpcExecResult::Error("jks-core: failed sending request to jksd".into());
    }
    let mut line = String::new();
    match BufReader::new(stream).read_line(&mut line) {
        Ok(0) => return IpcExecResult::Error("jks-core: jksd closed connection before replying (result indeterminate)".into()),
        Ok(_) => {}
        Err(e) => return IpcExecResult::Error(format!("jks-core: error reading reply from jksd (result indeterminate): {e}")),
    }
    let resp: CmdOutput = match serde_json::from_str(&line) {
        Ok(r) => r,
        Err(e) => return IpcExecResult::Error(format!("jks-core: invalid reply from jksd: {e}")),
    };
    if !resp.stdout.is_empty() {
        let _ = io::stdout().write_all(resp.stdout.as_bytes());
        let _ = io::stdout().flush();
    }
    if !resp.stderr.is_empty() {
        let _ = io::stderr().write_all(resp.stderr.as_bytes());
        let _ = io::stderr().flush();
    }
    IpcExecResult::Handled(resp.exit_code)
}

pub fn try_ipc_watch(env: &RuntimeEnv, raw_args: &[String]) -> WatchIpcResult {
    if env::var("JKS_NO_DAEMON").ok().as_deref() == Some("1") {
        return WatchIpcResult::Fallback;
    }
    let sock = env.socket_path();
    if !sock.exists() {
        return WatchIpcResult::Fallback;
    }
    let mut stream = match UnixStream::connect(&sock) {
        Ok(s) => s,
        Err(_) => return WatchIpcResult::Fallback,
    };
    let req = IpcRequest::Watch {
        args: raw_args.to_vec(),
        cwd: Some(env.cwd.to_string_lossy().into_owned()),
        env: collect_client_env(),
    };
    let payload = format!("{}\n", serde_json::to_string(&req).unwrap());
    if stream.write_all(payload.as_bytes()).is_err() || stream.flush().is_err() {
        return WatchIpcResult::Fallback;
    }
    let reader = BufReader::new(stream);
    let mut out = io::stdout();
    let mut last_id: Option<i64> = None;
    let mut emitted: usize = 0;
    for line in reader.lines() {
        match line {
            Ok(ln) if ln == "DONE" => return WatchIpcResult::Done(0),
            Ok(ln) => {
                if let Some(rest) = ln.strip_prefix("E:") {
                    if let Some((id_str, body)) = rest.split_once(':') {
                        if let Ok(id) = id_str.parse::<i64>() {
                            last_id = Some(id);
                        }
                        emitted += 1;
                        if writeln!(out, "{body}").is_err() || out.flush().is_err() {
                            return WatchIpcResult::Done(0);
                        }
                    }
                }
            }
            Err(_) => break,
        }
    }
    WatchIpcResult::Interrupted { last_id, emitted }
}
