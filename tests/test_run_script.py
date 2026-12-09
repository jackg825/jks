import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_REL = os.path.join(".agents", "plugins", "jks", "bin", "run.sh")
TEMPLATE = os.path.join(ROOT, "project-template")

MAIN_CHECKS = {
    "commands": [
        {"name": "where", "run": "pwd; echo \"argc=$#\"; for a in \"$@\"; do echo \"arg=$a\"; done"},
        {"name": "fail", "run": "echo failing; exit 3"},
        {"name": "five", "run": "for i in 1 2 3 4 5; do echo line$i; done; exit 4"},
        {"name": "marker", "run": "touch ran.marker"},
    ],
    "exercise": {"commands": [{"name": "cli", "run": "echo \"cli got: $*\""}]},
}
BRANCH_CHECKS = {"commands": [{"name": "where", "run": "echo branch copy"}]}


class RunScript(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="jks-run-"))
        self.main = os.path.join(self.tmp, "proj")
        self.wt = os.path.join(self.tmp, "wt")
        gitconfig = os.path.join(self.tmp, "gitconfig")
        with open(gitconfig, "w") as f:
            f.write("[user]\n\tname = Test\n\temail = test@example.invalid\n[commit]\n\tgpgsign = false\n")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "JKS_"))}
        self.env.update(GIT_CONFIG_GLOBAL=gitconfig, GIT_CONFIG_NOSYSTEM="1")
        os.makedirs(os.path.join(self.main, ".jks"))
        shutil.copytree(os.path.join(TEMPLATE, ".agents"), os.path.join(self.main, ".agents"))
        self.write(self.main, ".jks/checks.json", BRANCH_CHECKS)
        os.makedirs(os.path.join(self.main, "src", "deep"))
        self.write(self.main, "src/deep/.keep", "")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=self.main, check=True, env=self.env)
        subprocess.run(["git", "add", "-A"], cwd=self.main, check=True, env=self.env)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=self.main, check=True, env=self.env)
        subprocess.run(["git", "worktree", "add", "-q", "-b", "jks/T-1", self.wt], cwd=self.main, check=True,
                       env=self.env)
        self.write(self.main, ".jks/checks.json", MAIN_CHECKS)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, base, rel, data):
        with open(os.path.join(base, rel), "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def run_script(self, *args, cwd=None, extra_env=None):
        script = os.path.join(self.wt, SCRIPT_REL)
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        r = subprocess.run(["bash", script, *args], cwd=cwd or os.path.join(self.wt, "src", "deep"),
                           env=env, capture_output=True, text=True, timeout=30)
        return r.returncode, r.stdout, r.stderr

    def test_runs_main_checkout_command_from_worktree_root_with_arguments(self):
        rc, out, _ = self.run_script("where", "one", "two words")

        lines = out.splitlines()
        self.assertEqual(rc, 0, out)
        self.assertEqual(lines, [self.wt, "argc=2", "arg=one", "arg=two words", "exit status: 0"])

    def test_exit_status_is_printed_last_and_returned(self):
        rc, out, _ = self.run_script("fail")

        self.assertEqual(rc, 3)
        self.assertEqual(out.splitlines(), ["failing", "exit status: 3"])

    def test_runs_exercise_commands(self):
        rc, out, _ = self.run_script("cli", "show", "T-1", cwd=self.wt)

        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), ["cli got: show T-1", "exit status: 0"])

    def test_no_name_lists_names_and_runs_nothing(self):
        rc, out, err = self.run_script()

        self.assertNotEqual(rc, 0)
        for name in ("where", "fail", "five", "marker", "cli"):
            self.assertIn(f"  {name}\n", err)
        self.assertNotIn("exit status", out)
        self.assertFalse(os.path.exists(os.path.join(self.wt, "ran.marker")))

    def test_unknown_name_lists_names_and_runs_nothing(self):
        rc, out, err = self.run_script("nope", "marker")

        self.assertNotEqual(rc, 0)
        self.assertIn("no command named 'nope'", err)
        self.assertIn("  marker\n", err)
        self.assertEqual(out, "")
        self.assertFalse(os.path.exists(os.path.join(self.wt, "ran.marker")))

    def test_tail_prints_only_the_last_lines_then_status(self):
        rc, out, _ = self.run_script("--tail", "2", "five")

        self.assertEqual(rc, 4)
        self.assertEqual(out.splitlines(), ["line4", "line5", "exit status: 4"])

    def test_tail_equals_form_and_bad_count(self):
        rc, out, _ = self.run_script("--tail=1", "five")
        bad_rc, bad_out, bad_err = self.run_script("--tail", "x", "marker")

        self.assertEqual((rc, out.splitlines()), (4, ["line5", "exit status: 4"]))
        self.assertNotEqual(bad_rc, 0)
        self.assertIn("positive line count", bad_err)
        self.assertFalse(os.path.exists(os.path.join(self.wt, "ran.marker")))

    def test_metacharacters_reach_the_command_as_one_literal_argument(self):
        sub = "$(touch " + os.path.join(self.tmp, "pwned1") + ")"
        semi = "a; touch " + os.path.join(self.tmp, "pwned2")

        rc, out, _ = self.run_script("where", sub, semi)

        self.assertEqual(rc, 0, out)
        self.assertIn("argc=2", out)
        self.assertIn(f"arg={sub}\n", out)
        self.assertIn(f"arg={semi}\n", out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "pwned1")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "pwned2")))

    def test_output_over_max_lines_truncates_and_saves_full_log_in_worktree(self):
        rc, out, _ = self.run_script("five", extra_env={"JKS_RUN_MAX_LINES": "2"})

        lines = out.splitlines()
        self.assertEqual(rc, 4)
        self.assertRegex(lines[0], r"^\.\.\. \(showing last 2 of 5 lines; full output: \.jks/tasks/\.run-logs/five-.*\.log\)$")
        self.assertEqual(lines[1:], ["line4", "line5", "exit status: 4"])
        log_rel = lines[0].split("full output: ", 1)[1].rstrip(")")
        with open(os.path.join(self.wt, log_rel)) as f:
            self.assertEqual(f.read().splitlines(), ["line1", "line2", "line3", "line4", "line5"])

    def test_full_flag_and_zero_max_lines_bypass_default_cap(self):
        rc_full, out_full, _ = self.run_script("--full", "five", extra_env={"JKS_RUN_MAX_LINES": "2"})
        rc_zero, out_zero, _ = self.run_script("five", extra_env={"JKS_RUN_MAX_LINES": "0"})

        want = ["line1", "line2", "line3", "line4", "line5", "exit status: 4"]
        self.assertEqual((rc_full, out_full.splitlines()), (4, want))
        self.assertEqual((rc_zero, out_zero.splitlines()), (4, want))
        self.assertFalse(os.path.exists(os.path.join(self.wt, ".jks", "tasks", ".run-logs")))

    def test_invalid_max_lines_fails_without_running(self):
        rc, out, err = self.run_script("marker", extra_env={"JKS_RUN_MAX_LINES": "nope"})

        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("non-negative integer", err)
        self.assertFalse(os.path.exists(os.path.join(self.wt, "ran.marker")))

    def test_unwritable_run_logs_dir_falls_back_to_temp_file(self):
        blocker = os.path.join(self.wt, ".jks", "tasks")
        with open(blocker, "w") as f:
            f.write("not a directory")

        rc, out, _ = self.run_script("five", extra_env={"JKS_RUN_MAX_LINES": "2"})

        lines = out.splitlines()
        self.assertEqual(rc, 4)
        self.assertIn("showing last 2 of 5 lines; full output: ", lines[0])
        log_path = lines[0].split("full output: ", 1)[1].rstrip(")")
        self.assertTrue(os.path.isabs(log_path))
        try:
            with open(log_path) as f:
                self.assertEqual(f.read().splitlines(), ["line1", "line2", "line3", "line4", "line5"])
        finally:
            os.unlink(log_path)


class RunScriptWiring(unittest.TestCase):
    ENTRY = "bash .agents/plugins/jks/bin/run.sh"

    def read(self, *parts):
        with open(os.path.join(ROOT, *parts)) as f:
            return f.read()

    def test_script_is_shipped_executable_in_the_plugin(self):
        path = os.path.join(TEMPLATE, SCRIPT_REL)

        self.assertTrue(os.access(path, os.X_OK))

    def test_repo_agents_root_is_a_directory_and_uses_the_template_script(self):
        agents = os.path.join(ROOT, ".agents")

        self.assertTrue(os.path.isdir(agents))
        self.assertFalse(os.path.islink(agents))
        self.assertTrue(os.path.samefile(os.path.join(ROOT, SCRIPT_REL), os.path.join(TEMPLATE, SCRIPT_REL)))

    def test_worker_and_reviewer_claude_settings_allow_the_script(self):
        for role in ("worker", "reviewer"):
            allow = json.loads(self.read("project-template", ".jks", "settings", f"claude-{role}.json"))[
                "permissions"]["allow"]

            self.assertIn(f"Bash({self.ENTRY}:*)", allow, role)

    def test_shared_rules_and_role_prompts_name_the_script(self):
        rules = self.read("project-template", ".agents", "plugins", "jks", "rules", "AGENTS.md")
        worker = self.read("project-template", ".agents", "plugins", "jks", "agents", "worker.md")
        reviewer = self.read("project-template", ".agents", "plugins", "jks", "agents", "reviewer.md")

        for text in (rules, worker, reviewer):
            self.assertIn(self.ENTRY, text)

    def test_docs_describe_the_script_arguments_and_allow_lists(self):
        for doc in (self.read("README.md"), self.read("docs", "GUIDE.zh-TW.md")):
            self.assertIn(self.ENTRY, doc)
            self.assertIn('"$@"', doc)
            self.assertIn("--tail", doc)

        self.assertIn("no longer needs its own entry", self.read("README.md"))
        self.assertIn("不必再各自加進允許清單", self.read("docs", "GUIDE.zh-TW.md"))


if __name__ == "__main__":
    unittest.main()
