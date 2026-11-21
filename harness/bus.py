"""Repo mode's bus session (aura-maintainer#1, aura#5128).

Repo mode's cycle loop stays Python and still spawns no Aura *cycle*
process; when AM_BUS_WORKSPACE=N and an Aura binary is resolved, this
module keeps ONE bus peer process (harness/bus_peer.aura) for the run:
the cycle's trial, patch evidence and KEEP/ROLLBACK go on the target
workspace's bus, under the coordinator's constraint gate. KEEP runs the
current constraint set; a rejection is returned to the caller, which
restores the worktree and records bus-constraint-rejected — there is no
local bypass. Without the env (or without a binary) every call is a
no-op and the run is byte-identical.

Exit semantics: close() detaches cleanly; a crash/EOF is a disconnect —
the coordinator rolls back this session's pending trials and reclaims
its loans (the delivered semantics), so an orphaned worldline never
outlives the run.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def workspace_from_env() -> int:
    try:
        n = int(os.environ.get("AM_BUS_WORKSPACE", ""))
    except ValueError:
        return 0
    return n if n > 0 else 0


class RepoBus:
    def __init__(self, aura_bin: str | None, workspace: int | None = None):
        self.ws = workspace if workspace is not None else workspace_from_env()
        self.enabled = self.ws > 0 and bool(aura_bin) and Path(aura_bin).is_file()
        self.p: subprocess.Popen | None = None
        self.wl: int | None = None            # the cycle's open worldline
        self.error: str | None = None
        if not self.enabled:
            return
        env = os.environ.copy()
        env["AM_BUS_WORKSPACE"] = str(self.ws)
        env.setdefault("AURA_SANDBOX", "off")
        lib = Path(aura_bin).resolve().parent.parent / "lib"
        if (lib / "std" / "bus.aura").is_file():
            env["AURA_PATH"] = str(lib) + (":" + env["AURA_PATH"] if env.get("AURA_PATH") else "")
        try:
            self.p = subprocess.Popen(
                [aura_bin, str(ROOT / "harness" / "bus_peer.aura")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, bufsize=1, env=env, cwd=str(ROOT), start_new_session=True)
            r = self._reply()
            if not r or not r.get("ok"):
                self.error = (r or {}).get("reason", "attach-failed")
                self._kill()
        except OSError as e:
            self.error = str(e)
            self._kill()

    @property
    def attached(self) -> bool:
        return self.p is not None and self.error is None

    def _reply(self) -> dict | None:
        if self.p is None or self.p.stdout is None:
            return None
        line = self.p.stdout.readline()
        if not line:
            return None
        try:
            return json.loads(line)
        except ValueError:
            return None

    def _call(self, req: dict) -> dict | None:
        if not self.attached or self.p is None or self.p.stdin is None:
            return None
        try:
            self.p.stdin.write(json.dumps(req) + "\n")
            self.p.stdin.flush()
            return self._reply()
        except (OSError, ValueError):
            self.error = "transport-failed"
            return None

    def trial(self) -> int | None:
        """Open the cycle's worldline (before the worktree apply)."""
        if not self.attached:
            return None
        r = self._call({"op": "trial"})
        if r and r.get("ok"):
            self.wl = int(r["wl"])
            return self.wl
        self.error = (r or {}).get("reason", "trial-failed")
        return None

    def patch(self, node: int, value: int, key: int) -> bool:
        """Publish the cycle's evidence: metric key=value + a patch record."""
        if not self.attached or self.wl is None:
            return False
        r = self._call({"op": "patch", "wl": self.wl, "node": node, "value": value, "key": key})
        return bool(r and r.get("ok"))

    def keep(self, value: int) -> tuple[bool, str]:
        """KEEP through the coordinator's constraint gate. -> (ok, reason)."""
        if not self.attached or self.wl is None:
            return False, "no-bus"
        r = self._call({"op": "keep", "wl": self.wl, "value": value})
        if r and r.get("ok"):
            self.wl = None
            return True, ""
        return False, (r or {}).get("reason", "keep-failed")

    def rollback(self) -> None:
        if self.attached and self.wl is not None:
            self._call({"op": "rollback", "wl": self.wl})
            self.wl = None

    def audit_count(self, worldline: int = 0) -> int:
        if not self.attached:
            return -1
        r = self._call({"op": "audit", "wl": worldline})
        return int(r.get("count", -1)) if r and r.get("ok") else -1

    def _kill(self) -> None:
        if self.p is not None:
            try:
                self.p.kill()
                self.p.wait(timeout=5)
            except Exception:
                pass
            self.p = None

    def close(self) -> None:
        """Withdraw any pending trial, detach, stop the peer."""
        if self.p is None:
            return
        self.rollback()
        self._call({"op": "quit"})
        try:
            if self.p.stdin:
                self.p.stdin.close()
            self.p.wait(timeout=5)
        except Exception:
            self._kill()
        finally:
            if self.p is not None:
                self._kill()
