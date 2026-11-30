import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JKS, PLUGIN, ROOT, STUB_BIN, sh  # noqa: E402

TEMPLATE = os.path.join(ROOT, "project-template")


class Repos:
    """One JKS_HOME, a repository 'api' with its jks files inside and a repository 'web' that keeps them outside."""

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="jks-feature-")
        self.home = os.path.join(self.tmp, "home")
        self.stub = os.path.join(self.tmp, "stub")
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
        self.api = self.repo("api", inside=True)
        self.web = self.repo("web", inside=False)

    def repo(self, name, inside):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(path, "src"))
        open(os.path.join(path, "src", ".keep"), "w").close()
        sh(["git", "init", "-q", "-b", "main"], path, self.env)
        if inside:
            for d in (".jks", ".agents"):
                shutil.copytree(os.path.join(TEMPLATE, d), os.path.join(path, d))
            with open(os.path.join(path, ".jks", "checks.json"), "w") as f:
                json.dump({"commands": [{"name": "ok", "run": "true"}]}, f)
        sh(["git", "add", "-A"], path, self.env)
        sh(["git", "commit", "-q", "-m", "init"], path, self.env)
        if not inside:
            self.ok("setup", "--repo", path)
            with open(os.path.join(self.home, "projects", name, "checks.json"), "w") as f:
                json.dump({"commands": [{"name": "ok", "run": "true"}]}, f)
        return path

    def run(self, *args, cwd=None):
        r = subprocess.run(JKS + list(args), cwd=cwd or self.tmp, env=self.env, capture_output=True, text=True,
                           timeout=120)
        return r.returncode, r.stdout + r.stderr

    def ok(self, *args, cwd=None):
        rc, out = self.run(*args, cwd=cwd)
        if rc != 0:
            raise AssertionError(f"jks {' '.join(args)} exited {rc}: {out}")
        return out

    def ticket_file(self, project, task="T-1"):
        if project == "api":
            return os.path.join(self.api, ".jks", "tasks", task, "task.json")
        return os.path.join(self.home, "projects", project, "tasks", task, "task.json")

    def ticket(self, project):
        out = self.ok("new", f"{project} side", "--repo", os.path.join(self.tmp, project))
        task = out.split()[0].split("/")[1]
        path = self.ticket_file(project, task)
        with open(path) as f:
            spec = json.load(f)
        spec.update(scope={"paths": ["src/"]}, acceptance=[{"id": "A1", "text": "works"}])
        with open(path, "w") as f:
            json.dump(spec, f)
        return f"{project}/{task}"

    def contract(self, name="contract", files=None):
        root = os.path.join(self.tmp, name)
        for rel, text in (files or {"api.json": '{"user": "string"}\n'}).items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        return root

    def show(self, feature="F-1"):
        return json.loads(self.ok("feature", "show", feature, "--json"))

    def members(self, feature="F-1"):
        return {m["ref"]: m for m in self.show(feature)["members"]}

    def status(self, ref):
        return json.loads(self.ok("show", ref, "--json"))["task"]["status"]

    def events(self, ref, kind):
        return [e["detail"] for e in json.loads(self.ok("show", ref, "--json"))["events"] if e["type"] == kind]

    def plan(self, worker=None, reviewer=None):
        for name, data in (("worker", worker), ("reviewer", reviewer)):
            if data is not None:
                with open(os.path.join(self.stub, f"{name}.json"), "w") as f:
                    json.dump(data, f)

    def calls(self):
        try:
            with open(os.path.join(self.stub, "calls.jsonl")) as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def tdir(self, ref):
        project, task = ref.split("/")
        return os.path.join(self.home, "worktrees", project, task, ".jks", "tasks", task)

    def read(self, ref, name):
        with open(os.path.join(self.tdir(ref), name)) as f:
            return f.read()

    def tree(self, root):
        out = {}
        for d, _, files in os.walk(root):
            for name in files:
                with open(os.path.join(d, name)) as f:
                    out[os.path.relpath(os.path.join(d, name), root)] = f.read()
        return out

    def cleanup(self):
        for d, dirs, files in os.walk(self.tmp):
            for name in files:
                try:
                    os.chmod(os.path.join(d, name), 0o644)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)


class FeatureBase(unittest.TestCase):
    def repos(self):
        r = Repos()
        self.addCleanup(r.cleanup)
        return r


class Record(FeatureBase):
    def test_new_prints_the_id_and_stores_the_feature(self):
        r = self.repos()

        first = r.ok("feature", "new", "Login")
        second = r.ok("feature", "new", "Logout")

        self.assertEqual((first.strip(), second.strip()), ("F-1", "F-2"))
        d = r.show("F-1")
        self.assertEqual((d["id"], d["title"], d["status"], d["hash"], d["members"]), ("F-1", "Login", "draft", None, []))

    def test_add_takes_tickets_from_any_project_and_refuses_a_second_feature(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        r.ok("feature", "new", "Other")
        api, web = r.ticket("api"), r.ticket("web")

        r.ok("feature", "add", "F-1", api)
        r.ok("feature", "add", "F-1", web)
        again = r.ok("feature", "add", "F-1", api)
        rc, out = r.run("feature", "add", "F-2", api)

        self.assertEqual(rc, 3, out)
        self.assertIn("api/T-1 already belongs to feature F-1", out)
        self.assertIn("api/T-1 in F-1", again)
        self.assertEqual(sorted(r.members("F-1")), ["api/T-1", "web/T-1"])
        self.assertEqual(r.members("F-2"), {})

    def test_add_refuses_unknown_feature_or_ticket(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        api = r.ticket("api")

        rc1, out1 = r.run("feature", "add", "F-9", api)
        rc2, out2 = r.run("feature", "add", "F-1", "api/T-9")

        self.assertEqual(rc1, 2, out1)
        self.assertIn("no feature F-9", out1)
        self.assertEqual(rc2, 2, out2)
        self.assertIn("no task api/T-9", out2)


class Snapshot(FeatureBase):
    def test_snapshot_copies_files_and_directories_and_show_lists_them(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        api = r.ticket("api")
        r.ok("feature", "add", "F-1", api)
        spec = r.contract("spec", {"openapi.yaml": "paths: {}\n"})
        schemas = r.contract("schemas", {"user.json": "{}\n", "deep/role.json": "[]\n"})

        out = r.ok("feature", "snapshot", "F-1", os.path.join(spec, "openapi.yaml"), schemas)

        d = r.show()
        self.assertEqual(d["contract_dir"], os.path.join(r.home, "features", "F-1", "contract"))
        self.assertEqual(r.tree(d["contract_dir"]), {"openapi.yaml": "paths: {}\n", "schemas/user.json": "{}\n",
                                                     "schemas/deep/role.json": "[]\n"})
        self.assertEqual(d["files"], ["openapi.yaml", "schemas/deep/role.json", "schemas/user.json"])
        self.assertRegex(d["hash"], r"^[0-9a-f]{64}$")
        self.assertIn(d["hash"], out)
        text = r.ok("feature", "show", "F-1")
        self.assertIn(f"contract {d['hash']}", text)
        for name in d["files"]:
            self.assertIn(name, text)
        self.assertRegex(text, r"api/T-1\s+draft")

    def test_new_snapshot_replaces_the_previous_one(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        old = r.contract("v1", {"a.json": "1\n", "b.json": "2\n"})
        new = r.contract("v2", {"c.json": "3\n"})
        r.ok("feature", "snapshot", "F-1", os.path.join(old, "a.json"), os.path.join(old, "b.json"))

        r.ok("feature", "snapshot", "F-1", os.path.join(new, "c.json"))

        self.assertEqual(r.tree(r.show()["contract_dir"]), {"c.json": "3\n"})
        self.assertEqual(r.show()["files"], ["c.json"])

    def test_hash_depends_only_on_relative_paths_and_contents(self):
        r = self.repos()
        for n in range(1, 5):
            r.ok("feature", "new", f"f{n}")
        a = r.contract("one/contract", {"api.json": "{}\n", "x/y.txt": "y\n"})
        b = r.contract("two/elsewhere/contract", {"x/y.txt": "y\n", "api.json": "{}\n"})
        os.utime(os.path.join(b, "api.json"), (1, 1))
        os.chmod(os.path.join(b, "api.json"), 0o600)
        c = r.contract("three/contract", {"api.json": "{ }\n", "x/y.txt": "y\n"})
        d = r.contract("four/contract", {"api2.json": "{}\n", "x/y.txt": "y\n"})

        for n, src in ((1, a), (2, b), (3, c), (4, d)):
            r.ok("feature", "snapshot", f"F-{n}", src)

        hashes = [r.show(f"F-{n}")["hash"] for n in range(1, 5)]
        self.assertEqual(hashes[0], hashes[1])
        self.assertNotEqual(hashes[0], hashes[2])
        self.assertNotEqual(hashes[0], hashes[3])

    def test_snapshot_refuses_a_missing_path_and_keeps_the_old_one(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        src = r.contract()
        r.ok("feature", "snapshot", "F-1", src)
        before = r.show()["hash"]

        rc, out = r.run("feature", "snapshot", "F-1", os.path.join(r.tmp, "nope.json"))

        self.assertEqual(rc, 2, out)
        self.assertEqual(r.show()["hash"], before)
        self.assertEqual(r.tree(r.show()["contract_dir"]), {"contract/api.json": '{"user": "string"}\n'})


class NoSnapshot(FeatureBase):
    def test_member_cannot_be_queued_or_started_without_a_snapshot(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        api = r.ticket("api")
        r.ok("feature", "add", "F-1", api)

        rc_q, out_q = r.run("queue", api)
        rc_s, out_s = r.run("start", "T-1", cwd=r.api)

        for rc, out in ((rc_q, out_q), (rc_s, out_s)):
            self.assertNotEqual(rc, 0, out)
            self.assertIn("feature F-1", out)
            self.assertIn("jks feature snapshot F-1 <file or directory>...", out)
        self.assertEqual(rc_s, 2)
        self.assertEqual(r.status(api), "draft")
        self.assertEqual(r.calls(), [])
        self.assertFalse(os.path.exists(os.path.join(r.home, "worktrees", "api", "T-1")))

    def test_queue_works_once_the_snapshot_exists(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        web = r.ticket("web")
        r.ok("feature", "add", "F-1", web)
        r.ok("feature", "snapshot", "F-1", r.contract())

        r.ok("queue", web)

        self.assertEqual(r.status(web), "queued")

    def test_ticket_outside_a_feature_is_not_affected(self):
        r = self.repos()
        api = r.ticket("api")

        r.ok("queue", api)

        self.assertEqual(r.status(api), "queued")


class Run(FeatureBase):
    def member(self, project="api"):
        r = self.repos()
        r.ok("feature", "new", "Login")
        ref = r.ticket(project)
        r.ok("feature", "add", "F-1", ref)
        r.ok("feature", "snapshot", "F-1", r.contract())
        return r, ref

    def test_copy_is_present_and_named_in_both_prompts(self):
        r, ref = self.member()
        h = r.show()["hash"]

        rc, out = r.run("start", "T-1", cwd=r.api)

        self.assertEqual(rc, 0, out)
        calls = r.calls()
        self.assertEqual([c["role"] for c in calls], ["worker", "reviewer"])
        for c in calls:
            self.assertEqual(c["contract"], {"contract/api.json": '{"user": "string"}\n'})
            self.assertIn(".jks/tasks/T-1/contract/", c["prompt"])
            self.assertIn(f"feature F-1", c["prompt"])
            self.assertIn(h[:12], c["prompt"])
        self.assertIn("your work must conform to it", calls[0]["prompt"])
        self.assertIn("The change must conform to it", calls[1]["prompt"])
        copy = os.path.join(r.tdir(ref), "contract", "contract", "api.json")
        self.assertFalse(os.stat(copy).st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))

    def test_added_file_in_the_copy_fails_the_gate_and_is_restored(self):
        r, ref = self.member()
        r.plan(worker={"1": {"write": {".jks/tasks/T-1/contract/extra.json": "{}\n"}}})

        rc, out = r.run("start", "T-1", cwd=r.api)

        self.assertEqual(rc, 0, out)
        self.assertEqual(r.events(ref, "checks-failed"), ["round 1: contract"])
        fb = r.read(ref, "feedback.md")
        self.assertIn(".jks/tasks/T-1/contract/ differs from the contract snapshot of feature F-1", fb)
        self.assertIn("restored before the next round", fb)
        self.assertEqual(r.calls()[1]["contract"], {"contract/api.json": '{"user": "string"}\n'})
        self.assertEqual(r.tree(os.path.join(r.tdir(ref), "contract")), {"contract/api.json": '{"user": "string"}\n'})
        self.assertEqual(r.status(ref), "review")

    def test_edited_file_in_the_copy_fails_the_gate_in_the_outside_layout(self):
        r, ref = self.member("web")
        r.plan(worker={"1": {"write": {".jks/tasks/T-1/contract/contract/api.json": "{}\n"}}})

        rc, out = r.run("start", "T-1", cwd=r.web)

        self.assertEqual(rc, 0, out)
        self.assertEqual(r.events(ref, "checks-failed"), ["round 1: contract"])
        self.assertEqual(r.read(ref, "contract/contract/api.json"), '{"user": "string"}\n')

    def test_ticket_outside_a_feature_gets_no_contract(self):
        r = self.repos()
        r.ticket("api")

        rc, out = r.run("start", "T-1", cwd=r.api)

        self.assertEqual(rc, 0, out)
        for c in r.calls():
            self.assertIsNone(c["contract"])
            self.assertNotIn("contract", c["prompt"])


class Stale(FeatureBase):
    def test_approval_records_the_hash_and_a_new_snapshot_marks_it_stale_until_re_reviewed(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        api = r.ticket("api")
        r.ok("feature", "add", "F-1", api)
        r.ok("feature", "snapshot", "F-1", r.contract())
        old = r.show()["hash"]
        rc, out = r.run("start", "T-1", cwd=r.api)
        self.assertEqual(rc, 0, out)
        self.assertEqual(r.members()[api]["approved_hash"], old)
        self.assertEqual(r.members()[api]["state"], "approved")

        snap = r.ok("feature", "snapshot", "F-1", r.contract("v2", {"api.json": '{"user": "int"}\n'}))
        new = r.show()["hash"]
        text = r.ok("feature", "show", "F-1")

        self.assertNotEqual(old, new)
        self.assertIn("now stale: api/T-1", snap)
        self.assertEqual(r.members()[api]["state"], "stale")
        self.assertIn(f"STALE: approved against {old[:12]}, contract is now {new[:12]}", text)
        self.assertEqual(r.show()["status"], "building")

        r.ok("review", api)
        rc, out = r.run("start", "T-1", cwd=r.api)

        self.assertEqual(rc, 0, out)
        calls = r.calls()
        self.assertEqual([c["role"] for c in calls], ["worker", "reviewer", "reviewer"])
        self.assertIn(new[:12], calls[-1]["prompt"])
        self.assertEqual(calls[-1]["contract"], {"v2/api.json": '{"user": "int"}\n'})
        self.assertEqual(r.members()[api]["approved_hash"], new)
        self.assertEqual(r.members()[api]["state"], "approved")
        self.assertEqual(r.show()["status"], "ready")

    def test_closed_member_approved_against_the_old_hash_can_be_re_reviewed(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        web = r.ticket("web")
        r.ok("feature", "add", "F-1", web)
        r.ok("feature", "snapshot", "F-1", r.contract())
        rc, out = r.run("start", "T-1", cwd=r.web)
        self.assertEqual(rc, 0, out)
        r.ok("close", web)
        rc, out = r.run("review", web)
        self.assertEqual(rc, 3, out)
        self.assertIn("cannot go from done to queued", out)
        r.ok("feature", "snapshot", "F-1", r.contract("v2", {"api.json": "2\n"}))
        self.assertEqual(r.members()[web]["state"], "stale")
        self.assertEqual(r.show()["status"], "building")

        r.ok("review", web)
        rc, out = r.run("start", "T-1", cwd=r.web)

        self.assertEqual(rc, 0, out)
        self.assertEqual([c["role"] for c in r.calls()], ["worker", "reviewer", "reviewer"])
        self.assertEqual(r.calls()[-1]["contract"], {"v2/api.json": "2\n"})
        self.assertEqual(r.members()[web]["approved_hash"], r.show()["hash"])
        self.assertEqual(r.status(web), "review")
        self.assertEqual(r.show()["status"], "ready")

    def test_re_review_runs_the_gate_against_the_new_snapshot(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        web = r.ticket("web")
        r.ok("feature", "add", "F-1", web)
        r.ok("feature", "snapshot", "F-1", r.contract())
        rc, out = r.run("start", "T-1", cwd=r.web)
        self.assertEqual(rc, 0, out)
        r.ok("feature", "snapshot", "F-1", r.contract("v2", {"api.json": "2\n"}))

        r.ok("review", web)
        rc, out = r.run("start", "T-1", cwd=r.web)

        self.assertEqual(rc, 0, out)
        self.assertIn("checks", out)
        self.assertEqual(r.read(web, "checks/failed.txt"), "")
        self.assertEqual(r.tree(os.path.join(r.tdir(web), "contract")), {"v2/api.json": "2\n"})
        self.assertEqual(r.members()[web]["approved_hash"], r.show()["hash"])


class Status(FeatureBase):
    def state(self, r, *args):
        return r.ok("state", *args)

    def test_status_is_computed_from_members_and_hash_and_close_needs_ready(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        self.assertEqual(r.show()["status"], "draft")
        api, web = r.ticket("api"), r.ticket("web")
        r.ok("feature", "add", "F-1", api)
        r.ok("feature", "add", "F-1", web)
        self.assertEqual(r.show()["status"], "draft")
        rc, out = r.run("feature", "close", "F-1")
        self.assertEqual(rc, 3, out)
        self.assertIn("F-1 is draft, not ready", out)

        r.ok("feature", "snapshot", "F-1", r.contract())
        h = r.show()["hash"]
        self.assertEqual(r.show()["status"], "building")

        self.state(r, "task", "set", web, "--force", "--status", "needs_you")
        self.assertEqual(r.show()["status"], "needs_you")

        for ref in (api, web):
            self.state(r, "task", "set", ref, "--force", "--status", "review")
            self.state(r, "feature", "approved", ref, "--hash", h)
        self.assertEqual(r.show()["status"], "ready")

        self.state(r, "feature", "approved", web, "--hash", "0" * 64)
        self.assertEqual(r.show()["status"], "building")
        rc, out = r.run("feature", "close", "F-1")
        self.assertEqual(rc, 3, out)
        self.assertIn("F-1 is building, not ready", out)

        self.state(r, "feature", "approved", web, "--hash", h)
        r.ok("feature", "close", "F-1")
        self.assertEqual(r.show()["status"], "done")
        self.assertIn("F-1", r.ok("feature", "list"))

    def test_member_running_or_approved_against_nothing_keeps_it_building(self):
        r = self.repos()
        r.ok("feature", "new", "Login")
        api = r.ticket("api")
        r.ok("feature", "add", "F-1", api)
        r.ok("feature", "snapshot", "F-1", r.contract())

        self.state(r, "task", "set", api, "--force", "--status", "review")

        self.assertEqual(r.members()[api]["state"], "review")
        self.assertEqual(r.show()["status"], "building")


class TwoRepositories(FeatureBase):
    def test_feature_from_new_to_closed_across_an_inside_and_an_outside_repository(self):
        r = self.repos()
        self.assertEqual(r.ok("feature", "new", "Login").strip(), "F-1")
        api, web = r.ticket("api"), r.ticket("web")
        r.ok("feature", "add", "F-1", api)
        r.ok("feature", "add", "F-1", web)
        rc, out = r.run("queue", api)
        self.assertEqual(rc, 3, out)

        r.ok("feature", "snapshot", "F-1", r.contract())
        h1 = r.show()["hash"]
        r.ok("queue", api)
        r.ok("queue", web)
        for _ in range(2):
            rc, out = r.run("tick")
            self.assertEqual(rc, 0, out)
            self.assertIn("APPROVED", out)
        self.assertEqual({m["state"] for m in r.members().values()}, {"approved"})
        self.assertEqual({m["approved_hash"] for m in r.members().values()}, {h1})
        self.assertEqual(r.show()["status"], "ready")
        for ref in (api, web):
            self.assertEqual(r.tree(os.path.join(r.tdir(ref), "contract")), {"contract/api.json": '{"user": "string"}\n'})
        self.assertEqual(sh(["git", "status", "--porcelain"], r.web, r.env), "")
        self.assertEqual(sh(["git", "status", "--porcelain"], r.api, r.env), "")

        r.ok("feature", "snapshot", "F-1", r.contract("v2", {"api.json": '{"user": "int"}\n'}))
        h2 = r.show()["hash"]
        self.assertNotEqual(h1, h2)
        self.assertEqual({m["state"] for m in r.members().values()}, {"stale"})
        self.assertEqual(r.show()["status"], "building")
        rc, out = r.run("feature", "close", "F-1")
        self.assertEqual(rc, 3, out)

        r.ok("review", api)
        r.ok("review", web)
        for _ in range(2):
            rc, out = r.run("tick")
            self.assertEqual(rc, 0, out)
            self.assertIn("review only, worker skipped", out)
        self.assertEqual([c["role"] for c in r.calls()], ["worker", "reviewer"] * 2 + ["reviewer"] * 2)
        self.assertEqual({m["approved_hash"] for m in r.members().values()}, {h2})
        self.assertEqual(r.show()["status"], "ready")

        r.ok("feature", "close", "F-1")
        self.assertEqual(r.show()["status"], "done")

    def test_concurrent_snapshot_and_contract_copy_stay_consistent(self):
        import threading

        r = self.repos()
        api = r.ticket("api")
        r.ok("feature", "new", "lock test")
        r.ok("feature", "add", "F-1", api)
        v1 = r.contract("v1", {"api.json": '{"v": 1}\n'})
        v2 = r.contract("v2", {"api.json": '{"v": 2}\n'})
        r.ok("feature", "snapshot", "F-1", v1)
        errors, reads = [], [0]
        stop = threading.Event()

        def writer():
            try:
                for i in range(15):
                    rc, out = r.run("feature", "snapshot", "F-1", v2 if i % 2 else v1)
                    if rc != 0:
                        errors.append(f"snapshot failed: {out}")
            finally:
                stop.set()

        def reader():
            dst = os.path.join(r.tmp, "copied-contract")
            while not stop.is_set():
                rc, out = r.run("state", "feature", "contract", api, "--copy", dst)
                if rc != 0:
                    errors.append(f"copy failed: {out}")
                    break
                want = json.loads(out)["hash"]
                got = r.ok("state", "feature", "hash", dst).strip()
                if got != want:
                    errors.append(f"hash mismatch: {got} != {want}")
                    break
                reads[0] += 1

        t1, t2 = threading.Thread(target=writer), threading.Thread(target=reader)
        t1.start(); t2.start()
        t1.join(timeout=30); t2.join(timeout=30)

        self.assertEqual(errors, [])
        self.assertGreater(reads[0], 0)

        # Two concurrent identical snapshots must serialize via feature_lock so only one records a new contract event.
        v3 = r.contract("v3", {"api.json": '{"v": 3}\n'})
        outs = []
        bar = threading.Barrier(2)

        def same_writer():
            bar.wait()
            rc, out = r.run("feature", "snapshot", "F-1", v3)
            outs.append((rc, out))

        w1, w2 = threading.Thread(target=same_writer), threading.Thread(target=same_writer)
        w1.start(); w2.start()
        w1.join(timeout=30); w2.join(timeout=30)

        self.assertEqual([rc for rc, _ in outs], [0, 0], outs)
        self.assertEqual(sum("(unchanged)" in out for _, out in outs), 1, outs)
        h3 = r.show()["hash"][:12]
        self.assertEqual(sum(d == f"F-1 snapshot {h3}" for d in r.events(api, "contract")), 1)


class Docs(unittest.TestCase):
    def test_guide_describes_features_and_the_design_names_the_implemented_phase(self):
        with open(os.path.join(ROOT, "docs", "GUIDE.zh-TW.md")) as f:
            guide = f.read()
        with open(os.path.join(ROOT, "docs", "design-cross-repo-feature.zh-TW.md")) as f:
            status = next(line for line in f if line.startswith("狀態："))

        section = guide.split("## 跨 repo 的功能", 1)[1].split("\n## ", 1)[0]
        for cmd in ("jks feature new", "jks feature add", "jks feature snapshot", "jks feature show",
                    "jks feature close", "jks review"):
            self.assertIn(cmd, section)
        for word in ("draft", "building", "needs_you", "ready", "done", "contract"):
            self.assertIn(word, section)
        self.assertIn("第一階段已實作", status)


if __name__ == "__main__":
    unittest.main()
