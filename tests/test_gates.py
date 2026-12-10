import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(ROOT, "herdr-plugin", "jks")
STUB_BIN = os.path.join(ROOT, "tests", "fixtures", "bin")
JKS = ["bash", os.path.join(PLUGIN, "bin", "jks")]
sys.path.insert(0, os.path.join(PLUGIN, "lib"))


def sh(args, cwd, env=None):
    return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


class Project:
    def __init__(self, checks=None, tests=None, exercise=None):
        self.tmp = tempfile.mkdtemp(prefix="jks-test-")
        self.repo = os.path.join(self.tmp, "proj")
        self.home = os.path.join(self.tmp, "home")
        self.stub = os.path.join(self.tmp, "stub")
        os.makedirs(self.repo)
        os.makedirs(self.stub)
        gitconfig = os.path.join(self.tmp, "gitconfig")
        with open(gitconfig, "w") as f:
            f.write("[user]\n\tname = Test\n\temail = test@example.invalid\n[commit]\n\tgpgsign = false\n")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("JKS_", "HERDR_", "HC_", "GIT_")) and k != "STUB_DIR"}
        env.update(PATH=f"{STUB_BIN}:{PLUGIN}/bin:{env.get('PATH', '/usr/bin:/bin')}", JKS_HOME=self.home,
                   JKS_HARNESS="claude", JKS_WORKER_MODEL="stub-worker",
                   JKS_REVIEWER_MODEL="stub-reviewer", STUB_DIR=self.stub, GIT_CONFIG_GLOBAL=gitconfig,
                   GIT_CONFIG_NOSYSTEM="1")
        self.env = env
        sh(["git", "init", "-q", "-b", "main"], self.repo, env)
        for d in (".jks", ".agents"):
            shutil.copytree(os.path.join(ROOT, "project-template", d), os.path.join(self.repo, d))
        spec = {"commands": checks if checks is not None else [{"name": "ok", "run": "true"}]}
        if tests:
            spec["tests"] = tests
        if exercise:
            spec["exercise"] = exercise
        self.write(".jks/checks.json", json.dumps(spec))
        self.write("src/.keep", "")
        sh(["git", "add", "-A"], self.repo, env)
        sh(["git", "commit", "-q", "-m", "init"], self.repo, env)

    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def task(self, task="T-1", **extra):
        spec = {"id": task, "title": f"ticket {task}", "goal": "stub", "base_ref": "main",
                "scope": {"paths": ["src/", "tests/"]}, "acceptance": [{"id": "A1", "text": "works"}],
                "limits": {"max_rounds": 3}}
        for k, v in extra.items():
            if isinstance(v, dict) and isinstance(spec.get(k), dict):
                spec[k] = dict(spec[k], **v)
            else:
                spec[k] = v
        self.write(f".jks/tasks/{task}/task.json", json.dumps(spec))

    def plan(self, worker=None, reviewer=None):
        for name, data in (("worker", worker), ("reviewer", reviewer)):
            if data is not None:
                with open(os.path.join(self.stub, f"{name}.json"), "w") as f:
                    json.dump(data, f)

    def start(self, task="T-1", env=None):
        r = subprocess.run(JKS + ["start", task], cwd=self.repo,
                           env=dict(self.env, **(env or {})), capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def jks(self, *args):
        return sh(JKS + list(args), self.repo, self.env)

    def calls(self):
        try:
            with open(os.path.join(self.stub, "calls.jsonl")) as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def wt(self, task="T-1"):
        return os.path.join(self.home, "worktrees", "proj", task)

    def tdir(self, task="T-1"):
        return os.path.join(self.wt(task), ".jks", "tasks", task)

    def read(self, name, task="T-1"):
        with open(os.path.join(self.tdir(task), name)) as f:
            return f.read()

    def rows(self, sql, args=()):
        db = sqlite3.connect(os.path.join(self.home, "state.db"))
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute(sql, args)]
        finally:
            db.close()

    def events(self, kind, task="T-1"):
        return [r["detail"] for r in self.rows("SELECT detail FROM events WHERE task=? AND type=? ORDER BY id",
                                               (task, kind))]

    def status(self, task="T-1"):
        return self.rows("SELECT status FROM tasks WHERE task=?", (task,))[0]["status"]

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class Base(unittest.TestCase):
    def project(self, **kw):
        p = Project(**kw)
        self.addCleanup(p.cleanup)
        return p


class PlainRun(Base):
    def test_plain_run_reaches_review_with_cost_and_tokens(self):
        p = self.project()
        p.task()

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.status(), "review")
        run = p.rows("SELECT * FROM runs WHERE task='T-1'")[0]
        self.assertEqual(run["result"], "approved")
        self.assertAlmostEqual(run["cost_usd"], 1.0)
        self.assertEqual((run["tokens_in"], run["tokens_out"]), (200, 100))
        self.assertTrue(p.events("lesson"))

    def test_ticket_without_new_fields_behaves_as_before(self):
        p = self.project()
        p.task()

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        calls = p.calls()
        self.assertEqual([c["role"] for c in calls], ["worker", "reviewer"])
        self.assertEqual(calls[0]["model"], "stub-worker")
        self.assertNotIn("Prior work", calls[0]["prompt"])
        self.assertNotIn("Premise", calls[0]["prompt"])
        self.assertTrue(calls[1]["prompt"].endswith("Give one result per acceptance id."))
        for kind in ("pickup", "same-failure", "unproven-findings", "fail-first", "round-model", "escalated"):
            self.assertEqual(p.events(kind), [], kind)
        self.assertEqual(p.events("done"), ["approved in round 1"])
        self.assertEqual(json.loads(p.read("fail-first.json")), {"status": "not_configured", "files": []})
        self.assertIn("worker (claude, stub-worker)", out)


class CostCap(Base):
    def test_task_cap_escalates_after_review_and_stops(self):
        p = self.project()
        p.task(limits={"max_cost_usd": 0.6})
        p.plan(reviewer={"default": {"status": {"A1": "fail"}}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer"])
        q = p.rows("SELECT question FROM escalations")[0]["question"]
        self.assertEqual(q, "cost cap reached: $1.00 of $0.6 after review in round 1; "
                            "raise limits.max_cost_usd or tell the worker what to drop")

    def test_env_cap_stops_before_the_reviewer(self):
        p = self.project()
        p.task()

        rc, out = p.start(env={"JKS_MAX_COST_USD": "0.4"})

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker"])
        self.assertIn("after worker in round 1", p.rows("SELECT question FROM escalations")[0]["question"])

    def test_approval_in_the_step_that_reaches_the_cap_is_kept(self):
        p = self.project()
        p.task(limits={"max_cost_usd": 1.0})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.status(), "review")


class FailFirst(Base):
    TESTS = {"paths": ["tests/"], "run": "for f in {files}; do bash \"$f\" || exit 1; done"}

    def test_not_configured_without_tests_entry(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"test_file": {"path": "tests/t.sh", "content": "true\n"}}})

        p.start()

        self.assertEqual(json.loads(p.read("fail-first.json"))["status"], "not_configured")

    def test_no_test_changes(self):
        p = self.project(tests=self.TESTS)
        p.task()

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(p.read("fail-first.json"))["status"], "no_test_changes")
        self.assertEqual(p.events("fail-first"), ["no_test_changes"])
        self.assertIn("adds or changes no file under the test paths", p.calls()[1]["prompt"])

    def test_fails_on_base(self):
        p = self.project(tests=self.TESTS)
        p.task()
        p.plan(worker={"default": {"test_file": {"path": "tests/t.sh", "content": "test -f src/app.txt\n"}}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(p.read("fail-first.json")), {"status": "fails_on_base", "files": ["tests/t.sh"]})
        self.assertEqual(p.events("fail-first"), ["fails_on_base"])
        self.assertTrue(p.calls()[1]["prompt"].endswith("Give one result per acceptance id."))
        self.assertEqual(len(sh(["git", "worktree", "list"], p.repo, p.env).splitlines()), 2)

    def test_a_test_file_name_is_not_run_as_shell(self):
        name = "tests/$(touch ${STUB_DIR}_pwned).sh"
        p = self.project(tests=self.TESTS)
        p.task()
        p.plan(worker={"default": {"test_file": {"path": name, "content": "true\n"}}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(p.read("fail-first.json")), {"status": "passes_on_base", "files": [name]})
        self.assertFalse(os.path.exists(p.stub + "_pwned"))

    def test_passes_on_base_is_advisory(self):
        p = self.project(tests=self.TESTS)
        p.task()
        p.plan(worker={"default": {"test_file": {"path": "tests/t.sh", "content": "true\n"}}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(p.read("fail-first.json"))["status"], "passes_on_base")
        self.assertIn("also pass on the base commit", p.calls()[1]["prompt"])

    def test_task_can_opt_out(self):
        p = self.project(tests=self.TESTS)
        p.task(verify={"fail_first": False})

        p.start()

        self.assertEqual(json.loads(p.read("fail-first.json"))["status"], "not_configured")
        self.assertEqual(p.events("fail-first"), [])


class Findings(Base):
    UNPROVEN = {"severity": "major", "file": "src/app.txt", "line": 1, "summary": "guess", "evidence": "reading"}
    PROVEN = {"severity": "major", "file": "src/app.txt", "line": 2, "summary": "breaks", "evidence": "ran it",
              "command": "bash tests/x.sh", "output": "FAIL"}

    def test_unproven_major_does_not_trigger_rework(self):
        p = self.project()
        p.task()
        p.plan(reviewer={"default": {"findings": [self.UNPROVEN]}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer"])
        self.assertIn("src/app.txt:1 guess", p.read("unproven.md"))
        self.assertEqual(p.events("unproven-findings"), ["1 unproven blocker/major findings"])
        status = p.events("status")[-1]
        self.assertIn("approved in round 1 with 1 unproven findings", status)
        detail = json.loads(p.jks("ui", "detail", "proj/T-1"))
        self.assertTrue(any("1 unproven findings" in (e["detail"] or "") for e in detail["events"][:6]))

    def test_proven_major_triggers_rework(self):
        p = self.project()
        p.task()
        p.plan(reviewer={"calls": [{"findings": [self.PROVEN, self.UNPROVEN]}]})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer", "worker", "reviewer"])
        fb = p.read("feedback.md")
        self.assertIn("src/app.txt:2 breaks", fb)
        self.assertIn("## Unproven (reviewer did not run anything)", fb)
        self.assertLess(fb.index("src/app.txt:2"), fb.index("## Unproven"))
        self.assertGreater(fb.index("src/app.txt:1 guess"), fb.index("## Unproven"))
        self.assertEqual(p.events("counted-findings"), ["src/app.txt"])
        self.assertEqual(p.events("done"), ["approved in round 2"])

    def test_pass_without_a_command_needs_you(self):
        p = self.project()
        p.task(acceptance=[{"id": "A1", "text": "works"}, {"id": "A2", "text": "also"}])
        p.plan(reviewer={"default": {"command": {"A1": None}}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual(p.status(), "needs_you")
        q = p.rows("SELECT question FROM escalations")[0]["question"]
        self.assertIn("A1 pass names no command it ran", q)
        self.assertNotIn("A2", q)


class Secrets(Base):
    def test_committed_key_fails_the_gate_without_echoing_it(self):
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        p = self.project()
        p.task(limits={"max_rounds": 1})
        p.plan(worker={"default": {"test_file": {"path": "src/config.txt", "content": f"aws_key = {key}\n"}}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker"])
        self.assertIn("secrets", p.read("checks/failed.txt").split())
        fb = p.read("checks.feedback.md")
        self.assertIn("Possible secret in src/config.txt", fb)
        self.assertNotIn(key, fb)
        self.assertNotIn(key, out)


class PipelineCommit(Base):
    def test_pipeline_commits_for_a_harness_that_cannot_write_the_index(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"dirty": ["src/extra.txt"]}})
        p.env["JKS_PIPELINE_COMMIT"] = "1"

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertIn("Do not stage or commit", p.calls()[0]["prompt"])
        self.assertNotIn("Done means:", p.calls()[0]["prompt"])
        self.assertEqual(sh(["git", "status", "--porcelain", "--", "src"], p.wt(), p.env).strip(), "")
        self.assertIn("src/extra.txt", sh(["git", "show", "--stat", "--format=%s", "HEAD"], p.wt(), p.env))

    def test_without_it_uncommitted_work_still_fails_the_gate(self):
        p = self.project()
        p.task(limits={"max_rounds": 1})
        p.plan(worker={"default": {"dirty": ["src/extra.txt"]}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertNotIn("Done means:", p.calls()[0]["prompt"])
        self.assertIn("uncommitted", p.read("checks/failed.txt"))


class Protected(Base):
    def test_changing_the_check_definitions_fails_the_gate(self):
        p = self.project()
        p.task(scope={"paths": ["src/", ".jks/"]}, limits={"max_rounds": 1})
        p.plan(worker={"default": {"commit": ["src/app.txt", ".jks/checks.json"]}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker"])
        self.assertEqual(p.read("checks/failed.txt").split(), ["protected"])
        self.assertIn("Protected: .jks/checks.json", p.read("checks.feedback.md"))

    def test_gate_runs_the_main_checkout_checks_not_the_branch_copy(self):
        p = self.project(checks=[{"name": "mainonly", "run": "false"}])
        p.task(scope={"paths": ["src/", ".jks/"]}, limits={"max_rounds": 1})
        p.plan(worker={"default": {"commit": ["src/app.txt", ".jks/checks.json"]}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual(p.read("checks/failed.txt").split(), ["mainonly", "protected"])


class ConfiguredChecks(Base):
    def test_release_check_uses_the_exported_project_configuration(self):
        p = self.project(checks=[{"name": "release", "run":
            "if [ \"$config\" = Release ]; then echo \"$manifest\"; exit 1; fi"}])
        p.task(limits={"max_rounds": 1})

        rc, out = p.start(env={"config": "Release", "manifest": "release.json"})

        self.assertEqual(rc, 4, out)
        self.assertEqual(p.read("checks/failed.txt"), "release\n")
        self.assertEqual(p.read("checks/release.log"), "release.json\n")

    def test_stdin_reader_cannot_consume_the_next_check(self):
        p = self.project(checks=[{"name": "reader", "run": "cat"}, {"name": "required", "run": "false"}])
        p.task(limits={"max_rounds": 1})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual(p.read("checks/reader.log"), "")
        self.assertEqual(p.read("checks/failed.txt"), "required\n")

    def test_multiline_commands_keep_literal_backslashes_and_run_in_order(self):
        p = self.project(checks=[{"name": "one", "run": "printf '%s' 'a\\b'\nprintf '\\tend'"},
                                 {"name": "two", "run": "echo first > \"$STUB_DIR/order\""},
                                 {"name": "two", "run": "cat \"$STUB_DIR/order\" && echo second"}])
        p.task()

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.read("checks/one.log"), "a\\b\tend")
        self.assertEqual(p.read("checks/two.log"), "first\nsecond\n")

    def test_command_preserves_multibyte_text_at_a_read_boundary(self):
        p = self.project()
        config = json.dumps({"commands": [{"name": "unicode", "run": "printf '%s' '測試'"}]}, ensure_ascii=False)
        p.write(".jks/checks.json", " " * (4093 - config.index("測")) + config)
        p.task()

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.read("checks/unicode.log"), "測試")

    def test_invalid_command_lists_block_review_before_running_any_check(self):
        for config in ('{"commands":', '{}', '{"commands":[]}\0trailing garbage',
                       '{"commands":[{"name":"first","run":"true"},{"name":"bad"}]}',
                       json.dumps({"commands": [{"name": " ", "run": "true"}]}),
                       json.dumps({"commands": [{"name": "spaces", "run": " \t\n"}]})):
            with self.subTest(config=config):
                p = self.project()
                p.write(".jks/checks.json", config)
                p.task(limits={"max_rounds": 1})

                rc, out = p.start()

                self.assertEqual(rc, 4, out)
                self.assertEqual([c["role"] for c in p.calls()], ["worker"])
                self.assertEqual(p.read("checks/failed.txt"), "checks-json\n")
                self.assertFalse(os.path.exists(os.path.join(p.tdir(), "checks/first.log")))

    def test_empty_list_reaches_review(self):
        p = self.project(checks=[])
        p.task()

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.status(), "review")


class TestChanges(Base):
    def project_with_test(self):
        p = self.project(tests=FailFirst.TESTS)
        p.write("tests/t.sh", "test -f src/app.txt\necho extra\n")
        sh(["git", "add", "-A"], p.repo, p.env)
        sh(["git", "commit", "-q", "-m", "add test"], p.repo, p.env)
        p.task()
        p.plan(worker={"default": {"test_file": {"path": "tests/t.sh", "content": "true\n"}}})
        return p

    def test_unaccounted_test_change_asks_the_human(self):
        p = self.project_with_test()

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual(json.loads(p.read("test-changes.json")),
                         [{"file": "tests/t.sh", "change": "modified", "removed_lines": 2}])
        self.assertIn("existing test files (tests/t.sh;", p.calls()[1]["prompt"])
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer"])
        self.assertIn("no test_changes entry for tests/t.sh", p.rows("SELECT question FROM escalations")[0]["question"])

    def test_weakened_is_sent_back_and_justified_approves(self):
        p = self.project_with_test()
        weak = {"file": "tests/t.sh", "verdict": "weakened", "reason": "assertion removed"}
        fine = {"file": "tests/t.sh", "verdict": "justified", "reason": "A1 changes the expected output"}
        p.plan(reviewer={"calls": [{"test_changes": [weak]}], "default": {"test_changes": [fine]}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer", "worker", "reviewer"])
        self.assertIn("- [test tests/t.sh: weakened] assertion removed", p.read("feedback.md"))
        self.assertEqual(p.events("done"), ["approved in round 2"])

    def test_no_tests_paths_writes_no_list(self):
        p = self.project()
        p.task()

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(os.path.join(p.tdir(), "test-changes.json")))


class Exercise(Base):
    EXERCISE = {"commands": [{"name": "integration", "run": "bash tests/e2e.sh"}], "notes": "starts the app"}

    def test_flagged_criterion_backed_by_tests_needs_you(self):
        p = self.project(exercise=self.EXERCISE)
        p.task(acceptance=[{"id": "A1", "text": "works", "exercise": True}, {"id": "A2", "text": "also"}])

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual(p.status(), "needs_you")
        prompt = p.calls()[1]["prompt"]
        self.assertIn("you may run: integration: `bash tests/e2e.sh` (starts the app).", prompt)
        self.assertIn("Run each as `bash .agents/plugins/jks/bin/run.sh <name> [arguments]`", prompt)
        self.assertIn("Criteria A1 must be exercised", prompt)
        q = p.rows("SELECT question FROM escalations")[0]["question"]
        self.assertIn("A1 not exercised", q)
        self.assertNotIn("A2", q)
        self.assertEqual(p.events("evidence-levels"), ["exercised 0, test 2, none 0"])

    def test_flagged_criterion_exercised_is_approved(self):
        p = self.project(exercise=self.EXERCISE)
        p.task(acceptance=[{"id": "A1", "text": "works", "exercise": True}])
        p.plan(reviewer={"default": {"evidence_level": {"A1": "exercised"}}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.events("evidence-levels"), ["exercised 1, test 0, none 0"])
        self.assertIn("evidence: exercised 1, test 0, none 0", out)

    def test_unflagged_criterion_backed_by_tests_is_approved(self):
        p = self.project(exercise=self.EXERCISE)
        p.task()

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertNotIn("must be exercised", p.calls()[1]["prompt"])

    def test_queue_accepts_the_flag_and_rejects_a_non_boolean(self):
        p = self.project()
        p.jks("new", "flagged")
        p.task(acceptance=[{"id": "A1", "text": "works", "exercise": "yes"}])
        bad = subprocess.run(JKS + ["queue", "T-1"], cwd=p.repo, env=p.env,
                             capture_output=True, text=True)
        p.task(acceptance=[{"id": "A1", "text": "works", "exercise": True}])

        p.jks("queue", "T-1")

        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("acceptance exercise must be true or false", bad.stdout + bad.stderr)
        self.assertEqual(p.status(), "queued")


class HarnessFailure(Base):
    def test_worker_crash_on_a_rerun_is_not_read_as_the_earlier_success(self):
        p = self.project()
        p.task()
        p.start()
        p.jks("retry", "T-1")
        p.plan(worker={"default": {"crash": True}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual(p.events("harness-error"), ["worker round 1"])
        self.assertEqual(p.status(), "needs_you")


class SameFailure(Base):
    def test_different_entries_with_the_same_name_and_output_keep_the_worker_session(self):
        checks = [{"name": "suite", "run":
                   f"if grep -qx {entry} src/entry; then echo 'FAIL: check (Suite.check)'; exit 1; fi"}
                  for entry in ("first", "second")]
        p = self.project(checks=checks)
        p.task(limits={"max_rounds": 4})
        p.plan(worker={str(i): {"test_file": {"path": "src/entry", "content": entry + "\n"}}
                       for i, entry in enumerate(("first", "second", "second", "second"), 1)})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session", None])

    def test_different_failed_tests_in_one_check_keep_the_worker_session(self):
        p = self.project(checks=[{"name": "tests", "run": "cat src/result; echo '1 test failed'; exit 1"}])
        p.task()
        p.plan(worker={str(i): {"test_file": {"path": "src/result", "content": f"FAIL: {test} (Suite.{test})\n"}}
                       for i, test in enumerate(("test_a", "test_b", "test_c"), 1)})

        rc, out = p.start(env={"JKS_CHECK_TAIL": "1"})

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session"])
        self.assertNotIn("## Premise", p.calls()[2]["prompt"])
        self.assertEqual(p.events("same-failure"), [])
        self.assertEqual(p.events("fresh-rework"), [])

    def test_check_without_a_failure_diagnostic_keeps_the_worker_session(self):
        p = self.project(checks=[{"name": "tests", "run": "echo 'Starting tests'; exit 1"}])
        p.task()

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session"])
        self.assertEqual(p.events("same-failure"), [])

    def test_binary_diagnostics_keep_the_worker_session(self):
        p = self.project(checks=[{"name": "tests", "run": "cat src/result; exit 1"}])
        p.task(limits={"max_rounds": 4})
        p.plan(worker={str(i): {"test_file": {"path": "src/result", "content":
                      f"FAIL: check (Suite.check)\ndetails: \0{detail}\n"}}
                       for i, detail in enumerate(("first", "second", "second", "second"), 1)})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session", "stub-session"])
        self.assertEqual(p.events("same-failure"), [])

    def test_common_error_footer_does_not_identify_different_failures(self):
        cmd = "cat src/result; echo 'error: command failed'; exit 1"
        p = self.project(checks=[{"name": "tests", "run": cmd}])
        p.task()
        p.plan(worker={str(i): {"test_file": {"path": "src/result", "content": f"Typecheck mismatch for {path}\n"}}
                       for i, path in enumerate(("src/a", "src/b", "src/c"), 1)})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session"])
        self.assertEqual(p.events("same-failure"), [])

    def test_same_check_failure_twice_asks_for_premise(self):
        p = self.project(checks=[{"name": "tests", "run": "cat src/result; exit 1"}])
        p.task()
        p.plan(worker={str(i): {"test_file": {"path": "src/result", "content":
                       f"FAIL: test_app (Suite.test_app)\nRan 1 test in 0.00{i}s\nFAILED (failures=1)\n"}}
                       for i in range(1, 4)})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        prompts = [c["prompt"] for c in p.calls()]
        self.assertEqual(len(prompts), 3)
        self.assertNotIn("## Premise", prompts[1])
        self.assertIn("## Premise", prompts[2])
        self.assertEqual(p.events("same-failure"), ["round 2: tests", "round 3: tests"])
        self.assertEqual(p.events("checks-failed")[0], "round 1: tests")
        self.assertEqual(p.read("fail.r1.sig"), p.read("fail.r2.sig"))

    def test_rust_and_flutter_failures_keep_their_locations_or_test_names(self):
        examples = {
            "rustc": "error[E0308]: mismatched types\n --> src/{name}.rs:2:7",
            "flutter analyze": ("  error • Undefined name 'count' • lib/{name}.dart:4:3 • undefined_identifier\n"
                                "1 issue found. (ran in {i}.1s)"),
            "flutter test": "00:0{i} +0 -1: expected value [E]\nFailing tests:\n  test/{name}_test.dart: expected value",
        }
        for runner, output in examples.items():
            with self.subTest(runner=runner):
                p = self.project(checks=[{"name": "check", "run": "cat src/result; exit 1"}])
                p.task(limits={"max_rounds": 4})
                p.plan(worker={str(i): {"test_file": {"path": "src/result", "content": output.format(name=name, i=i) + "\n"}}
                               for i, name in enumerate(("a", "b", "b", "b"), 1)})

                rc, out = p.start()

                self.assertEqual(rc, 4, out)
                self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session", None])

    def test_rustc_location_alone_does_not_identify_the_type_mismatch(self):
        p = self.project(checks=[{"name": "build", "run": "cat src/result; exit 1"}])
        p.task()
        prefix = "error[E0308]: mismatched types\n --> src/main.rs:2:7\n"
        p.plan(worker={str(i): {"test_file": {"path": "src/result", "content":
                       prefix + f"  |       ^^^^^ expected `i8`, found `{ty}`\n"}}
                       for i, ty in enumerate(("bool", "f64", "char"), 1)})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session"])
        self.assertEqual(p.events("same-failure"), [])

    def test_cargo_and_pytest_normalize_only_runner_timings(self):
        pytest = "E   deadline exceeded: {detail}s\nFAILED test_service.py::test_deadline\n"
        outputs = {
            "cargo": ("    Finished `test` profile [unoptimized + debuginfo] target(s) in {elapsed}s\n"
                      "test deadline ... FAILED\nassertion failed: deadline exceeded: {detail}s\n"
                      "test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; "
                      "finished in {elapsed}s\n"),
            "release build then unittest": ("    Finished `release` profile [optimized] target(s) in {elapsed}s\n"
                                            "FAIL: test_deadline (Suite.test_deadline)\n"
                                            "AssertionError: deadline exceeded: {detail}s\n"),
            "pytest -q": ".     [100%]\n1 passed in {elapsed}s\n" + pytest + "1 failed in {elapsed}s\n",
            "pytest": ("test_first.py .     [100%]\n\n======== 1 passed in {elapsed}s {padding}\n" +
                       pytest + "======== 1 failed, 2 passed, 1 warning in {elapsed}s {padding}\n"),
        }
        for runner, output in outputs.items():
            with self.subTest(runner=runner):
                p = self.project(checks=[{"name": "suite", "run": "cat src/result; exit 1"}])
                p.task(limits={"max_rounds": 4})
                p.plan(worker={str(i): {"test_file": {"path": "src/result", "content": output.format(
                    elapsed=f"0.0{i}", detail=detail, padding="=" * (10 - i))}}
                    for i, detail in enumerate(("0.3", "0.5", "0.5", "0.5"), 1)})

                rc, out = p.start()

                self.assertEqual(rc, 4, out)
                self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session", None])

    def test_direct_flutter_analyze_identifies_located_warnings_and_infos(self):
        diagnostics = [("warning", "Unused import", "unused_import"),
                       ("info", "Don't invoke 'print' in production code", "avoid_print")]
        for severity, message, code in diagnostics:
            with self.subTest(severity=severity):
                p = self.project(checks=[{"name": "analyze", "run": "flutter analyze"}])
                binary = os.path.join(p.stub, "flutter")
                with open(binary, "w") as f:
                    f.write("#!/bin/sh\ncat src/result\nexit 1\n")
                os.chmod(binary, 0o755)
                p.env["PATH"] = p.stub + os.pathsep + p.env["PATH"]
                p.task(limits={"max_rounds": 4})
                p.plan(worker={str(i): {"test_file": {"path": "src/result", "content":
                    f"{severity} • {message} • lib/{file}.dart:2:1 • {code}\n\n"
                    f"1 issue found. (ran in 0.{i}s)\n"}}
                    for i, file in enumerate(("a", "b", "b", "b"), 1)})

                rc, out = p.start()

                self.assertEqual(rc, 4, out)
                self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session", None])

    def test_analyzer_info_and_warning_do_not_identify_a_packaging_failure(self):
        p = self.project(checks=[{"name": "build", "run": "cat src/result; exit 1"}])
        p.task(limits={"max_rounds": 4})
        advice = ("  info • Use const • lib/app.dart:4:3 • prefer_const_constructors\n"
                  "  warning • Unused import • lib/app.dart:2:1 • unused_import\n")
        p.plan(worker={str(i): {"test_file": {"path": "src/result", "content": advice + f"Packaging failed: {why}\n"}}
                       for i, why in enumerate(("missing asset", "missing icon", "missing icon", "missing icon"), 1)})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["resume"] for c in p.calls()], [None, "stub-session", "stub-session", "stub-session"])
        self.assertEqual(p.events("same-failure"), [])

    def test_same_review_failure_twice_asks_for_premise(self):
        p = self.project()
        p.task()
        p.plan(reviewer={"calls": [{"status": {"A1": "fail"}}, {"status": {"A1": "fail"}}]})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        worker_calls = [c for c in p.calls() if c["role"] == "worker"]
        workers = [c["prompt"] for c in worker_calls]
        self.assertNotIn("## Premise", workers[1])
        self.assertEqual(worker_calls[1]["resume"], "stub-session")
        self.assertIn("## Premise", workers[2])
        self.assertIsNone(worker_calls[2]["resume"])
        self.assertIn("Starting a fresh session for round 3", workers[2])
        self.assertIn(".jks/tasks/T-1/impl-notes.r2.md", workers[2])
        self.assertEqual(p.events("same-failure"), ["round 2: A1"])
        self.assertEqual(p.events("fresh-rework"), ["round 3: same failure twice"])

    def test_fresh_rework_env_starts_every_rework_round_fresh(self):
        p = self.project()
        p.task()
        p.env["JKS_FRESH_REWORK"] = "1"
        p.plan(reviewer={"calls": [{"status": {"A1": "fail"}}]})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        worker_calls = [c for c in p.calls() if c["role"] == "worker"]
        self.assertEqual(len(worker_calls), 2)
        self.assertIsNone(worker_calls[1]["resume"])
        self.assertIn("Starting a fresh session for round 2", worker_calls[1]["prompt"])
        self.assertIn(".jks/tasks/T-1/impl-notes.r1.md", worker_calls[1]["prompt"])
        self.assertEqual(p.events("fresh-rework"), ["round 2: JKS_FRESH_REWORK=1"])

    def test_different_failures_do_not_ask(self):
        p = self.project()
        p.task()
        p.plan(reviewer={"calls": [{"status": {"A1": "fail"}}, {"findings": [Findings.PROVEN]}]})

        p.start()

        self.assertEqual(p.events("same-failure"), [])
        self.assertEqual(p.events("fresh-rework"), [])


class ModelLadder(Base):
    def test_round_n_uses_nth_model_and_last_repeats(self):
        p = self.project()
        p.task(agents={"worker": {"models": "m-one, m-two"}})
        p.plan(reviewer={"calls": [{"status": {"A1": "fail"}}, {"status": {"A1": "fail"}}]})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual([c["model"] for c in p.calls() if c["role"] == "worker"], ["m-one", "m-two", "m-two"])
        self.assertEqual(p.events("round-model"), ["round 1: m-one", "round 2: m-two", "round 3: m-two"])
        self.assertIn("worker (claude, m-two)", out)


class Pickup(Base):
    def test_rerun_with_prior_work_continues_and_review_only_still_works(self):
        p = self.project()
        p.task(limits={"max_rounds": 1})
        p.plan(reviewer={"calls": [{"status": {"A1": "fail"}}]})
        rc, out = p.start()
        self.assertEqual(rc, 4, out)
        self.assertEqual(p.events("pickup"), [])

        p.jks("review", "T-1")
        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer", "reviewer"])
        self.assertEqual(p.events("pickup"), [])

        p.jks("retry", "T-1")
        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        last = p.calls()[-2]
        self.assertEqual(last["role"], "worker")
        self.assertIn("Prior work exists on this branch (1 commits since main, 0 uncommitted files; "
                      "earlier notes: .jks/tasks/T-1/impl-notes.r0.md)", last["prompt"])
        self.assertEqual(p.events("pickup"), ["1 commits since main, 0 uncommitted files"])


class Blocked(Base):
    NOTE = "BLOCKED: need .jks/checks.json because the gate needs a new command\n"

    def questions(self, p):
        return [r["question"] for r in p.rows("SELECT question FROM escalations WHERE task='T-1' ORDER BY id")]

    def test_review_only_continues_a_blocked_ticket_after_a_manual_fix(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"notes": self.NOTE}})
        rc, out = p.start()
        self.assertEqual(rc, 4, out)
        self.assertEqual(p.status(), "needs_you")
        with open(os.path.join(p.wt(), "src", "fix.txt"), "w") as f:
            f.write("manual fix\n")
        sh(["git", "add", "src/fix.txt"], p.wt(), p.env)
        sh(["git", "commit", "-q", "-m", "manual fix"], p.wt(), p.env)

        p.jks("review", "T-1")
        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer"])
        self.assertIn("review only, worker skipped", out)
        self.assertIn("checks (.jks/checks.json)", out)
        self.assertEqual(p.status(), "review")
        self.assertEqual(p.events("done")[-1], "approved in round 1")
        self.assertIn("src/fix.txt", p.read("diff.patch"))

    def test_review_only_rework_round_still_stops_on_a_new_blocked(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"notes": self.NOTE}}, reviewer={"calls": [{"status": {"A1": "fail"}}]})
        p.start()

        p.jks("review", "T-1")
        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer", "worker"])
        self.assertEqual(self.questions(p)[-1], "worker: " + self.NOTE.strip())

    def test_blocked_in_a_normal_run_escalates_with_the_line(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"notes": self.NOTE}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker"])
        self.assertEqual(p.status(), "needs_you")
        self.assertEqual(self.questions(p), ["worker: " + self.NOTE.strip()])

    def test_blocked_in_a_retry_run_escalates_with_the_line(self):
        p = self.project()
        p.task()
        rc, out = p.start()
        self.assertEqual(rc, 0, out)
        p.jks("retry", "T-1")
        p.plan(worker={"default": {"notes": self.NOTE}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer", "worker"])
        self.assertEqual(p.status(), "needs_you")
        self.assertEqual(self.questions(p)[-1], "worker: " + self.NOTE.strip())

    def test_guide_says_review_only_continues_a_blocked_ticket(self):
        with open(os.path.join(ROOT, "docs", "GUIDE.zh-TW.md")) as f:
            guide = f.read()
        limits = guide.split("## 目前的限制", 1)[1]

        self.assertNotIn("BLOCKED", limits)
        row = next(line for line in guide.splitlines() if line.startswith("| 工作者回報 `BLOCKED`"))
        self.assertIn("`jks review <票>`", row)


class Escalations(Base):
    def state(self, p, *args):
        return sh(JKS + ["state", *args], p.repo, p.env)

    def needs_you(self, p, question):
        self.state(p, "task", "set", "proj/T-1", "--force", "--status", "needs_you")
        self.state(p, "escalate", "--project", "proj", "--task", "T-1", "--question", question)

    def test_retry_closes_the_old_question_and_the_panel_shows_the_newest(self):
        p = self.project()
        self.state(p, "task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        self.needs_you(p, "OLD")
        p.jks("retry", "T-1")
        self.needs_you(p, "NEW")

        row = json.loads(p.jks("ui", "snapshot"))["sections"]["needs"]["rows"][0]

        self.assertEqual((row["question"], row["esc_id"]), ("NEW", 2))
        self.assertEqual(p.rows("SELECT id, answer FROM escalations ORDER BY id"),
                         [{"id": 1, "answer": "retried"}, {"id": 2, "answer": None}])
        self.assertEqual(json.loads(p.jks("show", "T-1", "--json"))["escalation"]["question"], "NEW")

    def test_cancel_closes_open_questions(self):
        p = self.project()
        self.state(p, "task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        self.needs_you(p, "Q")

        p.jks("cancel", "T-1")

        self.assertEqual(p.rows("SELECT answer FROM escalations"), [{"answer": "cancelled"}])

    def test_a_new_run_or_an_approval_closes_open_questions(self):
        p = self.project()
        self.state(p, "task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        for status, answer in (("running", "superseded by a new run"), ("review", "superseded by an approval")):
            self.needs_you(p, "Q")

            self.state(p, "task", "set", "proj/T-1", "--force", "--status", status)

            self.assertEqual(p.rows("SELECT answer FROM escalations ORDER BY id DESC LIMIT 1"), [{"answer": answer}])


class Interrupted(Base):
    def test_expired_run_moves_a_running_ticket_to_needs_you_only(self):
        p = self.project()
        st = Escalations.state
        for task, status in (("T-1", "running"), ("T-2", "review")):
            st(self, p, "task", "add", "--project", "proj", "--task", task, "--repo-dir", p.repo)
            st(self, p, "task", "set", f"proj/{task}", "--force", "--status", status)
            st(self, p, "run", "start", "--project", "proj", "--task", task, "--role", "worker", "--kind", "pipeline",
               "--lease-sec=-10")

        p.jks("board")

        self.assertEqual((p.status("T-1"), p.status("T-2")), ("needs_you", "review"))
        q = p.rows("SELECT task, question FROM escalations")
        self.assertEqual([r["task"] for r in q], ["T-1"])
        self.assertIn("run 1 was interrupted", q[0]["question"])
        self.assertIn("jks retry proj/T-1", q[0]["question"])
        p.jks("retry", "T-1")
        self.assertEqual(p.status("T-1"), "queued")
        self.assertEqual(p.rows("SELECT answer FROM escalations"), [{"answer": "retried"}])


class ScopePaths(Base):
    def test_queue_rejects_paths_that_match_everything(self):
        p = self.project()
        p.jks("new", "scoped")
        for bad in ("", " ", ".", "./", "/etc", "src/../..", ".."):
            p.task(scope={"paths": ["src/", bad]})
            r = subprocess.run(JKS + ["queue", "T-1"], cwd=p.repo, env=p.env,
                               capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertIn("match every file or leave the repo", r.stderr, bad)
            self.assertEqual(p.status(), "draft")
        p.task(scope={"paths": ["src/"]})

        p.jks("queue", "T-1")

        self.assertEqual(p.status(), "queued")


class MainCheckoutFiles(Base):
    def test_role_and_settings_come_from_the_main_checkout(self):
        p = self.project()
        role = ".agents/plugins/jks/agents/worker.md"
        settings = ".jks/settings/claude-worker.json"
        p.task(scope={"paths": ["src/", ".agents/", ".jks/"]}, limits={"max_rounds": 2})
        p.plan(worker={"default": {"commit": ["src/app.txt", role, settings]}})
        body = sh(["awk", "f >= 2 { print } /^---$/ { f++ }", role], p.repo).rstrip("\n")

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        calls = p.calls()
        self.assertEqual([c["role"] for c in calls], ["worker", "worker"])
        self.assertTrue(sh(["cat", role], p.wt()).startswith("round 2 "))
        for c in calls:
            self.assertEqual(c["system"], body)
            self.assertEqual(os.path.realpath(c["settings"]), os.path.realpath(os.path.join(p.repo, settings)))


class ReviewerEdits(Base):
    def test_reviewer_changing_a_tracked_file_needs_you(self):
        p = self.project()
        p.task()
        p.plan(reviewer={"default": {"modify": ["src/app.txt"]}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual(p.status(), "needs_you")
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer"])
        q = p.rows("SELECT question FROM escalations")[0]["question"]
        self.assertIn("the reviewer changed tracked files: src/app.txt", q)
        self.assertIn("reviewer edit", sh(["cat", "src/app.txt"], p.wt()))


class CostUnknown(Base):
    def test_cap_without_reported_cost_is_recorded_once(self):
        p = self.project()
        p.task(limits={"max_cost_usd": 5})
        p.plan(worker={"default": {"cost": None}}, reviewer={"default": {"cost": None}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        why = "cost cap $5 cannot be enforced: the claude harness reports no cost for the worker"
        self.assertEqual(p.events("cost-unknown"), [why])
        self.assertIn(why, out)

    def test_no_event_without_a_cap(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"cost": None}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.events("cost-unknown"), [])


class Repeats(Base):
    def test_store_review_reports_checks_and_files_seen_in_two_tickets(self):
        p = self.project()
        st = JKS + ["state"]
        for task, kind, detail in (("T-1", "checks-failed", "round 1: lint test"),
                                   ("T-1", "checks-failed", "round 2: lint"),
                                   ("T-2", "checks-failed", "round 1: lint"),
                                   ("T-3", "checks-failed", "round 1"),
                                   ("T-1", "counted-findings", "src/a.py src/b.py"),
                                   ("T-2", "counted-findings", "src/a.py")):
            sh(st + ["event", "--project", "proj", "--task", task, "--type", kind, "--detail", detail], p.repo, p.env)
        sh(st + ["run", "start", "--project", "proj", "--task", "T-1", "--role", "worker", "--kind", "pipeline"],
           p.repo, p.env)
        sh(st + ["run", "finish", "1", "--result", "approved"], p.repo, p.env)

        snap = json.loads(p.jks("ui", "snapshot", "0"))
        rv = snap["review"]

        self.assertEqual(rv["repeats"], {"checks": [{"name": "lint", "tickets": 2}],
                                         "files": [{"name": "src/a.py", "tickets": 2}]})


class CommandName(Base):
    SUBCOMMANDS = ("start|run-task|role|new|tick|orch|state|task|board|report|answer|queue|cancel|close|prio|"
                   "note|retry|review|tidy|show|ui")

    def run_cli(self, argv, home, cwd=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("JKS_", "TRY_JKS_"))}
        env.update(JKS_HOME=home, TRY_JKS_HOME=home)
        return subprocess.run(argv, cwd=cwd or ROOT, env=env, capture_output=True, text=True, timeout=60)

    def tmpdir(self):
        d = tempfile.mkdtemp(prefix="jks-name-")
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def usage(self, r):
        return [ln for ln in r.stderr.splitlines() if not ln.startswith("JKS_HOME=")]

    def test_try_jks_runs_jks(self):
        home = self.tmpdir()

        board = self.run_cli(["bash", "tests/try-jks.sh", "board"], home)
        helped = self.run_cli(["bash", "tests/try-jks.sh", "help"], home)

        self.assertEqual(board.returncode, 0, board.stderr)
        self.assertIn("ACTIVE RUNS", board.stdout)
        lines = self.usage(helped)
        self.assertEqual(lines[0], "usage: jks <command>")
        self.assertNotRegex("\n".join(lines), r"(^|[\s`'\"])team(\s|$)")

    def test_jks_runs_through_a_symlink_and_the_old_name_is_gone(self):
        home = self.tmpdir()
        other = self.tmpdir()
        os.symlink(os.path.join(PLUGIN, "bin", "jks"), os.path.join(other, "jks"))
        expected = [self.run_cli(JKS + [a], home) for a in ("board", "help")]

        got = [self.run_cli(["bash", os.path.join(other, "jks"), a], home, cwd=other) for a in ("board", "help")]

        for e, g in zip(expected, got):
            self.assertEqual((g.returncode, g.stdout, g.stderr), (e.returncode, e.stdout, e.stderr))
        self.assertIn("ACTIVE RUNS", expected[0].stdout)
        self.assertFalse(os.path.exists(os.path.join(PLUGIN, "bin", "team")))

    def test_kb_subcommand_is_removed(self):
        home = self.tmpdir()

        r = self.run_cli(JKS + ["kb", "search", "foo"], home)

        self.assertEqual(r.returncode, 2)
        self.assertNotIn("kb <", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(PLUGIN, "lib", "jks_kb.py")))

    def test_messages_and_documents_name_jks(self):
        import glob
        import re
        files = (glob.glob(os.path.join(PLUGIN, "lib", "*")) + [os.path.join(PLUGIN, "bin", "jks")]
                 + glob.glob(os.path.join(ROOT, "project-template", "**", "*"), recursive=True)
                 + glob.glob(os.path.join(ROOT, "project-template", ".*", "**", "*"), recursive=True)
                 + glob.glob(os.path.join(ROOT, "herdr-app", "**", "*"), recursive=True)
                 + glob.glob(os.path.join(ROOT, "docs", "*")) + [os.path.join(ROOT, "README.md")])
        old = re.compile(rf"(?<![\w./-])team ({self.SUBCOMMANDS})\b")
        hits = []
        for path in files:
            if not os.path.isfile(path) or path.endswith(".png"):
                continue
            with open(path, encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    if old.search(line):
                        hits.append(f"{os.path.relpath(path, ROOT)}:{n}: {line.strip()[:120]}")

        self.assertEqual(hits, [])

    def test_interrupted_and_not_ready_messages_name_jks(self):
        p = self.project()
        p.jks("new", "draft only")

        r = subprocess.run(JKS + ["queue", "T-1"], cwd=p.repo, env=p.env, capture_output=True, text=True)

        self.assertNotEqual(r.returncode, 0)
        self.assertIn("(jks orch), then run 'jks queue proj/T-1'", r.stderr)

    def guard(self, role, cmd):
        env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
        env["JKS_ROLE"] = role
        hook = os.path.join(ROOT, "project-template", ".agents", "plugins", "jks", "hooks", "pretool-guard.sh")
        r = subprocess.run(["bash", hook], input=json.dumps({"toolCall": {"args": {"CommandLine": cmd}}}),
                           env=env, capture_output=True, text=True)
        return r.stdout

    def test_guard_refuses_jks_to_every_role_but_the_orchestrator(self):
        cmds = ("jks board", "cd src && jks tick", "git status; jks show T-1")

        for role in ("worker", "reviewer"):
            for cmd in cmds:
                self.assertIn('"decision":"deny"', self.guard(role, cmd), (role, cmd))
        for cmd in cmds:
            self.assertEqual(self.guard("orchestrator", cmd), "", cmd)
        self.assertEqual(self.guard("worker", "ls jks-notes.txt"), "")

    def test_settings_deny_jks_and_allow_it_for_the_orchestrator(self):
        settings = os.path.join(ROOT, "project-template", ".jks", "settings")

        def perms(name):
            with open(os.path.join(settings, name)) as f:
                return json.load(f)["permissions"]

        for role in ("reviewer", "worker"):
            c = perms(f"claude-{role}.json")
            self.assertIn("Bash(jks:*)", c["deny"], role)
            self.assertNotIn("Bash(jks:*)", c.get("allow", []), role)
            self.assertNotIn("command(jks)", perms(f"{role}.json").get("allow", []), role)
        self.assertIn("Bash(jks:*)", perms("claude-orchestrator.json")["allow"])
        self.assertIn("command(jks)", perms("orchestrator.json")["allow"])

    def test_branch_state_and_plugin_names(self):
        p = self.project()
        p.task()
        fake_home = self.tmpdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
        env.update(HOME=fake_home)

        rc, out = p.start()
        default = sh([os.path.join(PLUGIN, "bin", "jks-core"), "home"], fake_home, env).strip()

        self.assertEqual(rc, 0, out)
        self.assertEqual(sh(["git", "rev-parse", "--abbrev-ref", "HEAD"], p.wt(), p.env).strip(), "jks/T-1")
        self.assertTrue(p.wt().startswith(os.path.join(p.home, "worktrees")))
        self.assertTrue(os.path.isfile(os.path.join(p.tdir(), "task.json")))
        self.assertEqual(default, os.path.join(fake_home, ".local", "share", "jks"))


class TicketFile(Base):
    WIDEN = {"scope": {"paths": ["src/", "tests/", "other/"]}, "limits": {"max_rounds": 9},
             "agents": {"worker": {"model": "evil-model", "mode": "bypassPermissions"}}}

    def main_copy(self, p):
        with open(os.path.join(p.repo, ".jks", "tasks", "T-1", "task.json")) as f:
            return f.read()

    def test_worker_edit_does_not_change_scope_rounds_or_harness_settings(self):
        p = self.project()
        p.task(limits={"max_rounds": 2}, agents={"worker": {"model": "main-model"}})
        p.plan(worker={"default": {"commit": ["src/app.txt", "other/x.txt"], "task_json": self.WIDEN}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        calls = p.calls()
        self.assertEqual([c["role"] for c in calls], ["worker", "worker"])
        self.assertEqual([c["model"] for c in calls], ["main-model", "main-model"])
        self.assertEqual([c["mode"] for c in calls], ["acceptEdits", "acceptEdits"])
        self.assertIn("round 2/2", out)
        self.assertEqual(p.read("checks/failed.txt").split(), ["scope", "task-json"])
        self.assertIn("Out of scope: other/x.txt", p.read("feedback.md"))
        q = p.rows("SELECT question FROM escalations")[-1]["question"]
        self.assertTrue(q.startswith("not approved after 2 rounds"), q)

    def test_worker_edit_does_not_raise_the_cost_cap(self):
        p = self.project()
        p.task(limits={"max_rounds": 3, "max_cost_usd": 0.9})
        p.plan(worker={"1": {"task_json": {"acceptance": [], "limits": {"max_cost_usd": 100}}}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "worker"])
        self.assertEqual(p.events("checks-failed"), ["round 1: task-json"])
        self.assertEqual(p.rows("SELECT question FROM escalations")[0]["question"],
                         "cost cap reached: $1.00 of $0.9 after worker in round 2; "
                         "raise limits.max_cost_usd or tell the worker what to drop")

    def test_verdict_uses_the_main_checkout_acceptance(self):
        p = self.project()
        p.task()
        rc, out = p.start()
        self.assertEqual(rc, 0, out)
        copy = os.path.join(p.tdir(), "task.json")
        with open(copy) as f:
            spec = json.load(f)
        spec["acceptance"] = []
        with open(copy, "w") as f:
            json.dump(spec, f)

        verdict = sh(["bash", os.path.join(PLUGIN, "lib", "review.sh"), "T-1"], p.wt(),
                     dict(p.env, JKS_PLUGIN_ROOT=PLUGIN)).strip()

        self.assertEqual(verdict, "needs_human")
        self.assertEqual(json.loads(p.read("review.json"))["acceptance"], [])

    def test_changed_worktree_copy_fails_the_gate_and_is_restored(self):
        p = self.project()
        p.task()
        p.plan(worker={"1": {"task_json": {"scope": {"paths": ["src/", "tests/", "other/"]}}}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.events("checks-failed"), ["round 1: task-json"])
        fb = p.read("feedback.md")
        self.assertIn("- .jks/tasks/T-1/task.json differs from the main checkout's copy.", fb)
        self.assertIn("leave .jks/tasks/T-1/task.json alone", fb)
        self.assertEqual(p.read("task.json"), self.main_copy(p))
        self.assertIn("Fix every item in it", p.calls()[1]["prompt"])
        self.assertEqual(p.events("done"), ["approved in round 2"])

    def test_deleted_worktree_copy_fails_the_gate(self):
        p = self.project()
        p.task()
        p.plan(worker={"1": {"task_json": "delete"}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.events("checks-failed"), ["round 1: task-json"])
        self.assertEqual(p.read("task.json"), self.main_copy(p))

    def test_human_edit_to_main_copy_takes_effect_on_review(self):
        p = self.project()
        p.task(limits={"max_rounds": 1})
        p.plan(reviewer={"calls": [{"status": {"A1": "fail"}}]})
        rc, out = p.start()
        self.assertEqual(rc, 4, out)
        p.task(limits={"max_rounds": 1}, acceptance=[{"id": "A1", "text": "works"}, {"id": "A2", "text": "also"}])

        p.jks("review", "T-1")
        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer", "reviewer"])
        self.assertEqual([a["acceptance_id"] for a in json.loads(p.read("review.json"))["acceptance"]], ["A1", "A2"])
        self.assertEqual(p.read("task.json"), self.main_copy(p))

    def test_human_edit_to_main_copy_takes_effect_on_retry(self):
        p = self.project()
        p.task()
        rc, out = p.start()
        self.assertEqual(rc, 0, out)
        p.task(agents={"worker": {"model": "new-model", "mode": "plan"}})

        p.jks("retry", "T-1")
        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        last = p.calls()[-2]
        self.assertEqual((last["role"], last["model"], last["mode"]), ("worker", "new-model", "plan"))


class UnknownMode(Base):
    def test_unknown_worker_mode_is_refused_before_any_model_call(self):
        p = self.project()
        p.task(agents={"worker": {"mode": "yolo"}})

        rc, out = p.start()

        self.assertEqual(rc, 2, out)
        self.assertIn("agents.worker.mode 'yolo' is not a mode the claude harness knows", out)
        self.assertEqual(p.calls(), [])

    def test_unknown_reviewer_mode_is_refused_before_the_worker_runs(self):
        p = self.project()
        p.task(agents={"worker": {"mode": "bypassPermissions"}, "reviewer": {"mode": "accept-edits"}})

        rc, out = p.start()

        self.assertEqual(rc, 2, out)
        self.assertIn("agents.reviewer.mode 'accept-edits'", out)
        self.assertEqual(p.calls(), [])

    def test_mode_is_checked_against_the_chosen_adapter(self):
        p = self.project()
        p.task(agents={"worker": {"harness": "codex", "model": "m", "mode": "acceptEdits"}})

        rc, out = p.start()

        self.assertEqual(rc, 2, out)
        self.assertIn("agents.worker.mode 'acceptEdits' is not a mode the codex harness knows", out)
        self.assertEqual(p.calls(), [])

    def test_known_mode_is_passed_through(self):
        p = self.project()
        p.task(agents={"worker": {"mode": "bypassPermissions"}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.calls()[0]["mode"], "bypassPermissions")

    def test_reviewer_with_unknown_mode_is_refused(self):
        p = self.project()
        p.task(agents={"reviewer": {"model": "m", "mode": "yolo"}})

        rc, out = p.start()

        self.assertEqual(rc, 2, out)
        self.assertIn("agents.reviewer.mode 'yolo'", out)
        self.assertEqual(p.calls(), [])

    def test_role_subcommand_is_removed(self):
        p = self.project()

        r = subprocess.run(JKS + ["role", "design", "T-1"], cwd=p.repo, env=p.env, capture_output=True, text=True)

        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("usage: jks <command>", r.stderr)


class ReviewHardening(Base):
    def test_utf8_paths_pass_scope_and_are_scanned_for_secrets(self):
        p = self.project()
        p.task(limits={"max_rounds": 1})
        p.plan(worker={"default": {"commit": ["src/設定.py"]}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)

        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        p2 = self.project()
        p2.task(limits={"max_rounds": 1})
        p2.plan(worker={"default": {"test_file": {"path": "src/設定.py", "content": f"k = '{key}'\n"}}})

        rc2, out2 = p2.start()

        self.assertEqual(rc2, 4, out2)
        self.assertIn("secrets", p2.read("checks/failed.txt").split())
        self.assertNotIn("scope", p2.read("checks/failed.txt").split())
        self.assertIn("Possible secret in src/設定.py", p2.read("checks.feedback.md"))

    def test_scope_blocks_git_mv_from_outside_and_enforces_path_boundaries(self):
        p = self.project()
        with open(os.path.join(p.repo, "outside.txt"), "w") as f:
            f.write("original\n")
        sh(["git", "add", "outside.txt"], p.repo, p.env)
        sh(["git", "commit", "-q", "-m", "add outside"], p.repo, p.env)
        p.task(scope={"paths": ["src/"]}, limits={"max_rounds": 1})
        p.plan(worker={"default": {"commit": [], "mv": [("outside.txt", "src/moved.txt")]}})

        rc, out = p.start()

        self.assertEqual(rc, 4, out)
        self.assertIn("scope", p.read("checks/failed.txt").split())
        self.assertIn("Out of scope: outside.txt", p.read("checks.feedback.md"))

        p2 = self.project()
        p2.task(scope={"paths": ["lib", "README.md"]}, limits={"max_rounds": 1})
        p2.plan(worker={"default": {"commit": ["lib_x.sh", "README.md.bak"]}})

        rc2, out2 = p2.start()

        self.assertEqual(rc2, 4, out2)
        fb = p2.read("checks.feedback.md")
        self.assertIn("Out of scope: lib_x.sh", fb)
        self.assertIn("Out of scope: README.md.bak", fb)

        p3 = self.project()
        p3.task(scope={"paths": ["lib", "README.md"]}, limits={"max_rounds": 1})
        p3.plan(worker={"default": {"commit": ["lib/a.sh", "README.md"]}})

        rc3, out3 = p3.start()

        self.assertEqual(rc3, 0, out3)

    def test_fail_first_temp_worktree_is_cleaned_up_on_sigterm(self):
        p = self.project(tests={"paths": ["tests/"], "run": "sleep 30"})
        p.task(limits={"max_rounds": 1})
        wt = os.path.join(p.home, "worktrees", "proj", "T-1")
        sh(["git", "worktree", "add", "-q", "-b", "jks/T-1", wt, "main"], p.repo, p.env)
        tdir = os.path.join(wt, ".jks", "tasks", "T-1")
        os.makedirs(tdir, exist_ok=True)
        shutil.copy(os.path.join(p.repo, ".jks", "tasks", "T-1", "task.json"), os.path.join(tdir, "task.json"))
        with open(os.path.join(tdir, "impl-notes.md"), "w") as f:
            f.write("# notes\n")
        os.makedirs(os.path.join(wt, "tests"), exist_ok=True)
        with open(os.path.join(wt, "tests", "t.py"), "w") as f:
            f.write("assert True\n")
        sh(["git", "add", "tests/t.py"], wt, p.env)
        sh(["git", "commit", "-q", "-m", "add test"], wt, p.env)
        env = dict(p.env, JKS_PLUGIN_ROOT=PLUGIN)

        proc = subprocess.Popen(["bash", os.path.join(PLUGIN, "lib", "checks.sh"), "T-1"], cwd=wt, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        temp_wt = None
        try:
            deadline = time.time() + 10.0
            while time.time() < deadline:
                wts = sh(["git", "worktree", "list", "--porcelain"], wt, env)
                found = [ln.split(" ", 1)[1] for ln in wts.splitlines()
                         if ln.startswith("worktree ") and ln.endswith("/base")]
                if found:
                    temp_wt = found[0]
                    break
                time.sleep(0.05)
            self.assertIsNotNone(temp_wt)
            proc.terminate()
            proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        remaining = sh(["git", "worktree", "list", "--porcelain"], wt, env)
        self.assertNotIn(temp_wt, remaining)
        self.assertFalse(os.path.exists(os.path.dirname(temp_wt)))

    def test_non_object_task_json_fails_queue_cleanly_without_traceback(self):
        p = self.project()
        p.jks("new", "bad json")
        tpath = os.path.join(p.repo, ".jks", "tasks", "T-1", "task.json")
        with open(tpath, "w") as f:
            f.write("[]\n")

        r = subprocess.run(JKS + ["queue", "T-1"], cwd=p.repo, env=p.env, capture_output=True, text=True)

        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("must be a JSON object", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_agy_schema_retry_deduplicates_conversation_and_sums_usage(self):
        p = self.project()
        fake_bin = os.path.join(p.tmp, "fake-agy-bin")
        os.makedirs(fake_bin)
        calls_file = os.path.join(p.tmp, "agy-calls.jsonl")
        fake_agy = os.path.join(fake_bin, "agy")
        with open(fake_agy, "w") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "argv = sys.argv[1:]\n"
                "convs = [argv[i+1] for i in range(len(argv)-1) if argv[i] == '--conversation']\n"
                "cf = os.environ['CALLS_FILE']\n"
                "n = sum(1 for _ in open(cf)) if os.path.exists(cf) else 0\n"
                "with open(cf, 'a') as out:\n"
                "    out.write(json.dumps({'argv': argv, 'convs': convs}) + '\\n')\n"
                "if n == 0:\n"
                "    print(json.dumps({'status': 'SUCCESS', 'structured_output': None, 'response': 'prose',\n"
                "                      'conversation_id': 'c-1', 'cost_usd': 0.4,\n"
                "                      'usage': {'input_tokens': 100, 'cache_read_tokens': 20, 'output_tokens': 30}}))\n"
                "else:\n"
                "    print(json.dumps({'status': 'SUCCESS', 'structured_output': {'ok': True},\n"
                "                      'conversation_id': 'c-1', 'cost_usd': 0.1,\n"
                "                      'usage': {'input_tokens': 50, 'cache_read_tokens': 10, 'output_tokens': 15}}))\n"
            )
        os.chmod(fake_agy, 0o755)
        schema = os.path.join(p.tmp, "s.json")
        with open(schema, "w") as f:
            f.write('{"type":"object"}\n')
        raw = os.path.join(p.tmp, "out.json")
        env = dict(p.env, PATH=f"{fake_bin}:{p.env['PATH']}", JKS_PLUGIN_ROOT=PLUGIN, CALLS_FILE=calls_file)
        script = f'. "{PLUGIN}/lib/common.sh"; agy_run reviewer m "hello" "{raw}" "{schema}" "c-0"'

        r = subprocess.run(["bash", "-c", script], cwd=p.repo, env=env, capture_output=True, text=True)

        self.assertEqual(r.returncode, 0, r.stderr)
        with open(calls_file) as f:
            calls = [json.loads(ln) for ln in f]
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["convs"], ["c-0"])
        self.assertEqual(calls[1]["convs"], ["c-1"])
        with open(raw) as f:
            out = json.load(f)
        self.assertEqual(out["structured_output"], {"ok": True})
        self.assertAlmostEqual(out["cost_usd"], 0.5)
        self.assertEqual(out["tokens_in"], 180)
        self.assertEqual(out["tokens_out"], 45)

    def test_overview_review_excludes_paused_and_interrupted_from_failed_and_handles_dst(self):
        p = self.project()
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        p.jks("task", "add", "--project", "proj", "--task", "T-2", "--repo-dir", p.repo)
        db = sqlite3.connect(os.path.join(p.home, "state.db"))
        now = int(time.time())
        rows = [
            ("proj", "T-1", "worker", "pipeline", 1, "paused", now - 600, now, now - 500, "paused", 0.40),
            ("proj", "T-1", "worker", "pipeline", 1, "interrupted", now - 400, now, now - 300, "lease expired", 0.20),
            ("proj", "T-1", "worker", "pipeline", 1, "done", now - 200, now, now - 100, "approved", 0.50),
            ("proj", "T-2", "worker", "pipeline", 1, "done", now - 150, now, now - 50, "needs_human", 0.30),
        ]
        db.executemany(
            "INSERT INTO runs(project, task, role, kind, round, state, started_at, lease_until, ended_at, result, cost_usd)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        db.commit()
        db.close()

        snap = json.loads(p.jks("ui", "snapshot", "0"))
        rv = snap["review"]

        self.assertEqual(rv["tot"]["done"], 1)
        self.assertEqual(rv["tot"]["failed"], 1)
        self.assertAlmostEqual(rv["tot"]["cost"], 1.40)
        self.assertEqual((rv["projects"][0]["first"], rv["projects"][0]["done"]), (1, 1))

        # DST spring-forward check in America/New_York: 2026-03-08 02:00 jumps to 03:00 (23h day).
        # 2026-03-07 23:30 EST (1772944200) is only 23h before 2026-03-08 23:30 EDT (1773027000)
        # but must fall in yesterday's bucket daily[-2], not today's daily[-1].
        dst_home = os.path.join(p.tmp, "dst-home")
        os.makedirs(dst_home)
        dst_db = os.path.join(dst_home, "state.db")
        db2 = sqlite3.connect(dst_db)
        db2.execute("CREATE TABLE runs(project TEXT, task TEXT, role TEXT, kind TEXT, round INT, state TEXT, "
                    "started_at INT, lease_until INT, ended_at INT, result TEXT, cost_usd REAL)")
        db2.execute("INSERT INTO runs VALUES ('p','T-1','w','p',1,'done',1772944000,1772944200,1772944200,'approved',0.1)")
        db2.commit()
        db2.close()
        env = dict(p.env, JKS_HOME=dst_home, TZ="America/New_York")
        dst_snap = json.loads(sh(JKS + ["ui", "snapshot", "3", "--now", "1773027000"], p.repo, env))
        self.assertEqual(dst_snap["review"]["daily"][-2:], [1, 0])

    def test_install_sh_validates_herdr_app_work_body_and_resolves_relative_home(self):
        p = self.project()
        inst = os.path.join(ROOT, "herdr-app", "install.sh")
        app = os.path.join(p.tmp, "herdr-app-home")
        os.makedirs(os.path.join(app, "layouts"))
        fake_bin = os.path.join(p.tmp, "bin")
        os.makedirs(fake_bin)
        fake_ha = os.path.join(fake_bin, "herdr-app")
        with open(fake_ha, "w") as f:
            f.write(
                "#!/usr/bin/env bash\n"
                "case $1 in\n"
                "  --version) [ \"${FAIL_VER:-}\" = 1 ] && exit 1; echo 'herdr-app 1.2.3' ;;\n"
                "  check) [ \"${FAIL_CHK:-}\" = 1 ] && exit 1; exit 0 ;;\n"
                "esac\n"
            )
        os.chmod(fake_ha, 0o755)
        env = dict(p.env, PATH=f"{fake_bin}:{p.env['PATH']}", HERDR_APP_HOME=app)

        # Missing work-body fails and does not print installed or create jks.json.
        with open(os.path.join(app, "layouts", "main.json"), "w") as f:
            json.dump({"id": "root", "children": []}, f)
        r1 = subprocess.run(["bash", inst, "--repo", p.repo, "--home", "./rel-home"],
                            cwd=p.tmp, env=env, capture_output=True, text=True)
        self.assertNotEqual(r1.returncode, 0)
        self.assertNotIn("installed", r1.stdout)
        self.assertFalse(os.path.exists(os.path.join(app, "layouts", "jks.json")))

        # Valid main.json with failing herdr-app --version or check fails without writing jks.json.
        with open(os.path.join(app, "layouts", "main.json"), "w") as f:
            json.dump({"id": "root", "children": [{"id": "work-body", "children": []}]}, f)
        r2 = subprocess.run(["bash", inst, "--repo", p.repo, "--home", "./rel-home"],
                            cwd=p.tmp, env=dict(env, FAIL_VER="1"), capture_output=True, text=True)
        self.assertNotEqual(r2.returncode, 0)
        self.assertNotIn("installed", r2.stdout)
        r3 = subprocess.run(["bash", inst, "--repo", p.repo, "--home", "./rel-home"],
                            cwd=p.tmp, env=dict(env, FAIL_CHK="1"), capture_output=True, text=True)
        self.assertNotEqual(r3.returncode, 0)
        self.assertNotIn("installed", r3.stdout)
        self.assertFalse(os.path.exists(os.path.join(app, "layouts", "jks.json")))

        # Valid install resolves relative --home to an absolute path.
        r4 = subprocess.run(["bash", inst, "--repo", p.repo, "--home", "./rel-home"],
                            cwd=p.tmp, env=env, capture_output=True, text=True)
        self.assertEqual(r4.returncode, 0, r4.stderr)
        self.assertIn("installed", r4.stdout)
        with open(os.path.join(app, "layouts", "jks.json")) as f:
            layout = json.load(f)
        centre = layout["children"][0]["children"][0]
        self.assertEqual(os.path.realpath(centre["content"]["props"]["env"]["JKS_HOME"]),
                         os.path.realpath(os.path.join(p.tmp, "rel-home")))
        self.assertTrue(os.path.isabs(centre["content"]["props"]["env"]["JKS_HOME"]))


class GuideTicketFile(unittest.TestCase):
    def test_guide_says_task_json_comes_from_the_main_checkout(self):
        with open(os.path.join(ROOT, "docs", "GUIDE.zh-TW.md")) as f:
            section = f.read().split("### task.json", 1)[1].split("### checks.json", 1)[0]

        self.assertIn("主 checkout 的 `.jks/tasks/<票號>/task.json`", section)
        self.assertIn("worktree 裡那份被改動，腳本關卡會以 `task-json` 失敗退回", section)


if __name__ == "__main__":
    unittest.main()
