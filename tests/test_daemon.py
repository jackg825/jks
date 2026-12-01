import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_gates import JKS, ROOT, Base, sh


def wait_until(pred, timeout=15.0, step=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        val = pred()
        if val:
            return val
        time.sleep(step)
    return pred()


class ResidentDaemon(Base):
    def start_daemon(self, p, *extra):
        r = subprocess.run(JKS + ["daemon", "start", *extra], cwd=p.repo, env=p.env,
                           capture_output=True, text=True, timeout=15)
        self.addCleanup(lambda: subprocess.run(
            JKS + ["daemon", "stop"], cwd=p.repo, env=p.env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10))
        if r.returncode != 0:
            log = ""
            lp = os.path.join(p.home, "jksd.log")
            if os.path.exists(lp):
                with open(lp) as f:
                    log = f.read()
            self.fail(f"daemon start failed ({r.returncode}): {r.stderr} | log: {log} | socklen={len(os.path.join(p.home, 'jksd.sock'))}")
        return r.stdout

    def test_daemon_lifecycle_ipc_routing_and_zero_daemon_fallback(self):
        p = self.project()

        stopped = subprocess.run(JKS + ["daemon", "status", "--json"], cwd=p.repo, env=p.env,
                                 capture_output=True, text=True)
        self.assertEqual(stopped.returncode, 1)
        self.assertFalse(json.loads(stopped.stdout)["running"])

        started = self.start_daemon(p, "--no-dispatch")
        self.assertIn("jksd started", started)

        st1 = json.loads(p.jks("daemon", "status", "--json"))
        self.assertTrue(st1["running"])
        self.assertFalse(st1["dispatch_enabled"])
        self.assertEqual(st1["requests_served"], 0)

        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--title", "via ipc", "--repo-dir", p.repo)
        board = json.loads(p.jks("board", "--json"))
        snap = json.loads(p.jks("ui", "snapshot", "1", "--repo", p.repo))
        detail = json.loads(p.jks("ui", "detail", "proj/T-1"))

        st2 = json.loads(p.jks("daemon", "status", "--json"))
        self.assertGreaterEqual(st2["requests_served"], 4)
        self.assertEqual(board["counts"]["status"]["draft"], 1)
        self.assertEqual(snap["sections"]["backlog"]["rows"][0]["title"], "via ipc")
        self.assertEqual(detail["title"], "via ipc")

        # JKS_NO_DAEMON=1 bypasses the socket without incrementing requests_served.
        bypass_env = dict(p.env, JKS_NO_DAEMON="1")
        sh(JKS + ["board", "--json"], p.repo, bypass_env)
        st3 = json.loads(p.jks("daemon", "status", "--json"))
        self.assertEqual(st3["requests_served"], st2["requests_served"])

        # Stopping the daemon removes the socket and seamlessly falls back to direct SQLite.
        stop_out = p.jks("daemon", "stop")
        self.assertIn("jksd stopped", stop_out)
        self.assertFalse(os.path.exists(os.path.join(p.home, "jksd.sock")))
        show = json.loads(p.jks("show", "T-1", "--json"))
        self.assertEqual(show["task"]["title"], "via ipc")

    def test_daemon_serializes_high_concurrency_writers_without_sqlite_busy(self):
        p = self.project()
        self.start_daemon(p, "--no-dispatch")

        errors = []

        def worker(i):
            r = subprocess.run(
                JKS + ["state", "event", "--project", "proj", "--task", f"T-{i}",
                       "--type", "bench", "--detail", f"concurrent write {i}"],
                cwd=p.repo, env=p.env, capture_output=True, text=True, timeout=30,
            )
            if r.returncode != 0:
                errors.append((i, r.returncode, r.stderr))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        ev = p.rows("SELECT detail FROM events WHERE type='bench'")
        self.assertEqual(len(ev), 20)
        st = json.loads(p.jks("daemon", "status", "--json"))
        self.assertGreaterEqual(st["requests_served"], 20)

    def test_daemon_pushes_watch_events_live_over_unix_socket(self):
        p = self.project()
        self.start_daemon(p, "--no-dispatch")
        p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "created", "--detail", "seed")

        # Even with a long fallback interval (5s), daemon Condvar wakes watch immediately.
        proc = subprocess.Popen(
            JKS + ["watch", "--json", "--interval", "5", "--count", "2", "--timeout", "10"],
            cwd=p.repo, env=p.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            time.sleep(0.15)
            t0 = time.monotonic()
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "triage-attempted",
                  "--detail", "instant 1")
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "triage-resolved",
                  "--detail", "instant 2")
            out, err = proc.communicate(timeout=5)
            elapsed = time.monotonic() - t0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        self.assertEqual(proc.returncode, 0, err)
        self.assertLess(elapsed, 2.5, f"expected instant push, took {elapsed:.2f}s")
        streamed = [json.loads(ln) for ln in out.splitlines()]
        self.assertEqual([e["type"] for e in streamed], ["triage-attempted", "triage-resolved"])

    def test_daemon_auto_dispatches_queued_ticket_without_manual_tick(self):
        p = self.project()
        p.task("T-1")
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        self.start_daemon(p, "--dispatch-interval", "0.2")

        p.jks("queue", "T-1")

        approved = wait_until(lambda: p.status("T-1") == "review", timeout=20.0, step=0.1)
        self.assertTrue(approved, p.jks("show", "T-1"))
        calls = p.calls()
        self.assertEqual([c["role"] for c in calls], ["worker", "reviewer"])

    def test_daemon_reaps_expired_lease_automatically(self):
        p = self.project()
        p.jks("task", "add", "--project", "proj", "--task", "T-1", "--repo-dir", p.repo)
        p.jks("state", "task", "set", "proj/T-1", "--force", "--status", "running")
        p.jks("state", "run", "start", "--project", "proj", "--task", "T-1",
              "--role", "worker", "--kind", "pipeline", "--lease-sec=-10")
        self.start_daemon(p, "--dispatch-interval", "0.1", "--no-dispatch")

        reaped = wait_until(lambda: p.status("T-1") == "needs_you", timeout=10.0, step=0.05)
        self.assertTrue(reaped, p.jks("show", "T-1"))
        show = json.loads(p.jks("show", "T-1", "--json"))
        self.assertEqual(show["escalation"]["kind"], "interrupted")

    def test_daemon_resolves_client_relative_paths_for_refusals_and_ui_repo(self):
        p = self.project()
        # Start daemon from a DIFFERENT directory than p.repo.
        r = subprocess.run(JKS + ["daemon", "start", "--no-dispatch"], cwd=p.tmp, env=p.env,
                           capture_output=True, text=True, timeout=15)
        self.addCleanup(lambda: subprocess.run(
            JKS + ["daemon", "stop"], cwd=p.tmp, env=p.env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10))
        self.assertEqual(r.returncode, 0, r.stderr)

        raw_rel = os.path.join(".jks", "tasks", "T-1", "worker.r1.raw.json")
        os.makedirs(os.path.join(p.repo, ".jks", "tasks", "T-1"), exist_ok=True)
        with open(os.path.join(p.repo, raw_rel), "w") as f:
            json.dump({"denials": [{"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/x"}}]}, f)

        ref_out = sh(JKS + ["state", "refusals", "--project", "proj", "--task", "T-1",
                            "--role", "worker", "--round", "1", "--raw", raw_rel], p.repo, p.env)
        self.assertIn("had 1 refused tool call", ref_out)
        self.assertEqual(p.events("refused"), ["worker round 1: rm -rf /tmp/x"])

        snap = json.loads(sh(JKS + ["ui", "snapshot", "1", "--repo", "."], p.repo, p.env))
        self.assertEqual([x["name"] for x in snap["projects"] if x["home"]], ["proj"])

    def test_daemon_watch_resumes_locally_when_daemon_stops_mid_stream(self):
        p = self.project()
        self.start_daemon(p, "--no-dispatch")
        p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "created", "--detail", "seed")

        proc = subprocess.Popen(
            JKS + ["watch", "--json", "--interval", "0.05", "--count", "2", "--timeout", "10"],
            cwd=p.repo, env=p.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            time.sleep(0.15)
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "step", "--detail", "before stop")
            time.sleep(0.15)
            p.jks("daemon", "stop")
            # Emit second event after daemon stopped; watch must NOT silently exit 0 early.
            p.jks("state", "event", "--project", "proj", "--task", "T-1", "--type", "step", "--detail", "after stop")
            out, err = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        self.assertEqual(proc.returncode, 0, err)
        streamed = [json.loads(ln) for ln in out.splitlines()]
        self.assertEqual([e["detail"] for e in streamed], ["before stop", "after stop"])

    def test_guards_block_jks_core_for_non_orchestrator_and_snapshot_rejects_root(self):
        p = self.project()
        guards = (
            os.path.join(ROOT, "plugins", "jks-guard", "hooks", "pretool-guard.sh"),
            os.path.join(ROOT, "project-template", ".agents", "plugins", "jks", "hooks", "pretool-guard.sh"),
        )
        for guard in guards:
            for cmd in ("jks-core state board", "/usr/local/bin/jks-core daemon stop", "git status; jks-core state board"):
                payload = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}, "cwd": p.repo})
                env = {k: v for k, v in os.environ.items() if not k.startswith("JKS_")}
                env["JKS_ROLE"] = "worker"
                r = subprocess.run(["bash", guard], input=payload, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue('"decision": "deny"' in r.stdout or '"decision":"deny"' in r.stdout, (guard, cmd, r.stdout))

        fid = p.jks("feature", "new", "root guard").strip()
        r_root = subprocess.run(JKS + ["feature", "snapshot", fid, "/"], cwd=p.repo, env=p.env,
                                capture_output=True, text=True)
        self.assertEqual(r_root.returncode, 2)
        self.assertIn("filesystem root", r_root.stderr)


class BuildStaleness(unittest.TestCase):
    def make_fake_tree(self):
        tmp = tempfile.mkdtemp(prefix="jks-bld-", dir="/tmp")
        self.addCleanup(shutil.rmtree, tmp, True)
        tree = os.path.join(tmp, "jks")
        plugin = os.path.join(tree, "herdr-plugin", "jks")
        os.makedirs(os.path.join(plugin, "bin"))
        os.makedirs(os.path.join(plugin, "lib"))
        os.makedirs(os.path.join(plugin, "adapters"))
        shutil.copy2(os.path.join(ROOT, "herdr-plugin", "jks", "build.sh"), os.path.join(plugin, "build.sh"))
        shutil.copy2(os.path.join(ROOT, "herdr-plugin", "jks", "bin", "jks"), os.path.join(plugin, "bin", "jks"))
        for name in ("core.sh", "common.sh", "setup.sh"):
            shutil.copy2(os.path.join(ROOT, "herdr-plugin", "jks", "lib", name), os.path.join(plugin, "lib", name))
        for name in os.listdir(os.path.join(ROOT, "herdr-plugin", "jks", "adapters")):
            if name.endswith(".sh"):
                shutil.copy2(os.path.join(ROOT, "herdr-plugin", "jks", "adapters", name),
                             os.path.join(plugin, "adapters", name))

        shutil.copytree(os.path.join(ROOT, "project-template"), os.path.join(tree, "project-template"))
        shutil.copytree(os.path.join(ROOT, "herdr-app"), os.path.join(tree, "herdr-app"))
        shutil.copytree(os.path.join(ROOT, "plugins"), os.path.join(tree, "plugins"))

        os.makedirs(os.path.join(tree, "rust", "src"))
        for rel, body in (
            ("rust/Cargo.toml", "[package]\nname = \"jks-core\"\n"),
            ("rust/Cargo.lock", "# lock\n"),
            ("rust/src/main.rs", "fn main() {}\n"),
        ):
            with open(os.path.join(tree, rel), "w") as f:
                f.write(body)

        fake_bin = os.path.join(tmp, "fake-bin")
        os.makedirs(fake_bin)
        cargo_log = os.path.join(tmp, "cargo.log")
        fake_cargo = os.path.join(fake_bin, "cargo")
        with open(fake_cargo, "w") as f:
            f.write(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "echo build >> \"$CARGO_LOG\"\n"
                "manifest=\"\"\n"
                "while [ $# -gt 0 ]; do\n"
                "  case $1 in --manifest-path) manifest=$2; shift ;; esac\n"
                "  shift\n"
                "done\n"
                "target=\"${CARGO_TARGET_DIR:-$(dirname \"$manifest\")/target}\"\n"
                "mkdir -p \"$target/release\"\n"
                "cat > \"$target/release/jks-core\" <<EOF\n"
                "#!/usr/bin/env bash\n"
                "# stamp: ${FAKE_STAMP:-built}\n"
                "if [ \"\\${1:-}\" = guard ] && [ \"\\${2:-}\" = realpath ]; then\n"
                "  p=\\$3\n"
                "  case \\$p in /*) printf '%s\\n' \"\\$p\" ;; *) printf '%s/%s\\n' \"\\$PWD\" \"\\${p#./}\" ;; esac\n"
                "  exit 0\n"
                "fi\n"
                "echo \"fake-jks-core:${FAKE_STAMP:-built}\"\n"
                "EOF\n"
                "chmod 755 \"$target/release/jks-core\"\n"
            )
        os.chmod(fake_cargo, 0o755)
        return tmp, tree, plugin, fake_bin, cargo_log

    def write_stub_core(self, path, stamp, mtime):
        with open(path, "w") as f:
            f.write(
                "#!/usr/bin/env bash\n"
                f"# stamp: {stamp}\n"
                "if [ \"${1:-}\" = guard ] && [ \"${2:-}\" = realpath ]; then\n"
                "  p=$3\n"
                "  case $p in /*) printf '%s\\n' \"$p\" ;; *) printf '%s/%s\\n' \"$PWD\" \"${p#./}\" ;; esac\n"
                "  exit 0\n"
                "fi\n"
                f"echo \"fake-jks-core:{stamp}\"\n"
            )
        os.chmod(path, 0o755)
        os.utime(path, (mtime, mtime))

    def cargo_calls(self, cargo_log):
        if not os.path.exists(cargo_log):
            return 0
        with open(cargo_log) as f:
            return len([ln for ln in f.read().splitlines() if ln.strip()])

    def test_build_if_stale_skips_fresh_rebuilds_stale_syncs_home_and_notes_running_jksd(self):
        tmp, tree, plugin, fake_bin, cargo_log = self.make_fake_tree()
        build_sh = os.path.join(plugin, "build.sh")
        dst = os.path.join(plugin, "bin", "jks-core")
        home = os.path.join(tmp, "home")
        os.makedirs(home)

        now = time.time()
        for rel in ("rust/Cargo.toml", "rust/Cargo.lock", "rust/src/main.rs"):
            os.utime(os.path.join(tree, rel), (now - 100, now - 100))
        self.write_stub_core(dst, "v1", now - 10)

        env = {k: v for k, v in os.environ.items() if not k.startswith(("JKS_", "CARGO_"))}
        env.update(PATH=f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                   JKS_HOME=home, CARGO_LOG=cargo_log, FAKE_STAMP="v2")

        # Fresh binary: skips cargo, but --install still syncs missing $JKS_HOME/bin/jks-core.
        r1 = subprocess.run(["bash", build_sh, "--if-stale", "--install"], env=env, capture_output=True, text=True)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(self.cargo_calls(cargo_log), 0)
        self.assertIn("installed ", r1.stdout)
        hdst = os.path.join(home, "bin", "jks-core")
        with open(hdst) as f:
            self.assertIn("stamp: v1", f.read())

        # Second run while fresh and already synced: skips cargo and skips copy.
        r2 = subprocess.run(["bash", build_sh, "--if-stale", "--install"], env=env, capture_output=True, text=True)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.cargo_calls(cargo_log), 0)
        self.assertEqual(r2.stdout.strip(), "")

        # Touch rust/src/main.rs newer than bin/jks-core with a live jksd.sock: rebuilds, syncs, and prints restart note.
        os.utime(os.path.join(tree, "rust", "src", "main.rs"), (now - 5, now - 5))
        sock_path = os.path.join(home, "jksd.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(srv.close)
        srv.bind(sock_path)
        srv.listen(1)

        r3 = subprocess.run(["bash", build_sh, "--if-stale", "--install"], env=env, capture_output=True, text=True)
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(self.cargo_calls(cargo_log), 1)
        self.assertIn("built ", r3.stdout)
        self.assertIn("installed ", r3.stdout)
        self.assertIn("jks daemon stop && jks daemon start", r3.stdout)
        for path in (dst, hdst):
            with open(path) as f:
                self.assertIn("stamp: v2", f.read(), path)

        # Immediately running --if-stale --install again is a no-op (no rebuild, no restart note).
        r4 = subprocess.run(["bash", build_sh, "--if-stale", "--install"], env=env, capture_output=True, text=True)
        self.assertEqual(r4.returncode, 0, r4.stderr)
        self.assertEqual(self.cargo_calls(cargo_log), 1)
        self.assertEqual(r4.stdout.strip(), "")

    def test_build_if_stale_without_cargo_warns_when_binary_exists_and_fails_when_missing(self):
        tmp, tree, plugin, _, _ = self.make_fake_tree()
        build_sh = os.path.join(plugin, "build.sh")
        dst = os.path.join(plugin, "bin", "jks-core")
        home = os.path.join(tmp, "home")

        no_cargo_bin = os.path.join(tmp, "no-cargo-bin")
        os.makedirs(no_cargo_bin)
        for tool in ("bash", "dirname", "find", "cp", "chmod", "mv", "mkdir", "cmp"):
            found = shutil.which(tool)
            self.assertIsNotNone(found, tool)
            os.symlink(found, os.path.join(no_cargo_bin, tool))

        now = time.time()
        self.write_stub_core(dst, "v1", now - 20)
        os.utime(os.path.join(tree, "rust", "src", "main.rs"), (now - 5, now - 5))

        env = {"PATH": no_cargo_bin, "HOME": tmp, "JKS_HOME": home}
        r_warn = subprocess.run([os.path.join(no_cargo_bin, "bash"), build_sh, "--if-stale", "--install"],
                                env=env, capture_output=True, text=True)
        self.assertEqual(r_warn.returncode, 0, r_warn.stderr)
        self.assertIn("cargo is not installed; keeping existing binary", r_warn.stderr)
        with open(os.path.join(home, "bin", "jks-core")) as f:
            self.assertIn("stamp: v1", f.read())

        os.remove(dst)
        r_fail = subprocess.run([os.path.join(no_cargo_bin, "bash"), build_sh, "--if-stale"],
                                env=env, capture_output=True, text=True)
        self.assertEqual(r_fail.returncode, 2)
        self.assertIn("cargo is not installed", r_fail.stderr)

    def test_setup_and_install_sh_auto_rebuild_and_sync_stale_jks_core(self):
        tmp, tree, plugin, fake_bin, cargo_log = self.make_fake_tree()
        dst = os.path.join(plugin, "bin", "jks-core")
        jks_bin = os.path.join(plugin, "bin", "jks")
        inst = os.path.join(tree, "herdr-app", "install.sh")

        repo = os.path.join(tmp, "proj")
        os.makedirs(repo)
        gitconfig = os.path.join(tmp, "gitconfig")
        with open(gitconfig, "w") as f:
            f.write("[user]\n\tname = Test\n\temail = test@example.invalid\n[commit]\n\tgpgsign = false\n")
        git_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp,
                   "GIT_CONFIG_GLOBAL": gitconfig, "GIT_CONFIG_NOSYSTEM": "1"}
        sh(["git", "init", "-q", "-b", "main"], repo, git_env)
        with open(os.path.join(repo, "README.md"), "w") as f:
            f.write("hi\n")
        sh(["git", "add", "-A"], repo, git_env)
        sh(["git", "commit", "-q", "-m", "init"], repo, git_env)

        home = os.path.join(tmp, "home")
        now = time.time()
        for rel in ("rust/Cargo.toml", "rust/Cargo.lock", "rust/src/main.rs"):
            os.utime(os.path.join(tree, rel), (now - 100, now - 100))
        self.write_stub_core(dst, "v1", now - 50)
        os.utime(os.path.join(tree, "rust", "src", "main.rs"), (now - 20, now - 20))

        env = {k: v for k, v in os.environ.items() if not k.startswith(("JKS_", "CARGO_", "HERDR_"))}
        env.update(PATH=f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                   JKS_HOME=home, CARGO_LOG=cargo_log, FAKE_STAMP="v2",
                   GIT_CONFIG_GLOBAL=gitconfig, GIT_CONFIG_NOSYSTEM="1")

        # jks setup detects stale rust/ sources, rebuilds bin/jks-core, and syncs $JKS_HOME/bin/jks-core.
        r_setup = subprocess.run([jks_bin, "setup", "--repo", repo], cwd=tmp, env=env, capture_output=True, text=True)
        self.assertEqual(r_setup.returncode, 0, r_setup.stderr)
        self.assertEqual(self.cargo_calls(cargo_log), 1)
        for path in (dst, os.path.join(home, "bin", "jks-core")):
            with open(path) as f:
                self.assertIn("stamp: v2", f.read(), path)

        # herdr-app/install.sh validates first (failing check does not run cargo or print installed),
        # then on valid install rebuilds stale sources and syncs --home/bin/jks-core.
        app = os.path.join(tmp, "herdr-app-home")
        os.makedirs(os.path.join(app, "layouts"))
        with open(os.path.join(app, "layouts", "main.json"), "w") as f:
            json.dump({"id": "root", "children": [{"id": "work-body", "children": []}]}, f)
        fake_ha = os.path.join(fake_bin, "herdr-app")
        with open(fake_ha, "w") as f:
            f.write(
                "#!/usr/bin/env bash\n"
                "case $1 in\n"
                "  --version) echo 'herdr-app 1.2.3' ;;\n"
                "  check) [ \"${FAIL_CHK:-}\" = 1 ] && exit 1; exit 0 ;;\n"
                "esac\n"
            )
        os.chmod(fake_ha, 0o755)

        os.utime(dst, (now - 10, now - 10))
        os.utime(os.path.join(tree, "rust", "Cargo.toml"), (now - 5, now - 5))
        home2 = os.path.join(tmp, "home2")
        inst_env = dict(env, HERDR_APP_HOME=app, FAKE_STAMP="v3")

        r_fail = subprocess.run(["bash", inst, "--repo", repo, "--home", home2],
                                cwd=tmp, env=dict(inst_env, FAIL_CHK="1"), capture_output=True, text=True)
        self.assertNotEqual(r_fail.returncode, 0)
        self.assertNotIn("installed", r_fail.stdout)
        self.assertEqual(self.cargo_calls(cargo_log), 1)
        self.assertFalse(os.path.exists(os.path.join(home2, "bin", "jks-core")))

        r_ok = subprocess.run(["bash", inst, "--repo", repo, "--home", home2],
                              cwd=tmp, env=inst_env, capture_output=True, text=True)
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertEqual(self.cargo_calls(cargo_log), 2)
        for path in (dst, os.path.join(home2, "bin", "jks-core")):
            with open(path) as f:
                self.assertIn("stamp: v3", f.read(), path)
        self.assertTrue(os.path.isfile(os.path.join(app, "layouts", "jks.json")))

        # Subsequent install.sh with fresh binary skips cargo.
        r_fresh = subprocess.run(["bash", inst, "--repo", repo, "--home", home2],
                                 cwd=tmp, env=inst_env, capture_output=True, text=True)
        self.assertEqual(r_fresh.returncode, 0, r_fresh.stderr)
        self.assertEqual(self.cargo_calls(cargo_log), 2)


if __name__ == "__main__":
    unittest.main()
