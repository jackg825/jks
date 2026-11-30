import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JKS, Base
from test_panel_projects import MAIN_JS, NODE, STUBS


def wait_until(pred, timeout=15.0, step=0.1):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            val = pred()
        except (sqlite3.OperationalError, OSError, IndexError):
            val = False
        if val:
            return val
        time.sleep(step)
    return pred()


class DurablePauseResume(Base):
    def test_pause_live_running_ticket_stops_process_frees_capacity_and_resumes_session(self):
        p = self.project()
        p.task(limits={"max_rounds": 3})
        p.plan(
            worker={
                "1": {"session_id": "sess-r1", "dirty": ["src/untracked.tmp"]},
                "2": {"session_id": "sess-r2", "sleep": 30},
            }
        )

        proc = subprocess.Popen(
            JKS + ["start", "T-1"], cwd=p.repo, env=p.env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        try:
            ready = wait_until(lambda: any(
                r["state"] == "active" and r["round"] == 2 and r["pid"]
                for r in p.rows("SELECT state, round, pid FROM runs")
            ) and p.rows("SELECT conv_id, conv_harness FROM tasks")[0]["conv_id"] == "sess-r1")
            self.assertTrue(ready, p.rows("SELECT * FROM runs"))

            pause_out = p.jks("pause", "T-1", "lunch break")
            out, _ = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        self.assertIn("proj/T-1: paused", pause_out)
        self.assertEqual(proc.returncode, 7, out)
        self.assertIn("PAUSED proj/T-1", out)
        show = json.loads(p.jks("show", "T-1", "--json"))
        self.assertEqual(show["task"]["status"], "paused")
        self.assertEqual(show["task"]["conv_id"], "sess-r1")
        self.assertEqual(show["task"]["conv_harness"], "claude")
        self.assertIsNone(show["escalation"])
        self.assertEqual(p.rows("SELECT COUNT(*) AS n FROM runs WHERE state='active'")[0]["n"], 0)
        snap = json.loads(p.jks("ui", "snapshot", "1", "--repo", p.repo))
        backlog_rows = {r["ref"]: r["status"] for r in snap["sections"]["backlog"]["rows"]}
        self.assertEqual(backlog_rows.get("proj/T-1"), "paused")

        os.remove(os.path.join(p.wt(), "src", "untracked.tmp"))
        p.plan(worker={"default": {"session_id": "sess-resumed"}})
        res_out = p.jks("resume", "T-1", "continue cleanly")
        self.assertIn("with saved session", res_out)
        tick_out = p.jks("tick")

        self.assertIn("APPROVED jks/T-1", tick_out)
        worker_calls = [c for c in p.calls() if c["role"] == "worker"]
        self.assertEqual(worker_calls[-1]["resume"], "sess-r1")
        self.assertIn("human-note.md", worker_calls[-1]["prompt"])
        show_after = json.loads(p.jks("show", "T-1", "--json"))
        self.assertEqual(show_after["task"]["status"], "review")
        self.assertIsNone(show_after["task"]["conv_id"])
        event_types = [e["type"] for e in p.rows("SELECT type FROM events")]
        self.assertIn("paused", event_types)
        self.assertIn("resumed", event_types)
        self.assertIn("resumed-session", event_types)

    def test_pause_queued_ticket_skips_tick_until_resumed(self):
        p = self.project()
        p.task()
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        p.jks("queue", "T-1")

        out = p.jks("pause", "T-1")

        self.assertIn("proj/T-1: paused", out)
        self.assertIn("nothing queued", p.jks("tick"))
        self.assertEqual(json.loads(p.jks("show", "T-1", "--json"))["task"]["status"], "paused")

        p.jks("resume", "T-1")
        tick_out = p.jks("tick")

        self.assertIn("APPROVED jks/T-1", tick_out)
        self.assertEqual(json.loads(p.jks("show", "T-1", "--json"))["task"]["status"], "review")

    def test_resume_fresh_clears_saved_session_while_picking_up_branch_work(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"session_id": "sess-stale", "notes": "BLOCKED: need choice\n"}})

        rc, _ = p.start()
        self.assertEqual(rc, 4)
        self.assertEqual(json.loads(p.jks("show", "T-1", "--json"))["task"]["conv_id"], "sess-stale")

        res_out = p.jks("resume", "T-1", "try new approach", "--fresh")
        self.assertIn("fresh session", res_out)
        self.assertIsNone(json.loads(p.jks("show", "T-1", "--json"))["task"]["conv_id"])

        p.plan(worker={"default": {"session_id": "sess-new"}})
        tick_out = p.jks("tick")

        self.assertIn("APPROVED jks/T-1", tick_out)
        worker_calls = [c for c in p.calls() if c["role"] == "worker"]
        self.assertIsNone(worker_calls[-1]["resume"])
        self.assertIn("Prior work exists on this branch", worker_calls[-1]["prompt"])

    def test_answer_resumes_saved_session_and_retry_fresh_clears_it(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"session_id": "sess-blocked", "notes": "BLOCKED: pick option\n"}})

        rc, _ = p.start()
        self.assertEqual(rc, 4)
        esc_id = json.loads(p.jks("show", "T-1", "--json"))["escalation"]["id"]

        p.jks("answer", str(esc_id), "--text", "use option A")
        p.plan(worker={"default": {"session_id": "sess-blocked"}})
        tick_out = p.jks("tick")

        self.assertIn("APPROVED jks/T-1", tick_out)
        worker_calls = [c for c in p.calls() if c["role"] == "worker"]
        self.assertEqual(worker_calls[-1]["resume"], "sess-blocked")

        # Also verify retry --fresh drops any saved checkpoint explicitly.
        p.jks("state", "run", "checkpoint", str(p.rows("SELECT MAX(id) AS id FROM runs")[0]["id"]),
              "--conversation", "sess-drop", "--harness", "claude", "--round", "1")
        p.jks("retry", "T-1", "restart clean", "--fresh")
        self.assertIsNone(json.loads(p.jks("show", "T-1", "--json"))["task"]["conv_id"])

    def test_harness_switch_between_runs_does_not_reuse_foreign_session_id(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"session_id": "sess-claude-only", "notes": "BLOCKED: pause here\n"}})

        rc, _ = p.start()
        self.assertEqual(rc, 4)
        p.jks("resume", "T-1", "switch to agy")
        p.env["JKS_HARNESS"] = "agy"

        tick_out = p.jks("tick")

        self.assertIn("APPROVED jks/T-1", tick_out)
        agy_worker = [c for c in p.calls() if c.get("harness") == "agy" and c["role"] == "worker"]
        self.assertEqual(len(agy_worker), 1)
        self.assertIsNone(agy_worker[0]["conversation"])
        events = [e["type"] for e in json.loads(p.jks("show", "T-1", "--json"))["events"]]
        self.assertIn("fresh-session", events)

    def test_start_and_run_start_reject_paused_ticket_without_overwriting_status(self):
        p = self.project()
        p.task()
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        p.jks("queue", "T-1")
        p.jks("pause", "T-1")

        rc, out = p.start()
        self.assertEqual(rc, 2, out)
        self.assertIn("paused", out)
        self.assertEqual(p.status(), "paused")

        r = subprocess.run(
            JKS + ["state", "run", "start", "--project", "proj", "--task", "T-1",
                   "--role", "worker", "--kind", "pipeline", "--worktree", p.repo],
            cwd=p.repo, env=p.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertEqual(p.status(), "paused")
        self.assertEqual(p.rows("SELECT COUNT(*) AS n FROM runs WHERE state='active'")[0]["n"], 0)

    def test_pause_interrupts_long_running_checks_promptly(self):
        p = self.project(checks=[{"name": "slow", "run": "sleep 30"}])
        p.task()
        p.plan(worker={"default": {"session_id": "sess-before-checks"}})

        proc = subprocess.Popen(
            JKS + ["start", "T-1"], cwd=p.repo, env=p.env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        try:
            in_checks = wait_until(lambda: any(
                r["state"] == "active" and r["stage"] == "checks" and r["pid"]
                for r in p.rows("SELECT state, stage, pid FROM runs")
            ))
            self.assertTrue(in_checks, p.rows("SELECT * FROM runs"))

            t0 = time.time()
            p.jks("pause", "T-1", "pause during checks")
            out, _ = proc.communicate(timeout=10)
            elapsed = time.time() - t0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        self.assertEqual(proc.returncode, 7, out)
        self.assertIn("PAUSED proj/T-1", out)
        self.assertLess(elapsed, 8.0)
        show = json.loads(p.jks("show", "T-1", "--json"))
        self.assertEqual(show["task"]["status"], "paused")
        self.assertEqual(show["task"]["conv_id"], "sess-before-checks")

    def test_worker_failure_on_resumed_session_clears_conv_id(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"session_id": "sess-bad", "notes": "BLOCKED: wait\n"}})

        rc, _ = p.start()
        self.assertEqual(rc, 4)
        self.assertEqual(json.loads(p.jks("show", "T-1", "--json"))["task"]["conv_id"], "sess-bad")

        p.jks("resume", "T-1", "try again")
        p.plan(worker={"default": {"crash": True}})
        tick_fail = p.jks("tick")
        self.assertIn("tick: proj/T-1 exited 4", tick_fail)

        show = json.loads(p.jks("show", "T-1", "--json"))
        self.assertEqual(show["task"]["status"], "needs_you")
        self.assertIsNone(show["task"]["conv_id"])
        self.assertIn("cleared saved session", show["escalation"]["question"])

        p.jks("retry", "T-1", "continue cleanly")
        p.plan(worker={"default": {"session_id": "sess-good"}})
        tick_out = p.jks("tick")
        self.assertIn("APPROVED jks/T-1", tick_out)
        worker_calls = [c for c in p.calls() if c["role"] == "worker"]
        self.assertIsNone(worker_calls[-1]["resume"])

    def test_cancel_clears_saved_session_checkpoint(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"session_id": "sess-cancel", "notes": "BLOCKED: hold\n"}})

        rc, _ = p.start()
        self.assertEqual(rc, 4)
        self.assertEqual(json.loads(p.jks("show", "T-1", "--json"))["task"]["conv_id"], "sess-cancel")

        p.jks("cancel", "T-1")
        task = json.loads(p.jks("show", "T-1", "--json"))["task"]
        self.assertEqual(task["status"], "cancelled")
        self.assertIsNone(task["conv_id"])
        self.assertIsNone(task["conv_harness"])
        self.assertIsNone(task["conv_round"])

    def test_pause_persists_cost_and_resume_enforces_max_cost_without_double_counting(self):
        p = self.project()
        p.task(limits={"max_rounds": 3, "max_cost_usd": 0.9})
        p.plan(
            worker={
                "1": {"session_id": "sess-r1", "cost": 0.5, "dirty": ["src/untracked.tmp"]},
                "2": {"session_id": "sess-r2", "sleep": 30},
            }
        )

        proc = subprocess.Popen(
            JKS + ["start", "T-1"], cwd=p.repo, env=p.env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        try:
            ready = wait_until(lambda: any(
                r["state"] == "active" and r["round"] == 2 and r["pid"]
                for r in p.rows("SELECT state, round, pid FROM runs")
            ))
            self.assertTrue(ready, p.rows("SELECT * FROM runs"))
            p.jks("pause", "T-1", "cost check")
            out, _ = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        self.assertEqual(proc.returncode, 7, out)
        paused_run = p.rows("SELECT state, cost_usd, tokens_in, tokens_out FROM runs")[0]
        self.assertEqual(paused_run["state"], "paused")
        self.assertAlmostEqual(paused_run["cost_usd"], 0.5)
        self.assertEqual((paused_run["tokens_in"], paused_run["tokens_out"]), (100, 50))

        os.remove(os.path.join(p.wt(), "src", "untracked.tmp"))
        p.plan(worker={"default": {"session_id": "sess-r1", "cost": 0.5}})
        p.jks("resume", "T-1")
        tick_out = p.jks("tick")

        self.assertIn("tick: proj/T-1 exited 4", tick_out)
        show = json.loads(p.jks("show", "T-1", "--json"))
        self.assertEqual(show["task"]["status"], "needs_you")
        self.assertIn("cost cap reached: $1.00 of $0.9", show["escalation"]["question"])
        total_cost = sum(r["cost_usd"] or 0.0 for r in p.rows("SELECT cost_usd FROM runs"))
        self.assertAlmostEqual(total_cost, 1.0)

        # Retry starts a fresh run budget rather than inheriting prior_cost from a finished run.
        p.plan(worker={"default": {"cost": 0.2}}, reviewer={"default": {"cost": 0.2}})
        p.jks("retry", "T-1")
        retry_out = p.jks("tick")
        self.assertIn("APPROVED jks/T-1", retry_out)

    def test_failed_worker_turn_still_records_cost_and_tokens(self):
        p = self.project()
        p.task(limits={"max_rounds": 1})
        p.plan(worker={"default": {"is_error": True, "cost": 0.42}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        run = p.rows("SELECT state, result, cost_usd, tokens_in, tokens_out FROM runs")[0]
        self.assertEqual((run["state"], run["result"]), ("done", "needs_human"))
        self.assertAlmostEqual(run["cost_usd"], 0.42)
        self.assertEqual((run["tokens_in"], run["tokens_out"]), (100, 50))

    def test_run_finish_requires_active_and_live_interrupted_run_blocks_restart(self):
        p = self.project()
        p.task(limits={"max_rounds": 2})
        p.plan(worker={"1": {"sleep": 4}})
        env = dict(p.env, JKS_TASK_LEASE="1")

        proc = subprocess.Popen(
            JKS + ["start", "T-1"], cwd=p.repo, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        try:
            started = wait_until(lambda: any(
                r["state"] == "active" and r["stage"] == "worker" and r["pid"]
                for r in p.rows("SELECT state, stage, pid FROM runs")
            ))
            self.assertTrue(started, p.rows("SELECT * FROM runs"))
            rid = p.rows("SELECT id FROM runs")[0]["id"]
            # Force lease expiry while the worker process is still alive.
            db = sqlite3.connect(os.path.join(p.home, "state.db"))
            db.execute("UPDATE runs SET lease_until=1 WHERE id=?", (rid,))
            db.commit()
            db.close()
            p.jks("state", "reconcile")

            # Direct run finish on the interrupted run must be refused.
            fin = subprocess.run(
                JKS + ["state", "run", "finish", str(rid), "--result", "approved"],
                cwd=p.repo, env=p.env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(fin.returncode, 2, fin.stdout + fin.stderr)

            # Starting a second run while the interrupted run-task PID is still alive must be refused.
            dup = subprocess.run(
                JKS + ["state", "run", "start", "--project", "proj", "--task", "T-1",
                       "--role", "worker", "--kind", "pipeline", "--worktree", p.repo],
                cwd=p.repo, env=p.env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(dup.returncode, 5, dup.stdout + dup.stderr)
            self.assertIn("CLAIMED", dup.stderr)

            out, _ = proc.communicate(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        self.assertEqual(proc.returncode, 1, out)
        self.assertIn("STOPPED proj/T-1", out)
        run = p.rows("SELECT state, result FROM runs WHERE id=?", (rid,))[0]
        self.assertEqual((run["state"], run["result"]), ("interrupted", "lease expired"))
        self.assertEqual(p.status(), "needs_you")

    def test_run_start_and_adopt_reject_cancelled_and_done_tickets(self):
        p = self.project()
        p.task()
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        p.jks("cancel", "T-1")

        r1 = subprocess.run(
            JKS + ["state", "run", "start", "--project", "proj", "--task", "T-1",
                   "--role", "worker", "--kind", "pipeline", "--worktree", p.repo],
            cwd=p.repo, env=p.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r1.returncode, 2, r1.stdout + r1.stderr)
        self.assertEqual(p.status(), "cancelled")

        p.jks("task", "set", "T-1", "--force", "--status", "done")
        r2 = subprocess.run(
            JKS + ["state", "run", "start", "--project", "proj", "--task", "T-1",
                   "--role", "worker", "--kind", "pipeline", "--worktree", p.repo],
            cwd=p.repo, env=p.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r2.returncode, 2, r2.stdout + r2.stderr)
        self.assertEqual(p.status(), "done")
        self.assertEqual(p.rows("SELECT COUNT(*) AS n FROM runs WHERE state='active'")[0]["n"], 0)

        # Claimed run adopted after the ticket is cancelled or closed must fail and release the active slot.
        for final_status in ("cancelled", "done"):
            p.jks("task", "set", "T-1", "--force", "--status", "queued")
            rid = p.jks("state", "run", "start", "--project", "proj", "--task", "T-1",
                        "--role", "worker", "--kind", "pipeline", "--worktree", p.repo, "--claim-task").strip()
            p.jks("task", "set", "T-1", "--force", "--status", final_status)

            ra = subprocess.run(
                JKS + ["state", "run", "adopt", rid, "--project", "proj", "--task", "T-1",
                       "--pid", "12345", "--worktree", p.repo],
                cwd=p.repo, env=p.env, capture_output=True, text=True, timeout=15,
            )

            self.assertEqual(ra.returncode, 2, ra.stdout + ra.stderr)
            self.assertEqual(p.status(), final_status)
            self.assertEqual(p.rows("SELECT COUNT(*) AS n FROM runs WHERE state='active'")[0]["n"], 0)
            row = p.rows("SELECT state, result FROM runs WHERE id=?", (int(rid),))[0]
            self.assertEqual((row["state"], row["result"]), ("interrupted", f"task {final_status}"))

    def test_unpause_preserves_review_resume_at_unless_fresh(self):
        p = self.project()
        p.task()
        rc, out = p.start()
        self.assertEqual(rc, 0, out)
        p.jks("review", "T-1")

        p.jks("resume", "T-1")
        self.assertEqual(p.rows("SELECT resume_at FROM tasks WHERE task='T-1'")[0]["resume_at"], "review")

        p.jks("pause", "T-1")
        p.jks("resume", "T-1")
        self.assertEqual(p.rows("SELECT resume_at FROM tasks WHERE task='T-1'")[0]["resume_at"], "review")

        p.jks("resume", "T-1", "--fresh")
        self.assertIsNone(p.rows("SELECT resume_at FROM tasks WHERE task='T-1'")[0]["resume_at"])


@unittest.skipUnless(NODE, "node is needed to load the panel module")
class PanelPauseResume(Base):
    def test_panel_renders_pause_on_running_and_resume_on_paused(self):
        p = self.project()
        d = os.path.join(p.tmp, "panel-pr")
        for name, src in STUBS.items():
            os.makedirs(os.path.join(d, "node_modules", name))
            with open(os.path.join(d, "node_modules", name, "package.json"), "w") as f:
                json.dump({"name": name, "type": "module", "main": "index.js"}, f)
            with open(os.path.join(d, "node_modules", name, "index.js"), "w") as f:
                f.write(src)
        with open(os.path.join(d, "package.json"), "w") as f:
            json.dump({"type": "module"}, f)
        shutil.copy(MAIN_JS, os.path.join(d, "main.js"))
        driver = r"""
import JksCentre from "./main.js";
import { calls, state } from "herdr";
async function check(status, sectionKey, expectedBtnId) {
  calls.length = 0;
  const row = { ref: "proj/T-1", project: "proj", task: "T-1", title: "X", status, priority: 2, stage: status, age: 5 };
  const snap = { ready: true, counts: { needs: 0, running: status === "running" ? 1 : 0, today: 0, cost: 0 }, sections: { [sectionKey]: { total: 1, rows: [row] } }, projects: [] };
  const detail = { ...row, worktree: "/tmp/wt", harness: "agy", model: "m", cost: 0, events: [] };
  state.props = { jks: "jks", repo: "/tmp", env: {}, open: "proj/T-1", tab: sectionKey === "backlog" ? "backlog" : "overview" };
  state.reply = (args) => ({ code: 0, stdout: JSON.stringify(args.includes("detail") ? detail : snap) });
  const pending = [];
  const cx = { notify() {}, stop_propagation() {}, spawn: (f) => pending.push(f(cx)) };
  const settle = async () => { while (pending.length) await pending.shift(); };
  const walk = (n, out = []) => { const el = n && n.__el; if (!el) return out; out.push(el); el.kids.forEach((k) => walk(k, out)); return out; };
  const view = new JksCentre();
  view.init({}, cx);
  view.refresh(cx);
  await settle();
  const btn = walk(view.render()).find((el) => el.id === expectedBtnId);
  if (btn) { btn.click({}, cx); await settle(); }
  const actionCall = calls.find((c) => c.args.includes("pause") || c.args.includes("resume"));
  return { found: Boolean(btn), args: actionCall ? actionCall.args.slice(actionCall.args.indexOf("jks") + 1) : null };
}
console.log(JSON.stringify({
  running: await check("running", "running", "a-pause-proj/T-1"),
  paused: await check("paused", "backlog", "a-resume-proj/T-1"),
}));
"""
        with open(os.path.join(d, "driver.js"), "w") as f:
            f.write(driver)

        r = subprocess.run([NODE, "driver.js"], cwd=d, capture_output=True, text=True, timeout=30)

        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["running"], {"found": True, "args": ["pause", "proj/T-1"]})
        self.assertEqual(out["paused"], {"found": True, "args": ["resume", "proj/T-1"]})


if __name__ == "__main__":
    unittest.main()
