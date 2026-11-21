"""Repo mode on the Aura bus (aura-maintainer#1, aura#5128).

Needs a bus-capable Aura (std/bus + bus:host) via AURA_BIN and the
target submodule; skipped otherwise. The host is a separate aura process
(the target workspace's coordinator); repo mode attaches one peer for the
run, routes KEEP through the constraint gate, and withdraws pending
trials on exit.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from harness import run as runmod
from harness.audit import load_audit

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "target" / "aura-redis"
AURA = os.environ.get("AURA_BIN")
HAVE = bool(AURA) and Path(AURA).is_file() and (TARGET / "src").is_dir()

HOST = """(require "std/bus" all:)
(define h (bus:host {ws}))
(display (if (bus:ok? h) "HOST-READY" "HOST-FAIL")) (newline)
(let loop () (let ((l (read-line))) (if (eof-object? l) #f (loop))))
(bus:unhost {ws})
"""

EXPERT = """(require "std/bus" all:)
(define s (bus:attach "" {ws} 0 127 255))
(define sid (car (cdr s)))
(define ic (bus:install-constraint sid "allow-small"
             "(lambda (ctx) (<= (ctx 'new-value) 100))"))
(display (if (bus:ok? ic) "EXPERT-OK" "EXPERT-FAIL")) (newline)
(bus:detach sid)
"""

READER = """(require "std/bus" all:)
(define s (bus:attach "" {ws} 2 1 255))
(define sid (car (cdr s)))
(define a (bus:audit sid 0))
(display (list 'audit (if (bus:ok? a) (car (cdr a)) -1))) (newline)
(define q (bus:query sid 1 0 0))
(display (list 'metrics (if (bus:ok? q) (list-ref q 4) '()))) (newline)
(bus:detach sid)
"""


def _env(ws, xdg):
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = xdg
    env["AM_BUS_WORKSPACE"] = str(ws)
    env.setdefault("AURA_SANDBOX", "off")
    lib = Path(AURA).resolve().parent.parent / "lib"
    if (lib / "std" / "bus.aura").is_file():
        env["AURA_PATH"] = str(lib) + (":" + env["AURA_PATH"] if env.get("AURA_PATH") else "")
    return env


@unittest.skipUnless(HAVE, "needs AURA_BIN with std/bus and the target submodule")
class RepoBusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mbus-")
        self.xdg = self.tmp.name
        self.reports = Path(self.tmp.name) / "reports"
        self.ws = 993
        self.host = subprocess.Popen(
            [AURA, "-e", HOST.format(ws=self.ws)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env=_env(self.ws, self.xdg))
        line = self.host.stdout.readline()
        if "HOST-READY" not in line:
            self.host.kill()
            self.skipTest(f"aura has no bus:host ({line.strip()})")
        self.choose = TARGET / "src" / "redis" / "policy" / "choose_normal.aura"
        self.original = self.choose.read_bytes()

    def tearDown(self):
        try:
            self.choose.write_bytes(self.original)
            subprocess.run(["git", "-C", str(TARGET), "worktree", "prune"],
                           capture_output=True, timeout=30)
            self.host.stdin.close()
            self.host.wait(timeout=10)
        except Exception:
            self.host.kill()
        finally:
            self.tmp.cleanup()

    def _run_repo(self, run_id, extra_env=None):
        env = _env(self.ws, self.xdg)
        if extra_env:
            env.update(extra_env)
        argv = [os.environ.get("PYTHON", "python3"), str(ROOT / "harness" / "run.py"),
                "--mode", "repo", "--aura-bin", AURA,
                "--reports-dir", str(self.reports), "--run-id", run_id]
        return subprocess.run(argv, cwd=str(ROOT), env=env,
                              capture_output=True, text=True, timeout=180)

    def test_keep_goes_through_bus_and_audit_is_shared(self):
        p = self._run_repo("bus-keep")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rows = load_audit(self.reports / "bus-keep" / "audit.jsonl")
        self.assertEqual(rows[0]["decision"], "KEEP")
        self.assertIn("bus", rows[0])
        self.assertEqual(rows[0]["bus"]["verdict"], "kept")
        self.assertEqual(self.choose.read_bytes(), self.original)
        # a harness-shaped reader sees the same audit and the cycle's metric
        r = subprocess.run([AURA, "-e", READER.format(ws=self.ws)],
                           env=_env(self.ws, self.xdg), capture_output=True, text=True, timeout=60)
        self.assertIn("audit", r.stdout)
        self.assertNotIn("(audit -1)", r.stdout)
        self.assertIn("950001", r.stdout)

    def test_constraint_rejection_downgrades_to_rollback(self):
        e = subprocess.run([AURA, "-e", EXPERT.format(ws=self.ws)],
                           env=_env(self.ws, self.xdg), capture_output=True, text=True, timeout=60)
        self.assertIn("EXPERT-OK", e.stdout)
        p = self._run_repo("bus-gated")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rows = load_audit(self.reports / "bus-gated" / "audit.jsonl")
        self.assertEqual(rows[0]["decision"], "ROLLBACK")
        self.assertEqual(rows[0]["reason"], "bus-constraint-rejected")
        self.assertIn("constraint-rejected", rows[0]["bus"]["reason"])
        # the worktree change was withdrawn: the human tree is untouched
        self.assertEqual(self.choose.read_bytes(), self.original)

    def test_off_is_identical(self):
        env = _env(self.ws, self.xdg)
        env.pop("AM_BUS_WORKSPACE", None)
        p = subprocess.run([os.environ.get("PYTHON", "python3"), str(ROOT / "harness" / "run.py"),
                            "--mode", "repo", "--aura-bin", AURA,
                            "--reports-dir", str(self.reports), "--run-id", "bus-off"],
                           cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rows = load_audit(self.reports / "bus-off" / "audit.jsonl")
        self.assertEqual(rows[0]["decision"], "KEEP")
        self.assertNotIn("bus", rows[0])
        self.assertEqual(self.choose.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
