use regex::Regex;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::Path;
use std::sync::OnceLock;

pub const DIAG_MAX_LINES: usize = 20;
pub const DIAG_MAX_CHARS: usize = 2000;
pub const REFUSED_MAX: usize = 160;
const REFUSED_ARGS: &[&str] = &[
    "command",
    "file_path",
    "notebook_path",
    "path",
    "url",
    "pattern",
    "query",
];

struct SecretRegexes {
    r1: Regex,
    r2: Regex,
    r3: Regex,
    r4: Regex,
    r5: Regex,
    r6: Regex,
}

fn secret_regexes() -> &'static SecretRegexes {
    static RE: OnceLock<SecretRegexes> = OnceLock::new();
    RE.get_or_init(|| SecretRegexes {
        r1: Regex::new(
            r"AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,}|xox[boaprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+|-----BEGIN ([A-Z]+ )?PRIVATE KEY-----",
        )
        .unwrap(),
        r2: Regex::new(r"(?i)\b(authorization\s*:\s*(?:bearer|basic|token)?\s*)\S+").unwrap(),
        r3: Regex::new(r"(?i)\b(bearer\s+)\S{8,}").unwrap(),
        r4: Regex::new(r"(://[^/\s:@]+:)[^@\s/]+@").unwrap(),
        r5: Regex::new(
            r#"(?i)(--?[a-z-]*(?:token|secret|password|passwd|api-?key|access-?key)[a-z-]*[= ]\s*)("[^"]*"|'[^']*'|\S+)"#,
        )
        .unwrap(),
        r6: Regex::new(
            r#"(?i)\b([a-z0-9_]*(?:token|secret|password|passwd|api_?key|access_?key|credential)[a-z0-9_]*\s*[=:]\s*)("[^"]*"|'[^']*'|\S+)"#,
        )
        .unwrap(),
    })
}

fn is_token_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'+' | b'/' | b'_' | b'=' | b'-')
}

/// Linear-time replacement equivalent to:
/// `(?<![A-Za-z0-9+/_=-])(?=[A-Za-z0-9+/_=-]*[A-Z])(?=[A-Za-z0-9+/_=-]*[a-z])(?=[A-Za-z0-9+/_=-]*[0-9])[A-Za-z0-9+/_=-]{32,}`
fn redact_high_entropy(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = String::with_capacity(input.len());
    let mut i = 0;
    while i < bytes.len() {
        if is_token_byte(bytes[i]) {
            let start = i;
            let mut has_upper = false;
            let mut has_lower = false;
            let mut has_digit = false;
            while i < bytes.len() && is_token_byte(bytes[i]) {
                let b = bytes[i];
                if b.is_ascii_uppercase() {
                    has_upper = true;
                } else if b.is_ascii_lowercase() {
                    has_lower = true;
                } else if b.is_ascii_digit() {
                    has_digit = true;
                }
                i += 1;
            }
            let len = i - start;
            if len >= 32 && has_upper && has_lower && has_digit {
                out.push_str("[redacted]");
            } else {
                out.push_str(&input[start..i]);
            }
        } else {
            let ch = input[i..].chars().next().unwrap();
            out.push(ch);
            i += ch.len_utf8();
        }
    }
    out
}

pub fn redact(text: &str) -> String {
    let rx = secret_regexes();
    let s = rx.r1.replace_all(text, "[redacted]");
    let s = rx.r2.replace_all(&s, "${1}[redacted]");
    let s = rx.r3.replace_all(&s, "${1}[redacted]");
    let s = rx.r4.replace_all(&s, "${1}[redacted]@");
    let s = rx.r5.replace_all(&s, "${1}[redacted]");
    let s = rx.r6.replace_all(&s, "${1}[redacted]");
    redact_high_entropy(&s)
}

struct FailureRegexes {
    quota: Regex,
    harness_cfg: Regex,
    perm: Regex,
    gate_flag: Regex,
    gate_blocked: Regex,
    refused_detail: Regex,
}

fn failure_regexes() -> &'static FailureRegexes {
    static RE: OnceLock<FailureRegexes> = OnceLock::new();
    RE.get_or_init(|| FailureRegexes {
        quota: Regex::new(
            r#"(?i)(?:RESOURCE_EXHAUSTED|rate[ _-]?limit(?:ed| exceeded)?|quota[ _-]?exceeded|insufficient_quota|too many requests|overloaded_error|\b(?:http(?:/[0-9.]+)?\s*|status(?:[ _]?code)?[:=\s]+|code["']?\s*[:=]\s*|error\s+)429\b|\b429\s+too\s+many\s+requests\b)"#,
        )
        .unwrap(),
        harness_cfg: Regex::new(
            r#"(?i)(?:invalid model selection|unknown model|invalid model|model[_ ]not[_ ]found|not a valid model|model ['"]?[^\n'"]+['"]? (?:not found|does not exist|is not supported)|unsupported[^\n]*(?:--effort|effort)|--effort[^\n]*(?:unsupported|not supported|invalid)|invalid value [^\n]* for '--(?:model|effort|mode)'|unrecognized (?:option|flag|argument)[^\n]*(?:--model|--effort|--mode)|is not a mode the \S+ harness knows|no model for \w+)"#,
        )
        .unwrap(),
        perm: Regex::new(
            r"(?i)(?:auto-denied|last command the agent tried:|jks policy:|allow it in [^\n]*settings/|\bsettings/[^\s]*\.json\b|permission denied)",
        )
        .unwrap(),
        gate_flag: Regex::new(
            r"(?i)(?:command not found|unknown (?:flag|option|argument|command)|unrecognized (?:flag|option|arguments?|command)|invalid (?:flag|option)|no such option|flag provided but not defined|error: unexpected argument|could not find an option named|\.jks/checks\.json is missing)",
        )
        .unwrap(),
        gate_blocked: Regex::new(
            r"(?i)(?:\bchecks\.json\b[^\n]*(?:flag|option|invalid|broken|misconfig|mismatch|not found|missing|unknown|fail)|\bneed\s+(?:\.jks/)?checks\.json\b)",
        )
        .unwrap(),
        refused_detail: Regex::new(r"(?s)^\S+ round \d+: (.*)$").unwrap(),
    })
}

pub fn bound_diagnostic(
    text: &str,
    max_lines: usize,
    max_chars: usize,
    from_head: bool,
) -> Option<String> {
    if text.is_empty() {
        return None;
    }
    let lines: Vec<&str> = text
        .lines()
        .map(|ln| ln.trim_end())
        .filter(|ln| !ln.trim().is_empty())
        .collect();
    if lines.is_empty() {
        return None;
    }
    let chosen: &[&str] = if from_head {
        &lines[..lines.len().min(max_lines)]
    } else {
        let start = lines.len().saturating_sub(max_lines);
        &lines[start..]
    };
    let mut out = redact(&chosen.join("\n"));
    let char_count = out.chars().count();
    if char_count > max_chars {
        let keep = max_chars.saturating_sub(1);
        if from_head {
            let prefix: String = out.chars().take(keep).collect();
            out = format!("{prefix}…");
        } else {
            let suffix: String = out.chars().skip(char_count - keep).collect();
            out = format!("…{suffix}");
        }
    }
    Some(out)
}

fn read_lossy(path: &str) -> String {
    match fs::read(path) {
        Ok(bytes) => String::from_utf8_lossy(&bytes).into_owned(),
        Err(_) => String::new(),
    }
}

pub fn extract_diagnostic(artifact_path: Option<&str>) -> Option<String> {
    let path = artifact_path.filter(|s| !s.is_empty())?;
    let base = Path::new(path)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("");
    let mut text = read_lossy(path);
    if text.trim().is_empty() && path.ends_with(".raw.err") {
        let stem = &path[..path.len() - ".raw.err".len()];
        for suffix in &[".raw.native", ".raw.json"] {
            let alt = format!("{stem}{suffix}");
            let candidate = read_lossy(&alt);
            if !candidate.trim().is_empty() {
                text = candidate;
                break;
            }
        }
    }
    if path.ends_with(".raw.err") && text.to_lowercase().contains("auto-denied") {
        let cmds_path = format!("{}.raw.cmds", &path[..path.len() - ".raw.err".len()]);
        let cmds_raw = read_lossy(&cmds_path);
        let cmd_lines: Vec<&str> = cmds_raw
            .lines()
            .map(|l| l.trim())
            .filter(|l| !l.is_empty())
            .collect();
        if !cmd_lines.is_empty() && !text.contains("last command the agent tried:") {
            let start = cmd_lines.len().saturating_sub(5);
            text = format!(
                "{}\n[cmds tail]\n{}",
                text.trim_end(),
                cmd_lines[start..].join("\n")
            );
        }
    }
    if text.trim().is_empty() {
        return None;
    }
    if base.starts_with("impl-notes") {
        return bound_diagnostic(&text, DIAG_MAX_LINES, DIAG_MAX_CHARS, true);
    }
    if base == "checks.feedback.md" || base == "feedback.md" {
        let lines: Vec<&str> = text
            .lines()
            .map(|l| l.trim_end())
            .filter(|l| !l.trim().is_empty())
            .collect();
        if lines.len() > DIAG_MAX_LINES && lines[0].starts_with("# ") {
            let mut merged = Vec::with_capacity(DIAG_MAX_LINES);
            merged.extend_from_slice(&lines[..2]);
            let tail_start = lines.len() - (DIAG_MAX_LINES - 2);
            merged.extend_from_slice(&lines[tail_start..]);
            return bound_diagnostic(&merged.join("\n"), DIAG_MAX_LINES, DIAG_MAX_CHARS, true);
        }
    }
    bound_diagnostic(&text, DIAG_MAX_LINES, DIAG_MAX_CHARS, false)
}

pub fn classify_failure(
    question: Option<&str>,
    diagnostic: Option<&str>,
    context: Option<&str>,
) -> Option<&'static str> {
    let rx = failure_regexes();
    let q = question.unwrap_or("");
    let d = diagnostic.unwrap_or("");
    let combined = format!("{q}\n{d}");
    let is_checks =
        context == Some("checks") || d.contains("# Checks failed") || q.contains("checks-json");
    if is_checks {
        return Some(if rx.gate_flag.is_match(&combined) {
            "gate_misconfig"
        } else {
            "check_failed"
        });
    }
    if context == Some("cost_cap") || q.starts_with("cost cap reached:") {
        return Some("cost_cap");
    }
    if context == Some("interrupted")
        || q.contains("lease ran out")
        || q.contains("was interrupted")
    {
        return Some("interrupted");
    }
    if context == Some("blocked") || q.starts_with("worker: BLOCKED:") {
        if rx.gate_blocked.is_match(&combined) {
            return Some("gate_misconfig");
        }
        if rx.perm.is_match(&combined) {
            return Some("permission_denied");
        }
        return Some("worker_blocked");
    }
    let ql = q.to_lowercase();
    if ql.starts_with("reviewer could not check")
        || ql.starts_with("the reviewer moved")
        || ql.starts_with("the reviewer changed")
        || ql.starts_with("the reviewer created")
        || d.contains("# Review feedback")
    {
        return Some("review_failed");
    }
    if rx.quota.is_match(&combined) {
        return Some("quota_rate_limit");
    }
    if rx.harness_cfg.is_match(&combined) {
        return Some("harness_config");
    }
    if rx.perm.is_match(&combined) {
        return Some("permission_denied");
    }
    if rx.gate_flag.is_match(d) {
        return Some("gate_misconfig");
    }
    if context == Some("review") || ql.starts_with("review run failed") {
        return Some("review_failed");
    }
    if context == Some("harness_config") {
        return Some("harness_config");
    }
    if context == Some("worker") {
        return Some("harness_error");
    }
    None
}

pub fn refused_text(item: &serde_json::Map<String, Value>) -> String {
    let tool = match item.get("tool_name") {
        Some(Value::String(s)) if !s.is_empty() => s.clone(),
        Some(v) if !v.is_null() => v.to_string(),
        _ => "unknown tool".to_string(),
    };
    let arg = item
        .get("tool_input")
        .and_then(|v| v.as_object())
        .and_then(|inp| {
            REFUSED_ARGS.iter().find_map(|k| {
                inp.get(*k)
                    .and_then(|v| v.as_str())
                    .filter(|s| !s.trim().is_empty())
            })
        })
        .unwrap_or("");
    let raw = if tool == "Bash" && !arg.is_empty() {
        arg.to_string()
    } else if arg.is_empty() {
        tool
    } else {
        format!("{tool} {arg}")
    };
    let normalized = raw.split_whitespace().collect::<Vec<_>>().join(" ");
    let redacted = redact(&normalized);
    if redacted.chars().count() <= REFUSED_MAX {
        redacted
    } else {
        let prefix: String = redacted.chars().take(REFUSED_MAX - 1).collect();
        format!("{prefix}…")
    }
}

pub fn refused_groups(rows: &[(String, Option<String>, Option<String>)]) -> Vec<(String, usize, usize)> {
    let rx = &failure_regexes().refused_detail;
    let mut groups: HashMap<String, (usize, HashSet<(String, Option<String>)>)> = HashMap::new();
    for (project, task, detail) in rows {
        let d = detail.as_deref().unwrap_or("");
        let rest = rx
            .captures(d)
            .and_then(|c| c.get(1))
            .map(|m| m.as_str())
            .unwrap_or(d);
        let words: Vec<&str> = rest.split_whitespace().take(2).collect();
        let key = if words.is_empty() {
            "?".to_string()
        } else {
            words.join(" ")
        };
        let entry = groups.entry(key).or_insert_with(|| (0, HashSet::new()));
        entry.0 += 1;
        entry.1.insert((project.clone(), task.clone()));
    }
    let mut out: Vec<(String, usize, usize)> = groups
        .into_iter()
        .map(|(k, (n, set))| (k, n, set.len()))
        .collect();
    out.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| b.2.cmp(&a.2)).then_with(|| a.0.cmp(&b.0)));
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_redact_patterns() {
        let gh = "ghp_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8";
        let out = redact(&format!("GITHUB_TOKEN={gh} gh api /user"));
        assert_eq!(out, "GITHUB_TOKEN=[redacted] gh api /user");

        let out2 = redact("Authorization: Bearer Zx9Qw8Er7Ty6Ui5Op4As3Df2Gh1Jk0");
        assert!(!out2.contains("Zx9Qw8Er7"));
        assert!(out2.contains("[redacted]"));

        let out3 = redact("git clone https://bob:hunter2secret@example.invalid/r.git");
        assert_eq!(out3, "git clone https://bob:[redacted]@example.invalid/r.git");

        let out4 = redact("mysql --password=hunter2secret -e 'select 1'");
        assert_eq!(out4, "mysql --password=[redacted] -e 'select 1'");

        let hi = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789";
        assert_eq!(redact(&format!("token is {hi} done")), "token is [redacted] done");
    }

    #[test]
    fn test_classify_failure() {
        assert_eq!(
            classify_failure(
                Some("worker run failed"),
                Some("APIError: HTTP 429 RESOURCE_EXHAUSTED"),
                Some("worker")
            ),
            Some("quota_rate_limit")
        );
        assert_eq!(
            classify_failure(
                Some("worker: BLOCKED: checks.json lint command uses invalid flag --fix"),
                None,
                Some("blocked")
            ),
            Some("gate_misconfig")
        );
        assert_eq!(
            classify_failure(
                Some("checks failed"),
                Some("# Checks failed\nAssertionError: HTTP 429 expected 200"),
                Some("checks")
            ),
            Some("check_failed")
        );
    }
}
