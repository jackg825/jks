import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JKS, PLUGIN, ROOT, STUB_BIN, Base, sh  # noqa: E402

TEMPLATE = os.path.join(ROOT, "project-template")
RUN_SCRIPT = "bash .agents/plugins/jks/bin/run.sh"


def git(repo, *args, env=None):
    return subprocess.run(["git", "-C", repo, *args], env=env, check=True, capture_output=True, text=True).stdout


class Outside:
    """A repository without any jks file; its jks files live under $JKS_HOME/projects/proj."""

    def __init__(self, inrepo=False, template=None, harness="claude"):
        self.tmp = tempfile.mkdtemp(prefix="jks-outside-")
        self.repo = os.path.join(self.tmp, "proj")
        self.home = os.path.join(self.tmp, "home")
        self.stub = os.path.join(self.tmp, "stub")
        self.pdir = os.path.join(self.home, "projects", "proj")
        os.makedirs(self.repo)
        os.makedirs(self.stub)
        gitconfig = os.path.join(self.tmp, "gitconfig")
        with open(gitconfig, "w") as f:
            f.write("[user]\n\tname = Test\n\temail = test@example.invalid\n[commit]\n\tgpgsign = false\n")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("JKS_", "HERDR_", "HC_", "GIT_")) and k != "STUB_DIR"}
        env.update(PATH=f"{STUB_BIN}:{PLUGIN}/bin:{env.get('PATH', '/usr/bin:/bin')}", JKS_HOME=self.home,
                   JKS_KB_DIR=os.path.join(self.tmp, "kb"), JKS_HARNESS=harness, JKS_WORKER_MODEL="stub-worker",
                   JKS_REVIEWER_MODEL="stub-reviewer", STUB_DIR=self.stub, GIT_CONFIG_GLOBAL=gitconfig,
                   GIT_CONFIG_NOSYSTEM="1")
        if template:
            env["JKS_TEMPLATE"] = template
        self.env = env
        sh(["git", "init", "-q", "-b", "main"], self.repo, env)
        if inrepo:
            for d in (".jks", ".agents"):
                shutil.copytree(os.path.join(TEMPLATE, d), os.path.join(self.repo, d))
        os.makedirs(os.path.join(self.repo, "src"))
        open(os.path.join(self.repo, "src", ".keep"), "w").close()
        sh(["git", "add", "-A"], self.repo, env)
        sh(["git", "commit", "-q", "-m", "init"], self.repo, env)

    def run(self, *args, cwd=None):
        r = subprocess.run(JKS + list(args), cwd=cwd or self.repo, env=self.env, capture_output=True, text=True,
                           timeout=120)
        return r.returncode, r.stdout + r.stderr

    def ok(self, *args, cwd=None):
        rc, out = self.run(*args, cwd=cwd)
        if rc != 0:
            raise AssertionError(f"jks {' '.join(args)} exited {rc}: {out}")
        return out

    def checks(self, commands, path=None):
        with open(path or os.path.join(self.pdir, "checks.json"), "w") as f:
            json.dump({"commands": commands}, f)

    def ticket_path(self, task="T-1"):
        return os.path.join(self.pdir, "tasks", task, "task.json")

    def fill(self, task="T-1", **extra):
        with open(self.ticket_path(task)) as f:
            spec = json.load(f)
        spec.update(scope={"paths": ["src/"]}, acceptance=[{"id": "A1", "text": "works"}], **extra)
        with open(self.ticket_path(task), "w") as f:
            json.dump(spec, f)

    def ticket(self, **extra):
        self.ok("new", "ticket", "--repo", self.repo)
        self.fill(**extra)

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

    def wt(self, task="T-1"):
        return os.path.join(self.home, "worktrees", "proj", task)

    def status(self, task="T-1"):
        return json.loads(self.ok("show", f"proj/{task}", "--json"))["task"]["status"]

    def events(self, kind, task="T-1"):
        return [e["detail"] for e in json.loads(self.ok("show", f"proj/{task}", "--json"))["events"] if e["type"] == kind]

    def porcelain(self, where=None):
        return git(where or self.repo, "status", "--porcelain", "--ignored", "--untracked-files=all", env=self.env)

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class OutsideBase(Base):
    def outside(self, setup=True, **kw):
        p = Outside(**kw)
        self.addCleanup(p.cleanup)
        if setup:
            p.ok("setup", cwd=p.repo)
            p.checks([{"name": "ok", "run": "true"}])
        return p


class Setup(OutsideBase):
    def test_setup_creates_the_project_dir_from_the_template_and_leaves_the_repo_unchanged(self):
        p = self.outside(setup=False)
        head = git(p.repo, "rev-parse", "HEAD")

        out = p.ok("setup")

        self.assertIn(p.pdir, out)
        for name in ("checks.json", "project.md"):
            self.assertTrue(filecmp.cmp(os.path.join(p.pdir, name), os.path.join(TEMPLATE, ".jks", name), shallow=False), name)
        settings = sorted(os.listdir(os.path.join(TEMPLATE, ".jks", "settings")))
        self.assertEqual(sorted(os.listdir(os.path.join(p.pdir, "settings"))), settings)
        for name in settings:
            self.assertTrue(filecmp.cmp(os.path.join(p.pdir, "settings", name),
                                        os.path.join(TEMPLATE, ".jks", "settings", name), shallow=False), name)
        self.assertTrue(os.path.isdir(os.path.join(p.pdir, "tasks")))
        self.assertEqual(p.porcelain(), "")
        self.assertEqual(git(p.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(sorted(os.listdir(p.repo)), [".git", "src"])

    def test_setup_with_repo_option_from_elsewhere(self):
        p = self.outside(setup=False)

        p.ok("setup", "--repo", p.repo, cwd=p.tmp)

        self.assertTrue(os.path.isfile(os.path.join(p.pdir, "checks.json")))
        self.assertEqual(p.porcelain(), "")

    def test_second_setup_keeps_the_existing_files(self):
        p = self.outside()
        p.checks([{"name": "mine", "run": "true"}])

        out = p.ok("setup")

        self.assertIn("already uses", out)
        with open(os.path.join(p.pdir, "checks.json")) as f:
            self.assertEqual(json.load(f), {"commands": [{"name": "mine", "run": "true"}]})

    def test_setup_outside_a_git_repository_fails(self):
        p = self.outside(setup=False)
        plain = os.path.join(p.tmp, "plain")
        os.makedirs(plain)

        rc, out = p.run("setup", cwd=plain)

        self.assertEqual(rc, 2, out)
        self.assertFalse(os.path.exists(os.path.join(p.home, "projects")))


class Tickets(OutsideBase):
    def test_new_and_queue_keep_the_ticket_outside_the_repo(self):
        p = self.outside()

        out = p.ok("new", "first", "--repo", p.repo)
        p.fill()
        p.ok("queue", "proj/T-1")

        self.assertIn(p.ticket_path(), out)
        self.assertEqual(p.status(), "queued")
        self.assertEqual(p.porcelain(), "")

    def test_whole_run_ends_approved_and_leaves_the_repo_and_branch_clean(self):
        p = self.outside()
        p.ticket()
        p.ok("queue", "proj/T-1")

        rc, out = p.run("tick")

        self.assertEqual(rc, 0, out)
        self.assertIn("APPROVED jks/T-1", out)
        self.assertEqual(p.status(), "review")
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer"])
        self.assertEqual(p.porcelain(), "")
        self.assertEqual(git(p.repo, "diff", "--name-only", "main...jks/T-1").split(), ["src/app.txt"])
        tree = git(p.repo, "ls-tree", "-r", "--name-only", "jks/T-1").split()
        self.assertEqual([f for f in tree if f.startswith((".jks", ".agents"))], [])
        self.assertEqual(git(p.wt(), "status", "--porcelain", env=p.env), "")
        self.assertTrue(os.path.isfile(os.path.join(p.wt(), ".jks", "tasks", "T-1", "impl-notes.md")))


class Enforced(OutsideBase):
    def test_worker_editing_the_checks_copy_does_not_change_the_gate(self):
        p = self.outside()
        p.checks([{"name": "gate", "run": "test -f src/never"}])
        p.ticket(limits={"max_rounds": 1})
        p.plan(worker={"default": {"write": {".jks/checks.json": json.dumps(
            {"commands": [{"name": "gate", "run": "true"}]})}}})

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 4, out)
        self.assertEqual(p.events("checks-failed"), ["round 1: gate"])
        self.assertEqual([c["role"] for c in p.calls()], ["worker"])

    def test_settings_role_prompts_and_notes_come_from_outside(self):
        tpl = os.path.join(tempfile.mkdtemp(prefix="jks-tpl-"), "project-template")
        self.addCleanup(shutil.rmtree, os.path.dirname(tpl), True)
        shutil.copytree(TEMPLATE, tpl)
        for role in ("worker", "reviewer"):
            with open(os.path.join(tpl, ".agents", "plugins", "jks", "agents", f"{role}.md"), "a") as f:
                f.write(f"\nMARKER-{role}\n")
        p = self.outside(template=tpl)
        with open(os.path.join(p.pdir, "project.md"), "w") as f:
            f.write("NOTES-OUTSIDE\n")
        p.ticket()
        p.plan(worker={"1": {"write": {".agents/plugins/jks/agents/reviewer.md": "EVIL\n", ".jks/project.md": "EVIL\n",
                                       ".jks/settings/claude-reviewer.json": "{}"}}})

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 0, out)
        worker, reviewer = p.calls()
        self.assertEqual(worker["settings"], os.path.join(p.pdir, "settings", "claude-worker.json"))
        self.assertEqual(reviewer["settings"], os.path.join(p.pdir, "settings", "claude-reviewer.json"))
        self.assertIn("MARKER-worker", worker["system"])
        self.assertIn("MARKER-reviewer", reviewer["system"])
        self.assertNotIn("EVIL", reviewer["system"])
        self.assertEqual(worker["project_md"], "NOTES-OUTSIDE\n")
        self.assertEqual(reviewer["project_md"], "NOTES-OUTSIDE\n")

    def test_changed_ticket_copy_fails_the_round_and_is_restored(self):
        p = self.outside()
        p.ticket()
        with open(p.ticket_path()) as f:
            original = f.read()
        p.plan(worker={"1": {"task_json": {"scope": {"paths": [""]}}}})

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.events("checks-failed"), ["round 1: task-json"])
        with open(p.ticket_path()) as f:
            self.assertEqual(f.read(), original)
        with open(os.path.join(p.wt(), ".jks", "tasks", "T-1", "task.json")) as f:
            self.assertEqual(f.read(), original)

    def test_run_script_in_the_worktree_reads_the_outside_checks(self):
        p = self.outside()
        p.checks([{"name": "ok", "run": "true"}, {"name": "hello", "run": "echo outside \"$@\""}])
        p.ticket()
        rc, out = p.run("start", "T-1")
        self.assertEqual(rc, 0, out)
        p.checks([{"name": "hello", "run": "echo copy"}], os.path.join(p.wt(), ".jks", "checks.json"))

        r = subprocess.run(["bash", ".agents/plugins/jks/bin/run.sh", "hello", "x"], cwd=p.wt(), env=p.env,
                           capture_output=True, text=True)

        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "outside x\nexit status: 0\n")


PATH_RE = re.compile(r"(?<![\w/])\.(?:jks|agents)/[\w.<>/-]*")


class Prompts(OutsideBase):
    def paths(self, text, task="T-1"):
        return {m.rstrip(".,;:)`").replace("<id>", task) for m in PATH_RE.findall(text)}

    def test_prompts_name_only_paths_that_exist_in_the_worktree(self):
        p = self.outside()
        p.ticket()

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 0, out)
        for call in p.calls():
            text = call["prompt"] + "\n" + call["system"]
            self.assertNotIn(p.home, text, call["role"])
            self.assertNotIn(p.tmp, text, call["role"])
            self.assertIn(".jks/project.md", call["prompt"], call["role"])
            self.assertIn(RUN_SCRIPT + " ", call["prompt"], call["role"])
            found = self.paths(text)
            self.assertIn(".agents/plugins/jks/bin/run.sh", found)
            for path in found:
                full = os.path.join(p.wt(), path)
                self.assertTrue(os.path.exists(full) or os.path.isdir(os.path.dirname(full)),
                                f"{call['role']} prompt names {path}, missing in the worktree")
        self.assertTrue(os.path.isfile(os.path.join(p.wt(), ".jks", "project.md")))

    def test_outside_project_claude_settings_allow_the_run_script(self):
        p = self.outside()

        for role in ("worker", "reviewer"):
            with open(os.path.join(p.pdir, "settings", f"claude-{role}.json")) as f:
                allow = json.load(f)["permissions"]["allow"]
            self.assertIn(f"Bash({RUN_SCRIPT}:*)", allow, role)


class BothLayouts(OutsideBase):
    def test_outside_wins_and_start_says_which_directory(self):
        p = self.outside(inrepo=True)
        p.checks([{"name": "inrepo", "run": "false"}], os.path.join(p.repo, ".jks", "checks.json"))
        git(p.repo, "commit", "-qam", "failing in-repo check", env=p.env)
        p.ticket()

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 0, out)
        self.assertIn(f"jks: project files in {p.pdir} (outside the repository)", out)
        self.assertEqual(p.events("checks-failed"), [])
        self.assertFalse(os.path.exists(os.path.join(p.repo, ".jks", "tasks", "T-1")))

    def test_in_repo_layout_start_names_the_repo_directory(self):
        p = self.outside(setup=False, inrepo=True)
        p.checks([{"name": "ok", "run": "true"}], os.path.join(p.repo, ".jks", "checks.json"))
        git(p.repo, "commit", "-qam", "checks", env=p.env)
        out = p.ok("new", "ticket")
        path = os.path.join(p.repo, ".jks", "tasks", "T-1", "task.json")
        self.assertIn(path, out)
        with open(path) as f:
            spec = json.load(f)
        spec.update(scope={"paths": ["src/"]}, acceptance=[{"id": "A1", "text": "works"}])
        with open(path, "w") as f:
            json.dump(spec, f)

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 0, out)
        self.assertIn(f"jks: project files in {os.path.realpath(p.repo)}/.jks", out)
        self.assertFalse(os.path.exists(os.path.join(p.home, "projects")))


class Lookup(OutsideBase):
    def test_show_finds_the_outside_ticket(self):
        p = self.outside()
        p.ok("new", "ticket", "--repo", p.repo)

        text = p.ok("show", "T-1")
        data = json.loads(p.ok("show", "proj/T-1", "--json"))

        self.assertIn(f"ticket {p.ticket_path()}", text)
        self.assertEqual(data["task"]["task_file"], p.ticket_path())

    def test_queue_validates_the_outside_ticket_after_editing(self):
        p = self.outside()
        p.ok("new", "ticket", "--repo", p.repo)

        rc, out = p.run("queue", "proj/T-1")
        self.assertEqual(rc, 3, out)
        self.assertIn(p.ticket_path(), out)
        p.fill()
        p.ok("queue", "proj/T-1")

        self.assertEqual(p.status(), "queued")

    def test_overview_and_panel_data_find_the_outside_ticket(self):
        p = self.outside()
        p.ticket()

        panel = json.loads(p.ok("ui", "detail", "proj/T-1"))
        with mock.patch.dict(os.environ, {"JKS_HOME": p.home}):
            sys.path.insert(0, os.path.join(PLUGIN, "lib"))
            from overview import App
            from overview_data import Store
            store = Store()
            store.reload()
            app = App(store)
            app.detail = store.detail("proj", "T-1")
            lines = "\n".join(app.drawer_lines(240, 30, int(time.time()), "side"))

        self.assertEqual(panel["task_file"], p.ticket_path())
        self.assertEqual(app.detail["task_file"], p.ticket_path())
        self.assertIn(p.ticket_path(), lines)

    def test_review_reruns_only_the_reviewer_in_the_outside_layout(self):
        p = self.outside()
        p.ticket()
        rc, out = p.run("start", "T-1")
        self.assertEqual(rc, 0, out)

        p.ok("review", "proj/T-1")
        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 0, out)
        self.assertEqual([c["role"] for c in p.calls()], ["worker", "reviewer", "reviewer"])
        self.assertEqual(p.status(), "review")
        self.assertEqual(p.porcelain(), "")


class Codex(OutsideBase):
    def test_codex_worker_and_reviewer_run_in_the_outside_layout(self):
        p = self.outside(harness="codex")
        p.ticket()

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 0, out)
        worker, reviewer = p.calls()
        self.assertEqual((worker["harness"], worker["role"], reviewer["role"]), ("codex", "worker", "reviewer"))
        self.assertTrue(worker["prompt"].startswith("\n# Worker"), worker["prompt"][:40])
        self.assertIn(".jks/project.md", worker["prompt"])
        self.assertEqual(git(p.repo, "diff", "--name-only", "main...jks/T-1").split(), ["src/app.txt"])
        self.assertEqual(p.porcelain(), "")


class Docs(unittest.TestCase):
    def read(self, *rel):
        with open(os.path.join(ROOT, *rel), encoding="utf-8") as f:
            return f.read()

    def test_guide_describes_both_layouts_setup_locations_and_harnesses(self):
        guide = self.read("docs", "GUIDE.zh-TW.md")

        for needle in ("專案內版面", "外部版面", "jks setup", "$JKS_HOME/projects/<專案>/checks.json",
                       "$JKS_HOME/projects/<專案>/tasks/<票號>/task.json", "project-template/.agents/plugins/jks/",
                       ".git/info/exclude", "Claude Code 與 Codex 的轉接層各用假的", "agy 不支援外部版面"):
            self.assertIn(needle, guide)

    def test_readme_describes_both_layouts_setup_locations_and_harnesses(self):
        readme = self.read("README.md")

        for needle in ("in-repository layout", "outside layout", "jks setup", "$JKS_HOME/projects/<project>/checks.json",
                       "$JKS_HOME/projects/<project>/tasks/<task>/task.json", "project-template/.agents/plugins/jks/",
                       ".git/info/exclude", "fake `claude` and `codex`", "agy is not supported"):
            self.assertIn(needle, readme)


if __name__ == "__main__":
    unittest.main()
