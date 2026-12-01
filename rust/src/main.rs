mod classify;
mod daemon;
mod db;
mod feature;
mod guard;
mod paths;
mod state;
mod timeutil;
mod ui;

use clap::{Parser, Subcommand};
use daemon::{
    run_daemon_cmd, try_ipc_exec, try_ipc_watch, DaemonCmd, IpcExecResult, WatchIpcResult,
};
use db::connect;
use guard::{run_guard_cmd, GuardCmd};
use paths::RuntimeEnv;
use state::{run_state_cmd, run_watch_direct, CmdOutput, StateCmd};
use std::env;
use std::io::{self, Write};
use std::process;
use ui::run_ui_raw;

#[derive(Parser, Debug)]
#[command(
    name = "jks-core",
    about = "jks state engine, UI snapshot service, guard helpers, and resident daemon"
)]
struct Cli {
    #[command(subcommand)]
    cmd: TopCmd,
}

#[derive(Subcommand, Debug)]
enum TopCmd {
    /// Low-level SQLite state, task, run, feature, board, report, and watch commands.
    State {
        #[command(subcommand)]
        cmd: StateCmd,
    },
    /// Herdr App control-centre JSON snapshots and ticket details.
    Ui {
        #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
        args: Vec<String>,
    },
    /// Fast PreToolUse guard helpers (realpath, git worktree bounds, settings allowlist).
    Guard {
        #[command(subcommand)]
        cmd: GuardCmd,
    },
    /// Resident scheduler & Unix socket IPC daemon (jksd).
    Daemon {
        #[command(subcommand)]
        cmd: DaemonCmd,
    },
    /// Print the resolved JKS_HOME directory.
    Home,
}

fn flush_out(out: &CmdOutput) {
    if !out.stdout.is_empty() {
        let _ = io::stdout().write_all(out.stdout.as_bytes());
        let _ = io::stdout().flush();
    }
    if !out.stderr.is_empty() {
        let _ = io::stderr().write_all(out.stderr.as_bytes());
        let _ = io::stderr().flush();
    }
}

fn main() {
    let raw_args: Vec<String> = env::args().skip(1).collect();
    let cli = Cli::parse();
    let rt_env = RuntimeEnv::from_process();

    let code = match cli.cmd {
        TopCmd::Home => {
            println!("{}", rt_env.home.display());
            0
        }
        TopCmd::Guard { cmd } => {
            let mut out = CmdOutput::default();
            let rc = run_guard_cmd(&rt_env, cmd, &mut out);
            flush_out(&out);
            rc
        }
        TopCmd::Daemon { cmd } => run_daemon_cmd(&rt_env, cmd),
        TopCmd::Ui { args } => match try_ipc_exec(&rt_env, &raw_args) {
            IpcExecResult::Handled(rc) => rc,
            IpcExecResult::Error(msg) => {
                eprintln!("{msg}");
                1
            }
            IpcExecResult::Fallback => {
                let mut out = CmdOutput::default();
                let rc = run_ui_raw(&rt_env, &args, &mut out);
                flush_out(&out);
                rc
            }
        },
        TopCmd::State { cmd } => match cmd {
            StateCmd::Watch(ref w) if !w.once => match try_ipc_watch(&rt_env, &raw_args) {
                WatchIpcResult::Done(rc) => rc,
                WatchIpcResult::Fallback => match connect(&rt_env) {
                    Ok(db) => {
                        let mut stdout = io::stdout();
                        run_watch_direct(&db, w, &mut stdout).unwrap_or(1)
                    }
                    Err(e) => {
                        eprintln!("jks-core: cannot open state.db: {e}");
                        1
                    }
                },
                WatchIpcResult::Interrupted { last_id, emitted } => {
                    // Daemon disconnected mid-watch: continue seamlessly via local SQLite without dropping events.
                    let mut resumed = w.clone();
                    if let Some(id) = last_id {
                        resumed.since = Some(id);
                    }
                    if let Some(c) = resumed.count {
                        if emitted >= c {
                            0
                        } else {
                            resumed.count = Some(c - emitted);
                            match connect(&rt_env) {
                                Ok(db) => {
                                    let mut stdout = io::stdout();
                                    run_watch_direct(&db, &resumed, &mut stdout).unwrap_or(1)
                                }
                                Err(e) => {
                                    eprintln!("jks-core: cannot open state.db: {e}");
                                    1
                                }
                            }
                        }
                    } else {
                        match connect(&rt_env) {
                            Ok(db) => {
                                let mut stdout = io::stdout();
                                run_watch_direct(&db, &resumed, &mut stdout).unwrap_or(1)
                            }
                            Err(e) => {
                                eprintln!("jks-core: cannot open state.db: {e}");
                                1
                            }
                        }
                    }
                }
            },
            other => match try_ipc_exec(&rt_env, &raw_args) {
                IpcExecResult::Handled(rc) => rc,
                IpcExecResult::Error(msg) => {
                    eprintln!("{msg}");
                    1
                }
                IpcExecResult::Fallback => match connect(&rt_env) {
                    Ok(db) => {
                        let mut out = CmdOutput::default();
                        let rc = match run_state_cmd(&db, &rt_env, other, &mut out) {
                            Ok(c) => c,
                            Err(e) => {
                                out.eprintln(&format!("jks-core: {e}"));
                                1
                            }
                        };
                        flush_out(&out);
                        rc
                    }
                    Err(e) => {
                        eprintln!("jks-core: cannot open state.db: {e}");
                        1
                    }
                },
            },
        },
    };
    process::exit(code);
}
