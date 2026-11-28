import argparse
import json
import os
import random
import sqlite3
import tempfile
import time

SCHEMA = """
CREATE TABLE runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project TEXT NOT NULL, task TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL,
  round INTEGER NOT NULL DEFAULT 1, state TEXT NOT NULL DEFAULT 'active',
  pane TEXT, worktree TEXT, harness TEXT, model TEXT,
  started_at INTEGER NOT NULL, lease_until INTEGER NOT NULL, ended_at INTEGER,
  result TEXT, cost_usd REAL, stage TEXT, stage_at INTEGER
);
CREATE TABLE events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
  project TEXT NOT NULL, task TEXT, type TEXT NOT NULL, detail TEXT, evidence TEXT
);
CREATE TABLE escalations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
  project TEXT NOT NULL, task TEXT, question TEXT NOT NULL, answer TEXT, answered_at INTEGER
);
"""

M = 60
H = 3600
D = 86400

RUNS = [
    ("shop-api", "T-14", 2, "active", "w1:p3", "claude", "claude-opus-5-5", 38 * M, None, None, None, "review", 4 * M, 3),
    ("mobile-app", "M-7", 1, "active", "w1:p4", "codex", "gpt-5.4", 12 * M, None, None, None, "worker", 9 * M, 4),
    ("shop-api", "T-12", 3, "done", "", "claude", "claude-opus-5-5", 3 * H + 10 * M, 2 * H + 14 * M, "needs_human", 3.4120, None, None, 3),
    ("docs-site", "D-3", 2, "done", "", "claude", "claude-sonnet-5", 70 * M, 26 * M, "needs_human", 1.1875, None, None, 3),
    ("mobile-app", "M-5", 1, "interrupted", "", "codex", "gpt-5.4", 6 * H, 5 * H + 20 * M, None, 0.4410, None, None, 3),
    ("shop-api", "T-9", 1, "done", "", "claude", "claude-opus-5-5", 4 * H, 3 * H + 22 * M, "approved", 0.8240, None, None, 3),
    ("shop-api", "T-11", 2, "done", "", "claude", "claude-opus-5-5", 7 * H, 5 * H + 48 * M, "approved", 2.1530, None, None, 3),
    ("docs-site", "D-2", 1, "done", "", "claude", "claude-sonnet-5", 9 * H, 8 * H + 40 * M, "approved", 0.3110, None, None, 3),
    ("mobile-app", "M-6", 1, "done", "", "codex", "gpt-5.4", 11 * H, 10 * H + 15 * M, "approved", 0.6725, None, None, 3),
    ("docs-site", "D-1", 2, "done", "", "claude", "claude-sonnet-5", 20 * H, 19 * H + 5 * M, "approved", 0.9480, None, None, 3),
    ("shop-api", "T-8", 1, "done", "", "claude", "claude-opus-5-5", 2 * D + 3 * H, 2 * D + 2 * H, "approved", 1.0200, None, None, 3),
    ("mobile-app", "M-4", 3, "done", "", "codex", "gpt-5.4", 3 * D + 5 * H, 3 * D + 2 * H, "needs_human", 2.8800, None, None, 3),
]

EVENTS = [
    (3 * D + 5 * H, "mobile-app", "M-4", "started", "worker pipeline round 1"),
    (3 * D + 2 * H, "mobile-app", "M-4", "escalated", "round limit reached"),
    (2 * D + 3 * H, "shop-api", "T-8", "started", "worker pipeline round 1"),
    (2 * D + 2 * H, "shop-api", "T-8", "done", "approved in round 1"),
    (20 * H, "docs-site", "D-1", "started", "worker pipeline round 1"),
    (19 * H + 40 * M, "docs-site", "D-1", "changes-requested", "reviewer: missing redirect for /guide/old"),
    (19 * H + 5 * M, "docs-site", "D-1", "done", "approved in round 2"),
    (11 * H, "mobile-app", "M-6", "started", "worker pipeline round 1"),
    (10 * H + 15 * M, "mobile-app", "M-6", "done", "approved in round 1"),
    (10 * H + 14 * M, "mobile-app", "M-6", "kb-proposal", "Prefer FlutterSecureStorage over shared_preferences for tokens"),
    (9 * H, "docs-site", "D-2", "started", "worker pipeline round 1"),
    (8 * H + 40 * M, "docs-site", "D-2", "done", "approved in round 1"),
    (7 * H, "shop-api", "T-11", "started", "worker pipeline round 1"),
    (6 * H + 20 * M, "shop-api", "T-11", "checks-failed", "pytest: 2 failed (test_refund_partial, test_refund_currency)"),
    (5 * H + 48 * M, "shop-api", "T-11", "done", "approved in round 2"),
    (6 * H, "mobile-app", "M-5", "started", "worker pipeline round 1"),
    (5 * H + 20 * M, "mobile-app", "M-5", "interrupted", "lease expired; pane w1:p5 closed"),
    (4 * H, "shop-api", "T-9", "started", "worker pipeline round 1"),
    (3 * H + 22 * M, "shop-api", "T-9", "done", "approved in round 1"),
    (3 * H + 10 * M, "shop-api", "T-12", "started", "worker pipeline round 1"),
    (2 * H + 50 * M, "shop-api", "T-12", "changes-requested", "reviewer: migration is not reversible"),
    (2 * H + 30 * M, "shop-api", "T-12", "checks-failed", "alembic downgrade failed on fixture db"),
    (2 * H + 14 * M, "shop-api", "T-12", "escalated", "needs a decision on legacy column"),
    (70 * M, "docs-site", "D-3", "started", "worker pipeline round 1"),
    (45 * M, "docs-site", "D-3", "changes-requested", "reviewer: 14 headings mix languages"),
    (38 * M, "shop-api", "T-14", "started", "worker pipeline round 1"),
    (26 * M, "docs-site", "D-3", "escalated", "glossary language policy"),
    (25 * M, "shop-api", "T-14", "checks-failed", "ruff: 3 errors in payments/webhook.py"),
    (21 * M, "shop-api", "T-14", "decision", "round 2 with effort high"),
    (12 * M, "mobile-app", "M-7", "started", "worker pipeline round 1"),
    (4 * M, "shop-api", "T-14", "decision", "checks passed; handing to reviewer"),
]

ESCALATIONS = [
    (2 * D, "shop-api", "T-7", "Can the webhook retry window grow from 1h to 6h?", "Yes, 6h is fine.", 2 * D - 30 * M),
    (2 * H + 14 * M, "shop-api", "T-12",
     "The orders.legacy_status column is still read by the nightly finance export (reports/export_v1.sql). "
     "Should the migration drop it now and update the export in the same task, keep it as a deprecated mirror "
     "for one release, or split the export change into a separate task owned by the data team?", None, None),
    (26 * M, "docs-site", "D-3",
     "術語表要保留「繁體中文」用語，還是統一改成英文？The reviewer flagged 14 mixed-language headings.", None, None),
]


PROJECTS = ["shop-api", "mobile-app", "docs-site", "billing-svc", "infra-tf", "search-api", "admin-web",
            "data-pipeline", "auth-svc", "notify-svc", "ml-ranker", "design-system", "team-trial", "cli-tools",
            "edge-proxy", "analytics-ui", "payments-gw", "kb-indexer", "status-page", "sdk-python"]

QUESTIONS = [
    "Can the webhook retry window grow from 1h to 6h?",
    "The orders.legacy_status column is still read by the nightly finance export. Drop it now, keep a deprecated "
    "mirror for one release, or split the export change into a separate task owned by the data team?",
    "術語表要保留「繁體中文」用語，還是統一改成英文？The reviewer flagged mixed-language headings.",
    "Round limit reached: reviewer still rejects the cache invalidation approach. Accept the TTL-based version?",
    "Is it acceptable to bump the minimum iOS version from 15 to 16 to use the new keychain API?",
    "這個 API 的錯誤訊息要不要在地化？目前前端直接顯示後端回傳的英文字串，審查者認為應該改成錯誤代碼。",
    "Two migrations touch the same table; should the worker squash them before merge?",
    "The flaky test test_refund_currency fails 1 in 20 runs. Quarantine it or block on a fix?",
    "Should feature flag checkout_v2 default to on for internal users only, or for 5% of all traffic?",
    "Reviewer asks for a load test before merging the connection pool change; there is no staging capacity this "
    "week. Merge behind a flag and load test next week, or wait?",
    "部署腳本需要 production 的唯讀憑證才能跑 smoke test，可以申請嗎？還是改成只在 staging 驗證？",
    "Dependency upgrade pulls in a licence change (MPL-2.0). OK to proceed?",
    "Which locale should be the fallback when Accept-Language is missing: en-US or zh-TW?",
    "Checks pass but coverage dropped from 84% to 79%. Accept, or ask for more tests?",
]

MID = [
    ("checks-failed", ["pytest: 2 failed (test_refund_partial, test_refund_currency)", "ruff: 3 errors in payments/webhook.py",
                       "tsc: 4 type errors in src/routes", "go vet: unreachable code in handler.go",
                       "flutter analyze: 2 warnings treated as errors"]),
    ("changes-requested", ["reviewer: migration is not reversible", "reviewer: missing redirect for /guide/old",
                           "reviewer: error path is untested", "reviewer: naming does not match the style guide",
                           "reviewer: 標題中英混用，請統一"]),
    ("decision", ["round 2 with effort high", "checks passed; handing to reviewer", "retry with smaller diff",
                  "switching reviewer model"]),
    ("stage", ["prepare → worker", "worker → checks", "checks → review"]),
    ("kb-proposal", ["Prefer FlutterSecureStorage over shared_preferences for tokens",
                     "Run alembic downgrade in checks for every migration", "Pin ruff version in pre-commit"]),
]


def small(home, db, now):
    for p, t, rnd, state, pane, harness, model, start, end, result, cost, stage, stage_ago, max_r in RUNS:
        wt = os.path.join(home, "worktrees", p, t)
        os.makedirs(os.path.join(wt, ".team", "tasks", t), exist_ok=True)
        with open(os.path.join(wt, ".team", "tasks", t, "task.json"), "w") as f:
            json.dump({"id": t, "limits": {"max_rounds": max_r}}, f)
        db.execute(
            "INSERT INTO runs(project, task, role, kind, round, state, pane, worktree, harness, model, started_at,"
            " lease_until, ended_at, result, cost_usd, stage, stage_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (p, t, "worker", "pipeline", rnd, state, pane, wt, harness, model, now - start, now - start + 4 * H,
             now - end if end is not None else None, result, cost, stage,
             now - stage_ago if stage_ago is not None else None))
    for at, p, t, kind, detail in sorted(EVENTS, key=lambda e: -e[0]):
        db.execute("INSERT INTO events(at, project, task, type, detail, evidence) VALUES (?,?,?,?,?,?)",
                   (now - at, p, t, kind, detail, None))
    for at, p, t, q, a, ans_at in ESCALATIONS:
        db.execute("INSERT INTO escalations(at, project, task, question, answer, answered_at) VALUES (?,?,?,?,?,?)",
                   (now - at, p, t, q, a, now - ans_at if ans_at is not None else None))


def large(home, db, now, n_tasks, n_projects, n_events, seed):
    rng = random.Random(seed)
    names = (PROJECTS + [f"svc-{i:02d}" for i in range(len(PROJECTS), n_projects)])[:max(1, n_projects)]
    weights = [1 / (i + 1) ** 1.2 for i in range(len(names))]
    counters = {p: 0 for p in names}
    agents = [("claude", "claude-opus-5-5"), ("claude", "claude-sonnet-5"), ("codex", "gpt-5.4")]
    runs, events = [], []
    n_run = min(3, n_tasks)
    for i in range(n_tasks):
        p = names[0] if i < n_run and i != 1 else rng.choices(names, weights)[0]
        counters[p] += 1
        t = f"{p.split('-')[0][:2].upper()}-{counters[p]}"
        harness, model = rng.choice(agents)
        if i < n_run:
            start = [38 * M, 75 * M, 14 * M][i]
            stage, stage_ago = [("review", 4 * M), ("worker", 47 * M), ("checks", 9 * M)][i]
            runs.append([p, t, 1 + (i == 0), "active", f"w1:p{3 + i}", harness, model, now - start, None, None,
                         None, stage, now - stage_ago])
            events.append((now - start, p, t, "started", "worker pipeline round 1"))
            for k in range(rng.randint(1, 4)):
                kind, details = rng.choice(MID[:4])
                events.append((now - rng.randint(stage_ago, start), p, t, kind, rng.choice(details)))
            continue
        start_ago = int(min(40 * D, rng.expovariate(1 / (8 * D)))) + 20 * M
        dur = rng.randint(10 * M, 3 * H)
        end = now - max(5 * M, start_ago - dur)
        start = now - start_ago
        roll = rng.random()
        if roll < 0.08:
            state, result, rnd = "done", "needs_human", rng.choice([2, 3, 3])
        elif roll < 0.11:
            state, result, rnd = "interrupted", "lease expired", rng.choice([1, 1, 2])
        else:
            state, result, rnd = "done", "approved", rng.choices([1, 2, 3], [70, 22, 8])[0]
        cost = round(rng.uniform(0.2, 1.6) * rnd, 4)
        runs.append([p, t, rnd, state, "", harness, model, start, end, result, cost, None, None])
        events.append((start, p, t, "started", "worker pipeline round 1"))
        for r in range(rnd):
            for k in range(rng.randint(1, 3)):
                kind, details = rng.choice(MID)
                events.append((rng.randint(start, end), p, t, kind, rng.choice(details)))
        if result == "approved":
            events.append((end, p, t, "done", f"approved in round {rnd}"))
        elif result == "needs_human":
            events.append((end, p, t, "escalated", "round limit reached"))
        else:
            events.append((end, p, t, "interrupted", "lease expired; pane closed"))
    nh = sorted([r for r in runs if r[9] == "needs_human"], key=lambda r: -r[8])
    act = [r for r in runs if r[3] == "active"]
    escalations = []
    for k, r in enumerate(nh[:13]):
        escalations.append((r[8] - rng.randint(1 * M, 20 * M), r[0], r[1], QUESTIONS[k % len(QUESTIONS)], None, None))
    if act:
        escalations.append((now - 4 * M, act[0][0], act[0][1], QUESTIONS[-1], None, None))
    for r in nh[13:]:
        at = r[8] - rng.randint(1 * M, 30 * M)
        escalations.append((at, r[0], r[1], rng.choice(QUESTIONS), "Go with the reviewer's suggestion.",
                            at + rng.randint(5 * M, 5 * H)))
    hot = [(r[0], r[1], r[7], r[8] or now) for r in runs]
    hw = [weights[names.index(h[0])] for h in hot]
    while len(events) < n_events:
        p, t, s, e = rng.choices(hot, hw)[0]
        kind, details = rng.choice(MID)
        events.append((rng.randint(s, max(s, e)), p, t, kind, rng.choice(details)))
    if len(events) > n_events:
        events = rng.sample(events, n_events)
    events.sort(key=lambda e: e[0])
    for r in runs:
        wt = os.path.join(home, "worktrees", r[0], r[1])
        if r[3] == "active":
            os.makedirs(os.path.join(wt, ".team", "tasks", r[1]), exist_ok=True)
            with open(os.path.join(wt, ".team", "tasks", r[1], "task.json"), "w") as f:
                json.dump({"id": r[1], "limits": {"max_rounds": 3}}, f)
        r.insert(5, wt)
    db.executemany(
        "INSERT INTO runs(project, task, round, state, pane, worktree, harness, model, started_at, ended_at, result,"
        " cost_usd, stage, stage_at, role, kind, lease_until) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'worker','pipeline',?)",
        [r + [r[8] + 4 * H] for r in runs])
    db.executemany("INSERT INTO events(at, project, task, type, detail, evidence) VALUES (?,?,?,?,?,NULL)", events)
    db.executemany("INSERT INTO escalations(at, project, task, question, answer, answered_at) VALUES (?,?,?,?,?,?)",
                   sorted(escalations))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("home", nargs="?")
    ap.add_argument("--tasks", type=int)
    ap.add_argument("--projects", type=int, default=12)
    ap.add_argument("--events", type=int)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    home = a.home or tempfile.mkdtemp(prefix="agent-team-demo-")
    os.makedirs(home, exist_ok=True)
    path = os.path.join(home, "state.db")
    if os.path.exists(path):
        os.remove(path)
    now = int(time.time())
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    if a.tasks is None and a.events is None:
        small(home, db, now)
    else:
        n_tasks = max(1, a.tasks or 300)
        large(home, db, now, n_tasks, max(1, a.projects), max(0, a.events if a.events is not None else n_tasks * 16), a.seed)
    db.commit()
    db.close()
    print(home)


if __name__ == "__main__":
    main()
