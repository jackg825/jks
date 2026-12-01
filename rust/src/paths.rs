use std::collections::HashMap;
use std::env;
use std::path::{Path, PathBuf};

#[derive(Clone, Debug)]
pub struct RuntimeEnv {
    pub home: PathBuf,
    pub max_active: i64,
    pub cwd: PathBuf,
    pub jks_plugin_root: Option<PathBuf>,
}

impl RuntimeEnv {
    pub fn from_process() -> Self {
        let cwd = env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
        let raw_home = jks_home_from_env(|k| env::var(k).ok());
        let home = if raw_home.is_absolute() {
            raw_home
        } else {
            cwd.join(raw_home)
        };
        let max_active = env::var("JKS_MAX_ACTIVE")
            .ok()
            .and_then(|s| s.parse::<i64>().ok())
            .unwrap_or(3);
        let jks_plugin_root = env::var("JKS_PLUGIN_ROOT")
            .ok()
            .filter(|s| !s.is_empty())
            .map(PathBuf::from);
        Self {
            home,
            max_active,
            cwd,
            jks_plugin_root,
        }
    }

    pub fn from_override(
        default_home: &Path,
        default_max_active: i64,
        cwd: Option<&str>,
        env_map: &HashMap<String, String>,
    ) -> Self {
        let max_active = env_map
            .get("JKS_MAX_ACTIVE")
            .and_then(|s| s.parse::<i64>().ok())
            .unwrap_or(default_max_active);
        let cwd = cwd
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| env::current_dir().unwrap_or_else(|_| PathBuf::from(".")));
        let jks_plugin_root = env_map
            .get("JKS_PLUGIN_ROOT")
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .or_else(|| {
                env::var("JKS_PLUGIN_ROOT")
                    .ok()
                    .filter(|s| !s.is_empty())
                    .map(PathBuf::from)
            });
        Self {
            home: default_home.to_path_buf(),
            max_active,
            cwd,
            jks_plugin_root,
        }
    }

    pub fn db_path(&self) -> PathBuf {
        self.home.join("state.db")
    }

    pub fn socket_path(&self) -> PathBuf {
        self.home.join("jksd.sock")
    }

    pub fn pid_path(&self) -> PathBuf {
        self.home.join("jksd.pid")
    }

    pub fn lock_path(&self) -> PathBuf {
        self.home.join("jksd.lock")
    }

    pub fn resolve_path(&self, raw: &str) -> PathBuf {
        let p = Path::new(raw);
        if p.is_absolute() {
            p.to_path_buf()
        } else {
            self.cwd.join(p)
        }
    }

    pub fn ticket_file(
        &self,
        project: &str,
        task: &str,
        repo_dir: Option<&str>,
    ) -> Option<PathBuf> {
        ticket_file(&self.home, project, task, repo_dir)
    }
}

pub fn expand_tilde(path: &str, home_dir: Option<&str>) -> PathBuf {
    if path == "~" {
        if let Some(h) = home_dir {
            return PathBuf::from(h);
        }
    } else if let Some(rest) = path.strip_prefix("~/") {
        if let Some(h) = home_dir {
            return PathBuf::from(h).join(rest);
        }
    }
    PathBuf::from(path)
}

pub fn jks_home_from_env<F>(get: F) -> PathBuf
where
    F: Fn(&str) -> Option<String>,
{
    if let Some(v) = get("JKS_HOME") {
        if !v.is_empty() {
            return PathBuf::from(v);
        }
    }
    let user_home = get("HOME").unwrap_or_else(|| ".".to_string());
    PathBuf::from(user_home).join(".local").join("share").join("jks")
}

pub fn project_dir(home: &Path, project: &str) -> Option<PathBuf> {
    if project.is_empty() {
        return None;
    }
    let d = home.join("projects").join(project);
    if d.is_dir() {
        Some(d)
    } else {
        None
    }
}

pub fn ticket_file(
    home: &Path,
    project: &str,
    task: &str,
    repo_dir: Option<&str>,
) -> Option<PathBuf> {
    if task.is_empty() {
        return None;
    }
    if let Some(d) = project_dir(home, project) {
        return Some(d.join("tasks").join(task).join("task.json"));
    }
    repo_dir
        .filter(|r| !r.is_empty())
        .map(|r| PathBuf::from(r).join(".jks").join("tasks").join(task).join("task.json"))
}
