"""Tests for how `heavy` reports heavy-guard kills. Run: python3 -m unittest discover tests"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

BIN = os.path.join(os.path.dirname(__file__), "..", "bin")
HEAVY = os.path.join(BIN, "heavy")

# Keeps the job running until the test creates "<pidfile>.go", then fails with exit 3.
FAILING_JOB = 'echo $$ > "$1"; while [ ! -f "$1.go" ]; do sleep 0.05; done; exit 3'

REAL_FAILURE_RULE = "If it fails again with no heavy-guard line, that is a real failure"


def logs_kill(redirect=">>"):
    """Shell snippet: the job writes to guard.jsonl a kill of its own process group."""
    entry = '{"event":"kill","pid":%s,"pgid":%s,"rss_mb":800,"level":5,"dry_run":false}'
    return f"""printf '{entry}\\n' $$ $$ {redirect} "$HEAVY_HOME/guard.jsonl"; """


def load_guard():
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader("heavy_guard", os.path.join(BIN, "heavy-guard"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


GUARD = load_guard()


class StopGuard(Exception):
    pass


class GuardKillTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.pidfile = os.path.join(self.home, "pid")
        self.addCleanup(shutil.rmtree, self.home)

    def spawn(self, args, **kw):
        proc = subprocess.Popen(args, **kw)
        self.addCleanup(self.stop, proc)
        return proc

    def stop(self, proc):
        if proc.poll() is None:
            proc.terminate()  # `heavy` forwards it to the whole job
        proc.communicate(timeout=10)

    def job_env(self):
        env = dict(os.environ, HEAVY_HOME=self.home)
        env.pop("HEAVY_HELD", None)
        return env

    def run_job(self, script):
        """Run `script` under `heavy` to completion; return its exit code and stderr."""
        done = subprocess.run([sys.executable, "-I", HEAVY, "sh", "-c", script],
                              capture_output=True, text=True, env=self.job_env(), timeout=15)
        return done.returncode, done.stderr

    def start_job(self, script):
        """Run `script` under `heavy`; return the wrapper and the pid the script wrote."""
        job = self.spawn([sys.executable, "-I", HEAVY, "sh", "-c", script, "sh", self.pidfile],
                         stderr=subprocess.PIPE, text=True, env=self.job_env())
        deadline = time.time() + 15
        while time.time() < deadline:
            if os.path.exists(self.pidfile):
                with open(self.pidfile) as f:
                    text = f.read()
                if text.endswith("\n"):
                    return job, int(text)
            time.sleep(0.02)
        self.fail("the job did not start")

    def finish(self, job):
        _, err = job.communicate(timeout=15)
        return job.returncode, err

    def run_guard_once(self, target_pid):
        """One pass of the real guard loop, with `target_pid` as its only candidate.

        It patches heavy-guard internals by name: update this if they are renamed.
        """
        def sleep(seconds):
            if seconds == 5:  # the pause after a kill: one pass is enough
                raise StopGuard
            # The guard waits 10 x 0.5 s before SIGKILL. At 10 x 0.2 s a killed wrapper has 2 s to report.
            time.sleep(0.2)

        fake_time = types.SimpleNamespace(time=time.time, strftime=time.strftime, sleep=sleep)
        with mock.patch.multiple(GUARD, STATE=self.home, mem_level=lambda: 5,
                                 candidates=lambda: [(2**20, target_pid, "jest x")],
                                 swap_used_mb=lambda: 0.0, node_total_mb=lambda: 0,
                                 notify=lambda msg: None, time=fake_time):
            with self.assertRaises(StopGuard):
                GUARD.main()

    def logged_kill(self):
        with open(os.path.join(self.home, "guard.jsonl")) as f:
            return next(e for e in map(json.loads, f) if e["event"] == "kill")

    def test_without_a_kill_nothing_changes(self):
        for code in (0, 3):
            with self.subTest(code=code):
                rc, err = self.run_job(f"exit {code}")
                self.assertEqual(rc, code, err)
                self.assertNotIn("heavy-guard", err)

    def test_killed_job_exits_tempfail(self):
        job, pid = self.start_job('echo $$ > "$1"; exec sleep 30')
        self.run_guard_once(pid)
        rc, err = self.finish(job)
        self.assertEqual(rc, os.EX_TEMPFAIL, err)
        self.assertIn(f"heavy-guard killed pid {pid}", err)
        self.assertIn("Do not treat this as a test failure", err)
        self.assertIn("command exit code: 143", err)
        self.assertEqual(self.logged_kill()["pgid"], pid)

    def test_masked_exit_code_stays_zero(self):
        job, pid = self.start_job('sleep 30 & echo $! > "$1"; wait; true')
        self.run_guard_once(pid)
        rc, err = self.finish(job)
        self.assertEqual(rc, 0, err)
        self.assertIn(f"heavy-guard killed pid {pid}", err)
        self.assertIn("still exited 0", err)

    def test_killed_wrapper_exits_tempfail(self):
        job, _ = self.start_job('echo $$ > "$1"; exec sleep 30')
        self.run_guard_once(job.pid)
        rc, err = self.finish(job)
        self.assertEqual(rc, os.EX_TEMPFAIL, err)
        self.assertIn(f"heavy-guard killed pid {job.pid}", err)

    def test_kill_outside_the_job_is_ignored(self):
        other = self.spawn(["sleep", "30"])
        job, _ = self.start_job(FAILING_JOB)
        self.run_guard_once(other.pid)
        open(self.pidfile + ".go", "w").close()
        rc, err = self.finish(job)
        self.assertLess(other.wait(timeout=5), 0, "the guard should have killed it")
        self.assertEqual(rc, 3, err)
        self.assertNotIn("heavy-guard", err)

    def test_dry_run_is_ignored(self):
        with open(os.path.join(self.home, "config.json"), "w") as f:
            json.dump({"guard_dry_run": True}, f)
        job, pid = self.start_job(FAILING_JOB)
        self.run_guard_once(pid)
        open(self.pidfile + ".go", "w").close()
        rc, err = self.finish(job)
        self.assertTrue(self.logged_kill()["dry_run"])
        self.assertEqual(rc, 3, err)
        self.assertNotIn("heavy-guard", err)

    def test_logged_kill_turns_a_failure_into_tempfail(self):
        rc, err = self.run_job(logs_kill() + "exit 1")
        self.assertEqual(rc, os.EX_TEMPFAIL, err)
        self.assertRegex(err, r"heavy-guard killed pid \d+ \(800 MB\) in this job: free memory fell to 5%")
        self.assertIn("Do not treat this as a test failure", err)
        self.assertIn(REAL_FAILURE_RULE, err)
        self.assertIn("command exit code: 1", err)

    def test_logged_kill_keeps_a_success(self):
        rc, err = self.run_job(logs_kill() + "exit 0")
        self.assertEqual(rc, 0, err)
        self.assertIn("still exited 0", err)
        self.assertIn(REAL_FAILURE_RULE, err)

    def test_shrunk_log_is_read_from_the_start(self):
        with open(os.path.join(self.home, "guard.jsonl"), "w") as f:
            f.write('{"event":"warn","level":15}\n' * 100)
        rc, err = self.run_job(logs_kill(redirect=">") + "exit 1")
        self.assertEqual(rc, os.EX_TEMPFAIL, err)


def killable(args):
    return bool(GUARD.KILLABLE.search(args)) and not GUARD.NEVER.search(args)


class KillableTest(unittest.TestCase):
    def test_go_processes_are_killable(self):
        for args in [
            "/opt/homebrew/Cellar/go/1.25.0/libexec/pkg/tool/darwin_arm64/compile -o /tmp/x.a -p main a.go",
            "/usr/local/go/pkg/tool/linux_amd64/link -o /tmp/go-build1/b001/exe/app",
            "/usr/local/go/pkg/tool/linux_amd64/vet /tmp/go-build2/b001/vet.cfg",
            "/var/folders/ab/T/go-build3141/b001/api.test -test.paniconexit0 -test.timeout=10m0s",
            "/tmp/go-build27/b042/store.test -test.run TestX",
            "golangci-lint run ./...",
        ]:
            self.assertTrue(killable(args), args)

    def test_other_go_processes_are_not(self):
        for args in [
            "go mod download",
            "/Users/me/go/bin/gopls",
            "/tmp/go-build9/b001/exe/server",  # binary started by `go run`
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]:
            self.assertFalse(killable(args), args)


if __name__ == "__main__":
    unittest.main()
