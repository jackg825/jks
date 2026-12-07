import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JKS, PLUGIN, ROOT, Base, sh
from test_panel_projects import MAIN_JS, NODE as PANEL_NODE, STUBS

NODE = PANEL_NODE or ("/opt/homebrew/bin/node" if os.path.isfile("/opt/homebrew/bin/node") else None)


def make_exe(directory, name, body):
    path = os.path.join(directory, name)
    with open(path, "w") as f:
        f.write(body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class FailureClassification(Base):
    def test_worker_quota_rate_limit_classified_with_bounded_redacted_diagnostic(self):
        secret = "sk-AbCdEfGhIjKlMnOpQrStUvWxYz123456"
        lines = [f"trace line {i}" for i in range(30)] + [
            f"Authorization: Bearer {secret}",
            "APIError: HTTP 429 RESOURCE_EXHAUSTED: quota exceeded",
        ]
        p = self.project()
        p.task()
        p.plan(worker={"default": {"crash": True, "stderr": "\n".join(lines) + "\n"}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        show = json.loads(p.jks("show", "T-1", "--json"))
        esc = show["escalation"]
        self.assertEqual(esc["kind"], "quota_rate_limit")
        self.assertTrue(esc["artifact_path"].endswith("worker.r1.raw.err"))
        self.assertIn("RESOURCE_EXHAUSTED", esc["diagnostic"])
        self.assertLessEqual(len(esc["diagnostic"].splitlines()), 20)
        self.assertNotIn(secret, esc["diagnostic"])
        self.assertIn("[redacted]", esc["diagnostic"])
        herr = [e for e in show["events"] if e["type"] == "harness-error"]
        self.assertEqual(herr[0]["kind"], "quota_rate_limit")
        self.assertIn("[quota_rate_limit]", p.jks("board"))
        self.assertIn("[quota_rate_limit]", p.jks("show", "T-1"))

    def test_worker_harness_config_classified_from_stderr(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"crash": True, "stderr": "Error: invalid model selection 'gemini-99' with unsupported --effort extreme\n"}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        esc = json.loads(p.jks("show", "T-1", "--json"))["escalation"]
        self.assertEqual(esc["kind"], "harness_config")
        self.assertIn("invalid model selection", esc["diagnostic"])

    def test_agy_auto_denied_classified_as_permission_denied_with_cmds_tail(self):
        p = self.project()
        p.task()
        p.env["JKS_HARNESS"] = "agy"
        with open(os.path.join(p.stub, "agy.json"), "w") as f:
            json.dump({"default": {"crash": True, "stderr": "Tool call auto-denied by policy\n",
                                   "cmds": ["git status", "flutter build apk"]}}, f)

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        esc = json.loads(p.jks("show", "T-1", "--json"))["escalation"]
        self.assertEqual(esc["kind"], "permission_denied")
        self.assertIn("auto-denied", esc["diagnostic"])
        self.assertIn("flutter build apk", esc["diagnostic"])

    def test_gate_misconfig_from_broken_check_flag_vs_normal_check_failed(self):
        p_bad = self.project(checks=[{"name": "lint", "run": "echo 'error: unknown flag --bogus-lint' >&2; exit 2"}])
        p_bad.task(limits={"max_rounds": 1})

        rc_bad, out_bad = p_bad.start()

        self.assertEqual(rc_bad, 4, out_bad)
        show_bad = json.loads(p_bad.jks("show", "T-1", "--json"))
        self.assertEqual(show_bad["escalation"]["kind"], "gate_misconfig")
        self.assertIn("unknown flag --bogus-lint", show_bad["escalation"]["diagnostic"])
        chk_ev = [e for e in show_bad["events"] if e["type"] == "checks-failed"]
        self.assertEqual(chk_ev[0]["kind"], "gate_misconfig")

        p_norm = self.project(checks=[{"name": "unit", "run": "echo 'AssertionError: HTTP 429 expected 200' >&2; exit 1"}])
        p_norm.task(limits={"max_rounds": 1})

        rc_norm, out_norm = p_norm.start()

        self.assertEqual(rc_norm, 4, out_norm)
        show_norm = json.loads(p_norm.jks("show", "T-1", "--json"))
        self.assertEqual(show_norm["escalation"]["kind"], "check_failed")

    def test_worker_blocked_distinguishes_gate_misconfig_from_worker_blocked(self):
        p1 = self.project()
        p1.task()
        p1.plan(worker={"default": {"notes": "BLOCKED: checks.json lint command uses invalid flag --fix-all\nCommitted work on branch.\n"}})

        rc1, _ = p1.start()

        self.assertEqual(rc1, 4)
        esc1 = json.loads(p1.jks("show", "T-1", "--json"))["escalation"]
        self.assertEqual(esc1["kind"], "gate_misconfig")
        self.assertIn("Committed work on branch.", esc1["diagnostic"])

        p2 = self.project()
        p2.task()
        p2.plan(worker={"default": {"notes": "BLOCKED: should deleted users be soft-deleted or purged?\n"}})

        rc2, _ = p2.start()

        self.assertEqual(rc2, 4)
        esc2 = json.loads(p2.jks("show", "T-1", "--json"))["escalation"]
        self.assertEqual(esc2["kind"], "worker_blocked")
        self.assertIn("soft-deleted", esc2["diagnostic"])

    def test_reviewer_quota_error_vs_review_failed(self):
        p1 = self.project()
        p1.task()
        p1.plan(reviewer={"default": {"crash": True, "stderr": "429 Too Many Requests: RESOURCE_EXHAUSTED\n"}})

        rc1, _ = p1.start()

        self.assertEqual(rc1, 4)
        esc1 = json.loads(p1.jks("show", "T-1", "--json"))["escalation"]
        self.assertEqual(esc1["kind"], "quota_rate_limit")

        p2 = self.project()
        p2.task()
        p2.plan(reviewer={"default": {"status": {"A1": "blocked"}}})

        rc2, _ = p2.start()

        self.assertEqual(rc2, 4)
        esc2 = json.loads(p2.jks("show", "T-1", "--json"))["escalation"]
        self.assertEqual(esc2["kind"], "review_failed")


class OrchestratorWakeup(Base):
    def fake_hc(self, p):
        bin_dir = os.path.join(p.tmp, "hc-bin")
        os.makedirs(bin_dir, exist_ok=True)
        log = os.path.join(p.tmp, "hc.jsonl")
        make_exe(bin_dir, "hc", f"""#!/usr/bin/env python3
import json, sys
with open({log!r}, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
""")
        p.env["PATH"] = f"{bin_dir}:{p.env['PATH']}"
        return log

    def fake_herdr(self, p):
        bin_dir = os.path.join(p.tmp, "herdr-bin")
        os.makedirs(bin_dir, exist_ok=True)
        log = os.path.join(p.tmp, "herdr.jsonl")
        make_exe(bin_dir, "herdr", f"""#!/usr/bin/env python3
import json, sys
with open({log!r}, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
""")
        p.env["PATH"] = f"{bin_dir}:{p.env['PATH']}"
        return log

    def read_jsonl(self, path):
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def run_task_direct(self, p, task="T-1", env=None):
        wt = p.wt(task)
        if not os.path.isdir(wt):
            os.makedirs(os.path.dirname(wt), exist_ok=True)
            sh(["git", "worktree", "add", "-q", "-b", f"jks/{task}", wt, "main"], p.repo, p.env)
            os.makedirs(os.path.join(wt, ".jks", "tasks", task), exist_ok=True)
            shutil.copy(os.path.join(p.repo, ".jks", "tasks", task, "task.json"),
                        os.path.join(wt, ".jks", "tasks", task, "task.json"))
            p.jks("task", "add", "--project", "proj", "--task", task, "--repo-dir", p.repo)
        r = subprocess.run(JKS + ["run-task", task], cwd=wt,
                           env=dict(p.env, **(env or {})), capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def test_herdr_app_orch_registration_and_wakeup_on_escalation_and_approval(self):
        p = self.project()
        hc_log = self.fake_hc(p)
        orch_env = dict(p.env, JKS_HARNESS="agy", HC_TERMINAL_ID="t-orch")
        r = subprocess.run(JKS + ["orch"], cwd=p.repo, env=orch_env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)

        p.task()
        p.plan(worker={"default": {"crash": True, "stderr": "HTTP 429 RESOURCE_EXHAUSTED\n"}})
        rc, out = self.run_task_direct(p, env={"HC_TERMINAL_ID": "t-worker"})

        self.assertEqual(rc, 4, out)
        calls = self.read_jsonl(hc_log)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0][:2], ["send", "t-orch"])
        self.assertIn("proj/T-1 needs_you [quota_rate_limit]", calls[0][2])
        self.assertIn("jks show proj/T-1 --json", calls[0][2])

        p.jks("retry", "T-1")
        p.plan(worker={"default": {}})
        rc2, out2 = self.run_task_direct(p, env={"HC_TERMINAL_ID": "t-worker2"})

        self.assertEqual(rc2, 0, out2)
        calls2 = self.read_jsonl(hc_log)
        self.assertEqual(len(calls2), 2, calls2)
        self.assertEqual(calls2[1][:2], ["send", "t-orch"])
        self.assertIn("proj/T-1 finished: approved in round 1", calls2[1][2])

    def test_herdr_app_wakeup_skips_self_send_and_falls_back_across_projects(self):
        p = self.project()
        hc_log = self.fake_hc(p)
        p.jks("state", "orch", "register", "--project", "other-repo", "--backend", "hc", "--target", "t-global")
        p.task()

        rc_self, out_self = self.run_task_direct(p, env={"HC_TERMINAL_ID": "t-global"})
        self.assertEqual(rc_self, 0, out_self)
        self.assertEqual(self.read_jsonl(hc_log), [])

        p.jks("retry", "T-1")
        rc_other, out_other = self.run_task_direct(p, env={"HC_TERMINAL_ID": "t-worker"})
        self.assertEqual(rc_other, 0, out_other)
        calls = self.read_jsonl(hc_log)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:2], ["send", "t-global"])

    def test_legacy_herdr_env_wakeup_still_dispatches_notification_and_prompt(self):
        p = self.project()
        herdr_log = self.fake_herdr(p)
        p.task()
        p.plan(worker={"default": {"notes": "BLOCKED: need human\n"}})

        rc, out = self.run_task_direct(p, env={"HERDR_ENV": "1", "HERDR_PANE_ID": "p-worker", "JKS_ORCH_PANE": "p-orch"})

        self.assertEqual(rc, 4, out)
        calls = self.read_jsonl(herdr_log)
        self.assertTrue(any(c[:2] == ["notification", "show"] for c in calls), calls)
        prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
        self.assertEqual(len(prompts), 1, calls)
        self.assertEqual(prompts[0][2], "p-orch")
        self.assertIn("[worker_blocked]", prompts[0][3])


class WatchCursor(Base):
    def test_watch_once_respects_since_cursor_and_types_filter(self):
        p = self.project()
        p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "created", "--detail", "first")
        p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "escalated",
              "--kind", "quota_rate_limit", "--detail", "hit 429", "--diagnostic", "RESOURCE_EXHAUSTED")
        p.jks("state", "event", "--project", "proj", "--task", "T-2", "--type", "done", "--detail", "approved")

        all_ev = [json.loads(ln) for ln in p.jks("watch", "--since", "0", "--once", "--json").splitlines()]
        after_first = [json.loads(ln) for ln in p.jks("watch", "--since", str(all_ev[0]["id"]), "--once", "--json").splitlines()]
        only_esc = [json.loads(ln) for ln in p.jks("watch", "--since", "0", "--types", "escalated", "--once", "--json").splitlines()]

        self.assertEqual([e["type"] for e in all_ev], ["created", "escalated", "done"])
        self.assertEqual([e["type"] for e in after_first], ["escalated", "done"])
        self.assertEqual(len(only_esc), 1)
        self.assertEqual(only_esc[0]["kind"], "quota_rate_limit")
        self.assertEqual(only_esc[0]["diagnostic"], "RESOURCE_EXHAUSTED")

    def test_watch_streams_new_events_live_from_cursor_as_ndjson(self):
        p = self.project()
        p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "created", "--detail", "seed")

        proc = subprocess.Popen(
            JKS + ["watch", "--json", "--interval", "0.05", "--count", "2", "--timeout", "10"],
            cwd=p.repo, env=p.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            time.sleep(0.25)
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "triage-attempted",
                  "--kind", "gate_misconfig", "--detail", "fixing check flag")
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "triage-resolved",
                  "--kind", "gate_misconfig", "--detail", "updated checks.json")
            out, err = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        self.assertEqual(proc.returncode, 0, err)
        streamed = [json.loads(ln) for ln in out.splitlines()]
        self.assertEqual([e["type"] for e in streamed], ["triage-attempted", "triage-resolved"])
        self.assertEqual([e["kind"] for e in streamed], ["gate_misconfig", "gate_misconfig"])


class AsyncStartClaimRace(Base):
    def fake_herdr_app(self, p, fail_new=False):
        bin_dir = os.path.join(p.tmp, "happ-bin")
        os.makedirs(bin_dir, exist_ok=True)
        log = os.path.join(p.tmp, "herdr-app.jsonl")
        make_exe(bin_dir, "herdr-app", f"""#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if args and args[0] == "ls":
    print(json.dumps({{"spaces": []}}))
    sys.exit(0)
with open({log!r}, "a") as f:
    f.write(json.dumps(args) + "\\n")
if {fail_new!r} and len(args) >= 2 and args[0] == "do" and args[1] == "tab.new":
    sys.stderr.write("tab.new failed\\n")
    sys.exit(1)
print(json.dumps({{"terminal": "t99"}}))
""")
        p.env["PATH"] = f"{bin_dir}:{p.env['PATH']}"
        return log

    def test_back_to_back_jks_tick_under_herdr_app_cannot_double_start_ticket(self):
        p = self.project()
        app_log = self.fake_herdr_app(p)
        p.task()
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        p.jks("queue", "T-1")
        env = dict(p.env, JKS_UI="herdr-app")

        r1 = subprocess.run(JKS + ["tick"], cwd=p.repo, env=env, capture_output=True, text=True, timeout=30)
        r2 = subprocess.run(JKS + ["tick"], cwd=p.repo, env=env, capture_output=True, text=True, timeout=30)
        r3 = subprocess.run(JKS + ["start", "T-1"], cwd=p.repo, env=env, capture_output=True, text=True, timeout=30)

        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertIn("STARTED T-1 in a Herdr tab", r1.stdout)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("tick: nothing queued", r2.stdout)
        self.assertEqual(r3.returncode, 5, r3.stdout + r3.stderr)
        self.assertIn("CLAIMED by run 1", r3.stderr)
        with open(app_log) as f:
            spawns = [json.loads(ln) for ln in f if ln.strip()]
        self.assertEqual(len(spawns), 1, spawns)
        self.assertEqual(p.status(), "running")
        runs = p.rows("SELECT id, state, stage FROM runs")
        self.assertEqual(runs, [{"id": 1, "state": "active", "stage": "starting"}])

        argv_idx = spawns[0].index("--argv") + 1
        spawn_argv = json.loads(spawns[0][argv_idx])
        self.assertIn("JKS_RUN_ID=1", spawn_argv)
        run_res = subprocess.run(spawn_argv, cwd=p.wt(), env=p.env, capture_output=True, text=True, timeout=60)

        self.assertEqual(run_res.returncode, 0, run_res.stdout + run_res.stderr)
        self.assertIn("APPROVED jks/T-1", run_res.stdout)
        self.assertEqual(p.status(), "review")
        self.assertEqual(len(p.rows("SELECT id FROM runs")), 1)

    def test_herdr_app_tab_spawn_failure_releases_claim_and_restores_status(self):
        p = self.project()
        self.fake_herdr_app(p, fail_new=True)
        p.task()
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        p.jks("queue", "T-1")
        env = dict(p.env, JKS_UI="herdr-app")

        r = subprocess.run(JKS + ["tick"], cwd=p.repo, env=env, capture_output=True, text=True, timeout=30)

        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(p.status(), "queued")
        self.assertEqual(p.rows("SELECT COUNT(*) AS n FROM runs WHERE state='active'")[0]["n"], 0)

    def test_pause_during_starting_prevents_adopted_run_task_from_starting_worker(self):
        p = self.project()
        app_log = self.fake_herdr_app(p)
        p.task()
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        p.jks("queue", "T-1")
        env = dict(p.env, JKS_UI="herdr-app")

        r1 = subprocess.run(JKS + ["tick"], cwd=p.repo, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        p.jks("pause", "T-1", "hold before start")

        with open(app_log) as f:
            spawn = json.loads(f.readline())
        spawn_argv = json.loads(spawn[spawn.index("--argv") + 1])
        run_res = subprocess.run(spawn_argv, cwd=p.wt(), env=p.env, capture_output=True, text=True, timeout=30)

        self.assertEqual(run_res.returncode, 7, run_res.stdout + run_res.stderr)
        self.assertIn("PAUSED proj/T-1", run_res.stdout)
        self.assertEqual(p.calls(), [])
        self.assertEqual(p.status(), "paused")


class OrchestratorPolicyAndReporting(Base):
    GUARD = os.path.join(ROOT, "plugins", "jks-guard", "hooks", "pretool-guard.sh")

    def invoke_guard(self, payload, extra_env=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
        env["JKS_ROLE"] = "orchestrator"
        if extra_env:
            env.update(extra_env)
        r = subprocess.run(["bash", self.GUARD], input=json.dumps(payload), env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_jks_guard_bounds_orchestrator_writes_to_jks_and_outside_projects(self):
        p = self.project()
        outside_checks = os.path.join(p.home, "projects", "proj", "checks.json")
        os.makedirs(os.path.dirname(outside_checks), exist_ok=True)

        ok_repo = self.invoke_guard({"toolCall": {"name": "write_file", "args": {"Path": os.path.join(p.repo, ".jks/checks.json")}}, "cwd": p.repo},
                                    {"JKS_HOME": p.home})
        ok_out = self.invoke_guard({"toolCall": {"name": "edit_file", "args": {"Path": outside_checks}}, "cwd": p.repo},
                                   {"JKS_HOME": p.home})
        bad_src = self.invoke_guard({"toolCall": {"name": "write_file", "args": {"Path": os.path.join(p.repo, "src/app.txt")}}, "cwd": p.repo},
                                    {"JKS_HOME": p.home})
        bad_hc = self.invoke_guard({"toolCall": {"name": "run_command", "args": {"CommandLine": "hc server stop"}}, "cwd": p.repo},
                                   {"JKS_HOME": p.home})

        self.assertEqual(ok_repo, "")
        self.assertEqual(ok_out, "")
        self.assertIn('"decision": "deny"', bad_src)
        self.assertIn('"decision": "deny"', bad_hc)

    def test_state_event_refuses_a_second_triage_attempt_for_the_same_ticket_and_kind(self):
        p = self.project()
        attempt = lambda task, kind: subprocess.run(
            JKS + ["state", "event", "--project", "proj", "--task", task, "--type", "triage-attempted",
                   "--kind", kind, "--detail", "fix"], cwd=p.repo, env=p.env, capture_output=True, text=True)

        first = attempt("T-1", "gate_misconfig")
        second = attempt("T-1", "gate_misconfig")
        other_kind = attempt("T-1", "quota_rate_limit")
        other_task = attempt("T-2", "gate_misconfig")

        self.assertEqual([first.returncode, second.returncode, other_kind.returncode, other_task.returncode],
                         [0, 2, 0, 0])
        self.assertIn("triage already attempted for proj/T-1 kind gate_misconfig", second.stderr)
        self.assertEqual(p.jks("report").count("- triage-attempted ["), 3)

    def test_report_and_panel_surface_failure_kinds_diagnostics_and_triage_events(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"crash": True, "stderr": "HTTP 429 RESOURCE_EXHAUSTED\n"}})
        rc, _ = p.start()
        self.assertEqual(rc, 4)
        p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "triage-attempted",
              "--kind", "quota_rate_limit", "--detail", "checking fallback model")
        p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "triage-escalated",
              "--kind", "quota_rate_limit", "--detail", "no fallback configured")

        report = p.jks("report")
        snap = json.loads(p.jks("ui", "snapshot", "1", "--repo", p.repo))
        detail = json.loads(p.jks("ui", "detail", "proj/T-1"))

        self.assertIn("## Failures and triage", report)
        self.assertIn("- failure quota_rate_limit: 1", report)
        self.assertIn("- triage-attempted [quota_rate_limit] proj/T-1: checking fallback model", report)
        self.assertEqual(snap["sections"]["needs"]["rows"][0]["esc_kind"], "quota_rate_limit")
        self.assertEqual(snap["review"]["failures"], {"quota_rate_limit": 1})
        self.assertEqual(snap["review"]["triage"], {"triage-attempted": 1, "triage-escalated": 1})
        self.assertIn("RESOURCE_EXHAUSTED", detail["esc_diagnostic"])

        if NODE:
            d = os.path.join(p.tmp, "panel-triage")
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
import { state } from "herdr";
const input = JSON.parse(process.argv[2]);
state.props = { jks: "jks", repo: input.repo, env: {}, open: "proj/T-1" };
state.reply = (args) => ({ code: 0, stdout: JSON.stringify(args.includes("detail") ? input.detail : input.snap) });
const pending = [];
const cx = { notify() {}, stop_propagation() {}, spawn: (f) => pending.push(f(cx)) };
const settle = async () => { while (pending.length) await pending.shift(); };
const texts = (n, out = []) => {
  if (typeof n === "string") { out.push(n); return out; }
  const el = n && n.__el;
  if (!el) return out;
  el.kids.forEach((k) => texts(k, out));
  return out;
};
const view = new JksCentre();
view.init({}, cx);
view.refresh(cx);
await settle();
const overText = texts(view.render()).join("\n");
view.tab = "review";
const revText = texts(view.render()).join("\n");
console.log(JSON.stringify({ overText, revText }));
"""
            with open(os.path.join(d, "driver.js"), "w") as f:
                f.write(driver)
            r = subprocess.run([NODE, "driver.js", json.dumps({"repo": p.repo, "snap": snap, "detail": detail})],
                               cwd=d, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            rendered = json.loads(r.stdout)
            self.assertIn("[quota_rate_limit]", rendered["overText"])
            self.assertIn("RESOURCE_EXHAUSTED", rendered["overText"])
            self.assertIn("失敗分類", rendered["revText"])
            self.assertIn("quota_rate_limit 1", rendered["revText"])
            self.assertIn("異常分診", rendered["revText"])

    def test_orchestrator_md_and_settings_cover_triage_matrix_and_outside_layout(self):
        with open(os.path.join(ROOT, "project-template", ".agents", "plugins", "jks", "agents", "orchestrator.md")) as f:
            orch_md = f.read()
        with open(os.path.join(ROOT, "project-template", ".jks", "settings", "orchestrator.json")) as f:
            orch_cfg = json.load(f)
        with open(os.path.join(ROOT, "rust", "src", "classify.rs")) as f:
            classify = f.read().split("pub fn classify_failure", 1)[1].split("\n}\n", 1)[0]
        with open(os.path.join(ROOT, "docs", "GUIDE.zh-TW.md"), encoding="utf-8") as f:
            guide_kinds = next(line for line in f if "自動分類 `kind`" in line)
        with open(os.path.join(ROOT, "README.md")) as f:
            readme = f.read()
        kinds = set(re.findall(r'return Some\("([a-z_]+)"\)|^\s+"([a-z_]+)"$', classify, re.M))
        kinds = {a or b for a, b in kinds}

        self.assertIn("harness_error", kinds)
        for kind in kinds:
            self.assertIn(f"`{kind}`", orch_md, kind)
            self.assertIn(f"`{kind}`", guide_kinds, kind)
            self.assertIn(f"`{kind}`", readme, kind)
        for needle in ("Exception Triage Loop", "Failure-Kind Triage Matrix",
                       "triage-attempted", "triage-resolved", "triage-escalated", "$JKS_HOME/projects/<project>/"):
            self.assertIn(needle, orch_md)
        self.assertIn("command(hc)", orch_cfg["permissions"]["allow"])
        self.assertIn("write_file(~/.local/share/jks/projects/)", orch_cfg["permissions"]["allow"])


if __name__ == "__main__":
    unittest.main()
