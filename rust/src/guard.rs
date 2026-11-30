use crate::paths::{expand_tilde, RuntimeEnv};
use crate::state::CmdOutput;
use clap::Subcommand;
use regex::Regex;
use serde_json::Value;
use std::collections::HashSet;
use std::env;
use std::fs;
use std::path::{Component, Path, PathBuf};

#[derive(Subcommand, Debug, Clone)]
pub enum GuardCmd {
    /// Resolve symlinks and lexical path components even when the final path does not exist yet.
    Realpath {
        path: String,
        base: Option<String>,
    },
    /// Verify git -C / --git-dir / --work-tree targets stay within the active worktree.
    GitBounds {
        #[arg(long, allow_hyphen_values = true)]
        cmd: String,
        #[arg(long)]
        cwd: String,
        #[arg(long)]
        root: String,
        #[arg(long)]
        role: String,
    },
    /// Validate a shell command against role settings allow/deny command(...) rules.
    Allowlist {
        #[arg(long)]
        settings: String,
        #[arg(long)]
        role: String,
        #[arg(long, allow_hyphen_values = true)]
        cmd: String,
    },
}

/// Resolves symlinks component-by-component like Python's `os.path.realpath`,
/// handling paths whose trailing components do not yet exist (e.g. new files).
pub fn resolve_realpath(raw: &str, base: Option<&str>) -> PathBuf {
    let home = env::var("HOME").ok();
    let expanded = expand_tilde(raw, home.as_deref());
    let start = if expanded.is_absolute() {
        expanded
    } else if let Some(b) = base.filter(|s| !s.is_empty()) {
        let bp = expand_tilde(b, home.as_deref());
        let bp_abs = if bp.is_absolute() {
            bp
        } else {
            env::current_dir().unwrap_or_else(|_| PathBuf::from(".")).join(bp)
        };
        bp_abs.join(expanded)
    } else {
        env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("."))
            .join(expanded)
    };
    resolve_realpath_inner(&start, 0)
}

fn resolve_realpath_inner(path: &Path, depth: usize) -> PathBuf {
    if depth > 40 {
        return path.to_path_buf();
    }
    let mut resolved = PathBuf::new();
    let mut components = path.components().peekable();
    while let Some(comp) = components.next() {
        match comp {
            Component::RootDir => {
                resolved.push("/");
            }
            Component::Prefix(p) => {
                resolved.push(p.as_os_str());
            }
            Component::CurDir => {}
            Component::ParentDir => {
                resolved.pop();
                if resolved.as_os_str().is_empty() {
                    resolved.push("/");
                }
            }
            Component::Normal(seg) => {
                resolved.push(seg);
                if let Ok(meta) = fs::symlink_metadata(&resolved) {
                    if meta.file_type().is_symlink() {
                        if let Ok(target) = fs::read_link(&resolved) {
                            resolved.pop();
                            let next_base = if target.is_absolute() {
                                target
                            } else {
                                resolved.join(target)
                            };
                            let mut rest = next_base;
                            for rem in components {
                                rest.push(rem.as_os_str());
                            }
                            return resolve_realpath_inner(&rest, depth + 1);
                        }
                    }
                }
            }
        }
    }
    if resolved.as_os_str().is_empty() {
        PathBuf::from("/")
    } else {
        resolved
    }
}

/// POSIX shell word splitting compatible with Python's `shlex.split`.
pub fn shlex_split(input: &str) -> Result<Vec<String>, ()> {
    let mut tokens = Vec::new();
    let mut cur = String::new();
    let mut has_token = false;
    let mut chars = input.chars().peekable();
    let mut in_single = false;
    let mut in_double = false;

    while let Some(ch) = chars.next() {
        if in_single {
            if ch == '\'' {
                in_single = false;
            } else {
                cur.push(ch);
            }
            continue;
        }
        if in_double {
            if ch == '"' {
                in_double = false;
            } else if ch == '\\' {
                match chars.peek().copied() {
                    Some(next @ ('"' | '\\' | '$' | '`' | '\n')) => {
                        chars.next();
                        if next != '\n' {
                            cur.push(next);
                        }
                    }
                    Some(_) => {
                        cur.push('\\');
                    }
                    None => return Err(()),
                }
            } else {
                cur.push(ch);
            }
            continue;
        }
        match ch {
            '\'' => {
                in_single = true;
                has_token = true;
            }
            '"' => {
                in_double = true;
                has_token = true;
            }
            '\\' => match chars.next() {
                Some('\n') => {}
                Some(escaped) => {
                    cur.push(escaped);
                    has_token = true;
                }
                None => return Err(()),
            },
            c if c.is_whitespace() => {
                if has_token {
                    tokens.push(std::mem::take(&mut cur));
                    has_token = false;
                }
            }
            '#' if !has_token => {
                // Comment to end of line.
                for c2 in chars.by_ref() {
                    if c2 == '\n' {
                        break;
                    }
                }
            }
            other => {
                cur.push(other);
                has_token = true;
            }
        }
    }
    if in_single || in_double {
        return Err(());
    }
    if has_token {
        tokens.push(cur);
    }
    Ok(tokens)
}

/// Case-sensitive glob matching compatible with Python's `fnmatch.fnmatchcase`.
pub fn fnmatch_case(pattern: &str, text: &str) -> bool {
    let pat: Vec<char> = pattern.chars().collect();
    let txt: Vec<char> = text.chars().collect();
    fnmatch_rec(&pat, &txt)
}

fn fnmatch_rec(pat: &[char], txt: &[char]) -> bool {
    let mut pi = 0;
    let mut ti = 0;
    while pi < pat.len() {
        match pat[pi] {
            '*' => {
                while pi < pat.len() && pat[pi] == '*' {
                    pi += 1;
                }
                if pi == pat.len() {
                    return true;
                }
                for k in ti..=txt.len() {
                    if fnmatch_rec(&pat[pi..], &txt[k..]) {
                        return true;
                    }
                }
                return false;
            }
            '?' => {
                if ti >= txt.len() {
                    return false;
                }
                pi += 1;
                ti += 1;
            }
            '[' => {
                if ti >= txt.len() {
                    return false;
                }
                if let Some((matched, next_pi)) = match_char_class(&pat[pi..], txt[ti]) {
                    if !matched {
                        return false;
                    }
                    pi += next_pi;
                    ti += 1;
                } else {
                    if txt[ti] != '[' {
                        return false;
                    }
                    pi += 1;
                    ti += 1;
                }
            }
            c => {
                if ti >= txt.len() || txt[ti] != c {
                    return false;
                }
                pi += 1;
                ti += 1;
            }
        }
    }
    ti == txt.len()
}

fn match_char_class(pat: &[char], ch: char) -> Option<(bool, usize)> {
    let mut i = 1;
    if i >= pat.len() {
        return None;
    }
    let negate = pat[i] == '!';
    if negate {
        i += 1;
    }
    let start = i;
    let mut close = None;
    while i < pat.len() {
        if pat[i] == ']' && i > start {
            close = Some(i);
            break;
        }
        i += 1;
    }
    let close = close?;
    let body = &pat[start..close];
    let mut found = false;
    let mut k = 0;
    while k < body.len() {
        if k + 2 < body.len() && body[k + 1] == '-' {
            let lo = body[k];
            let hi = body[k + 2];
            if ch >= lo && ch <= hi {
                found = true;
            }
            k += 3;
        } else {
            if ch == body[k] {
                found = true;
            }
            k += 1;
        }
    }
    let matched = if negate { !found } else { found };
    Some((matched, close + 1))
}

fn check_git_bounds(cmd: &str, cwd: &str, real_root: &str, role: &str, out: &mut CmdOutput) -> i32 {
    let tokens = match shlex_split(cmd) {
        Ok(t) => t,
        Err(()) => {
            out.println(&format!(
                "jks policy: {role} must not run unparseable git -C/--git-dir/--work-tree command ({cmd})."
            ));
            return 1;
        }
    };
    let git_val_flags: HashSet<&str> = [
        "-c",
        "-C",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--config-env",
        "--super-prefix",
        "--exec-path",
    ]
    .into_iter()
    .collect();

    let mut targets: Vec<String> = Vec::new();
    let mut i = 0;
    while i < tokens.len() {
        let base = Path::new(&tokens[i])
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("");
        if base == "git" {
            let mut j = i + 1;
            while j < tokens.len() {
                let t = tokens[j].as_str();
                if t == "--" {
                    break;
                }
                if t == "-C" && j + 1 < tokens.len() {
                    targets.push(tokens[j + 1].clone());
                    j += 2;
                    continue;
                }
                if let Some(rest) = t.strip_prefix("-C") {
                    if !rest.is_empty() {
                        targets.push(rest.to_string());
                        j += 1;
                        continue;
                    }
                }
                if (t == "--git-dir" || t == "--work-tree") && j + 1 < tokens.len() {
                    targets.push(tokens[j + 1].clone());
                    j += 2;
                    continue;
                }
                if let Some(rest) = t.strip_prefix("--git-dir=") {
                    targets.push(rest.to_string());
                    j += 1;
                    continue;
                }
                if let Some(rest) = t.strip_prefix("--work-tree=") {
                    targets.push(rest.to_string());
                    j += 1;
                    continue;
                }
                if git_val_flags.contains(t) && j + 1 < tokens.len() {
                    j += 2;
                    continue;
                }
                if t.starts_with('-') {
                    j += 1;
                    continue;
                }
                break;
            }
            i = j;
        } else {
            i += 1;
        }
    }

    let root_prefix = format!("{real_root}/");
    for p in targets {
        let resolved = resolve_realpath(&p, Some(cwd));
        let rs = resolved.to_string_lossy();
        if rs != real_root && !rs.starts_with(&root_prefix) {
            out.println(&format!(
                "jks policy: {role} must not run git against paths outside this worktree ({cmd}). Inspect only the current worktree and its task directory (.jks/tasks/<id>/)."
            ));
            return 1;
        }
    }
    0
}

fn rule_matches(rule: &str, c: &str) -> Result<bool, String> {
    if let Some(pat) = rule.strip_prefix("regex:") {
        let anchored = format!(r"\A(?:{pat})");
        let rx = Regex::new(&anchored).map_err(|e| e.to_string())?;
        return Ok(rx.is_match(c));
    }
    if rule.contains('*') || rule.contains('?') || rule.contains('[') {
        return Ok(fnmatch_case(rule, c));
    }
    Ok(c == rule
        || c.starts_with(&format!("{rule} "))
        || c.starts_with(&format!("{rule}\t")))
}

fn check_allowlist(settings_path: &str, role: &str, cmd: &str, out: &mut CmdOutput) -> i32 {
    let stripped = cmd.trim();
    if stripped.is_empty() {
        out.println(&format!("jks policy: refusing empty command for {role}."));
        return 1;
    }
    let raw = match fs::read_to_string(settings_path) {
        Ok(s) => s,
        Err(e) => {
            out.println(&format!(
                "jks policy: could not read settings allowlist ({settings_path}): {e}"
            ));
            return 1;
        }
    };
    let data: Value = match serde_json::from_str(&raw) {
        Ok(v) => v,
        Err(e) => {
            out.println(&format!(
                "jks policy: could not read settings allowlist ({settings_path}): {e}"
            ));
            return 1;
        }
    };
    let perms = data.get("permissions").and_then(|v| v.as_object());
    let extract = |key: &str| -> Vec<String> {
        perms
            .and_then(|p| p.get(key))
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|item| item.as_str())
                    .filter_map(|s| s.strip_prefix("command(").and_then(|r| r.strip_suffix(')')))
                    .map(str::to_string)
                    .collect()
            })
            .unwrap_or_default()
    };
    let allow_cmds = extract("allow");
    let deny_cmds = extract("deny");

    let chars: Vec<char> = stripped.chars().collect();
    let mut in_s = false;
    let mut in_d = false;
    let mut esc = false;
    for i in 0..chars.len() {
        let ch = chars[i];
        let next = chars.get(i + 1).copied();
        let prev = if i > 0 { Some(chars[i - 1]) } else { None };
        if esc {
            esc = false;
            continue;
        }
        if in_s {
            if ch == '\'' {
                in_s = false;
            }
            continue;
        }
        if ch == '\\' {
            esc = true;
            continue;
        }
        if in_d {
            if ch == '"' {
                in_d = false;
            } else if ch == '`' || (ch == '$' && next == Some('(')) {
                out.println(&format!(
                    "jks policy: shell command substitution is not allowed for {role}. Run one plain allowed command per call. Command: {stripped}"
                ));
                return 1;
            }
            continue;
        }
        if ch == '\'' {
            in_s = true;
        } else if ch == '"' {
            in_d = true;
        } else if matches!(ch, '\n' | '\r' | ';' | '|') {
            out.println(&format!(
                "jks policy: compound or piped shell commands are not allowed for {role}. Run one plain allowed command per call or use file tools. Command: {stripped}"
            ));
            return 1;
        } else if (ch == '&' && next == Some('&')) || (ch == '&' && prev != Some('>')) {
            out.println(&format!(
                "jks policy: chained or backgrounded shell commands are not allowed for {role}. Run one plain allowed command per call. Command: {stripped}"
            ));
            return 1;
        } else if ch == '`' || (ch == '$' && next == Some('(')) {
            out.println(&format!(
                "jks policy: shell command substitution is not allowed for {role}. Run one plain allowed command per call. Command: {stripped}"
            ));
            return 1;
        }
    }
    if in_s || in_d {
        out.println(&format!(
            "jks policy: unclosed quote in shell command for {role}. Command: {stripped}"
        ));
        return 1;
    }

    for rule in &deny_cmds {
        match rule_matches(rule, stripped) {
            Ok(true) => {
                out.println(&format!(
                    "jks policy: command is denied by {role} settings ({rule}). Command: {stripped}"
                ));
                return 1;
            }
            Ok(false) => {}
            Err(e) => {
                out.println(&format!(
                    "jks policy: invalid deny regex in {role} settings ({rule}): {e}. Command: {stripped}"
                ));
                return 1;
            }
        }
    }
    if allow_cmds.is_empty() {
        out.println(&format!(
            "jks policy: no shell commands are allowed for {role}. Use your file tools instead. Command: {stripped}"
        ));
        return 1;
    }
    for rule in &allow_cmds {
        match rule_matches(rule, stripped) {
            Ok(true) => return 0,
            Ok(false) => {}
            Err(e) => {
                out.println(&format!(
                    "jks policy: invalid allow regex in {role} settings ({rule}): {e}. Command: {stripped}"
                ));
                return 1;
            }
        }
    }
    let summary = allow_cmds.join("; ");
    out.println(&format!(
        "jks policy: command is not in the allowed list for {role} ({summary}). Use file tools or an allowed plain command without pipes/chaining. Command: {stripped}"
    ));
    1
}

pub fn run_guard_cmd(_env: &RuntimeEnv, cmd: GuardCmd, out: &mut CmdOutput) -> i32 {
    match cmd {
        GuardCmd::Realpath { path, base } => {
            let resolved = resolve_realpath(&path, base.as_deref());
            out.println(&resolved.to_string_lossy());
            0
        }
        GuardCmd::GitBounds {
            cmd,
            cwd,
            root,
            role,
        } => check_git_bounds(&cmd, &cwd, &root, &role, out),
        GuardCmd::Allowlist {
            settings,
            role,
            cmd,
        } => check_allowlist(&settings, &role, &cmd, out),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_shlex_split_and_fnmatch() {
        assert_eq!(
            shlex_split("git -C '/tmp/a b' status").unwrap(),
            vec!["git", "-C", "/tmp/a b", "status"]
        );
        assert!(shlex_split("git -C 'unclosed").is_err());
        assert!(fnmatch_case("git diff*", "git diff HEAD"));
        assert!(!fnmatch_case("git diff*", "git status"));
        assert!(fnmatch_case("test_[0-9].py", "test_3.py"));
        assert!(!fnmatch_case("test_[!0-9].py", "test_3.py"));
        // Python fnmatchcase treats '^' as a literal character inside [...], not negation.
        assert!(fnmatch_case("test_[^a].py", "test_^.py"));
        assert!(fnmatch_case("test_[^a].py", "test_a.py"));
        assert!(!fnmatch_case("test_[^a].py", "test_b.py"));
    }

    #[test]
    fn test_invalid_deny_regex_fails_closed() {
        let dir = std::env::temp_dir().join(format!("jks-guard-deny-rx-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let settings = dir.join("worker.json");
        fs::write(
            &settings,
            r#"{"permissions":{"allow":["command(git *)"],"deny":["command(regex:git (?=push).*)"]}}"#,
        )
        .unwrap();
        let mut out = CmdOutput::default();
        let rc = check_allowlist(settings.to_str().unwrap(), "worker", "git status", &mut out);
        assert_eq!(rc, 1);
        assert!(out.stdout.contains("invalid deny regex"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_realpath_nonexistent_leaf() {
        let base = std::env::temp_dir();
        let canonical_base = fs::canonicalize(&base).unwrap();
        let got = resolve_realpath("subdir/../new_leaf.txt", Some(base.to_str().unwrap()));
        assert_eq!(got, canonical_base.join("new_leaf.txt"));
    }

    #[test]
    fn test_allowlist_rules() {
        let dir = std::env::temp_dir().join(format!("jks-guard-test-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let settings = dir.join("worker.json");
        fs::write(
            &settings,
            r#"{"permissions":{"allow":["command(git status)","command(regex:flutter (test|analyze).*)","command(bash .agents/plugins/jks/bin/run.sh *)"],"deny":["command(git status --evil*)"]}}"#,
        )
        .unwrap();
        let sp = settings.to_str().unwrap();

        let mut out = CmdOutput::default();
        assert_eq!(check_allowlist(sp, "worker", "git status", &mut out), 0);
        assert_eq!(check_allowlist(sp, "worker", "flutter test foo", &mut out), 0);
        assert_eq!(
            check_allowlist(sp, "worker", "bash .agents/plugins/jks/bin/run.sh tests 2>&1", &mut out),
            0
        );
        assert_eq!(check_allowlist(sp, "worker", "git status | cat", &mut out), 1);
        assert_eq!(check_allowlist(sp, "worker", "git status && ls", &mut out), 1);
        assert_eq!(check_allowlist(sp, "worker", "git status --evil", &mut out), 1);
        assert_eq!(check_allowlist(sp, "worker", "rm -rf /tmp/x", &mut out), 1);
        let _ = fs::remove_dir_all(&dir);
    }
}
