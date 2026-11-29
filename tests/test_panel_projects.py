import json
import os
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JKS, PLUGIN, ROOT, Base, sh  # noqa: E402

MAIN_JS = os.path.join(ROOT, "herdr-app", "mods", "jks-centre", "main.js")
GUIDE = os.path.join(ROOT, "docs", "GUIDE.zh-TW.md")
NODE = shutil.which("node")

HARNESS = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const line = (name) => src.match(new RegExp("^const " + name + " = .*;$", "m"))[0];
const body = src.match(/\n  picker\(t\) \{\n([\s\S]*?)\n  \}\n/)[1];
const chain = () => {
  const el = { kids: [], child(x) { el.kids.push(x); return el; }, children(xs) { el.kids.push(...xs); return el; } };
  const px = new Proxy(el, { get: (o, k) => (k in o ? o[k] : () => px) });
  el.child = (x) => { el.kids.push(x); return px; };
  el.children = (xs) => { el.kids.push(...xs); return px; };
  return px;
};
const h_flex = chain, div = chain;
const fn = new Function("h_flex", "div", line("target") + "\n" + line("newTicket") +
  "\nreturn { target, newTicket, picker: function (t) {\n" + body + "\n} };");
const lib = fn(h_flex, div);
const input = JSON.parse(process.argv[2]);
const view = { snap: { projects: input.projects }, chosen: null, picking: false,
  button: (_t, id, text, action, kind) => ({ id, text, action, kind }) };
const cx = { notify() {} };
const show = () => lib.picker.call(view, {}).map((x) => (x.kids ? x.kids.filter((k) => typeof k.text === "string").map((k) => k.text) : x.text));
const out = { first: show(), start: lib.target(view.snap.projects, view.chosen) };
const chip = lib.picker.call(view, {})[0];
if (chip) {
  chip.action(cx);
  out.open = show();
  const pick = lib.picker.call(view, {})[1].kids.find((k) => k.text === input.pick);
  if (pick) pick.action(cx);
  out.after = show();
}
out.ticket = lib.newTicket("panel ticket", lib.target(view.snap.projects, view.chosen));
console.log(JSON.stringify(out));
"""


def git_repo(path, env):
    os.makedirs(path)
    sh(["git", "init", "-q", "-b", "main"], path, env)
    with open(os.path.join(path, "README"), "w") as f:
        f.write("x\n")
    sh(["git", "add", "-A"], path, env)
    sh(["git", "commit", "-q", "-m", "init"], path, env)


class WithProjects(Base):
    def setup_projects(self):
        p = self.project()
        other = os.path.join(p.tmp, "other")
        gone = os.path.join(p.tmp, "gone")
        git_repo(other, p.env)
        git_repo(gone, p.env)
        state = [sys.executable, os.path.join(PLUGIN, "lib", "jks_state.py"), "task", "add"]
        sh(state + ["--project", "other", "--task", "T-1", "--repo-dir", other], other, p.env)
        sh(state + ["--project", "gone", "--task", "T-1", "--repo-dir", gone], gone, p.env)
        shutil.rmtree(gone)
        return p, other

    def snapshot(self, p, *extra):
        return json.loads(sh(JKS + ["ui", "snapshot", "1", *extra], p.repo, p.env))


class Projects(WithProjects):
    def test_snapshot_lists_projects_with_tickets_and_the_installed_repo(self):
        p, other = self.setup_projects()

        snap = self.snapshot(p, "--repo", p.repo)

        names = [(x["name"], os.path.realpath(x["repo"]), x["home"]) for x in snap["projects"]]
        self.assertEqual(names, [("proj", os.path.realpath(p.repo), True),
                                 ("other", os.path.realpath(other), False)])

    def test_installed_repo_is_listed_without_any_ticket_and_from_a_subdirectory(self):
        p = self.project()

        snap = self.snapshot(p, "--repo", os.path.join(p.repo, "src"))

        self.assertEqual([(x["name"], x["home"]) for x in snap["projects"]], [("proj", True)])

    def test_snapshot_without_repo_still_lists_ticket_projects(self):
        p, other = self.setup_projects()

        snap = self.snapshot(p)

        self.assertEqual([x["name"] for x in snap["projects"]], ["other"])

    def test_panel_passes_its_repo_to_the_snapshot(self):
        with open(MAIN_JS) as f:
            src = f.read()

        self.assertRegex(src, r'\["ui", "snapshot", String\(this\.win\), "--repo", home\]')
        self.assertRegex(src, r'const home = \(props\(\) \?\? \{\}\)\.repo;')


@unittest.skipUnless(NODE, "node is needed to run the panel's new-ticket logic")
class PanelNewTicket(WithProjects):
    def panel(self, projects, pick=None):
        r = subprocess.run([NODE, "-e", HARNESS, MAIN_JS, json.dumps({"projects": projects, "pick": pick})],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def run_ticket(self, p, ticket):
        cwd = ticket.get("cwd") or p.repo
        return subprocess.run(JKS + ticket["args"], cwd=cwd, env=p.env, capture_output=True, text=True)

    def test_box_shows_the_target_starts_on_home_and_switches_to_another_project(self):
        p, other = self.setup_projects()
        projects = self.snapshot(p, "--repo", p.repo)["projects"]

        out = self.panel(projects, pick="other")

        self.assertEqual(out["first"], ["→ proj ▾"])
        self.assertEqual(out["start"]["name"], "proj")
        self.assertEqual(out["open"][0], "→ proj ▾")
        self.assertEqual(out["open"][1], ["proj", "other"])
        self.assertEqual(out["after"], ["→ other ▾"])

    def test_opening_with_another_project_runs_jks_new_there_and_lists_it(self):
        p, other = self.setup_projects()
        projects = self.snapshot(p, "--repo", p.repo)["projects"]
        out = self.panel(projects, pick="other")

        r = self.run_ticket(p, out["ticket"])

        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("other/T-2 draft", r.stdout)
        self.assertTrue(os.path.isfile(os.path.join(other, ".jks", "tasks", "T-2", "task.json")))
        self.assertFalse(os.path.exists(os.path.join(p.repo, ".jks", "tasks", "T-2")))
        snap = self.snapshot(p, "--repo", p.repo)
        refs = [row["ref"] for row in snap["sections"]["backlog"]["rows"]]
        self.assertIn("other/T-2", refs)

    def test_single_project_box_has_no_extra_step(self):
        p = self.project()
        projects = self.snapshot(p, "--repo", p.repo)["projects"]

        out = self.panel(projects)

        self.assertEqual(out["first"], [])
        self.assertEqual(out["ticket"]["args"], ["new", "panel ticket"])
        r = self.run_ticket(p, out["ticket"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("proj/T-1 draft", r.stdout)

    def test_home_project_keeps_todays_command(self):
        p, _ = self.setup_projects()
        projects = self.snapshot(p, "--repo", p.repo)["projects"]

        out = self.panel(projects)

        self.assertEqual(out["ticket"]["args"], ["new", "panel ticket"])

    def test_create_uses_the_chosen_project(self):
        with open(MAIN_JS) as f:
            src = f.read()
        create = re.search(r"\n  create\(cx\) \{\n([\s\S]*?)\n  \}\n", src).group(1)

        self.assertIn("target(this.snap?.projects, this.chosen)", create)
        self.assertIn("newTicket(title, project)", create)
        self.assertRegex(create, r"this\.act\(cx, args, cwd \? \{ repo_dir: cwd \} : null")


class GuidePanelProjects(unittest.TestCase):
    def test_guide_says_panel_spans_projects_and_how_to_pick_one(self):
        with open(GUIDE) as f:
            text = f.read()

        self.assertIn("面板列出狀態資料庫裡所有專案的票", text)
        self.assertIn("點它選別的專案", text)


if __name__ == "__main__":
    unittest.main()
