import argparse
import json
import os
import random
import sqlite3
import time

SCHEMA = """
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project TEXT NOT NULL, task TEXT NOT NULL, title TEXT, status TEXT NOT NULL DEFAULT 'draft',
  priority INTEGER NOT NULL DEFAULT 2, repo_dir TEXT, note TEXT,
  created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, seen_at INTEGER,
  UNIQUE(project, task)
);
"""

BASE = """
CREATE TABLE runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project TEXT NOT NULL, task TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL,
  round INTEGER NOT NULL DEFAULT 1, state TEXT NOT NULL DEFAULT 'active',
  pane TEXT, worktree TEXT, harness TEXT, model TEXT,
  started_at INTEGER NOT NULL, lease_until INTEGER NOT NULL, ended_at INTEGER,
  result TEXT, cost_usd REAL, stage TEXT, stage_at INTEGER
);
CREATE INDEX runs_active ON runs(state, project, task);
CREATE TABLE events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
  project TEXT NOT NULL, task TEXT, type TEXT NOT NULL, detail TEXT, evidence TEXT
);
CREATE TABLE escalations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
  project TEXT NOT NULL, task TEXT, question TEXT NOT NULL, answer TEXT, answered_at INTEGER
);
"""

M, H, D = 60, 3600, 86400
PROJECTS = ["shop-api", "mobile-app", "docs-site", "billing", "search", "infra", "web-admin", "auth",
            "data-etl", "notify", "cli-tools", "analytics", "payments", "media", "chat"]
PREFIX = {"shop-api": "T", "mobile-app": "M", "docs-site": "D"}
HARNESS = [("claude", "claude-opus-5-5"), ("codex", "gpt-5.4"), ("claude", "claude-sonnet-5")]
TITLES = [
    "Add rate limiting to /checkout", "購物車結帳流程改用新的付款 API", "Fix flaky login test on CI",
    "Migrate settings screen to Riverpod", "文件站加入搜尋與版本切換", "Paginate order history endpoint",
    "Remove deprecated v1 webhooks", "推播通知權限提示改為延後顯示", "Cache product images on device",
    "Write upgrade guide for 3.0", "修正深色模式下按鈕對比不足", "Add OpenAPI examples for refunds",
    "Speed up cold start by deferring analytics init", "訂單匯出 CSV 支援時區", "Rename env vars to TEAM_* prefix",
    "Add retry with jitter to webhook sender", "多語系字串補齊繁體中文", "Fix memory leak in image picker",
    "Split monolithic routes.py into modules", "首頁載入時間優化到 1 秒內", "Audit logging for admin actions",
    "Replace moment.js with date-fns", "整理 README 安裝步驟", "Handle 429 from upstream gracefully",
]
EVENT_TYPES = [("started", "worker pipeline round {r}"), ("stage", "checks started"), ("checks-failed", "flutter test: 2 failed"),
               ("changes-requested", "reviewer: missing error handling for timeout"), ("stage", "review started"),
               ("kb-proposal", "worker proposed notes"), ("done", "approved in round {r}")]

LONG_Q = ("Reviewer and worker disagree on how to deprecate the v1 refund endpoint. The worker kept it alive behind a "
          "feature flag, the reviewer wants it removed now because nothing in the logs has called it for 30 days. "
          "Which way should this go? [1] Keep v1 behind the flag for one more release and add a sunset header "
          "[2] Remove v1 now and return 410 Gone with a link to the migration guide [3] Stop and let me look at the "
          "logs myself first")
CJK_Q = ("推播權限提示要改成延後顯示，但 iOS 與 Android 的行為不一致：iOS 只能問一次，Android 13 以上也需要執行期權限。"
         "要先只做 iOS，還是兩個平台一起做並共用同一套延後邏輯？請直接回覆你的決定。")


def worktree(root, project, task, max_rounds):
    wt = os.path.join(root, "worktrees", project, task)
    d = os.path.join(wt, ".team", "tasks", task)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "task.json"), "w") as f:
        json.dump({"id": task, "limits": {"max_rounds": max_rounds}}, f)
    return wt


class Builder:
    def __init__(self, db, root, now, with_tasks):
        self.db, self.root, self.now, self.with_tasks = db, root, now, with_tasks
        self.repos = {}

    def repo(self, project):
        if project not in self.repos:
            p = os.path.join(self.root, "repos", project)
            os.makedirs(p, exist_ok=True)
            self.repos[project] = p
        return self.repos[project]

    def task(self, project, task, title, status, priority, created_ago, updated_ago, seen=False, note=None):
        if not self.with_tasks:
            return
        upd = self.now - updated_ago
        self.db.execute("INSERT INTO tasks(project, task, title, status, priority, repo_dir, note, created_at, updated_at, seen_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (project, task, title, status, priority, self.repo(project), note, self.now - created_ago, upd,
                         upd + 5 if seen else None))

    def run(self, project, task, rnd, state, started_ago, ended_ago, result, cost, stage, stage_ago, max_rounds=3, harness=0):
        wt = worktree(self.root, project, task, max_rounds)
        h, m = HARNESS[harness % len(HARNESS)]
        start = self.now - started_ago
        self.db.execute("INSERT INTO runs(project, task, role, kind, round, state, pane, worktree, harness, model, started_at, "
                        "lease_until, ended_at, result, cost_usd, stage, stage_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (project, task, "worker", "pipeline", rnd, state, "w1:p3" if state == "active" else "", wt, h, m,
                         start, start + 4 * H, None if ended_ago is None else self.now - ended_ago, result, cost, stage,
                         None if stage_ago is None else self.now - stage_ago))

    def event(self, ago, project, task, kind, detail):
        self.db.execute("INSERT INTO events(at, project, task, type, detail, evidence) VALUES (?,?,?,?,?,?)",
                        (self.now - ago, project, task, kind, detail, f"branch team/{task}"))

    def esc(self, ago, project, task, question, answered=False):
        self.db.execute("INSERT INTO escalations(at, project, task, question, answer, answered_at) VALUES (?,?,?,?,?,?)",
                        (self.now - ago, project, task, question, "ok" if answered else None, self.now - ago + 60 if answered else None))


def default_data(b):
    S, MA, DS = "shop-api", "mobile-app", "docs-site"
    b.task(S, "T-21", "Deprecate v1 refund endpoint", "needs_you", 1, 3 * H, 52 * M)
    b.run(S, "T-21", 2, "done", 2 * H, 52 * M, "needs_human", 2.41, "needs_human", 52 * M)
    b.esc(52 * M, S, "T-21", LONG_Q)
    b.event(2 * H, S, "T-21", "started", "worker pipeline round 1")
    b.event(90 * M, S, "T-21", "changes-requested", "reviewer: v1 endpoint should be removed, not flagged")
    b.event(70 * M, S, "T-21", "started", "worker pipeline round 2")
    b.event(52 * M, S, "T-21", "escalated", "worker and reviewer disagree on v1 removal")
    b.task(MA, "M-9", "推播通知權限提示改為延後顯示", "needs_you", 2, 5 * H, 18 * M)
    b.run(MA, "M-9", 1, "done", 40 * M, 18 * M, "needs_human", 0.92, "needs_human", 18 * M, harness=1)
    b.esc(18 * M, MA, "M-9", CJK_Q)
    b.event(40 * M, MA, "M-9", "started", "worker pipeline round 1")
    b.event(18 * M, MA, "M-9", "escalated", "平台行為不一致，需要決策")

    b.task(S, "T-19", "Paginate order history endpoint", "review", 2, 6 * H, 35 * M)
    b.run(S, "T-19", 1, "done", 80 * M, 35 * M, "approved", 1.12, "approved", 35 * M)
    b.event(35 * M, S, "T-19", "done", "approved in round 1")
    b.task(DS, "D-5", "文件站加入搜尋與版本切換", "review", 2, 9 * H, 2 * H + 5 * M)
    b.run(DS, "D-5", 2, "done", 3 * H, 2 * H + 5 * M, "approved", 1.87, "approved", 2 * H + 5 * M, harness=2)
    b.event(2 * H + 5 * M, DS, "D-5", "done", "approved in round 2")

    b.task(S, "T-22", "Add retry with jitter to webhook sender", "running", 1, 2 * H, 50 * M, note="use exponential backoff, cap at 30s")
    b.run(S, "T-22", 2, "active", 70 * M, None, None, 1.35, "checks", 45 * M, 3)
    b.event(70 * M, S, "T-22", "started", "worker pipeline round 1")
    b.event(55 * M, S, "T-22", "checks-failed", "pytest: test_retry_backoff timed out")
    b.event(50 * M, S, "T-22", "started", "worker pipeline round 2")
    b.event(45 * M, S, "T-22", "stage", "checks started")
    b.task(MA, "M-10", "Cache product images on device", "running", 2, 90 * M, 12 * M)
    b.run(MA, "M-10", 1, "active", 25 * M, None, None, 0.48, "worker", 12 * M, 3, harness=1)
    b.event(25 * M, MA, "M-10", "started", "worker pipeline round 1")
    b.task(DS, "D-6", "Write upgrade guide for 3.0", "running", 2, 3 * H, 4 * M)
    b.run(DS, "D-6", 1, "active", 50 * M, None, None, 0.66, "review", 4 * M, 2, harness=2)
    b.event(50 * M, DS, "D-6", "started", "worker pipeline round 1")
    b.event(4 * M, DS, "D-6", "stage", "review started")

    backlog = [
        (S, "T-23", "Remove deprecated v1 webhooks", "queued", 1), (S, "T-24", "訂單匯出 CSV 支援時區", "queued", 2),
        (S, "T-25", "Audit logging for admin actions", "draft", 3), (MA, "M-11", "修正深色模式下按鈕對比不足", "queued", 2),
        (MA, "M-12", "Fix memory leak in image picker", "draft", 1), (MA, "M-13", "多語系字串補齊繁體中文", "draft", 3),
        (DS, "D-7", "整理 README 安裝步驟", "queued", 3), (DS, "D-8", "Add OpenAPI examples for refunds", "draft", 2),
        (DS, "D-9", "Replace moment.js with date-fns", "draft", 2),
    ]
    for i, (p, t, title, st, pr) in enumerate(backlog):
        b.task(p, t, title, st, pr, (i + 1) * 47 * M, (i + 1) * 31 * M)

    finished = [
        (S, "T-18", "Add rate limiting to /checkout", "done", 1, 1, "approved", 1 * H, False),
        (MA, "M-8", "Speed up cold start by deferring analytics init", "done", 2, 2, "approved", 3 * H, False),
        (DS, "D-4", "Fix broken links in API reference", "cancelled", 2, 1, None, 5 * H, False),
        (S, "T-17", "Handle 429 from upstream gracefully", "done", 1, 1, "approved", 7 * H, True),
        (MA, "M-7", "Migrate settings screen to Riverpod", "done", 2, 3, "needs_human", 10 * H, True),
        (S, "T-16", "Split monolithic routes.py into modules", "done", 3, 2, "approved", 20 * H, True),
        (DS, "D-3", "首頁載入時間優化到 1 秒內", "done", 2, 1, "approved", 26 * H, True),
        (MA, "M-6", "Fix flaky login test on CI", "done", 1, 1, "approved", 2 * D, True),
        (S, "T-15", "購物車結帳流程改用新的付款 API", "done", 1, 3, "approved", 2 * D + 4 * H, True),
        (MA, "M-5", "Rename env vars to TEAM_* prefix", "done", 3, 1, None, 3 * D, True),
        (DS, "D-2", "Add dark theme to docs", "done", 2, 1, "approved", 4 * D, True),
        (S, "T-14", "Remove unused feature flags", "cancelled", 3, 1, None, 5 * D, True),
        (S, "T-13", "Add idempotency keys to POST /orders", "done", 1, 2, "approved", 6 * D, True),
        (MA, "M-4", "Offline mode for cart", "done", 1, 3, "needs_human", 8 * D, True),
        (DS, "D-1", "Migrate docs to Astro", "done", 2, 2, "approved", 9 * D, True),
        (S, "T-12", "Paginate admin users list", "done", 2, 1, "approved", 12 * D, True),
        (MA, "M-3", "Biometric login", "done", 1, 2, "approved", 15 * D, True),
        (S, "T-11", "Upgrade to Postgres 17", "done", 2, 1, "approved", 20 * D, True),
        (MA, "M-2", "App icon refresh", "done", 3, 1, "approved", 31 * D, True),
        (S, "T-10", "Initial CI pipeline", "done", 2, 1, "approved", 40 * D, True),
    ]
    for i, (p, t, title, st, pr, rnd, result, ago, seen) in enumerate(finished):
        b.task(p, t, title, st, pr, ago + 3 * H, ago, seen)
        state = "interrupted" if result is None and st == "done" else "done"
        b.run(p, t, rnd, state, ago + 70 * M, ago, result, round(0.3 + (i % 7) * 0.41, 4), result or state, ago, 3, harness=i)
        b.event(ago + 70 * M, p, t, "started", "worker pipeline round 1")
        b.event(ago, p, t, "done" if result == "approved" else ("interrupted" if state == "interrupted" else "escalated"),
                f"approved in round {rnd}" if result == "approved" else "run ended without approval")
    b.event(30, S, "T-22", "stage", "checks still running")


def bulk_data(b, n_tasks, n_projects, n_events, rng):
    projects = (PROJECTS * (n_projects // len(PROJECTS) + 1))[:n_projects]
    projects = [p if i < len(PROJECTS) else f"{p}-{i}" for i, p in enumerate(projects)]
    weights = [("needs_you", 3), ("review", 4), ("running", 5), ("queued", 7), ("draft", 8), ("done", 66), ("cancelled", 7)]
    pool = [s for s, w in weights for _ in range(w)]
    keys = []
    for i in range(n_tasks):
        p = projects[i % len(projects)]
        t = f"{p[:2].upper()}-{i + 1}"
        st = rng.choice(pool)
        title = rng.choice(TITLES)
        age = rng.randint(5 * M, 45 * D)
        b.task(p, t, title, st, rng.choice([1, 2, 2, 3]), age + rng.randint(H, 3 * D), age, seen=st in ("done", "cancelled") and rng.random() < 0.8)
        keys.append((p, t))
        if st in ("draft", "queued"):
            continue
        rnd = rng.randint(1, 3)
        h = rng.randint(0, 2)
        if st == "running":
            stage = rng.choice(["prepare", "worker", "checks", "review"])
            age = rng.randint(M, 80 * M)
            b.run(p, t, rnd, "active", age + 20 * M, None, None, round(rng.uniform(0.1, 3), 4), stage, rng.randint(M, age), 3, h)
        elif st == "needs_you":
            b.run(p, t, rnd, "done", age + 40 * M, age, "needs_human", round(rng.uniform(0.3, 4), 4), "needs_human", age, 3, h)
            b.esc(age, p, t, rng.choice([LONG_Q, CJK_Q, "Tests need a staging database. Use the shared one or spin up a fresh container?"]))
        elif st == "review":
            b.run(p, t, rnd, "done", age + 40 * M, age, "approved", round(rng.uniform(0.3, 4), 4), "approved", age, 3, h)
        else:
            res = rng.choice(["approved"] * 8 + ["needs_human", None])
            b.run(p, t, rnd, "interrupted" if res is None else "done", age + 40 * M, age, res, round(rng.uniform(0.2, 4), 4), res or "worker", age, 3, h)
    for _ in range(n_events):
        p, t = rng.choice(keys)
        kind, detail = rng.choice(EVENT_TYPES)
        b.event(rng.randint(0, 45 * D), p, t, kind, detail.format(r=rng.randint(1, 3)))


def build(root, n_tasks=None, n_projects=3, n_events=None, with_tasks=True, seed=7):
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, "state.db")
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    db = sqlite3.connect(path)
    db.executescript(BASE + (SCHEMA if with_tasks else ""))
    b = Builder(db, root, int(time.time()), with_tasks)
    if n_tasks is None and n_events is None and n_projects == 3:
        default_data(b)
    else:
        bulk_data(b, n_tasks or 300, n_projects, n_events or 5000, random.Random(seed))
    db.commit()
    db.execute("PRAGMA journal_mode=WAL")
    db.close()
    return path


def main():
    ap = argparse.ArgumentParser(description="build a throwaway agent-team state.db for the overview")
    ap.add_argument("dir")
    ap.add_argument("--tasks", type=int)
    ap.add_argument("--projects", type=int, default=3)
    ap.add_argument("--events", type=int)
    ap.add_argument("--no-tasks", action="store_true")
    a = ap.parse_args()
    path = build(os.path.abspath(a.dir), a.tasks, a.projects, a.events, not a.no_tasks)
    print(path)
    print(f"TEAM_HOME={os.path.abspath(a.dir)} python3 {os.path.join(os.path.dirname(os.path.abspath(__file__)), 'overview.py')}")


if __name__ == "__main__":
    main()
