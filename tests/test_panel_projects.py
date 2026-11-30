import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JKS, PLUGIN, ROOT, Base, sh  # noqa: E402

MAIN_JS = os.path.join(ROOT, "herdr-app", "mods", "jks-centre", "main.js")
GUIDE = os.path.join(ROOT, "docs", "GUIDE.zh-TW.md")
NODE = shutil.which("node") or next((p for p in ("/opt/homebrew/bin/node", "/usr/local/bin/node") if os.path.exists(p)), None)

UI_STUB = r"""
export const chain = () => {
  const el = { kids: [], id: null, click: null };
  const px = new Proxy(el, { get: (o, k) => {
    if (k === "__el") return o;
    if (k === "child") return (x) => { o.kids.push(x); return px; };
    if (k === "children") return (xs) => { o.kids.push(...xs.filter((x) => x !== null && x !== undefined)); return px; };
    if (k === "id") return (v) => { o.id = v; return px; };
    if (k === "on_click") return (f) => { o.click = f; return px; };
    if (k === "when") return (c, f) => (c ? f(px) : px);
    return () => px;
  } });
  return px;
};
"""

STUBS = {
    "gpui-kit": UI_STUB + "export class View {}\nexport const div = chain;\n",
    "gpui-base": UI_STUB + (
        "export const v_flex = chain, h_flex = chain;\n"
        "export const InputState = { new: () => ({ on() {}, value: () => '', set_value() {}, focus() {} }) };\n"
        "export const Input = { new: () => chain() };\n"),
    "herdr": (
        "export const calls = [];\n"
        "export const runs = [];\n"
        "export const state = { props: {}, reply: () => ({ code: 0, stdout: '' }) };\n"
        "export const exec = async (cmd, args, opts) => { calls.push({ args, cwd: opts.cwd }); return state.reply(args); };\n"
        "export const props = () => state.props;\n"
        "export const theme = () => new Proxy({}, { get: (_o, k) => String(k) });\n"
        "export const run = (name, args) => { runs.push({ name, args }); };\n"
        "export const notify = () => {}, window = () => ({ visible: true }), setBadge = () => {};\n"
        "export const checking = () => true;\n"),
}

DRIVER = r"""
import JksCentre from "./main.js";
import { calls, state } from "herdr";
const input = JSON.parse(process.argv[2]);
state.props = { jks: "jks", repo: input.home, env: {} };
state.reply = (args) => (args.includes("snapshot") ? { code: 0, stdout: JSON.stringify(input.snap) } : { code: 0, stdout: "ok" });
const pending = [];
const cx = { notify() {}, stop_propagation() {}, spawn: (f) => pending.push(f(cx)) };
const settle = async () => { while (pending.length) await pending.shift(); };
const walk = (n, out = []) => {
  const el = n && n.__el;
  if (!el) return out;
  out.push(el);
  el.kids.forEach((k) => walk(k, out));
  return out;
};
const text = (el) => el.kids.filter((k) => typeof k === "string").join("");
const view = new JksCentre();
view.init({}, cx);
view.refresh(cx);
await settle();
const tree = () => walk(view.render());
const byId = (pre) => tree().filter((el) => typeof el.id === "string" && el.id.startsWith(pre));
const out = { snapshot: calls[0].args.slice(calls[0].args.indexOf("jks") + 1) };
out.header = tree().some((el) => text(el) === "0 待你");
out.first = byId("new-project").map(text);
const chip = byId("new-project")[0];
if (chip) {
  chip.click({}, cx);
  out.open = byId("new-project-").map(text);
  const pick = byId("new-project-").find((el) => text(el) === input.pick);
  if (pick) pick.click({}, cx);
  out.after = byId("new-project").map(text);
}
view.title = "panel ticket";
const before = calls.length;
tree().find((el) => el.id === "new").click({}, cx);
await settle();
const made = calls.slice(before).find((c) => c.args.includes("new"));
out.ticket = { args: made.args.slice(made.args.indexOf("jks") + 1), cwd: made.cwd };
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

    def test_snapshot_lists_outside_setup_project_before_any_ticket(self):
        p = self.project()
        ext = os.path.join(p.tmp, "extrepo")
        git_repo(ext, p.env)
        sh(JKS + ["setup", "--repo", ext], p.tmp, p.env)

        snap = self.snapshot(p, "--repo", p.repo)

        names = [(x["name"], os.path.realpath(x["repo"]), x["home"]) for x in snap["projects"]]
        self.assertEqual(names, [("proj", os.path.realpath(p.repo), True),
                                 ("extrepo", os.path.realpath(ext), False)])


@unittest.skipUnless(NODE, "node is needed to load the panel module")
class PanelNewTicket(WithProjects):
    def panel(self, p, snap, pick=None):
        d = os.path.join(p.tmp, "panel")
        for name, src in STUBS.items():
            os.makedirs(os.path.join(d, "node_modules", name))
            with open(os.path.join(d, "node_modules", name, "package.json"), "w") as f:
                json.dump({"name": name, "type": "module", "main": "index.js"}, f)
            with open(os.path.join(d, "node_modules", name, "index.js"), "w") as f:
                f.write(src)
        with open(os.path.join(d, "package.json"), "w") as f:
            json.dump({"type": "module"}, f)
        shutil.copy(MAIN_JS, os.path.join(d, "main.js"))
        with open(os.path.join(d, "driver.js"), "w") as f:
            f.write(DRIVER)
        r = subprocess.run([NODE, "driver.js", json.dumps({"home": p.repo, "snap": snap, "pick": pick})], cwd=d,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_panel_module_loads_and_asks_the_snapshot_for_its_repo(self):
        p = self.project()

        out = self.panel(p, self.snapshot(p, "--repo", p.repo))

        self.assertEqual(out["snapshot"], ["ui", "snapshot", "1", "--repo", p.repo])
        self.assertTrue(out["header"])

    def run_ticket(self, p, ticket):
        cwd = ticket.get("cwd") or p.repo
        return subprocess.run(JKS + ticket["args"], cwd=cwd, env=p.env, capture_output=True, text=True)

    def test_box_shows_the_target_starts_on_home_and_switches_to_another_project(self):
        p, other = self.setup_projects()

        out = self.panel(p, self.snapshot(p, "--repo", p.repo), pick="other")

        self.assertEqual(out["first"], ["→ proj ▾"])
        self.assertEqual(out["open"], ["proj", "other"])
        self.assertEqual(out["after"], ["→ other ▾"])

    def test_opening_with_another_project_runs_jks_new_there_and_lists_it(self):
        p, other = self.setup_projects()
        out = self.panel(p, self.snapshot(p, "--repo", p.repo), pick="other")

        r = self.run_ticket(p, out["ticket"])

        self.assertEqual(out["ticket"]["args"], ["new", "panel ticket", "--repo", other])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("other/T-2 draft", r.stdout)
        self.assertTrue(os.path.isfile(os.path.join(other, ".jks", "tasks", "T-2", "task.json")))
        self.assertFalse(os.path.exists(os.path.join(p.repo, ".jks", "tasks", "T-2")))
        snap = self.snapshot(p, "--repo", p.repo)
        refs = [row["ref"] for row in snap["sections"]["backlog"]["rows"]]
        self.assertIn("other/T-2", refs)

    def test_single_project_box_has_no_extra_step(self):
        p = self.project()

        out = self.panel(p, self.snapshot(p, "--repo", p.repo))

        self.assertEqual(out["first"], [])
        self.assertEqual(out["ticket"], {"args": ["new", "panel ticket"], "cwd": p.repo})
        r = self.run_ticket(p, out["ticket"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("proj/T-1 draft", r.stdout)

    def test_home_project_keeps_todays_command(self):
        p, _ = self.setup_projects()

        out = self.panel(p, self.snapshot(p, "--repo", p.repo))

        self.assertEqual(out["ticket"], {"args": ["new", "panel ticket"], "cwd": p.repo})

    def test_review_drawer_opens_worktree_tab(self):
        p = self.project()
        d = os.path.join(p.tmp, "panel-wt")
        for name, src in STUBS.items():
            os.makedirs(os.path.join(d, "node_modules", name))
            with open(os.path.join(d, "node_modules", name, "package.json"), "w") as f:
                json.dump({"name": name, "type": "module", "main": "index.js"}, f)
            with open(os.path.join(d, "node_modules", name, "index.js"), "w") as f:
                f.write(src)
        with open(os.path.join(d, "package.json"), "w") as f:
            json.dump({"type": "module"}, f)
        shutil.copy(MAIN_JS, os.path.join(d, "main.js"))
        wt = os.path.join(p.home, "worktrees", "proj", "T-1")
        driver = r"""
import JksCentre from "./main.js";
import { runs, state } from "herdr";
const wt = process.argv[2];
const row = { ref: "proj/T-1", project: "proj", task: "T-1", title: "Ready", status: "review", priority: 2, stage: "approved", age: 10 };
const snap = { ready: true, counts: { needs: 0, running: 0, today: 1, cost: 0 }, sections: { review: { total: 1, rows: [row] } }, projects: [] };
const detail = { ...row, worktree: wt, harness: "agy", model: "gemini-4-neon-medium", cost: 0, events: [] };
state.props = { jks: "jks", repo: "/tmp", env: {}, open: "proj/T-1" };
state.reply = (args) => ({ code: 0, stdout: JSON.stringify(args.includes("detail") ? detail : snap) });
const pending = [];
const cx = { notify() {}, stop_propagation() {}, spawn: (f) => pending.push(f(cx)) };
const settle = async () => { while (pending.length) await pending.shift(); };
const walk = (n, out = []) => { const el = n && n.__el; if (!el) return out; out.push(el); el.kids.forEach((k) => walk(k, out)); return out; };
const view = new JksCentre();
view.init({}, cx);
view.refresh(cx);
await settle();
const btn = walk(view.render()).find((el) => el.id === "a-wt-proj/T-1");
if (btn) btn.click({}, cx);
console.log(JSON.stringify({ found: Boolean(btn), runs }));
"""
        with open(os.path.join(d, "driver_wt.js"), "w") as f:
            f.write(driver)
        r = subprocess.run([NODE, "driver_wt.js", wt], cwd=d, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(out["found"])
        self.assertEqual(out["runs"], [{"name": "tab.new", "args": {"name": "T-1 review", "folder": wt, "focus": True}}])

    def test_create_ignores_busy_and_refresh_drops_stale_responses(self):
        p = self.project()
        d = os.path.join(p.tmp, "panel-race")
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
const deferred = [];
state.props = { jks: "jks", repo: "/tmp", env: {} };
state.reply = (args) => new Promise((resolve) => deferred.push({ args, resolve }));
const pending = [];
const cx = { notify() {}, stop_propagation() {}, spawn: (f) => pending.push(f(cx)) };
const view = new JksCentre();
view.init({}, cx);
let cleared = 0;
view.newInput.set_value = () => { cleared += 1; };
view.busy = true;
view.title = "keep me";
view.create(cx);
const busyResult = { title: view.title, cleared };
view.busy = false;
view.win = 1;
view.refresh(cx);
view.win = 2;
view.refresh(cx);
deferred[1].resolve({ code: 0, stdout: JSON.stringify({ ready: true, window: "30d", counts: { needs: 0 }, sections: {} }) });
await pending[1];
deferred[0].resolve({ code: 0, stdout: JSON.stringify({ ready: true, window: "7d", counts: { needs: 0 }, sections: {} }) });
await pending[0];
console.log(JSON.stringify({
  busyResult,
  finalWindow: view.snap?.window,
  reqWins: deferred.map((d) => d.args.slice(d.args.indexOf("jks") + 1)),
}));
"""
        with open(os.path.join(d, "driver_race.js"), "w") as f:
            f.write(driver)

        r = subprocess.run([NODE, "driver_race.js"], cwd=d, capture_output=True, text=True, timeout=30)

        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["busyResult"], {"title": "keep me", "cleared": 0})
        self.assertEqual(out["finalWindow"], "30d")
        self.assertEqual(out["reqWins"], [["ui", "snapshot", "1", "--repo", "/tmp"], ["ui", "snapshot", "2", "--repo", "/tmp"]])


class GuidePanelProjects(unittest.TestCase):
    def test_guide_says_panel_spans_projects_and_how_to_pick_one(self):
        with open(GUIDE) as f:
            text = f.read()

        self.assertIn("面板列出狀態資料庫裡所有專案的票", text)
        self.assertIn("點它選別的專案", text)


if __name__ == "__main__":
    unittest.main()
