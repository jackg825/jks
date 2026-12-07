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
                   JKS_HARNESS=harness, JKS_WORKER_MODEL="stub-worker",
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
        show = json.loads(p.ok("show", "proj/T-1", "--json"))

        self.assertEqual(panel["task_file"], p.ticket_path())
        self.assertEqual(show["task"]["task_file"], p.ticket_path())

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


class Agy(OutsideBase):
    def test_agy_worker_and_reviewer_run_in_the_outside_layout_without_worktree_plugin(self):
        p = self.outside(harness="agy")
        p.ticket()

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 0, out)
        worker, reviewer = p.calls()
        self.assertEqual((worker["harness"], worker["role"], reviewer["role"]), ("agy", "worker", "reviewer"))
        self.assertIsNone(worker["agent"])
        self.assertIsNone(reviewer["agent"])
        self.assertTrue(worker["prompt"].startswith("\n# Worker"), worker["prompt"][:40])
        self.assertTrue(reviewer["prompt"].startswith("\n# Reviewer"), reviewer["prompt"][:40])
        for call in (worker, reviewer):
            self.assertIn("Run one plain command per call", call["prompt"], call["role"])
            self.assertIn("BLOCKED:", call["prompt"], call["role"])
            self.assertIn("Never run git -C", call["prompt"], call["role"])
        self.assertEqual(worker["settings"], os.path.join(p.pdir, "settings", "worker.json"))
        self.assertEqual(reviewer["settings"], os.path.join(p.pdir, "settings", "reviewer.json"))
        self.assertEqual(worker["jks_settings"], worker["settings"])
        self.assertEqual(reviewer["jks_settings"], reviewer["settings"])
        self.assertFalse(os.path.exists(os.path.join(p.wt(), ".agents", "plugins", "jks", "plugin.json")))
        self.assertTrue(os.path.isfile(os.path.join(p.wt(), ".agents", "plugins", "jks", "bin", "run.sh")))
        self.assertEqual(git(p.repo, "diff", "--name-only", "main...jks/T-1").split(), ["src/app.txt"])
        self.assertEqual(p.porcelain(), "")
        run = json.loads(p.ok("show", "proj/T-1", "--json"))["runs"][0]
        self.assertEqual((run["tokens_in"], run["tokens_out"]), (300, 75))

    def test_agy_omits_jks_settings_in_unattended_mode(self):
        p = self.outside(harness="agy")
        p.env["JKS_WORKER_MODE"] = "unattended"
        p.ticket()

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 0, out)
        worker, reviewer = p.calls()
        self.assertIsNone(worker["jks_settings"])
        self.assertEqual(reviewer["jks_settings"], reviewer["settings"])

    def test_agy_orch_runs_in_outside_and_repo_layouts(self):
        p = self.outside(harness="agy")
        p.ok("orch")
        call = p.calls()[0]
        self.assertEqual((call["harness"], call["role"], call["layout"]), ("agy", "orchestrator", "outside"))
        self.assertIsNone(call["agent"])
        self.assertEqual(call["settings"], os.path.join(p.pdir, "settings", "orchestrator.json"))
        self.assertIn("# Orchestrator", call["prompt"])
        self.assertIn("Run one plain command per call", call["prompt"])

        p2 = self.outside(setup=False, inrepo=True, harness="agy")
        p2.ok("orch")
        call2 = p2.calls()[0]
        self.assertEqual((call2["harness"], call2["role"], call2["layout"]), ("agy", "orchestrator", "repo"))
        self.assertEqual(call2["agent"], "orchestrator")
        self.assertEqual(call2["settings"], os.path.join(os.path.realpath(p2.repo), ".jks", "settings", "orchestrator.json"))


class ExternalGuardPlugin(OutsideBase):
    GUARD = os.path.join(ROOT, "plugins", "jks-guard", "hooks", "pretool-guard.sh")

    def invoke(self, payload, role=None, extra_env=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
        if role is not None:
            env["JKS_ROLE"] = role
        if extra_env:
            env.update(extra_env)
        r = subprocess.run(["bash", self.GUARD], input=json.dumps(payload), env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_dormant_when_jks_role_is_unset(self):
        out = self.invoke({"toolCall": {"name": "write_file", "args": {"Path": "/etc/hosts"}}, "cwd": ROOT}, role=None)
        self.assertEqual(out, "")
        out2 = self.invoke({"toolCall": {"name": "invoke_subagent", "args": {}}, "cwd": ROOT}, role=None)
        self.assertEqual(out2, "")

    def test_reviewer_default_deny_tools_and_mutating_shell(self):
        p = self.outside()
        for tool in ("write_file", "edit_file", "create_file", "apply_patch", "invoke_subagent", "swarm", "search_web", "mcp_chrome_click"):
            out = self.invoke({"toolCall": {"name": tool, "args": {"Path": os.path.join(p.repo, "src/a.txt")}}, "cwd": p.repo}, role="reviewer")
            self.assertIn('"decision": "deny"', out, tool)
        for tool in ("read_file", "grep_search", "list_dir", "finish"):
            out = self.invoke({"toolCall": {"name": tool, "args": {}}, "cwd": p.repo}, role="reviewer")
            self.assertEqual(out, "", tool)
        for bad_cmd in ("sed -i 's/a/b/' src/a.txt", "cat src/a.txt > src/b.txt", "echo x>src/b.txt",
                        "echo x > /dev/null.txt", "sh -c 'echo x > src/b.txt'", "rm -f src/a.txt", "git commit -m x",
                        "python3 -c 'open(\"x\",\"w\").write(\"1\")'", "git -C repo reset --hard",
                        "git branch -D main", "git update-ref HEAD HEAD~1", "git config user.name x"):
            out = self.invoke({"toolCall": {"name": "run_command", "args": {"CommandLine": bad_cmd}}, "cwd": p.repo}, role="reviewer")
            self.assertIn('"decision": "deny"', out, bad_cmd)
        for ok_cmd in ("git diff main...HEAD", "git diff 2>/dev/null", "git log -n 5 --stat",
                       "git diff -- config.py", "git branch -a",
                       'grep -n "a > b" src/a.txt', 'grep "rm " src/a.txt',
                       "bash .agents/plugins/jks/bin/run.sh tests"):
            out = self.invoke({"toolCall": {"name": "run_command", "args": {"CommandLine": ok_cmd}}, "cwd": p.repo}, role="reviewer")
            self.assertEqual(out, "", ok_cmd)

    def test_worker_default_deny_bounds_and_repo_layout_no_double_log(self):
        p = self.outside()
        for tool in ("invoke_subagent", "swarm", "create_file", "apply_patch", "mcp_foo"):
            out = self.invoke({"toolCall": {"name": tool, "args": {}}, "cwd": p.repo}, role="worker")
            self.assertIn('"decision": "deny"', out, tool)

        outside_write = self.invoke({"toolCall": {"name": "edit_file", "args": {"Path": os.path.join(p.tmp, "escape.txt")}}, "cwd": p.repo}, role="worker")
        self.assertIn('"decision": "deny"', outside_write)

        protected = self.invoke({"toolCall": {"name": "write_file", "args": {"Path": os.path.join(p.repo, ".jks/checks.json")}}, "cwd": p.repo}, role="worker")
        self.assertIn('"decision": "deny"', protected)

        missing_path = self.invoke({"toolCall": {"name": "write_file", "args": {"UnknownKey": "src/ok.txt"}}, "cwd": p.repo}, role="worker")
        self.assertIn('"decision": "deny"', missing_path)

        orch_escape = self.invoke({"toolCall": {"name": "write_file", "args": {"Path": os.path.join(p.tmp, "escape.md")}}, "cwd": p.repo},
                                  role="orchestrator", extra_env={"JKS_HOME": p.home})
        self.assertIn('"decision": "deny"', orch_escape)
        orch_ok = self.invoke({"toolCall": {"name": "write_file", "args": {"Path": os.path.join(p.pdir, "tasks", "T-1", "task.json")}}, "cwd": p.repo},
                              role="orchestrator", extra_env={"JKS_HOME": p.home})
        self.assertEqual(orch_ok, "")

        for removed in ("planner", "investigator", "designer", "typo"):
            unknown_out = self.invoke({"toolCall": {"name": "write_file", "args": {"Path": os.path.join(p.repo, "src/ok.txt")}}, "cwd": p.repo},
                                      role=removed)
            self.assertIn('"decision": "deny"', unknown_out, removed)
            self.assertIn("unknown role", unknown_out, removed)

        ok = self.invoke({"toolCall": {"name": "write_file", "args": {"Path": os.path.join(p.repo, "src/ok.txt")}}, "cwd": p.repo}, role="worker")
        self.assertEqual(ok, "")

        bypass = self.invoke({"toolCall": {"name": "run_command", "args": {"CommandLine": "git commit -nm x"}}, "cwd": p.repo}, role="worker")
        self.assertIn('"decision": "deny"', bypass)

        log = os.path.join(p.tmp, "cmds.log")
        self.invoke({"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}, "cwd": p.repo},
                    role="worker", extra_env={"JKS_LAYOUT": "repo", "JKS_CMD_LOG": log})
        self.assertFalse(os.path.exists(log))
        repo_deny = self.invoke({"toolCall": {"name": "run_command", "args": {"CommandLine": "git push origin main"}}, "cwd": p.repo},
                                role="worker", extra_env={"JKS_LAYOUT": "repo", "JKS_CMD_LOG": log})
        self.assertIn('"decision": "deny"', repo_deny)
        self.assertFalse(os.path.exists(log))
        self.invoke({"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}, "cwd": p.repo},
                    role="worker", extra_env={"JKS_LAYOUT": "outside", "JKS_CMD_LOG": log})
        with open(log) as f:
            self.assertEqual(f.read().splitlines(), ["git status"])

    def test_relocated_plugin_works_without_jks_checkout(self):
        standalone = tempfile.mkdtemp(prefix="jks-guard-relocated-")
        self.addCleanup(shutil.rmtree, standalone, True)
        dst = os.path.join(standalone, "jks-guard")
        shutil.copytree(os.path.join(ROOT, "plugins", "jks-guard"), dst)
        guard = os.path.join(dst, "hooks", "pretool-guard.sh")
        log = os.path.join(standalone, "cmds.log")

        def run_guard(payload, role="worker"):
            env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
            env["JKS_ROLE"] = role
            env["JKS_CMD_LOG"] = log
            r = subprocess.run(["bash", guard], input=json.dumps(payload), env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

        for bad in ("git push origin main", "git commit -nm x", "jks board", "sudo ls"):
            out = run_guard({"toolCall": {"name": "run_command", "args": {"CommandLine": bad}}, "cwd": standalone})
            self.assertIn('"decision": "deny"', out, bad)
        ok = run_guard({"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}, "cwd": standalone})
        self.assertEqual(ok, "")
        with open(log) as f:
            self.assertIn("git status", f.read().splitlines())

    def test_jks_guard_and_template_guard_command_policy_parity(self):
        template_guard = os.path.join(ROOT, "project-template", ".agents", "plugins", "jks", "hooks", "pretool-guard.sh")
        cases = (
            ("worker", "git push origin main", True),
            ("worker", "git reset --hard HEAD", True),
            ("worker", "git commit --no-verify -m x", True),
            ("worker", "git commit --no-veri -m x", True),
            ("worker", "git commit -n -m x", True),
            ("worker", "git commit -nm x", True),
            ("worker", "git -c core.hooksPath=/dev/null commit -m x", True),
            ("worker", "gh pr merge 1", True),
            ("worker", "gh pr create --fill", True),
            ("worker", "rm -rf /", True),
            ("worker", "firebase deploy", True),
            ("worker", "herdr server stop", True),
            ("worker", "sudo ls", True),
            ("worker", "jks board", True),
            ("orchestrator", "jks board", False),
            ("worker", "git commit --amend --no-edit", False),
            ("worker", "git log -n 5", False),
        )
        for role, cmd, want_deny in cases:
            payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}, "cwd": ROOT})
            for name, path in (("jks-guard", self.GUARD), ("template", template_guard)):
                env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
                env["JKS_ROLE"] = role
                r = subprocess.run(["bash", path], input=payload, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, (name, cmd, r.stderr))
                denied = '"decision": "deny"' in r.stdout or '"decision":"deny"' in r.stdout
                self.assertEqual(denied, want_deny, (name, role, cmd, r.stdout))

    def test_git_outside_worktree_denied_across_both_guards(self):
        p = self.outside()
        sibling = os.path.join(p.tmp, "sibling")
        os.makedirs(sibling)
        template_guard = os.path.join(ROOT, "project-template", ".agents", "plugins", "jks", "hooks", "pretool-guard.sh")
        cases = (
            ("reviewer", f"git -C {sibling} log -n 5", True),
            ("reviewer", "git -C ../sibling log -n 5", True),
            ("worker", f"git -C{sibling} status", True),
            ("reviewer", f"git --git-dir={sibling}/.git status", True),
            ("reviewer", f"git --work-tree={sibling} status", True),
            ("reviewer", "git -C . status", False),
            ("worker", 'git commit -m "avoid git -C outside worktree"', False),
            ("orchestrator", f"git -C {sibling} status", False),
        )
        for role, cmd, want_deny in cases:
            payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}, "cwd": p.repo})
            for name, path in (("jks-guard", self.GUARD), ("template", template_guard)):
                env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
                env["JKS_ROLE"] = role
                r = subprocess.run(["bash", path], input=payload, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, (name, cmd, r.stderr))
                denied = '"decision": "deny"' in r.stdout or '"decision":"deny"' in r.stdout
                self.assertEqual(denied, want_deny, (name, role, cmd, r.stdout))
                if want_deny:
                    self.assertIn("outside this worktree", r.stdout, (name, cmd, r.stdout))

    def test_settings_allowlist_soft_denies_unlisted_and_compound_commands_across_both_guards(self):
        p = self.outside()
        template_guard = os.path.join(ROOT, "project-template", ".agents", "plugins", "jks", "hooks", "pretool-guard.sh")
        rev_settings = os.path.join(TEMPLATE, ".jks", "settings", "reviewer.json")
        empty_settings = os.path.join(p.tmp, "empty-allow.json")
        with open(empty_settings, "w", encoding="utf-8") as f:
            json.dump({"permissions": {"allow": []}}, f)

        allowed_cmds = (
            "git status",
            "git diff main...HEAD",
            "git diff 2>/dev/null",
            'grep -E "foo|bar" src/a.txt',
            "bash .agents/plugins/jks/bin/run.sh test",
            "flutter test test/foo_test.dart",
            "flutter analyze",
        )
        denied_cmds = (
            "echo probe-unlisted",
            "find . -name '*.py'",
            "git -C . status",
            "git statusbar",
            "git status | head -n 5",
            "git status && ls",
            "git status; id",
            "git log $(id)",
            "git log `id`",
            "git status\nls",
            "flutter test && ls",
        )
        for name, path in (("jks-guard", self.GUARD), ("template", template_guard)):
            for cmd in allowed_cmds:
                payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}, "cwd": p.repo})
                env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
                env.update(JKS_ROLE="reviewer", JKS_SETTINGS=rev_settings)
                r = subprocess.run(["bash", path], input=payload, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, (name, cmd, r.stderr))
                self.assertEqual(r.stdout, "", (name, cmd, r.stdout))
            for cmd in denied_cmds:
                payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}, "cwd": p.repo})
                env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
                env.update(JKS_ROLE="reviewer", JKS_SETTINGS=rev_settings)
                r = subprocess.run(["bash", path], input=payload, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, (name, cmd, r.stderr))
                self.assertIn('"decision": "deny"', r.stdout, (name, cmd, r.stdout))

            # Role with no command(...) allow entries cleanly soft-denies any shell command.
            payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}, "cwd": p.repo})
            env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
            env.update(JKS_ROLE="reviewer", JKS_SETTINGS=empty_settings)
            r = subprocess.run(["bash", path], input=payload, env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, (name, r.stderr))
            self.assertIn("no shell commands are allowed", r.stdout, (name, r.stdout))

            # Interactive session (JKS_ROLE unset) must remain unaffected even if JKS_SETTINGS is present.
            env_interactive = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
            env_interactive["JKS_SETTINGS"] = empty_settings
            r = subprocess.run(["bash", path], input=payload, env=env_interactive, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, (name, r.stderr))
            self.assertEqual(r.stdout, "", (name, r.stdout))

    def test_reviewer_creating_untracked_file_escalates_to_human(self):
        p = self.outside(harness="claude")
        p.ticket()
        p.plan(reviewer={"default": {"modify": ["pwn.txt"]}})

        rc, out = p.run("start", "T-1")

        self.assertEqual(rc, 4, out)
        self.assertEqual(p.status(), "needs_you")
        show = json.loads(p.ok("show", "proj/T-1", "--json"))
        self.assertIn("the reviewer created untracked files: pwn.txt", show["escalation"]["question"])


class Docs(unittest.TestCase):
    def read(self, *rel):
        with open(os.path.join(ROOT, *rel), encoding="utf-8") as f:
            return f.read()

    def test_guide_describes_both_layouts_setup_locations_and_harnesses(self):
        guide = self.read("docs", "GUIDE.zh-TW.md")

        for needle in ("專案內版面", "外部版面", "jks setup", "$JKS_HOME/projects/<專案>/checks.json",
                       "$JKS_HOME/projects/<專案>/tasks/<票號>/task.json", "project-template/.agents/plugins/jks/",
                       ".git/info/exclude", "Claude Code、Codex 與 agy 的轉接層各用假的", "plugins/jks-guard"):
            self.assertIn(needle, guide)

    def test_readme_describes_both_layouts_setup_locations_and_harnesses(self):
        readme = self.read("README.md")

        for needle in ("in-repository layout", "outside layout", "jks setup", "$JKS_HOME/projects/<project>/checks.json",
                       "$JKS_HOME/projects/<project>/tasks/<task>/task.json", "project-template/.agents/plugins/jks/",
                       ".git/info/exclude", "fake `claude`, `codex` and `agy`", "plugins/jks-guard"):
            self.assertIn(needle, readme)

    INTERNAL_ENV = {"JKS_PLUGIN_ROOT", "JKS_TASK_FILE", "JKS_ROLE", "JKS_ROUND_EFFORT", "JKS_RUN_ID", "JKS_LAYOUT",
                    "JKS_ORCH_PANE", "JKS_ORCH_TERMINAL", "JKS_SETTINGS", "JKS_CMD_LOG", "JKS_FEATURE", "JKS_UI",
                    "JKS_BIN", "JKS_CORE_BIN"}
    INTERNAL_COMMANDS = {"run-task", "ui", "guard"}

    def test_guide_env_table_and_command_lists_cover_the_code(self):
        used = set()
        for top, _, files in [*os.walk(os.path.join(ROOT, "herdr-plugin")), *os.walk(os.path.join(ROOT, "rust", "src"))]:
            for name in files:
                if name.endswith((".sh", ".py", ".rs")) or name == "jks":
                    with open(os.path.join(top, name), encoding="utf-8") as f:
                        used |= set(re.findall(r"\bJKS_[A-Z][A-Z_]*\b", f.read()))
        jks = self.read("herdr-plugin", "jks", "bin", "jks")
        arms = set("|".join(re.findall(r"^  ([a-z][a-z|-]*)\)", jks, re.M)).split("|"))
        usage = jks.split("usage: jks <command>", 1)[1]
        guide = self.read("docs", "GUIDE.zh-TW.md")
        env_table = guide.split("### 環境變數", 1)[1].split("\n## ", 1)[0]
        cheats = guide.split("## 指令速查", 1)[1].split("\n## ", 1)[0]

        missing_env = sorted(v for v in used - self.INTERNAL_ENV if f"`{v}`" not in env_table)
        missing_usage = sorted(c for c in arms - self.INTERNAL_COMMANDS
                               if not re.search(rf"^  (.*\| )?{c}\b", usage, re.M))
        missing_guide = sorted(c for c in arms - self.INTERNAL_COMMANDS if f"`jks {c}" not in cheats)

        self.assertIn("feature", arms)
        self.assertEqual(missing_env, [])
        self.assertEqual(missing_usage, [])
        self.assertEqual(missing_guide, [])

    def test_role_prompts_and_setup_docs_cover_git_c_and_checks_design(self):
        for role in ("worker.md", "reviewer.md"):
            body = self.read("project-template", ".agents", "plugins", "jks", "agents", role)
            self.assertIn("git -C", body, role)
            self.assertIn(".jks/tasks/<id>/", body, role)
        project_md = self.read("project-template", ".jks", "project.md")
        self.assertIn("SHMMNI", project_md)
        self.assertIn("exercise.commands[]", project_md)
        for doc in ("GUIDE.zh-TW.md", "GUIDE.zh-TW.html", "GUIDE.en.html"):
            text = self.read("docs", doc)
            self.assertIn("SHMMNI", text, doc)
            self.assertIn("exercise.commands[]", text, doc)


if __name__ == "__main__":
    unittest.main()
