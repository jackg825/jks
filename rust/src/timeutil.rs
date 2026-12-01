use std::time::{SystemTime, UNIX_EPOCH};

pub fn now_epoch() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

extern "C" {
    fn tzset();
}

pub fn localtime(epoch: i64) -> libc::tm {
    let t = epoch as libc::time_t;
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe {
        tzset();
        libc::localtime_r(&t, &mut tm);
    }
    tm
}

pub fn fmt_ts(value: Option<i64>) -> String {
    match value {
        Some(v) if v != 0 => {
            let tm = localtime(v);
            format!(
                "{:02}-{:02} {:02}:{:02}",
                tm.tm_mon + 1,
                tm.tm_mday,
                tm.tm_hour,
                tm.tm_min
            )
        }
        _ => "-".to_string(),
    }
}

pub fn fmt_hhmmss(epoch: i64) -> String {
    let tm = localtime(epoch);
    format!("{:02}:{:02}:{:02}", tm.tm_hour, tm.tm_min, tm.tm_sec)
}

pub fn fmt_stamp(epoch: i64) -> String {
    let tm = localtime(epoch);
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}",
        tm.tm_year + 1900,
        tm.tm_mon + 1,
        tm.tm_mday,
        tm.tm_hour,
        tm.tm_min
    )
}

pub fn fmt_ago(value: Option<i64>, now: i64) -> String {
    match value {
        Some(v) if v != 0 => {
            let s = (now - v).max(0);
            if s < 3600 {
                format!("{}m{:02}s", s / 60, s % 60)
            } else {
                format!("{}h{:02}m", s / 3600, (s % 3600) / 60)
            }
        }
        _ => "-".to_string(),
    }
}

pub fn local_midnight(epoch: i64) -> i64 {
    let mut tm = localtime(epoch);
    tm.tm_hour = 0;
    tm.tm_min = 0;
    tm.tm_sec = 0;
    tm.tm_isdst = -1;
    unsafe { libc::mktime(&mut tm) as i64 }
}

/// Returns `(start_ts, dates)` for the 14 local calendar days ending on `now`'s local date.
pub fn local_date_window_14(now: i64) -> (i64, Vec<String>) {
    let today = localtime(now);

    let mut start_tm = today;
    start_tm.tm_mday -= 13;
    start_tm.tm_hour = 0;
    start_tm.tm_min = 0;
    start_tm.tm_sec = 0;
    start_tm.tm_isdst = -1;
    let start_ts = unsafe { libc::mktime(&mut start_tm) as i64 };

    let mut dates = Vec::with_capacity(14);
    for offset in -13..=0 {
        let mut tm = today;
        tm.tm_mday += offset;
        tm.tm_hour = 12;
        tm.tm_min = 0;
        tm.tm_sec = 0;
        tm.tm_isdst = -1;
        unsafe {
            libc::mktime(&mut tm);
        }
        dates.push(format!(
            "{:04}-{:02}-{:02}",
            tm.tm_year + 1900,
            tm.tm_mon + 1,
            tm.tm_mday
        ));
    }
    (start_ts, dates)
}
