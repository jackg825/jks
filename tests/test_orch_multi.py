import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JKS, PLUGIN, ROOT, STUB_BIN, sh

TEMPLATE = os.path.join(ROOT, "project-template")
GUARD = os.path.join(ROOT, "plugins", "jks-guard", "hooks", "pretool-guard.sh")


def make_exe(directory, name, body):
    path = os.path.join(directory, name)
    with open(path, "w") as f:
        f.write(body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class Workspace:
    """Multi-repo test harness with a non-git workspace root and shared $JKS_HOME."""

    def __init__(self, harness="agy"):
        self.tmp = tempfile.mkdtemp(prefix="jks-multi-")
        self.ws = os.path.join(self.tmp, "workspace")
        self.home = os.path.join(self.tmp, "home")
        self.stub = os.path.join(self.tmp, "stub")
        os.makedirs(self.ws)
        os.makedirs(self.stub)
        gitconfig = os.path.join(self.tmp, "gitconfig")
        with open(gitconfig, "w") as f:
            f.write("[user]\n\tname = Test\n\temail = test@example.invalid\n[commit]\n\tgpgsign = false\n")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("JKS_", "HERDR_", "HC_", "GIT_")) and k != "STUB_DIR"}
        env.update(
            PATH=f"{STUB_BIN}:{PLUGIN}/bin:{env.get('PATH', '/usr/bin:/bin')}",
            JKS_HOME=self.home,
            JKS_HARNESS=harness,
            JKS_WORKER_MODEL="stub-worker",
            JKS_REVIEWER_MODEL="stub-reviewer",
            STUB_DIR=self.stub,
            GIT_CONFIG_GLOBAL=gitconfig,
            GIT_CONFIG_NOSYSTEM="1",
        )
        self.env = env
        self.repos = {}

    def add_repo(self, name, outside=True):
        repo = os.path.join(self.ws, name)
        os.makedirs(os.path.join(repo, "src"))
        open(os.path.join(repo, "src", ".keep"), "w").close()
        sh(["git", "init", "-q", "-b", "main"], repo, self.env)
        if not outside:
            for d in (".jks", ".agents"):
                shutil.copytree(os.path.join(TEMPLATE, d), os.path.join(repo, d))
            with open(os.path.join(repo, ".jks", "checks.json"), "w") as f:
                json.dump({"commands": [{"name": "ok", "run": "true"}]}, f)
        sh(["git", "add", "-A"], repo, self.env)
        sh(["git", "commit", "-q", "-m", "init"], repo, self.env)
        self.repos[name] = repo
        if outside:
            self.ok("setup", "--repo", repo, cwd=self.ws)
            with open(os.path.join(self.home, "projects", name, "checks.json"), "w") as f:
                json.dump({"commands": [{"name": "ok", "run": "true"}]}, f)
        return repo

    def run(self, *args, cwd=None, extra_env=None):
        env = dict(self.env, **(extra_env or {}))
        r = subprocess.run(JKS + list(args), cwd=cwd or self.ws, env=env, capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr

    def ok(self, *args, cwd=None, extra_env=None):
        rc, out = self.run(*args, cwd=cwd, extra_env=extra_env)
        if rc != 0:
            raise AssertionError(f"jks {' '.join(args)} exited {rc}: {out}")
        return out

    def ticket(self, project, title="work"):
        out = self.ok("new", title, "--repo", self.repos[project])
        lines = out.strip().splitlines()
        ref = lines[0].split()[0]
        path = lines[1].strip()
        with open(path) as f:
            spec = json.load(f)
        spec.update(scope={"paths": ["src/"]}, acceptance=[{"id": "A1", "text": "works"}])
        with open(path, "w") as f:
            json.dump(spec, f)
        return ref, path

    def calls(self):
        path = os.path.join(self.stub, "calls.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def clear_calls(self):
        path = os.path.join(self.stub, "calls.jsonl")
        if os.path.exists(path):
            os.remove(path)

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class MultiBase(unittest.TestCase):
    def workspace(self, harness="agy"):
        w = Workspace(harness=harness)
        self.addCleanup(w.cleanup)
        return w


class OrchArgParsing(MultiBase):
    def test_rejects_invalid_flag_combinations_and_missing_feature(self):
        w = self.workspace()

        rc_both, out_both = w.run("orch", "--feature", "F-1", "--global")
        rc_missing_val, out_missing_val = w.run("orch", "--feature")
        rc_flag_val, out_flag_val = w.run("orch", "--feature", "--global")
        rc_unknown, out_unknown = w.run("orch", "--bogus")
        rc_no_feat, out_no_feat = w.run("orch", "--feature", "F-999")
        rc_outside, out_outside = w.run("orch")

        self.assertEqual(rc_both, 2, out_both)
        self.assertIn("cannot be combined", out_both)
        self.assertEqual(rc_missing_val, 2, out_missing_val)
        self.assertEqual(rc_flag_val, 2, out_flag_val)
        self.assertEqual(rc_unknown, 2, out_unknown)
        self.assertEqual(rc_no_feat, 2, out_no_feat)
        self.assertIn("no feature F-999", out_no_feat)
        self.assertEqual(rc_outside, 2, out_outside)
        self.assertIn("--feature", out_outside)
        self.assertIn("--global", out_outside)
        self.assertEqual(w.calls(), [])

    def test_rejects_invalid_mode_and_conflicting_skip_permissions(self):
        w = self.workspace()
        cases = (
            (["orch", "--global", "--mode"], None, "usage:"),
            (["orch", "--global", "--mode", "--global"], None, "usage:"),
            (["orch", "--global", "--mode="], None, "usage:"),
            (["orch", "--global", "--mode", "auto", "--mode", "plan"], None, "usage:"),
            (["orch", "--global", "--mode", "bypass"], None, "--dangerously-skip-permissions"),
            (["orch", "--global", "--mode", "bogus"], None, "unknown --mode"),
            (["orch", "--global"], {"JKS_ORCHESTRATOR_MODE": "bogus"}, "unknown JKS_ORCHESTRATOR_MODE"),
            (["orch", "--global", "--mode", "auto", "--dangerously-skip-permissions"], None, "cannot be combined"),
        )
        for argv, extra_env, needle in cases:
            rc, out = w.run(*argv, extra_env=extra_env)
            self.assertEqual(rc, 2, (argv, extra_env, out))
            self.assertIn(needle, out, (argv, extra_env, out))
        self.assertEqual(w.calls(), [])


class OrchMultiRepoLaunch(MultiBase):
    def test_feature_mode_launches_outside_git_repo_with_feature_repos_and_board(self):
        w = self.workspace(harness="agy")
        proto = w.add_repo("proto")
        backend = w.add_repo("backend")
        spec_file = os.path.join(proto, "api.yaml")
        with open(spec_file, "w") as f:
            f.write("openapi: 3.1.0\n")
        feat = w.ok("feature", "new", "Auth v2").strip()
        w.ok("feature", "snapshot", feat, spec_file)
        ref1, _ = w.ticket("proto", "define auth schema")
        ref2, _ = w.ticket("backend", "implement auth endpoint")
        w.ok("feature", "add", feat, ref1)
        w.ok("feature", "add", feat, ref2)

        w.ok("orch", "--feature", feat, cwd=w.ws)

        call = w.calls()[-1]
        self.assertEqual((call["harness"], call["role"], call["layout"], call["feature"]),
                         ("agy", "orchestrator", "global", feat))
        self.assertIsNone(call["agent"])
        self.assertEqual(os.path.realpath(call["cwd"]), os.path.realpath(w.ws))
        self.assertEqual(call["settings"], os.path.join(TEMPLATE, ".jks", "settings", "orchestrator.json"))
        self.assertIn("# Orchestrator", call["prompt"])
        self.assertIn(f"Mode: feature ({feat})", call["prompt"])
        self.assertIn("Auth v2", call["prompt"])
        self.assertIn(ref1, call["prompt"])
        self.assertIn(ref2, call["prompt"])
        self.assertIn(os.path.realpath(proto), call["prompt"])
        self.assertIn(os.path.realpath(backend), call["prompt"])
        self.assertIn("ACTIVE RUNS", call["prompt"])

    def test_global_settings_override_template_fallback(self):
        w = self.workspace(harness="agy")
        w.add_repo("alpha")
        custom_dir = os.path.join(w.home, "settings")
        os.makedirs(custom_dir)
        custom_agy = os.path.join(custom_dir, "orchestrator.json")
        shutil.copy(os.path.join(TEMPLATE, ".jks", "settings", "orchestrator.json"), custom_agy)
        custom_claude = os.path.join(custom_dir, "claude-orchestrator.json")
        shutil.copy(os.path.join(TEMPLATE, ".jks", "settings", "claude-orchestrator.json"), custom_claude)

        w.ok("orch", "--global", cwd=w.ws)
        w.ok("orch", "--global", cwd=w.ws, extra_env={"JKS_ORCHESTRATOR_HARNESS": "claude"})

        agy_call, claude_call = w.calls()
        self.assertEqual(agy_call["settings"], custom_agy)
        self.assertEqual(claude_call["settings"], custom_claude)
        self.assertEqual((claude_call["harness"], claude_call["layout"]), ("claude", "global"))
        self.assertIn("Mode: global", claude_call["system"])
        self.assertIn("alpha", claude_call["system"])

    def test_global_mode_handles_empty_workspace_and_lists_features(self):
        w = self.workspace(harness="agy")

        w.ok("orch", "--global", cwd=w.ws)
        call_empty = w.calls()[-1]
        feat = w.ok("feature", "new", "Empty Feature").strip()
        w.ok("orch", "--global", cwd=w.ws)
        call_with_feat = w.calls()[-1]

        self.assertIn("no registered projects", call_empty["prompt"])
        self.assertIn("no features", call_empty["prompt"])
        self.assertIn(feat, call_with_feat["prompt"])
        self.assertIn("Empty Feature", call_with_feat["prompt"])

    def test_single_repo_orch_preserves_existing_behavior(self):
        w = self.workspace(harness="agy")
        outside_repo = w.add_repo("outproj", outside=True)
        inrepo = w.add_repo("inproj", outside=False)

        w.ok("orch", cwd=outside_repo)
        w.ok("orch", cwd=inrepo)

        c_out, c_in = w.calls()
        self.assertEqual((c_out["layout"], c_out["agent"]), ("outside", None))
        self.assertEqual(c_out["settings"], os.path.join(w.home, "projects", "outproj", "settings", "orchestrator.json"))
        self.assertEqual((c_in["layout"], c_in["agent"]), ("repo", "orchestrator"))
        self.assertEqual(c_in["settings"], os.path.join(os.path.realpath(inrepo), ".jks", "settings", "orchestrator.json"))


class OrchGlobalGuard(MultiBase):
    def invoke_guard(self, payload, extra_env=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
        env["JKS_ROLE"] = "orchestrator"
        if extra_env:
            env.update(extra_env)
        r = subprocess.run(["bash", GUARD], input=json.dumps(payload), env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_guard_allows_projects_and_feature_notes_but_blocks_contracts_state_source_and_global_dotjks(self):
        w = self.workspace()
        repo = w.add_repo("backend")
        env = {"JKS_HOME": w.home, "JKS_LAYOUT": "global"}
        ok_task = os.path.join(w.home, "projects", "backend", "tasks", "T-1", "task.json")
        ok_checks = os.path.join(w.home, "projects", "backend", "checks.json")
        ok_feat_note = os.path.join(w.home, "features", "F-1", "notes.md")
        bad_contract_file = os.path.join(w.home, "features", "F-1", "contract", "api.yaml")
        bad_contract_dir = os.path.join(w.home, "features", "F-1", "contract")
        bad_contract_tmp = os.path.join(w.home, "features", "F-1", "contract.tmp123", "api.yaml")
        bad_lock = os.path.join(w.home, "features", "F-1", ".lock")
        bad_db = os.path.join(w.home, "state.db")
        bad_src = os.path.join(repo, "src", "app.txt")
        bad_repo_dotjks = os.path.join(repo, ".jks", "tasks", "T-1", "task.json")

        self.assertEqual(self.invoke_guard({"toolCall": {"name": "write_file", "args": {"Path": ok_task}}, "cwd": w.ws}, env), "")
        self.assertEqual(self.invoke_guard({"toolCall": {"name": "edit_file", "args": {"Path": ok_checks}}, "cwd": w.ws}, env), "")
        self.assertEqual(self.invoke_guard({"toolCall": {"name": "write_file", "args": {"Path": ok_feat_note}}, "cwd": w.ws}, env), "")
        for p in (bad_contract_file, bad_contract_dir, bad_contract_tmp, bad_lock, bad_db, bad_src):
            out = self.invoke_guard({"toolCall": {"name": "write_file", "args": {"Path": p}}, "cwd": w.ws}, env)
            self.assertIn('"decision": "deny"', out, p)
        out_dotjks = self.invoke_guard({"toolCall": {"name": "write_file", "args": {"Path": bad_repo_dotjks}}, "cwd": repo}, env)
        self.assertIn('"decision": "deny"', out_dotjks)

    def test_template_orchestrator_settings_cover_features_and_protect_contracts(self):
        with open(os.path.join(TEMPLATE, ".jks", "settings", "orchestrator.json")) as f:
            agy_cfg = json.load(f)
        with open(os.path.join(TEMPLATE, ".jks", "settings", "claude-orchestrator.json")) as f:
            claude_cfg = json.load(f)

        self.assertIn("write_file(~/.local/share/jks/features/)", agy_cfg["permissions"]["allow"])
        self.assertIn("Write(~/.local/share/jks/features/**)", claude_cfg["permissions"]["allow"])
        self.assertIn("Write(~/.local/share/jks/features/*/contract/**)", claude_cfg["permissions"]["deny"])
        self.assertIn("Edit(~/.local/share/jks/features/*/contract/**)", claude_cfg["permissions"]["deny"])


class OrchMultiRepoWakeupAndHelpers(MultiBase):
    def fake_hc(self, w):
        bin_dir = os.path.join(w.tmp, "hc-bin")
        os.makedirs(bin_dir, exist_ok=True)
        log = os.path.join(w.tmp, "hc.jsonl")
        make_exe(bin_dir, "hc", f"""#!/usr/bin/env python3
import json, sys
with open({log!r}, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
""")
        w.env["PATH"] = f"{bin_dir}:{w.env['PATH']}"
        return log

    def read_jsonl(self, path):
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_feature_and_global_orch_wakeup_routing_and_precedence(self):
        w = self.workspace(harness="claude")
        hc_log = self.fake_hc(w)
        proto = w.add_repo("proto")
        backend = w.add_repo("backend")
        spec = os.path.join(proto, "api.yaml")
        with open(spec, "w") as f:
            f.write("v1\n")
        feat = w.ok("feature", "new", "Sync").strip()
        w.ok("feature", "snapshot", feat, spec)
        ref_feat, _ = w.ticket("backend", "feature ticket")
        w.ok("feature", "add", feat, ref_feat)
        w.ok("queue", ref_feat)
        ref_plain, _ = w.ticket("proto", "plain ticket")
        w.ok("queue", ref_plain)

        # Register stale single-repo orchestrators, then newer --global and --feature orchestrators.
        w.ok("orch", cwd=backend, extra_env={"HC_TERMINAL_ID": "t-old-backend"})
        w.ok("orch", cwd=proto, extra_env={"HC_TERMINAL_ID": "t-old-proto"})
        w.ok("orch", "--global", cwd=w.ws, extra_env={"HC_TERMINAL_ID": "t-global"})
        w.ok("orch", "--feature", feat, cwd=w.ws, extra_env={"HC_TERMINAL_ID": "t-feat"})

        with open(os.path.join(w.stub, "worker.json"), "w") as f:
            json.dump({"default": {"crash": True, "stderr": "HTTP 429 RESOURCE_EXHAUSTED\n"}}, f)
        rc1, out1 = w.run("start", ref_feat, cwd=w.ws)
        with open(os.path.join(w.stub, "worker.json"), "w") as f:
            json.dump({"default": {}}, f)
        rc2, out2 = w.run("start", ref_plain, cwd=w.ws)

        self.assertEqual(rc1, 4, out1)
        self.assertEqual(rc2, 0, out2)
        calls = self.read_jsonl(hc_log)
        self.assertEqual(len(calls), 2, calls)
        self.assertEqual(calls[0][:2], ["send", "t-feat"])
        self.assertIn("backend/T-1 needs_you [quota_rate_limit]", calls[0][2])
        self.assertEqual(calls[1][:2], ["send", "t-global"])
        self.assertIn("proto/T-1 finished: approved", calls[1][2])
        self.assertNotIn("jks board", calls[1][2])

        # A newer single-repo orchestrator overrides --global for that repo,
        # and a newer backend orchestrator supersedes a stale feature registration.
        w.ok("orch", cwd=proto, extra_env={"HC_TERMINAL_ID": "t-proto-new"})
        lookup_proto = w.ok("state", "orch", "lookup", "--project", "proto").strip()
        lookup_feat_before = w.ok("state", "orch", "lookup", "--project", "backend", "--feature", feat).strip()
        w.ok("orch", cwd=backend, extra_env={"HC_TERMINAL_ID": "t-backend-newer"})
        lookup_feat_after = w.ok("state", "orch", "lookup", "--project", "backend", "--feature", feat).strip()
        self.assertEqual(lookup_proto, "hc\tt-proto-new")
        self.assertEqual(lookup_feat_before, "hc\tt-feat")
        self.assertEqual(lookup_feat_after, "hc\tt-backend-newer")

    def test_feature_lookup_does_not_leak_to_unrelated_project_and_normalizes_leading_zeros(self):
        w = self.workspace(harness="agy")
        w.add_repo("proto")
        w.add_repo("other")
        ref_proto, _ = w.ticket("proto", "feat work")
        feat = w.ok("feature", "new", "Normalized").strip()
        w.ok("feature", "add", feat, ref_proto)

        w.ok("orch", "--feature", "F-01", cwd=w.ws, extra_env={"HC_TERMINAL_ID": "t-f1"})

        call = w.calls()[-1]
        self.assertEqual(call["feature"], "F-1")
        self.assertEqual(w.ok("state", "orch", "lookup", "--project", "proto", "--feature", "F-1").strip(), "hc\tt-f1")
        self.assertEqual(w.ok("state", "orch", "lookup", "--project", "proto", "--feature", "F-01").strip(), "hc\tt-f1")
        rc_other, _ = w.run("state", "orch", "lookup", "--project", "other")
        self.assertEqual(rc_other, 1)
        tasks_padded = json.loads(w.ok("task", "list", "--feature", "F-01", "--json"))
        ev_padded = [json.loads(ln) for ln in w.ok("watch", "--since", "0", "--feature", "F-01", "--once", "--json").splitlines()]
        self.assertEqual([t["ref"] for t in tasks_padded], [ref_proto])
        self.assertTrue(ev_padded)

    def test_projects_discovery_and_feature_filters_on_task_list_and_watch(self):
        w = self.workspace(harness="claude")
        out_repo = w.add_repo("outproj", outside=True)
        in_repo = w.add_repo("inproj", outside=False)
        ref_out, _ = w.ticket("outproj", "outside task")
        ref_in, _ = w.ticket("inproj", "inrepo task")
        feat = w.ok("feature", "new", "Cross").strip()
        w.ok("feature", "add", feat, ref_out)

        projs = json.loads(w.ok("state", "projects", "--json"))
        feat_tasks = json.loads(w.ok("task", "list", "--feature", feat, "--json"))
        feat_events = [json.loads(ln) for ln in w.ok("watch", "--since", "0", "--feature", feat, "--once", "--json").splitlines()]

        by_name = {p["name"]: p for p in projs}
        self.assertEqual(by_name["outproj"]["layout"], "outside")
        self.assertEqual(by_name["outproj"]["repo_dir"], os.path.realpath(out_repo))
        self.assertEqual(by_name["inproj"]["layout"], "repo")
        self.assertEqual(by_name["inproj"]["repo_dir"], os.path.realpath(in_repo))
        self.assertEqual([t["ref"] for t in feat_tasks], [ref_out])
        self.assertTrue(feat_events)
        self.assertTrue(all(e["project"] == "outproj" and e["task"] == "T-1" for e in feat_events), feat_events)


class OrchPermissionModesAndCodex(MultiBase):
    def test_codex_plan_board_leaves_expired_leases_for_normal_reconciliation(self):
        w = self.workspace(harness="codex")
        repo = w.add_repo("alpha")
        feat = w.ok("feature", "new", "Plan snapshot").strip()
        ref, _ = w.ticket("alpha")
        w.ok("state", "task", "set", ref, "--force", "--status", "running")
        w.ok("state", "run", "start", "--project", "alpha", "--task", ref.split("/")[1],
             "--role", "worker", "--kind", "pipeline", "--lease-sec=-10")

        for scope in ([], ["--global"], ["--feature", feat]):
            with self.subTest(scope=scope):
                w.ok("orch", "--mode", "plan", *scope, cwd=repo if not scope else w.ws)
                prompt = w.calls()[-1]["prompt"]
                self.assertIn("ACTIVE RUNS (1/", prompt)
                self.assertIn("snapshot on each turn", prompt)
                self.assertNotIn("Re-run 'jks board'", prompt)
                self.assertEqual(json.loads(w.ok("task", "show", ref, "--json"))["task"]["status"], "running")

        board = json.loads(w.ok("board", "--json"))
        self.assertEqual(len(board["interrupted"]), 1)
        self.assertEqual(board["counts"]["status"]["needs_you"], 1)

    def test_orch_modes_and_env_override_for_agy_and_claude(self):
        w = self.workspace(harness="agy")
        w.add_repo("alpha")
        tpl_agy = os.path.join(TEMPLATE, ".jks", "settings", "orchestrator.json")

        # agy: default, auto, plan, acceptEdits alias, bypass (without --sandbox), env var, and CLI override.
        w.ok("orch", "--global")
        w.ok("orch", "--global", "--mode", "auto")
        w.ok("orch", "--global", "--mode=plan")
        w.ok("orch", "--global", "--mode", "acceptEdits")
        w.ok("orch", "--global", "--dangerously-skip-permissions")
        w.ok("orch", "--global", extra_env={"JKS_ORCHESTRATOR_MODE": "auto"})
        w.ok("orch", "--global", extra_env={"JKS_ORCHESTRATOR_MODE": "bypass"})
        w.ok("orch", "--global", "--mode", "plan", extra_env={"JKS_ORCHESTRATOR_MODE": "bypass"})

        agy_calls = w.calls()
        self.assertEqual(
            [(c["mode"], c["skip_permissions"], c["sandbox"], c["jks_settings"]) for c in agy_calls],
            [
                ("accept-edits", False, False, None),
                ("auto", False, False, tpl_agy),
                ("plan", False, False, None),
                ("accept-edits", False, False, None),
                ("accept-edits", True, False, tpl_agy),
                ("auto", False, False, tpl_agy),
                ("accept-edits", True, False, tpl_agy),
                ("plan", False, False, None),
            ],
        )

        # Verify jks-guard enforces orchestrator.json allowlist when JKS_SETTINGS is exported (auto/bypass).
        for ok_cmd in ("jks board", "git status", "git log -n 5"):
            payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": ok_cmd}}, "cwd": w.ws})
            env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
            env.update(JKS_ROLE="orchestrator", JKS_SETTINGS=tpl_agy, JKS_HOME=w.home)
            r = subprocess.run(["bash", GUARD], input=payload, env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, (ok_cmd, r.stderr))
            self.assertEqual(r.stdout, "", (ok_cmd, r.stdout))
        for bad_cmd in ("pwd", "rm -f src/a.txt", "curl https://example.invalid"):
            payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": bad_cmd}}, "cwd": w.ws})
            env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
            env.update(JKS_ROLE="orchestrator", JKS_SETTINGS=tpl_agy, JKS_HOME=w.home)
            r = subprocess.run(["bash", GUARD], input=payload, env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, (bad_cmd, r.stderr))
            self.assertIn('"decision": "deny"', r.stdout, (bad_cmd, r.stdout))

        # claude: default omits --permission-mode; explicit modes map cleanly; bypass emits warning.
        w.clear_calls()
        cenv = {"JKS_ORCHESTRATOR_HARNESS": "claude"}
        w.ok("orch", "--global", extra_env=cenv)
        w.ok("orch", "--global", "--mode", "accept-edits", extra_env=cenv)
        w.ok("orch", "--global", "--mode", "auto", extra_env=cenv)
        w.ok("orch", "--global", "--mode", "plan", extra_env=cenv)
        out_bypass = w.ok("orch", "--global", "--dangerously-skip-permissions", extra_env=cenv)
        w.ok("orch", "--global", extra_env=dict(cenv, JKS_ORCHESTRATOR_MODE="bypassPermissions"))

        self.assertIn("permissions.deny", out_bypass)
        claude_calls = w.calls()
        self.assertEqual(
            [(c["mode"], c["skip_permissions"]) for c in claude_calls],
            [
                (None, False),
                ("acceptEdits", False),
                ("auto", False),
                ("plan", False),
                (None, True),
                (None, True),
            ],
        )

    def test_claude_orch_write_guard_enforces_orchestrator_bounds_across_modes(self):
        w = self.workspace(harness="claude")
        repo = w.add_repo("backend", outside=False)
        guard = os.path.join(PLUGIN, "lib", "claude-orch-guard.sh")

        for settings_path in (
            os.path.join(TEMPLATE, ".jks", "settings", "claude-orchestrator.json"),
            os.path.join(ROOT, ".jks", "settings", "claude-orchestrator.json"),
        ):
            with open(settings_path) as f:
                cfg = json.load(f)
            hooks = cfg.get("hooks", {}).get("PreToolUse", [])
            self.assertTrue(
                any("claude-orch-guard.sh" in h.get("command", "") for entry in hooks for h in entry.get("hooks", [])),
                settings_path,
            )

        def run_guard(path, cwd, layout="repo", role="orchestrator"):
            env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
            env["JKS_HOME"] = w.home
            env["JKS_PLUGIN_ROOT"] = PLUGIN
            if role is not None:
                env["JKS_ROLE"] = role
            if layout is not None:
                env["JKS_LAYOUT"] = layout
            payload = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": path}, "cwd": cwd})
            return subprocess.run(["bash", guard], input=payload, env=env, capture_output=True, text=True)

        # Allowed targets: repo .jks/ (when non-global), $JKS_HOME/projects/, $JKS_HOME/features/ notes.
        for ok_path, layout in (
            (os.path.join(repo, ".jks", "tasks", "T-1", "task.json"), "repo"),
            (os.path.join(w.home, "projects", "backend", "tasks", "T-1", "task.json"), "global"),
            (os.path.join(w.home, "features", "F-1", "notes.md"), "global"),
        ):
            r = run_guard(ok_path, repo, layout=layout)
            self.assertEqual(r.returncode, 0, (ok_path, layout, r.stderr))

        # Denied targets (exit 2): source files, state.db, contract snapshots, contract temp dirs, locks, global .jks/.
        for bad_path, layout in (
            (os.path.join(repo, "src", "app.ts"), "repo"),
            (os.path.join(repo, "src", "app.ts"), "global"),
            (os.path.join(repo, ".jks", "tasks", "T-1", "task.json"), "global"),
            (os.path.join(w.home, "state.db"), "global"),
            (os.path.join(w.home, "features", "F-1", "contract", "api.yaml"), "global"),
            (os.path.join(w.home, "features", "F-1", "contract.tmp123", "api.yaml"), "global"),
            (os.path.join(w.home, "features", "F-1", ".lock"), "global"),
        ):
            r = run_guard(bad_path, repo, layout=layout)
            self.assertEqual(r.returncode, 2, (bad_path, layout, r.stdout, r.stderr))
            self.assertIn("jks policy:", r.stderr)

        # Dormant outside orchestrator role.
        r_dormant = run_guard(os.path.join(repo, "src", "app.ts"), repo, layout="repo", role=None)
        self.assertEqual(r_dormant.returncode, 0, r_dormant.stderr)

    def test_orch_supports_codex_across_layouts_and_permission_modes(self):
        w = self.workspace(harness="codex")
        out_repo = w.add_repo("backend", outside=True)
        in_repo = w.add_repo("inproj", outside=False)
        feat = w.ok("feature", "new", "Codex Coord").strip()
        ref, _ = w.ticket("backend", "wire endpoint")
        w.ok("feature", "add", feat, ref)

        # Single-repo outside layout: writable root constrained to $JKS_HOME/projects/backend (not repo or $JKS_HOME).
        w.ok("orch", cwd=out_repo)
        # Single-repo in-repo layout: writable root constrained to <repo>/.jks (not repo root).
        w.ok("orch", cwd=in_repo)
        # Feature auto mode with effort: -C $JKS_HOME/projects + --approve-for-me (no --add-dir $JKS_HOME).
        w.ok("orch", "--feature", feat, "--mode", "auto", extra_env={"JKS_ORCHESTRATOR_EFFORT": "high"})
        # Single-repo plan mode: read-only sandbox + pre-injected board snapshot in prompt.
        w.ok("orch", "--mode", "plan", cwd=out_repo)
        # Bypass via CLI flag and via env var: --dangerously-bypass-approvals-and-sandbox + warning.
        out_bypass = w.ok("orch", "--global", "--dangerously-skip-permissions")
        w.ok("orch", "--global", extra_env={"JKS_ORCHESTRATOR_MODE": "dangerously-skip-permissions"})

        self.assertIn("disables both approval prompts and sandboxing", out_bypass)
        c_out, c_in, c_auto, c_plan, c_bypass, c_env = w.calls()

        self.assertEqual((c_out["harness"], c_out["model"], c_out["layout"]), ("codex", "gpt-6.2-astra", "outside"))
        self.assertEqual((c_out["sandbox"], c_out["approval"], c_out["approve_for_me"], c_out["bypass"]),
                         ("workspace-write", "on-request", False, False))
        self.assertEqual(os.path.realpath(c_out["cd"]), os.path.realpath(os.path.join(w.home, "projects", "backend")))
        self.assertEqual(c_out["add_dirs"], [])
        self.assertIn("# Orchestrator", c_out["prompt"])
        self.assertIn("outside layout", c_out["prompt"])
        self.assertIn("--repo", c_out["prompt"])

        self.assertEqual(c_in["layout"], "repo")
        self.assertEqual(os.path.realpath(c_in["cd"]), os.path.realpath(os.path.join(in_repo, ".jks")))
        self.assertEqual(c_in["add_dirs"], [])

        self.assertEqual((c_auto["feature"], c_auto["layout"]), (feat, "global"))
        self.assertEqual((c_auto["sandbox"], c_auto["approval"], c_auto["approve_for_me"], c_auto["bypass"]),
                         (None, None, True, False))
        self.assertEqual(os.path.realpath(c_auto["cd"]), os.path.realpath(os.path.join(w.home, "projects")))
        self.assertEqual(c_auto["add_dirs"], [])
        self.assertEqual(c_auto["configs"], ['model_reasoning_effort="high"'])
        self.assertIn(f"Mode: feature ({feat})", c_auto["prompt"])

        self.assertEqual((c_plan["sandbox"], c_plan["approval"], c_plan["approve_for_me"], c_plan["bypass"]),
                         ("read-only", "on-request", False, False))
        self.assertIsNone(c_plan["cd"])
        self.assertEqual(c_plan["add_dirs"], [])
        self.assertIn("Mode: plan (read-only)", c_plan["prompt"])
        self.assertIn("ACTIVE RUNS", c_plan["prompt"])

        for c in (c_bypass, c_env):
            self.assertEqual((c["sandbox"], c["approval"], c["approve_for_me"], c["bypass"]),
                             (None, None, False, True))
            self.assertIsNone(c["cd"])
            self.assertEqual(c["add_dirs"], [])


if __name__ == "__main__":
    unittest.main()
