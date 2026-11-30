import json
import os
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JKS, ROOT, Base, sh


def wait_until(pred, timeout=15.0, step=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        val = pred()
        if val:
            return val
        time.sleep(step)
    return pred()


class ResidentDaemon(Base):
    def start_daemon(self, p, *extra):
        r = subprocess.run(JKS + ["daemon", "start", *extra], cwd=p.repo, env=p.env,
                           capture_output=True, text=True, timeout=15)
        self.addCleanup(lambda: subprocess.run(
            JKS + ["daemon", "stop"], cwd=p.repo, env=p.env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10))
        if r.returncode != 0:
            log = ""
            lp = os.path.join(p.home, "jksd.log")
            if os.path.exists(lp):
                with open(lp) as f:
                    log = f.read()
            self.fail(f"daemon start failed ({r.returncode}): {r.stderr} | log: {log} | socklen={len(os.path.join(p.home, 'jksd.sock'))}")
        return r.stdout

    def test_daemon_lifecycle_ipc_routing_and_zero_daemon_fallback(self):
        p = self.project()

        stopped = subprocess.run(JKS + ["daemon", "status", "--json"], cwd=p.repo, env=p.env,
                                 capture_output=True, text=True)
        self.assertEqual(stopped.returncode, 1)
        self.assertFalse(json.loads(stopped.stdout)["running"])

        started = self.start_daemon(p, "--no-dispatch")
        self.assertIn("jksd started", started)

        st1 = json.loads(p.jks("daemon", "status", "--json"))
        self.assertTrue(st1["running"])
        self.assertFalse(st1["dispatch_enabled"])
        self.assertEqual(st1["requests_served"], 0)

        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--title", "via ipc", "--repo-dir", p.repo)
        board = json.loads(p.jks("board", "--json"))
        snap = json.loads(p.jks("ui", "snapshot", "1", "--repo", p.repo))
        detail = json.loads(p.jks("ui", "detail", "proj/T-1"))

        st2 = json.loads(p.jks("daemon", "status", "--json"))
        self.assertGreaterEqual(st2["requests_served"], 4)
        self.assertEqual(board["counts"]["status"]["draft"], 1)
        self.assertEqual(snap["sections"]["backlog"]["rows"][0]["title"], "via ipc")
        self.assertEqual(detail["title"], "via ipc")

        # JKS_NO_DAEMON=1 bypasses the socket without incrementing requests_served.
        bypass_env = dict(p.env, JKS_NO_DAEMON="1")
        sh(JKS + ["board", "--json"], p.repo, bypass_env)
        st3 = json.loads(p.jks("daemon", "status", "--json"))
        self.assertEqual(st3["requests_served"], st2["requests_served"])

        # Stopping the daemon removes the socket and seamlessly falls back to direct SQLite.
        stop_out = p.jks("daemon", "stop")
        self.assertIn("jksd stopped", stop_out)
        self.assertFalse(os.path.exists(os.path.join(p.home, "jksd.sock")))
        show = json.loads(p.jks("show", "T-1", "--json"))
        self.assertEqual(show["task"]["title"], "via ipc")

    def test_daemon_serializes_high_concurrency_writers_without_sqlite_busy(self):
        p = self.project()
        self.start_daemon(p, "--no-dispatch")

        errors = []

        def worker(i):
            r = subprocess.run(
                JKS + ["state", "event", "--project", "proj", "--task", f"T-{i}",
                       "--type", "bench", "--detail", f"concurrent write {i}"],
                cwd=p.repo, env=p.env, capture_output=True, text=True, timeout=30,
            )
            if r.returncode != 0:
                errors.append((i, r.returncode, r.stderr))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        ev = p.rows("SELECT detail FROM events WHERE type='bench'")
        self.assertEqual(len(ev), 20)
        st = json.loads(p.jks("daemon", "status", "--json"))
        self.assertGreaterEqual(st["requests_served"], 20)

    def test_daemon_pushes_watch_events_live_over_unix_socket(self):
        p = self.project()
        self.start_daemon(p, "--no-dispatch")
        p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "created", "--detail", "seed")

        # Even with a long fallback interval (5s), daemon Condvar wakes watch immediately.
        proc = subprocess.Popen(
            JKS + ["watch", "--json", "--interval", "5", "--count", "2", "--timeout", "10"],
            cwd=p.repo, env=p.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            time.sleep(0.15)
            t0 = time.monotonic()
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "triage-attempted",
                  "--detail", "instant 1")
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "triage-resolved",
                  "--detail", "instant 2")
            out, err = proc.communicate(timeout=5)
            elapsed = time.monotonic() - t0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        self.assertEqual(proc.returncode, 0, err)
        self.assertLess(elapsed, 2.5, f"expected instant push, took {elapsed:.2f}s")
        streamed = [json.loads(ln) for ln in out.splitlines()]
        self.assertEqual([e["type"] for e in streamed], ["triage-attempted", "triage-resolved"])

    def test_daemon_auto_dispatches_queued_ticket_without_manual_tick(self):
        p = self.project()
        p.task("T-1")
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        self.start_daemon(p, "--dispatch-interval", "0.2")

        p.jks("queue", "T-1")

        approved = wait_until(lambda: p.status("T-1") == "review", timeout=20.0, step=0.1)
        self.assertTrue(approved, p.jks("show", "T-1"))
        calls = p.calls()
        self.assertEqual([c["role"] for c in calls], ["worker", "reviewer"])

    def test_daemon_reaps_expired_lease_automatically(self):
        p = self.project()
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        p.jks("state", "task", "set", "proj/T-1", "--force", "--status", "running")
        p.jks("state", "run", "start", "--project", "proj", "--task", "T-1",
              "--role", "worker", "--kind", "pipeline", "--lease-sec=-10")
        self.start_daemon(p, "--dispatch-interval", "0.1", "--no-dispatch")

        reaped = wait_until(lambda: p.status("T-1") == "needs_you", timeout=10.0, step=0.05)
        self.assertTrue(reaped, p.jks("show", "T-1"))
        show = json.loads(p.jks("show", "T-1", "--json"))
        self.assertEqual(show["escalation"]["kind"], "interrupted")

    def test_daemon_resolves_client_relative_paths_for_refusals_and_ui_repo(self):
        p = self.project()
        # Start daemon from a DIFFERENT directory than p.repo.
        r = subprocess.run(JKS + ["daemon", "start", "--no-dispatch"], cwd=p.tmp, env=p.env,
                           capture_output=True, text=True, timeout=15)
        self.addCleanup(lambda: subprocess.run(
            JKS + ["daemon", "stop"], cwd=p.tmp, env=p.env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10))
        self.assertEqual(r.returncode, 0, r.stderr)

        raw_rel = os.path.join(".jks", "tasks", "T-1", "worker.r1.raw.json")
        os.makedirs(os.path.join(p.repo, ".jks", "tasks", "T-1"), exist_ok=True)
        with open(os.path.join(p.repo, raw_rel), "w") as f:
            json.dump({"denials": [{"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/x"}}]}, f)

        ref_out = sh(JKS + ["state", "refusals", "--project", "proj", "--task", "T-1",
                            "--role", "worker", "--round", "1", "--raw", raw_rel], p.repo, p.env)
        self.assertIn("had 1 refused tool call", ref_out)
        self.assertEqual(p.events("refused"), ["worker round 1: rm -rf /tmp/x"])

        snap = json.loads(sh(JKS + ["ui", "snapshot", "1", "--repo", "."], p.repo, p.env))
        self.assertEqual([x["name"] for x in snap["projects"] if x["home"]], ["proj"])

    def test_daemon_watch_resumes_locally_when_daemon_stops_mid_stream(self):
        p = self.project()
        self.start_daemon(p, "--no-dispatch")
        p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "created", "--detail", "seed")

        proc = subprocess.Popen(
            JKS + ["watch", "--json", "--interval", "0.05", "--count", "2", "--timeout", "10"],
            cwd=p.repo, env=p.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            time.sleep(0.15)
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "step", "--detail", "before stop")
            time.sleep(0.15)
            p.jks("daemon", "stop")
            # Emit second event after daemon stopped; watch must NOT silently exit 0 early.
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "step", "--detail", "after stop")
            out, err = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        self.assertEqual(proc.returncode, 0, err)
        streamed = [json.loads(ln) for ln in out.splitlines()]
        self.assertEqual([e["detail"] for e in streamed], ["before stop", "after stop"])

    def test_guards_block_jks_core_for_non_orchestrator_and_snapshot_rejects_root(self):
        p = self.project()
        guards = (
            os.path.join(ROOT, "plugins", "jks-guard", "hooks", "pretool-guard.sh"),
            os.path.join(ROOT, "project-template", ".agents", "plugins", "jks", "hooks", "pretool-guard.sh"),
        )
        for guard in guards:
            for cmd in ("jks-core state board", "/usr/local/bin/jks-core daemon stop", "git status; jks-core state board"):
                payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}, "cwd": p.repo})
                env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
                env["JKS_ROLE"] = "worker"
                r = subprocess.run(["bash", guard], input=payload, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue('"decision": "deny"' in r.stdout or '"decision":"deny"' in r.stdout, (guard, cmd, r.stdout))

        fid = p.jks("feature", "new", "root guard").strip()
        r_root = subprocess.run(JKS + ["feature", "snapshot", fid, "/"], cwd=p.repo, env=p.env,
                                capture_output=True, text=True)
        self.assertEqual(r_root.returncode, 2)
        self.assertIn("filesystem root", r_root.stderr)


if __name__ == "__main__":
    unittest.main()
