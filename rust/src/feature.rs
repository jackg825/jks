use crate::db::{add_event, TaskRow};
use crate::paths::RuntimeEnv;
use crate::state::{find_task, CmdOutput, FeatureCmd};
use crate::timeutil::{fmt_ts, now_epoch};
use regex::Regex;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs::{self, File, OpenOptions};
use std::io;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::io::AsRawFd;
use std::path::{Component, Path, PathBuf};
use std::sync::OnceLock;
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Clone, Debug)]
pub struct FeatureRow {
    pub id: i64,
    pub title: String,
    pub closed: i64,
    pub hash: Option<String>,
    pub sources: Option<String>,
    pub snapshot_at: Option<i64>,
}

impl FeatureRow {
    pub const SELECT_COLS: &'static str = "id, title, closed, hash, sources, snapshot_at";

    pub fn from_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            id: r.get(0)?,
            title: r.get(1)?,
            closed: r.get(2)?,
            hash: r.get(3)?,
            sources: r.get(4)?,
            snapshot_at: r.get(5)?,
        })
    }

    pub fn name(&self) -> String {
        format!("F-{}", self.id)
    }
}

fn feature_id_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^F-([0-9]+)$").unwrap())
}

pub fn normalize_feature(name: &str) -> String {
    if let Some(caps) = feature_id_re().captures(name) {
        if let Ok(n) = caps[1].parse::<i64>() {
            return format!("F-{n}");
        }
    }
    name.to_string()
}

pub fn contract_dir(env: &RuntimeEnv, feature_id: i64) -> PathBuf {
    env.home
        .join("features")
        .join(format!("F-{feature_id}"))
        .join("contract")
}

struct FeatureLock {
    file: File,
}

impl FeatureLock {
    fn acquire(parent: &Path, exclusive: bool) -> io::Result<Self> {
        fs::create_dir_all(parent)?;
        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .append(true)
            .open(parent.join(".lock"))?;
        let op = if exclusive {
            libc::LOCK_EX
        } else {
            libc::LOCK_SH
        };
        let rc = unsafe { libc::flock(file.as_raw_fd(), op) };
        if rc != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self { file })
    }
}

impl Drop for FeatureLock {
    fn drop(&mut self) {
        unsafe {
            libc::flock(self.file.as_raw_fd(), libc::LOCK_UN);
        }
    }
}

fn make_tree_writable(root: &Path) -> io::Result<()> {
    if !root.exists() {
        return Ok(());
    }
    let meta = fs::symlink_metadata(root)?;
    if meta.file_type().is_symlink() {
        return Ok(());
    }
    let mut perms = meta.permissions();
    perms.set_mode(perms.mode() | 0o200);
    fs::set_permissions(root, perms)?;
    if meta.is_dir() {
        for entry in fs::read_dir(root)? {
            let entry = entry?;
            make_tree_writable(&entry.path())?;
        }
    }
    Ok(())
}

fn short_hash(s: &str) -> String {
    s.chars().take(12).collect()
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> io::Result<()> {
    if dst.exists() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            format!("destination already exists: {}", dst.display()),
        ));
    }
    let src_meta = fs::metadata(src)?;
    fs::create_dir(dst)?;
    // Preserve owner-write bit while copying children, then apply source directory mode afterward.
    let _ = fs::set_permissions(dst, fs::Permissions::from_mode(src_meta.permissions().mode() | 0o700));
    for entry in fs::read_dir(src)? {
        let entry = entry?;
        let src_path = entry.path();
        let dst_path = dst.join(entry.file_name());
        let meta = fs::metadata(&src_path)?;
        if meta.is_dir() {
            copy_dir_recursive(&src_path, &dst_path)?;
        } else {
            fs::copy(&src_path, &dst_path)?;
            let _ = fs::set_permissions(&dst_path, meta.permissions());
        }
    }
    let _ = fs::set_permissions(dst, src_meta.permissions());
    Ok(())
}

fn set_files_readonly(root: &Path) -> io::Result<()> {
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        let path = entry.path();
        let meta = fs::symlink_metadata(&path)?;
        if meta.file_type().is_symlink() {
            continue;
        }
        if meta.is_dir() {
            set_files_readonly(&path)?;
        } else {
            let mut perms = meta.permissions();
            perms.set_mode(perms.mode() & !0o222);
            fs::set_permissions(&path, perms)?;
        }
    }
    Ok(())
}

pub fn copy_contract_readonly(src: &Path, dst: &Path) -> io::Result<()> {
    if dst.exists() {
        make_tree_writable(dst)?;
        fs::remove_dir_all(dst)?;
    }
    copy_dir_recursive(src, dst)?;
    set_files_readonly(dst)?;
    Ok(())
}

fn walk_files(root: &Path, dir: &Path, out: &mut Vec<String>) -> io::Result<()> {
    let mut entries: Vec<_> = fs::read_dir(dir)?.collect::<Result<_, _>>()?;
    entries.sort_by_key(|e| e.file_name());
    for entry in entries {
        let p = entry.path();
        let meta = match fs::metadata(&p) {
            Ok(m) => m,
            Err(_) => continue,
        };
        if meta.is_dir() {
            walk_files(root, &p, out)?;
        } else if meta.is_file() {
            if let Ok(rel) = p.strip_prefix(root) {
                let rel_str = rel
                    .components()
                    .map(|c| c.as_os_str().to_string_lossy().into_owned())
                    .collect::<Vec<_>>()
                    .join("/");
                out.push(rel_str);
            }
        }
    }
    Ok(())
}

pub fn contract_files(root: &Path) -> Vec<String> {
    if !root.is_dir() {
        return Vec::new();
    }
    let mut out = Vec::new();
    let _ = walk_files(root, root, &mut out);
    out.sort();
    out
}

pub fn contract_hash(root: &Path) -> io::Result<String> {
    let mut hasher = Sha256::new();
    for rel in contract_files(root) {
        let mut p = root.to_path_buf();
        for part in rel.split('/') {
            p.push(part);
        }
        let data = fs::read(&p)?;
        let name = rel.as_bytes();
        hasher.update((name.len() as u64).to_be_bytes());
        hasher.update(name);
        hasher.update((data.len() as u64).to_be_bytes());
        hasher.update(&data);
    }
    let digest = hasher.finalize();
    let mut hex = String::with_capacity(digest.len() * 2);
    for b in digest {
        hex.push_str(&format!("{b:02x}"));
    }
    Ok(hex)
}

pub fn find_feature(
    db: &Connection,
    name: &str,
    out: &mut CmdOutput,
) -> rusqlite::Result<Option<FeatureRow>> {
    let caps = feature_id_re().captures(name);
    let row = match caps {
        Some(c) => {
            let id: i64 = c[1].parse().unwrap_or(0);
            db.query_row(
                &format!("SELECT {} FROM features WHERE id=?", FeatureRow::SELECT_COLS),
                params![id],
                FeatureRow::from_row,
            )
            .optional()?
        }
        None => None,
    };
    if row.is_none() {
        let suffix = if feature_id_re().is_match(name) {
            ""
        } else {
            ": feature ids look like F-1"
        };
        out.eprintln(&format!("no feature {name}{suffix}"));
    }
    Ok(row)
}

pub fn feature_members(db: &Connection, f: &FeatureRow) -> rusqlite::Result<Vec<TaskRow>> {
    let mut stmt = db.prepare(&format!(
        "SELECT {} FROM tasks WHERE feature=? ORDER BY project, task",
        TaskRow::SELECT_COLS
    ))?;
    let rows = stmt
        .query_map(params![f.name()], TaskRow::from_row)?
        .collect::<Result<Vec<_>, _>>()?;
    Ok(rows)
}

pub fn member_state<'a>(f: &FeatureRow, t: &'a TaskRow) -> &'a str {
    if matches!(t.status.as_str(), "review" | "done") {
        if let Some(ref ah) = t.approved_hash {
            if !ah.is_empty() {
                return if f.hash.as_deref() == Some(ah.as_str()) {
                    "approved"
                } else {
                    "stale"
                };
            }
        }
    }
    t.status.as_str()
}

pub fn feature_status(f: &FeatureRow, members: &[TaskRow]) -> &'static str {
    if f.closed != 0 {
        return "done";
    }
    if members.is_empty() || f.hash.as_deref().unwrap_or("").is_empty() {
        return "draft";
    }
    if members.iter().any(|t| t.status == "needs_you") {
        return "needs_you";
    }
    if members.iter().all(|t| member_state(f, t) == "approved") {
        return "ready";
    }
    "building"
}

pub fn stale_member(db: &Connection, t: &TaskRow) -> rusqlite::Result<bool> {
    let fname = match t.feature.as_deref() {
        Some(f) if f.len() > 2 => f,
        _ => return Ok(false),
    };
    let id: i64 = match fname[2..].parse() {
        Ok(n) => n,
        Err(_) => return Ok(false),
    };
    let f = db
        .query_row(
            &format!("SELECT {} FROM features WHERE id=?", FeatureRow::SELECT_COLS),
            params![id],
            FeatureRow::from_row,
        )
        .optional()?;
    Ok(match f {
        Some(f) if f.hash.as_deref().map(|h| !h.is_empty()).unwrap_or(false) => {
            member_state(&f, t) == "stale"
        }
        _ => false,
    })
}

fn snapshot_hint(fname: &str) -> String {
    format!("jks feature snapshot {fname} <file or directory>...")
}

pub fn no_snapshot(db: &Connection, t: &TaskRow) -> rusqlite::Result<Option<String>> {
    let fname = match t.feature.as_deref() {
        Some(f) if f.len() > 2 => f,
        _ => return Ok(None),
    };
    let id: i64 = match fname[2..].parse() {
        Ok(n) => n,
        Err(_) => return Ok(None),
    };
    let f = db
        .query_row(
            &format!("SELECT {} FROM features WHERE id=?", FeatureRow::SELECT_COLS),
            params![id],
            FeatureRow::from_row,
        )
        .optional()?;
    if let Some(ref f) = f {
        if f.hash.as_deref().map(|h| !h.is_empty()).unwrap_or(false) {
            return Ok(None);
        }
    }
    let hint = match f {
        Some(ref f) => snapshot_hint(&f.name()),
        None => snapshot_hint(fname),
    };
    Ok(Some(format!(
        "{} belongs to feature {}, which has no contract snapshot yet; take one first: {}",
        t.ref_str(),
        fname,
        hint
    )))
}

fn abspath(cwd: &Path, raw: &str) -> PathBuf {
    let p = Path::new(raw);
    let joined = if p.is_absolute() {
        p.to_path_buf()
    } else {
        cwd.join(p)
    };
    let mut norm = PathBuf::new();
    for comp in joined.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                norm.pop();
            }
            c => norm.push(c.as_os_str()),
        }
    }
    if norm.as_os_str().is_empty() {
        PathBuf::from("/")
    } else {
        norm
    }
}

fn feature_json(db: &Connection, env: &RuntimeEnv, f: &FeatureRow) -> rusqlite::Result<Value> {
    let members = feature_members(db, f)?;
    let has_hash = f.hash.as_deref().map(|h| !h.is_empty()).unwrap_or(false);
    let cdir = contract_dir(env, f.id);
    let sources: Value = f
        .sources
        .as_deref()
        .and_then(|s| serde_json::from_str(s).ok())
        .unwrap_or_else(|| json!([]));
    let files = if has_hash {
        contract_files(&cdir)
    } else {
        Vec::new()
    };
    let member_vals: Vec<Value> = members
        .iter()
        .map(|t| {
            json!({
                "ref": t.ref_str(),
                "status": t.status,
                "state": member_state(f, t),
                "approved_hash": t.approved_hash,
            })
        })
        .collect();
    Ok(json!({
        "id": f.name(),
        "title": f.title,
        "status": feature_status(f, &members),
        "hash": f.hash,
        "snapshot_at": f.snapshot_at,
        "sources": sources,
        "contract_dir": if has_hash { Some(cdir.to_string_lossy().into_owned()) } else { None },
        "files": files,
        "members": member_vals,
    }))
}

fn make_temp_dir(parent: &Path, prefix: &str) -> io::Result<PathBuf> {
    fs::create_dir_all(parent)?;
    let pid = std::process::id();
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    for attempt in 0..1000u32 {
        let candidate = parent.join(format!("{prefix}{pid}.{nanos}.{attempt}"));
        match fs::create_dir(&candidate) {
            Ok(()) => {
                let _ = fs::set_permissions(&candidate, fs::Permissions::from_mode(0o700));
                return Ok(candidate);
            }
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e),
        }
    }
    Err(io::Error::new(
        io::ErrorKind::AlreadyExists,
        "could not allocate temporary contract directory",
    ))
}

struct TempDirGuard(PathBuf);

impl Drop for TempDirGuard {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

pub fn run_feature_cmd(
    db: &Connection,
    env: &RuntimeEnv,
    cmd: FeatureCmd,
    out: &mut CmdOutput,
) -> rusqlite::Result<i32> {
    match cmd {
        FeatureCmd::New { title } => {
            let trimmed = title.trim();
            if trimmed.is_empty() {
                out.eprintln("the title is empty");
                return Ok(2);
            }
            let t_now = now_epoch();
            db.execute(
                "INSERT INTO features(title, created_at, updated_at) VALUES (?,?,?)",
                params![trimmed, t_now, t_now],
            )?;
            let id = db.last_insert_rowid();
            out.println(&format!("F-{id}"));
            Ok(0)
        }
        FeatureCmd::Add { feature, task_ref } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let f = match find_feature(db, &feature, out)? {
                Some(f) => f,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            let t = match find_task(db, &task_ref, out)? {
                Some(t) => t,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            let name = f.name();
            if f.closed != 0 {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&format!(
                    "{name} is closed; open a new feature with 'jks feature new'"
                ));
                return Ok(3);
            }
            if let Some(ref tf) = t.feature {
                if !tf.is_empty() && tf != &name {
                    let _ = db.execute_batch("ROLLBACK");
                    out.eprintln(&format!(
                        "{} already belongs to feature {tf}; a ticket belongs to at most one feature",
                        t.ref_str()
                    ));
                    return Ok(3);
                }
            }
            if t.feature.as_deref() != Some(name.as_str()) {
                let t_now = now_epoch();
                db.execute(
                    "UPDATE tasks SET feature=?, approved_hash=NULL, updated_at=? WHERE id=?",
                    params![name, t_now, t.id],
                )?;
                db.execute(
                    "UPDATE features SET updated_at=? WHERE id=?",
                    params![t_now, f.id],
                )?;
                add_event(
                    db,
                    &t.project,
                    Some(&t.task),
                    "feature",
                    &format!("added to {name}"),
                    None,
                    None,
                    None,
                )?;
            }
            db.execute_batch("COMMIT")?;
            out.println(&format!("{} in {name}", t.ref_str()));
            if f.hash.as_deref().unwrap_or("").is_empty() {
                out.println(&format!(
                    "{name} has no contract snapshot yet; its tickets cannot be queued until you take one: {}",
                    snapshot_hint(&name)
                ));
            }
            Ok(0)
        }
        FeatureCmd::Snapshot { feature, paths } => {
            let f = match find_feature(db, &feature, out)? {
                Some(f) => f,
                None => return Ok(2),
            };
            let name = f.name();
            if f.closed != 0 {
                out.eprintln(&format!("{name} is closed"));
                return Ok(3);
            }
            let mut srcs: Vec<(PathBuf, String)> = Vec::new();
            let mut seen: HashMap<String, String> = HashMap::new();
            for p in &paths {
                let src = abspath(&env.cwd, p);
                if !src.exists() {
                    out.eprintln(&format!("{p}: no such file or directory"));
                    return Ok(2);
                }
                let base = match src.file_name() {
                    Some(s) => s.to_string_lossy().into_owned(),
                    None => {
                        out.eprintln(&format!("{p}: cannot snapshot filesystem root"));
                        return Ok(2);
                    }
                };
                if let Some(prev) = seen.get(&base) {
                    out.eprintln(&format!(
                        "{p} and {prev} would both be stored as {base} in the contract"
                    ));
                    return Ok(2);
                }
                seen.insert(base.clone(), p.clone());
                srcs.push((src, base));
            }
            let dest = contract_dir(env, f.id);
            let parent = dest.parent().unwrap_or(&env.home).to_path_buf();
            let tmp = match make_temp_dir(&parent, "contract.") {
                Ok(t) => t,
                Err(e) => {
                    out.eprintln(&format!("cannot create snapshot staging dir: {e}"));
                    return Ok(1);
                }
            };
            let _guard = TempDirGuard(tmp.clone());
            for (src, base) in &srcs {
                let target = tmp.join(base);
                let res = if src.is_dir() {
                    copy_dir_recursive(src, &target)
                } else {
                    fs::copy(src, &target).map(|_| ())
                };
                if let Err(e) = res {
                    out.eprintln(&format!("cannot copy {}: {e}", src.display()));
                    return Ok(1);
                }
            }
            let files = contract_files(&tmp);
            if files.is_empty() {
                out.eprintln("no files to snapshot");
                return Ok(2);
            }
            let digest = match contract_hash(&tmp) {
                Ok(d) => d,
                Err(e) => {
                    out.eprintln(&format!("cannot hash contract: {e}"));
                    return Ok(1);
                }
            };
            let old = parent.join("contract.old");
            let unchanged: bool;
            let members: Vec<TaskRow>;
            {
                let _lock = match FeatureLock::acquire(&parent, true) {
                    Ok(l) => l,
                    Err(e) => {
                        out.eprintln(&format!("cannot lock feature {name}: {e}"));
                        return Ok(1);
                    }
                };
                let (cur_closed, prev_hash): (i64, Option<String>) = db.query_row(
                    "SELECT closed, hash FROM features WHERE id=?",
                    params![f.id],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )?;
                if cur_closed != 0 {
                    out.eprintln(&format!("{name} is closed"));
                    return Ok(3);
                }
                let _ = fs::remove_dir_all(&old);
                if dest.exists() {
                    if let Err(e) = fs::rename(&dest, &old) {
                        out.eprintln(&format!("cannot swap contract dir: {e}"));
                        return Ok(1);
                    }
                }
                if let Err(e) = fs::rename(&tmp, &dest) {
                    if old.exists() {
                        let _ = fs::rename(&old, &dest);
                    }
                    out.eprintln(&format!("cannot install contract dir: {e}"));
                    return Ok(1);
                }
                let _ = fs::remove_dir_all(&old);

                db.execute_batch("BEGIN IMMEDIATE")?;
                let src_strings: Vec<String> = srcs
                    .iter()
                    .map(|(s, _)| s.to_string_lossy().into_owned())
                    .collect();
                let sources_json = serde_json::to_string(&src_strings).unwrap_or_else(|_| "[]".into());
                let t_now = now_epoch();
                db.execute(
                    "UPDATE features SET hash=?, sources=?, snapshot_at=?, updated_at=? WHERE id=?",
                    params![digest, sources_json, t_now, t_now, f.id],
                )?;
                members = feature_members(db, &f)?;
                unchanged = prev_hash.as_deref() == Some(digest.as_str());
                if !unchanged {
                    let short = short_hash(&digest);
                    for t in &members {
                        add_event(
                            db,
                            &t.project,
                            Some(&t.task),
                            "contract",
                            &format!("{name} snapshot {short}"),
                            None,
                            None,
                            None,
                        )?;
                    }
                }
                db.execute_batch("COMMIT")?;
            }
            let updated_f = db.query_row(
                &format!("SELECT {} FROM features WHERE id=?", FeatureRow::SELECT_COLS),
                params![f.id],
                FeatureRow::from_row,
            )?;
            out.println(&format!(
                "{name} contract {digest}{}",
                if unchanged { " (unchanged)" } else { "" }
            ));
            for rel in &files {
                out.println(&format!("  {rel}"));
            }
            let stale: Vec<String> = members
                .iter()
                .filter(|t| member_state(&updated_f, t) == "stale")
                .map(|t| t.ref_str())
                .collect();
            if !stale.is_empty() {
                out.println(&format!(
                    "approved against an older contract, now stale: {}; re-review each with 'jks review <ref>'",
                    stale.join(", ")
                ));
            }
            Ok(0)
        }
        FeatureCmd::Show { feature, json } => {
            let f = match find_feature(db, &feature, out)? {
                Some(f) => f,
                None => return Ok(2),
            };
            let d = feature_json(db, env, &f)?;
            if json {
                out.println(&serde_json::to_string(&d).unwrap());
                return Ok(0);
            }
            let id = d["id"].as_str().unwrap_or("");
            let status = d["status"].as_str().unwrap_or("");
            let title = d["title"].as_str().unwrap_or("");
            out.println(&format!("{id}  {status}  {title}"));
            if let Some(h) = d["hash"].as_str().filter(|s| !s.is_empty()) {
                let snap_ts = fmt_ts(d["snapshot_at"].as_i64());
                let cdir = d["contract_dir"].as_str().unwrap_or("");
                out.println(&format!("  contract {h}  taken {snap_ts}  in {cdir}"));
                if let Some(files) = d["files"].as_array() {
                    for rel in files {
                        if let Some(s) = rel.as_str() {
                            out.println(&format!("    {s}"));
                        }
                    }
                }
            } else {
                out.println(&format!("  no contract snapshot: {}", snapshot_hint(&f.name())));
            }
            let members = d["members"].as_array().cloned().unwrap_or_default();
            out.println(&format!("MEMBERS ({})", members.len()));
            let cur_hash = d["hash"].as_str().unwrap_or("");
            let cur_short = short_hash(cur_hash);
            for m in &members {
                let mref = m["ref"].as_str().unwrap_or("");
                let mst = m["status"].as_str().unwrap_or("");
                let mstate = m["state"].as_str().unwrap_or("");
                let ah = m["approved_hash"].as_str().unwrap_or("");
                let ah_short = short_hash(ah);
                let note = if mstate == "approved" {
                    format!("approved against {ah_short}")
                } else if mstate == "stale" {
                    format!(
                        "STALE: approved against {ah_short}, contract is now {cur_short}; jks review {mref}"
                    )
                } else {
                    String::new()
                };
                let line = format!("  {mref:<28} {mst:<9} {note}");
                out.println(line.trim_end());
            }
            if members.is_empty() {
                out.println(&format!("  none: jks feature add {id} <project>/<task>"));
            }
            Ok(0)
        }
        FeatureCmd::List { json } => {
            let mut stmt = db.prepare(&format!(
                "SELECT {} FROM features ORDER BY id",
                FeatureRow::SELECT_COLS
            ))?;
            let rows: Vec<FeatureRow> = stmt
                .query_map([], FeatureRow::from_row)?
                .collect::<Result<_, _>>()?;
            let mut vals = Vec::with_capacity(rows.len());
            for f in &rows {
                vals.push(feature_json(db, env, f)?);
            }
            if json {
                out.println(&serde_json::to_string(&vals).unwrap());
                return Ok(0);
            }
            for d in &vals {
                let id = d["id"].as_str().unwrap_or("");
                let status = d["status"].as_str().unwrap_or("");
                let h = d["hash"].as_str().filter(|s| !s.is_empty()).unwrap_or("-");
                let h12 = short_hash(h);
                let n = d["members"].as_array().map(|a| a.len()).unwrap_or(0);
                let title = d["title"].as_str().unwrap_or("");
                out.println(&format!("  {id:<6} {status:<9} {h12:<12} {n} tickets  {title}"));
            }
            if vals.is_empty() {
                out.println("  no features");
            }
            Ok(0)
        }
        FeatureCmd::Close { feature } => {
            db.execute_batch("BEGIN IMMEDIATE")?;
            let f = match find_feature(db, &feature, out)? {
                Some(f) => f,
                None => {
                    let _ = db.execute_batch("ROLLBACK");
                    return Ok(2);
                }
            };
            let members = feature_members(db, &f)?;
            let status = feature_status(&f, &members);
            if status != "ready" {
                let _ = db.execute_batch("ROLLBACK");
                out.eprintln(&format!(
                    "{} is {status}, not ready: every member ticket must be approved against the current contract (jks feature show {})",
                    f.name(),
                    f.name()
                ));
                return Ok(3);
            }
            db.execute(
                "UPDATE features SET closed=1, updated_at=? WHERE id=?",
                params![now_epoch(), f.id],
            )?;
            db.execute_batch("COMMIT")?;
            out.println(&format!("{} done", f.name()));
            Ok(0)
        }
        FeatureCmd::Contract { task_ref, copy } => {
            let (project, task) = match task_ref.split_once('/') {
                Some((p, t)) => (p, t),
                None => (task_ref.as_str(), ""),
            };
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
            let t = match t {
                Some(t) if t.feature.as_deref().map(|s| !s.is_empty()).unwrap_or(false) => t,
                _ => {
                    out.println("{}");
                    return Ok(0);
                }
            };
            if let Some(err) = no_snapshot(db, &t)? {
                out.eprintln(&err);
                return Ok(3);
            }
            let fname = t.feature.as_deref().unwrap();
            let fid: i64 = fname[2..].parse().unwrap_or(0);
            let mut f = db.query_row(
                &format!("SELECT {} FROM features WHERE id=?", FeatureRow::SELECT_COLS),
                params![fid],
                FeatureRow::from_row,
            )?;
            let dest = contract_dir(env, f.id);
            if let Some(copy_dst) = copy {
                let parent = dest.parent().unwrap_or(&env.home);
                let dst_path = abspath(&env.cwd, &copy_dst);
                let res = (|| -> io::Result<()> {
                    let _lock = FeatureLock::acquire(parent, false)?;
                    if let Ok(reloaded) = db.query_row(
                        &format!("SELECT {} FROM features WHERE id=?", FeatureRow::SELECT_COLS),
                        params![fid],
                        FeatureRow::from_row,
                    ) {
                        f = reloaded;
                    }
                    copy_contract_readonly(&dest, &dst_path)
                })();
                if let Err(e) = res {
                    out.eprintln(&format!("cannot copy contract {}: {e}", f.name()));
                    return Ok(1);
                }
            }
            out.println(
                &serde_json::to_string(&json!({
                    "feature": f.name(),
                    "hash": f.hash,
                    "dir": dest.to_string_lossy(),
                }))
                .unwrap(),
            );
            Ok(0)
        }
        FeatureCmd::Approved { task_ref, hash } => {
            let (project, task) = match task_ref.split_once('/') {
                Some((p, t)) => (p, t),
                None => (task_ref.as_str(), ""),
            };
            let n = db.execute(
                "UPDATE tasks SET approved_hash=? WHERE project=? AND task=? AND feature IS NOT NULL",
                params![hash, project, task],
            )?;
            if n > 0 {
                let short = short_hash(&hash);
                add_event(
                    db,
                    project,
                    Some(task),
                    "contract",
                    &format!("approved against {short}"),
                    None,
                    None,
                    None,
                )?;
            }
            Ok(0)
        }
        FeatureCmd::Hash { dir } => {
            let p = abspath(&env.cwd, &dir);
            match contract_hash(&p) {
                Ok(h) => {
                    out.println(&h);
                    Ok(0)
                }
                Err(e) => {
                    out.eprintln(&format!("cannot hash {}: {e}", p.display()));
                    Ok(1)
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_contract_hash_deterministic_and_readonly_copy() {
        let base = std::env::temp_dir().join(format!("jks-feat-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        let src = base.join("src");
        let dst = base.join("dst");
        fs::create_dir_all(src.join("sub")).unwrap();
        fs::write(src.join("a.txt"), b"hello\n").unwrap();
        fs::write(src.join("sub").join("b.json"), b"{\"ok\":true}\n").unwrap();

        let h1 = contract_hash(&src).unwrap();
        assert_eq!(h1.len(), 64);
        copy_contract_readonly(&src, &dst).unwrap();
        let h2 = contract_hash(&dst).unwrap();
        assert_eq!(h1, h2);

        // Verify copied files have write bits cleared.
        let mode = fs::metadata(dst.join("a.txt")).unwrap().permissions().mode();
        assert_eq!(mode & 0o222, 0);

        // Replacing an existing read-only copy must succeed.
        fs::write(src.join("a.txt"), b"updated\n").unwrap();
        copy_contract_readonly(&src, &dst).unwrap();
        let h3 = contract_hash(&dst).unwrap();
        assert_ne!(h1, h3);

        make_tree_writable(&dst).unwrap();
        let _ = fs::remove_dir_all(&base);
    }
}
