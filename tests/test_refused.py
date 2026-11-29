import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_gates import Base, PLUGIN, ROOT, sh
ST = [sys.executable, os.path.join(PLUGIN, "lib", "jks_state.py")]


def bash(cmd):
    return {"tool_name": "Bash", "tool_use_id": "toolu_1", "tool_input": {"command": cmd}}


class RefusedInPipeline(Base):
    def test_worker_and_reviewer_refusals_become_events_and_show_lists_them(self):
        long_cmd = "find . -name '*.tmp' " + "-o -name x " * 40
        p = self.project()
        p.task(limits={"max_rounds": 2})
        p.plan(worker={"1": {"denials": [bash("git check-ignore -v run.log"),
                                         {"tool_name": "Write", "tool_use_id": "t2",
                                          "tool_input": {"file_path": "/etc/hosts", "content": "x"}}]},
                       "2": {"denials": [bash(long_cmd)]}},
               reviewer={"calls": [{"status": {"A1": "fail"}, "denials": [bash("rm -rf build")]}, {}]})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        ev = p.events("refused")
        self.assertEqual(ev[:3], ["worker round 1: git check-ignore -v run.log",
                                  "worker round 1: Write /etc/hosts",
                                  "reviewer round 1: rm -rf build"])
        self.assertEqual(len(ev), 4)
        self.assertTrue(ev[3].startswith("worker round 2: find . -name '*.tmp'"))
        self.assertTrue(ev[3].endswith("…"))
        self.assertLessEqual(len(ev[3]), len("worker round 2: ") + 160)
        show = p.jks("show", "T-1")
        self.assertIn("REFUSED TOOL CALLS (4)", show)
        for detail in ev:
            self.assertIn(detail, show)
        self.assertEqual(len(json.loads(p.jks("show", "T-1", "--json"))["refused"]), 4)
        log = p.read("run.log")
        self.assertIn("T-1 round 1: worker had 2 refused tool calls", log)
        self.assertIn("T-1 round 1: reviewer had 1 refused tool call (", log)
        self.assertIn("T-1 round 2: worker had 1 refused tool call (", log)
        self.assertEqual(log.count("refused tool call"), 3)

    def test_no_refusals_and_no_list_record_nothing(self):
        p = self.project()
        p.task()
        p.plan(worker={"default": {"denials": []}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        self.assertEqual(p.status(), "review")
        self.assertEqual(p.events("refused"), [])
        self.assertNotIn("REFUSED", p.jks("show", "T-1"))
        self.assertNotIn("refused tool call", p.read("run.log"))
        self.assertIsNone(json.loads(p.read("review.raw.json"))["denials"])

    def test_refused_command_with_a_token_is_not_stored_in_full(self):
        gh = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
        bearer = "Zx9" + "Qw8Er7Ty6Ui5Op4As3Df2Gh1Jk0"
        pw = "hunter2" + "secret"
        p = self.project()
        p.task()
        p.plan(worker={"default": {"denials": [
            bash(f"GITHUB_TOKEN={gh} gh api /user"),
            bash(f"curl -H 'Authorization: Bearer {bearer}' https://example.invalid"),
            bash(f"mysql --password={pw} -e 'select 1'"),
            bash(f"git clone https://bob:{pw}@example.invalid/r.git"),
        ]}})

        rc, out = p.start()

        self.assertEqual(rc, 0, out)
        ev = p.events("refused")
        self.assertEqual(len(ev), 4)
        self.assertIn("worker round 1: GITHUB_TOKEN=[redacted] gh api /user", ev)
        dump = json.dumps(p.rows("SELECT * FROM events")) + p.read("run.log") + out + p.jks("show", "T-1")
        for secret in (gh, bearer, pw):
            self.assertNotIn(secret, dump)


class RefusalsCommand(Base):
    def raw(self, p, name, data):
        path = os.path.join(p.tmp, name)
        with open(path, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return path

    def refusals(self, p, task, raw, role="worker", rnd="1"):
        return sh(ST + ["refusals", "--project", "proj", "--task", task, "--role", role, "--round", rnd,
                        "--raw", raw], p.repo, p.env)

    def test_missing_list_broken_or_absent_output_is_silent(self):
        p = self.project()
        cases = [self.raw(p, "a.json", {"status": "SUCCESS"}), self.raw(p, "b.json", {"denials": None}),
                 self.raw(p, "c.json", "not json"), self.raw(p, "d.json", []), os.path.join(p.tmp, "missing.json")]

        outs = [self.refusals(p, "T-1", c) for c in cases]

        self.assertEqual(outs, [""] * len(cases))
        self.assertEqual(p.events("refused"), [])

    def test_report_groups_by_first_two_words_most_frequent_first(self):
        p = self.project()
        self.refusals(p, "T-1", self.raw(p, "1.json", {"denials": [
            bash("git check-ignore -v a"), bash("git check-ignore b"), bash("python3 - <<EOF"),
            bash("rm -rf x")]}))
        self.refusals(p, "T-2", self.raw(p, "2.json", {"denials": [
            bash("git check-ignore c"), bash("python3 - x"), {"tool_name": "WebFetch", "tool_input": {}}]}),
            role="reviewer", rnd="2")

        report = p.jks("report")

        section = report.split("## Refused commands (by first two words)\n", 1)[1].strip().splitlines()
        self.assertEqual(section, ["- git check-ignore: 3 refusals in 2 tickets",
                                   "- python3 -: 2 refusals in 2 tickets",
                                   "- WebFetch: 1 refusal in 1 ticket",
                                   "- rm -rf: 1 refusal in 1 ticket"])

    def test_report_without_refusals_says_none(self):
        p = self.project()

        report = p.jks("report")

        self.assertIn("## Refused commands (by first two words)\n- none", report)


class GuideRefused(unittest.TestCase):
    def test_guide_lists_refused_commands_as_a_signal_and_where_to_see_them(self):
        with open(os.path.join(ROOT, "docs", "GUIDE.zh-TW.md")) as f:
            guide = f.read()

        para = next(block for block in guide.split("\n\n") if "被拒絕的指令" in block)

        for where in ("`refused`", "`jks show <票>`", "`jks report`", "run.log"):
            self.assertIn(where, para)


if __name__ == "__main__":
    unittest.main()
