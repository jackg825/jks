import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import Base, PLUGIN, ROOT, sh

SILENCERS = os.path.join(PLUGIN, "lib", "silencers.sh")
GUARD = os.path.join(ROOT, "project-template", ".agents", "plugins", "jks", "hooks", "pretool-guard.sh")


class SilencerGate(Base):
    def test_added_silencers_fail_the_gate(self):
        cases = (
            ("src/app.ts", "// " + "eslint" + "-disable-next-line\nexport const x = 1;\n"),
            ("src/app.dart", "// " + "ignore" + ": avoid_print\nvoid main() {}\n"),
            ("src/app.py", "x = 1  # " + "no" + "qa: F401\n"),
            ("src/lint.py", "# " + "pylint" + ": disable=unused-variable\nx = 1\n"),
            ("src/types.ts", "// " + "@ts" + "-ignore\nexport const y: any = 1;\n"),
            ("src/App.java", "@" + "Suppress" + "Warnings(\"unchecked\")\nclass App {}\n"),
            ("tests/test_a.py", "@" + "unittest" + ".skip('later')\ndef test_x(): pass\n"),
            ("tests/test_b.py", "@" + "pytest" + ".mark.xfail\ndef test_y(): pass\n"),
            ("tests/app.test.ts", "it." + "skip('later', () => {});\n"),
            ("tests/app_test.go", "func TestX(t *testing.T) { t." + "Skip(\"later\") }\n"),
            ("test/widget_test.dart", "@" + "Skip('broken')\nvoid main() {}\n"),
            ("test/unit_test.dart", "void main() { test('x', () {}, " + "skip" + ": true); }\n"),
            ("test/reason_test.dart", "void main() { test('y', () {}, " + "skip" + ": 'wip'); }\n"),
        )
        for path, content in cases:
            with self.subTest(path=path):
                p = self.project()
                p.task(limits={"max_rounds": 1})
                p.plan(worker={"default": {"test_file": {"path": path, "content": content}}})

                rc, out = p.start()

                self.assertEqual(rc, 4, out)
                self.assertEqual([c["role"] for c in p.calls()], ["worker"])
                self.assertIn("silencers", p.read("checks/failed.txt").split())
                fb = p.read("checks.feedback.md")
                self.assertIn(f"Lint/type/test silencer in {path}", fb)

    def test_iterator_skip_method_does_not_false_positive(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"test_file": {
            "path": "src/app.dart",
            "content": "final rest = items.skip(1).toList();\nfinal run = test('ok', () {}, " + "skip" + ": false);\n",
        }}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertNotIn("silencers", p.read("checks/failed.txt").split())

    def test_non_ascii_filename_silencer_is_caught_in_range_and_staged(self):
        p = self.project()
        body = "".join(f"line_{i} = {i}\n" for i in range(15))
        p.write("src/舊檔.py", body)
        sh(["git", "add", "src/舊檔.py"], p.repo, p.env)
        sh(["git", "commit", "-q", "-m", "seed utf8"], p.repo, p.env)
        base = sh(["git", "rev-parse", "HEAD"], p.repo, p.env).strip()

        sh(["git", "mv", "src/舊檔.py", "src/中文測試.py"], p.repo, p.env)
        p.write("src/中文測試.py", body + "x = 1  # " + "no" + "qa: F401\n")
        sh(["git", "add", "src/中文測試.py"], p.repo, p.env)

        r_staged = subprocess.run(["bash", SILENCERS, "--staged"], cwd=p.repo, env=p.env, capture_output=True, text=True)
        self.assertEqual(r_staged.returncode, 1, r_staged.stderr)
        self.assertIn("src/中文測試.py", r_staged.stderr)

        sh(["git", "commit", "-q", "-m", "utf8 rename silence"], p.repo, p.env)
        r_range = subprocess.run(["bash", SILENCERS, "--range", f"{base}...HEAD"], cwd=p.repo, env=p.env, capture_output=True, text=True)
        self.assertEqual(r_range.returncode, 1, r_range.stdout)
        self.assertIn("1\tsrc/中文測試.py", r_range.stdout)

    def test_docs_and_preexisting_silencers_do_not_fail(self):
        p = self.project()
        p.write("src/legacy.ts", "// " + "eslint" + "-disable-next-line\nexport const a = 1;\n")
        sh(["git", "add", "src/legacy.ts"], p.repo, p.env)
        sh(["git", "commit", "-q", "-m", "legacy"], p.repo, p.env)
        p.task(scope={"paths": ["src/", "docs/"]})
        p.plan(worker={"default": {
            "test_file": {
                "path": "src/legacy.ts",
                "content": "// " + "eslint" + "-disable-next-line\nexport const a = 2;\n",
            }
        }})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertNotIn("silencers", p.read("checks/failed.txt").split())

    def test_renamed_file_adding_silencer_is_caught_in_range_and_staged(self):
        p = self.project()
        body = "".join(f"line_{i} = {i}\n" for i in range(20))
        p.write("src/old.py", body)
        sh(["git", "add", "src/old.py"], p.repo, p.env)
        sh(["git", "commit", "-q", "-m", "seed"], p.repo, p.env)
        base = sh(["git", "rev-parse", "HEAD"], p.repo, p.env).strip()

        sh(["git", "mv", "src/old.py", "src/renamed.py"], p.repo, p.env)
        p.write("src/renamed.py", body + "x = 1  # " + "no" + "qa: F401\n")
        sh(["git", "add", "src/renamed.py"], p.repo, p.env)

        r_staged = subprocess.run(["bash", SILENCERS, "--staged"], cwd=p.repo, env=p.env, capture_output=True, text=True)
        self.assertEqual(r_staged.returncode, 1, r_staged.stderr)
        self.assertIn("src/renamed.py", r_staged.stderr)

        sh(["git", "commit", "-q", "-m", "rename and silence"], p.repo, p.env)
        r_range = subprocess.run(["bash", SILENCERS, "--range", f"{base}...HEAD"], cwd=p.repo, env=p.env, capture_output=True, text=True)
        self.assertEqual(r_range.returncode, 1, r_range.stdout)
        self.assertIn("1\tsrc/renamed.py", r_range.stdout)

    def test_pure_rename_with_preexisting_silencer_does_not_fail(self):
        p = self.project()
        body = "x = 1  # " + "no" + "qa: F401\n" + "".join(f"line_{i} = {i}\n" for i in range(20))
        p.write("src/old.py", body)
        sh(["git", "add", "src/old.py"], p.repo, p.env)
        sh(["git", "commit", "-q", "-m", "seed legacy"], p.repo, p.env)
        base = sh(["git", "rev-parse", "HEAD"], p.repo, p.env).strip()

        sh(["git", "mv", "src/old.py", "src/moved.py"], p.repo, p.env)
        r_staged = subprocess.run(["bash", SILENCERS, "--staged"], cwd=p.repo, env=p.env, capture_output=True, text=True)
        self.assertEqual(r_staged.returncode, 0, r_staged.stderr)

        sh(["git", "commit", "-q", "-m", "pure rename"], p.repo, p.env)
        r_range = subprocess.run(["bash", SILENCERS, "--range", f"{base}...HEAD"], cwd=p.repo, env=p.env, capture_output=True, text=True)
        self.assertEqual(r_range.returncode, 0, r_range.stdout)

    def test_silencers_script_and_this_test_do_not_self_trip(self):
        p = self.project()
        base = sh(["git", "rev-parse", "HEAD"], p.repo, p.env).strip()
        for src, dst in ((SILENCERS, "src/silencers.sh"), (os.path.abspath(__file__), "tests/test_silencers_copy.py")):
            with open(src, encoding="utf-8") as f:
                p.write(dst, f.read())
        sh(["git", "add", "src/silencers.sh", "tests/test_silencers_copy.py"], p.repo, p.env)
        sh(["git", "commit", "-q", "-m", "add self files"], p.repo, p.env)

        r = subprocess.run(["bash", SILENCERS, "--range", f"{base}...HEAD"], cwd=p.repo, env=p.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, f"self-tripped:\n{r.stdout}{r.stderr}")

    def test_markdown_docs_mentioning_silencers_do_not_fail(self):
        p = self.project()
        p.task(scope={"paths": ["src/", "docs/"]})
        p.plan(worker={"default": {
            "test_file": {
                "path": "docs/notes.md",
                "content": "Do not add " + "eslint" + "-disable or @ts" + "-ignore.\n",
            }
        }})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertNotIn("silencers", p.read("checks/failed.txt").split())

    def test_allow_silencers_opt_out_in_task_json(self):
        p = self.project()
        p.task(verify={"allow_silencers": True})
        p.plan(worker={"default": {"test_file": {"path": "src/app.ts", "content": "// " + "eslint" + "-disable\n"}}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)

    def test_silencers_disabled_in_checks_json(self):
        p = self.project()
        with open(os.path.join(p.repo, ".jks", "checks.json")) as f:
            spec = json.load(f)
        spec["silencers"] = False
        p.write(".jks/checks.json", json.dumps(spec))
        sh(["git", "commit", "-qam", "disable silencers"], p.repo, p.env)
        p.task()
        p.plan(worker={"default": {"test_file": {"path": "src/app.py", "content": "x = 1  # " + "type" + ": ignore\n"}}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)

    def test_staged_mode_blocks_staged_silencer_and_passes_clean(self):
        p = self.project()
        p.write("src/bad.dart", "// " + "ignore" + "_for_file: unused_import\n")
        sh(["git", "add", "src/bad.dart"], p.repo, p.env)

        r_bad = subprocess.run(["bash", SILENCERS, "--staged"], cwd=p.repo, env=p.env, capture_output=True, text=True)

        self.assertEqual(r_bad.returncode, 1)
        self.assertIn("src/bad.dart", r_bad.stderr)

        p.write("src/bad.dart", "void main() {}\n")
        sh(["git", "add", "src/bad.dart"], p.repo, p.env)

        r_ok = subprocess.run(["bash", SILENCERS, "--staged"], cwd=p.repo, env=p.env, capture_output=True, text=True)

        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)


class PretoolBypassGuard(unittest.TestCase):
    def guard(self, cmd, role="worker"):
        env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
        if role is not None:
            env["JKS_ROLE"] = role
        r = subprocess.run(["bash", GUARD], input=json.dumps({"toolCall": {"args": {"CommandLine": cmd}}}),
                           env=env, capture_output=True, text=True)
        return r.stdout

    def test_blocks_git_hook_bypass_flags_without_blocking_normal_git(self):
        for bad in (
            "git commit --no-verify -m x",
            "git commit --no-veri -m x",
            "git commit --no-ver -m x",
            "git commit -n -m x",
            "git commit -nm x",
            "git commit -an -m x",
            "git commit -anm x",
            "git -c core.hooksPath=/dev/null commit -m x",
            "git merge --no-verify feat",
        ):
            self.assertIn('"decision": "deny"', self.guard(bad), bad)
        for ok in (
            "git log -n 5",
            "git diff --stat",
            "git commit -m 'normal commit'",
            "git commit --amend --no-edit",
            "git commit -am 'fix bug'",
        ):
            self.assertEqual(self.guard(ok), "", ok)

    def test_interactive_session_prompts_only_for_destructive_commands_while_roles_deny_all(self):
        for cmd in (
            "git push --force origin main",
            "git push -f origin feat",
            "git push --force-with-lease origin feat",
            "git push origin +main",
            "git reset --hard HEAD",
            "git commit --no-verify -m x",
            "firebase deploy",
            "sudo ls",
        ):
            self.assertIn('"decision": "force_ask"', self.guard(cmd, role=None), cmd)
            self.assertIn('"decision": "deny"', self.guard(cmd, role="worker"), cmd)
        for cmd in (
            "git push -u origin feat/branch",
            "git push origin main",
            "git push --follow-tags origin main",
            "gh pr create --fill",
            "gh pr merge 2 --squash --delete-branch",
            "gh pr close 2",
        ):
            self.assertEqual(self.guard(cmd, role=None), "", cmd)
            self.assertIn('"decision": "deny"', self.guard(cmd, role="worker"), cmd)
        for ok in ("jks board", "git commit -m 'interactive commit'"):
            self.assertEqual(self.guard(ok, role=None), "", ok)


if __name__ == "__main__":
    unittest.main()
