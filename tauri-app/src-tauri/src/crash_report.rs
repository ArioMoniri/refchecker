//! Desktop-shell side of RefChecker's local crash reports.
//!
//! Writes the same JSON format as the shared Python reporter
//! (`src/refchecker/utils/crash_report.py`) into the same directory, so Rust
//! panics and unexpected sidecar exits show up next to the backend's reports
//! in Settings -> Crash reports. Standard library only, never panics, and
//! never sends anything over the network.
//!
//! Directory (mirrors Python): `$REFCHECKER_CRASH_DIR`, else
//! `$REFCHECKER_CACHE_DIR/crash-reports`, else `~/.cache/refchecker/crash-reports`.
//! `REFCHECKER_NO_CRASH_REPORTS=1` disables recording.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub const MAX_REPORTS: usize = 50;
const MAX_MESSAGE_CHARS: usize = 2000;
const MAX_TRACEBACK_CHARS: usize = 20000;
const MAX_LOG_LINE_CHARS: usize = 500;

fn env_nonempty(name: &str) -> Option<String> {
    std::env::var(name).ok().map(|v| v.trim().to_string()).filter(|v| !v.is_empty())
}

/// The user's home directory, resolved like Python's `Path.home()`.
pub fn home_dir() -> Option<PathBuf> {
    let candidates: &[&str] = if cfg!(windows) { &["USERPROFILE", "HOME"] } else { &["HOME"] };
    for name in candidates {
        if let Some(v) = env_nonempty(name) {
            return Some(PathBuf::from(v));
        }
    }
    if cfg!(windows) {
        if let (Some(drive), Some(path)) = (env_nonempty("HOMEDRIVE"), env_nonempty("HOMEPATH")) {
            return Some(PathBuf::from(format!("{drive}{path}")));
        }
    }
    None
}

fn expand_user(value: &str) -> PathBuf {
    if value == "~" {
        if let Some(h) = home_dir() {
            return h;
        }
    }
    if let Some(rest) = value.strip_prefix("~/").or_else(|| value.strip_prefix("~\\")) {
        if let Some(h) = home_dir() {
            return h.join(rest);
        }
    }
    PathBuf::from(value)
}

/// Same resolution as `refchecker.utils.crash_report.get_crash_dir()`.
pub fn crash_dir() -> Option<PathBuf> {
    if let Some(dir) = env_nonempty("REFCHECKER_CRASH_DIR") {
        return Some(expand_user(&dir));
    }
    if let Some(cache) = env_nonempty("REFCHECKER_CACHE_DIR") {
        return Some(expand_user(&cache).join("crash-reports"));
    }
    home_dir().map(|h| h.join(".cache").join("refchecker").join("crash-reports"))
}

pub fn disabled() -> bool {
    matches!(
        std::env::var("REFCHECKER_NO_CRASH_REPORTS")
            .unwrap_or_default()
            .trim()
            .to_ascii_lowercase()
            .as_str(),
        "1" | "true" | "yes" | "on"
    )
}

// ---------------------------------------------------------------------------
// Redaction (a std-only subset of the Python rules: key/token shapes, secret
// name=value pairs, Bearer/Authorization values, emails, the home directory)
// ---------------------------------------------------------------------------

const SECRET_PREFIXES: &[&str] = &[
    "sk-ant-", "sk-", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "hf_", "AIza", "xoxb-", "xoxp-",
];
const SECRET_NAMES: &[&str] = &["key", "token", "secret", "password", "passwd", "pwd", "authorization"];

fn is_token_char(c: char) -> bool {
    !(c.is_whitespace() || c == '"' || c == '\'' || c == ',' || c == ';' || c == '(' || c == ')'
        || c == '[' || c == ']' || c == '{' || c == '}' || c == '<' || c == '>' || c == '&')
}

fn looks_like_email(tok: &str) -> bool {
    match tok.find('@') {
        Some(at) if at > 0 => {
            let domain = &tok[at + 1..];
            domain.contains('.') && !domain.starts_with('.') && !domain.ends_with('.')
        }
        _ => false,
    }
}

fn looks_like_jwt(tok: &str) -> bool {
    tok.starts_with("eyJ") && tok.split('.').filter(|p| p.len() >= 5).count() >= 3
}

fn redact_token(tok: &str, prev: &str) -> String {
    let prev_lower = prev.to_ascii_lowercase();
    if prev_lower == "bearer" || prev_lower == "basic" || prev_lower == "token"
        || prev_lower.trim_end_matches(':') == "authorization"
    {
        if tok.len() >= 6 {
            return "[REDACTED]".to_string();
        }
    }
    if looks_like_jwt(tok) {
        return "[REDACTED_JWT]".to_string();
    }
    for prefix in SECRET_PREFIXES {
        if tok.starts_with(prefix) && tok.len() >= prefix.len() + 6 {
            return format!("{prefix}[REDACTED]");
        }
    }
    // name=value / name:value where the name ends with a secret-ish word.
    if let Some(pos) = tok.find(|c| c == '=' || c == ':') {
        let (name, rest) = tok.split_at(pos);
        let value = &rest[1..];
        let lname = name.to_ascii_lowercase();
        if !value.is_empty() && !value.starts_with("//") && SECRET_NAMES.iter().any(|n| lname.ends_with(n)) {
            return format!("{name}{}[REDACTED]", &rest[..1]);
        }
    }
    if looks_like_email(tok) {
        return "[REDACTED_EMAIL]".to_string();
    }
    tok.to_string()
}

/// Scrub secrets, emails and the home directory (replaced by `~`) from `text`.
pub fn redact(text: &str) -> String {
    let mut s = text.to_string();
    if let Some(home) = home_dir() {
        let h = home.to_string_lossy().to_string();
        if h.len() > 1 {
            s = s.replace(&h, "~");
            if h.contains('\\') {
                s = s.replace(&h.replace('\\', "/"), "~");
            }
        }
    }
    let mut out = String::with_capacity(s.len());
    let mut token = String::new();
    let mut prev_word = String::new();
    let flush = |token: &mut String, prev_word: &mut String, out: &mut String| {
        if !token.is_empty() {
            let red = redact_token(token, prev_word);
            out.push_str(&red);
            *prev_word = std::mem::take(token);
        }
    };
    for c in s.chars() {
        if is_token_char(c) {
            token.push(c);
        } else {
            flush(&mut token, &mut prev_word, &mut out);
            out.push(c);
        }
    }
    flush(&mut token, &mut prev_word, &mut out);
    out
}

// ---------------------------------------------------------------------------
// JSON (hand-written so this module needs no crates and can be tested alone)
// ---------------------------------------------------------------------------

pub fn json_string(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn truncate(s: &str, max_chars: usize) -> String {
    s.chars().take(max_chars).collect()
}

fn tail_chars(s: &str, max_chars: usize) -> String {
    let n = s.chars().count();
    if n <= max_chars {
        return s.to_string();
    }
    let rest: String = s.chars().skip(n - max_chars).collect();
    format!("...\n{rest}")
}

/// (YYYY, MM, DD, hh, mm, ss) in UTC for a Unix timestamp.
fn civil_utc(secs: u64) -> (i64, u32, u32, u32, u32, u32) {
    let days = (secs / 86_400) as i64;
    let rem = secs % 86_400;
    // Howard Hinnant's days-to-civil algorithm.
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    let y = if m <= 2 { y + 1 } else { y };
    (y, m, d, (rem / 3600) as u32, ((rem % 3600) / 60) as u32, (rem % 60) as u32)
}

fn fingerprint(source: &str, exception_type: &str, message: &str) -> String {
    // FNV-1a: stable across runs and platforms (DefaultHasher is not).
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    let first_line = message.lines().next().unwrap_or("");
    let normalized: String = first_line.chars().map(|c| if c.is_ascii_digit() { '#' } else { c }).collect();
    for b in format!("{source}\n{exception_type}\n{normalized}").bytes() {
        hash ^= b as u64;
        hash = hash.wrapping_mul(0x0100_0000_01b3);
    }
    format!("{hash:016x}")
}

pub struct CrashInfo<'a> {
    pub source: &'a str,
    pub exception_type: &'a str,
    pub message: &'a str,
    pub traceback: &'a str,
    /// Flat string context (redacted on write).
    pub context: Vec<(String, String)>,
    pub log_tail: Vec<String>,
    pub desktop_version: Option<String>,
}

/// Build the report JSON text and its id for `now` (seconds since the epoch).
pub fn build_report(info: &CrashInfo, now: SystemTime) -> (String, String) {
    let dur = now.duration_since(UNIX_EPOCH).unwrap_or_default();
    let (y, mo, d, h, mi, s) = civil_utc(dur.as_secs());
    let iso = format!("{y:04}-{mo:02}-{d:02}T{h:02}:{mi:02}:{s:02}Z");
    let suffix = (dur.subsec_nanos() ^ std::process::id().rotate_left(16)) & 0xffff_ffff;
    let id = format!("{y:04}{mo:02}{d:02}T{h:02}{mi:02}{s:02}Z-{suffix:08x}");

    let message = truncate(&redact(info.message), MAX_MESSAGE_CHARS);
    let traceback = tail_chars(&redact(info.traceback), MAX_TRACEBACK_CHARS);
    let context = if info.context.is_empty() {
        "null".to_string()
    } else {
        let items: Vec<String> = info
            .context
            .iter()
            .map(|(k, v)| format!("{}: {}", json_string(&redact(k)), json_string(&truncate(&redact(v), 4000))))
            .collect();
        format!("{{{}}}", items.join(", "))
    };
    let tail: Vec<String> = info
        .log_tail
        .iter()
        .map(|l| json_string(&truncate(&redact(l), MAX_LOG_LINE_CHARS)))
        .collect();
    let os = format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH);
    let desktop_version = match &info.desktop_version {
        Some(v) => json_string(v),
        None => "null".to_string(),
    };
    let json = format!(
        "{{\n  \"schema_version\": 1,\n  \"id\": {},\n  \"timestamp\": {},\n  \"last_seen\": {},\n  \"count\": 1,\n  \"source\": {},\n  \"refchecker_version\": null,\n  \"desktop_version\": {},\n  \"python_version\": null,\n  \"os\": {},\n  \"exception_type\": {},\n  \"message\": {},\n  \"traceback\": {},\n  \"context\": {},\n  \"log_tail\": [{}],\n  \"fingerprint\": {}\n}}\n",
        json_string(&id),
        json_string(&iso),
        json_string(&iso),
        json_string(info.source),
        desktop_version,
        json_string(&os),
        json_string(&redact(info.exception_type)),
        json_string(&message),
        json_string(&traceback),
        context,
        tail.join(", "),
        json_string(&fingerprint(info.source, info.exception_type, &message)),
    );
    (id, json)
}

fn prune(dir: &Path) {
    let Ok(entries) = fs::read_dir(dir) else { return };
    let mut files: Vec<(SystemTime, PathBuf)> = entries
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .filter(|p| {
            p.file_name()
                .and_then(|n| n.to_str())
                .map(|n| n.starts_with("crash-") && n.ends_with(".json"))
                .unwrap_or(false)
        })
        .map(|p| (fs::metadata(&p).and_then(|m| m.modified()).unwrap_or(UNIX_EPOCH), p))
        .collect();
    files.sort_by(|a, b| b.0.cmp(&a.0));
    for (_, path) in files.into_iter().skip(MAX_REPORTS) {
        let _ = fs::remove_file(path);
    }
}

/// Write one report. Returns its path, or None when disabled or on any error.
/// Never panics.
pub fn record(info: &CrashInfo) -> Option<PathBuf> {
    if disabled() {
        return None;
    }
    let dir = crash_dir()?;
    fs::create_dir_all(&dir).ok()?;
    let (id, json) = build_report(info, SystemTime::now());
    let path = dir.join(format!("crash-{id}.json"));
    let tmp = dir.join(format!(".crash-{id}.json.tmp"));
    fs::write(&tmp, json.as_bytes()).ok()?;
    if fs::rename(&tmp, &path).is_err() {
        let _ = fs::remove_file(&tmp);
        return None;
    }
    prune(&dir);
    Some(path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redacts_secrets_emails() {
        let input = "key sk-ant-abcdefghijkl and ghp_ABCDEFGHIJKLMNOP hf_abcdefghijkl AIzaSyABCDEFGHIJ \
                     Bearer abcdef123456 api_key=zzz123 password:hunter2 user@example.com \
                     eyJhbGciOi.eyJzdWIiOi.abcdefghij max_tokens=100";
        let out = redact(input);
        for leaked in ["abcdefghijkl", "ABCDEFGHIJKLMNOP", "SyABCDEFGHIJ", "abcdef123456", "zzz123", "hunter2", "user@example.com", "eyJzdWIiOi"] {
            assert!(!out.contains(leaked), "leaked {leaked}: {out}");
        }
        assert!(out.contains("api_key=[REDACTED]"));
        assert!(out.contains("max_tokens=100"), "{out}");
    }

    #[test]
    fn redacts_home() {
        if let Some(home) = home_dir() {
            let p = format!("{}/x/y", home.to_string_lossy());
            assert_eq!(redact(&p), "~/x/y");
        }
    }

    #[test]
    fn civil_dates() {
        assert_eq!(civil_utc(0), (1970, 1, 1, 0, 0, 0));
        assert_eq!(civil_utc(1_796_515_200), (2026, 12, 6, 0, 0, 0));
        assert_eq!(civil_utc(951_782_400 + 3661), (2000, 2, 29, 1, 1, 1));
    }

    #[test]
    fn json_escaping() {
        assert_eq!(json_string("a\"b\\c\n\u{1}"), "\"a\\\"b\\\\c\\n\\u0001\"");
    }

    #[test]
    fn report_shape() {
        let info = CrashInfo {
            source: "sidecar",
            exception_type: "SidecarExited",
            message: "exit code 1",
            traceback: "",
            context: vec![("exit_code".into(), "1".into())],
            log_tail: vec!["line \"one\"".into()],
            desktop_version: Some("0.10.1".into()),
        };
        let (id, json) = build_report(&info, UNIX_EPOCH + std::time::Duration::from_secs(1_796_515_200));
        assert!(id.starts_with("20261206T000000Z-"));
        assert!(json.contains("\"source\": \"sidecar\""));
        assert!(json.contains("\"timestamp\": \"2026-12-06T00:00:00Z\""));
        assert!(json.contains("\"context\": {\"exit_code\": \"1\"}"));
        assert!(json.contains("\"log_tail\": [\"line \\\"one\\\"\"]"));
    }

    #[test]
    fn record_and_prune() {
        let dir = std::env::temp_dir().join(format!("rc-crash-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        std::env::set_var("REFCHECKER_CRASH_DIR", &dir);
        std::env::remove_var("REFCHECKER_NO_CRASH_REPORTS");
        for i in 0..(MAX_REPORTS + 3) {
            let msg = format!("m{i}");
            let info = CrashInfo {
                source: "desktop", exception_type: "RustPanic", message: &msg, traceback: "",
                context: vec![], log_tail: vec![], desktop_version: None,
            };
            assert!(record(&info).is_some());
            std::thread::sleep(std::time::Duration::from_millis(2));
        }
        let n = fs::read_dir(&dir).unwrap().count();
        assert_eq!(n, MAX_REPORTS);
        std::env::set_var("REFCHECKER_NO_CRASH_REPORTS", "1");
        let info = CrashInfo {
            source: "desktop", exception_type: "RustPanic", message: "x", traceback: "",
            context: vec![], log_tail: vec![], desktop_version: None,
        };
        assert!(record(&info).is_none());
        std::env::remove_var("REFCHECKER_NO_CRASH_REPORTS");
        let _ = fs::remove_dir_all(&dir);
    }
}
