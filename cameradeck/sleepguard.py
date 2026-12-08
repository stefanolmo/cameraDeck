"""Keep the computer awake while the bird watch runs (an idle suspend would freeze the detection and drop the camera).

No library needed: the system's own inhibit tools are used and always released when the watch stops, the app closes, or the app dies.
  * Linux: `gnome-session-inhibit` (GNOME: stops the idle suspend and screen blanking decisions of the desktop) and `systemd-inhibit`
    (logind: blocks suspend requests); each runs a tiny shell loop that exits as soon as this process is gone.
  * macOS: `caffeinate -i -s -w <pid>` (ends by itself when the app ends).
  * Windows: SetThreadExecutionState.
Acquiring never raises: if nothing is available the caller is told (False) and keeps working.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys

REASON = "Camera Deck: bird watch is running"
# exits when the process whose pid is $0 is gone: a crashed app never leaves the computer locked awake
_WATCH = 'while kill -0 "$0" 2>/dev/null; do sleep 5; done'


def _set_windows_state(on: bool) -> bool:                      # pragma: no cover - only runs on Windows
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_AWAYMODE_REQUIRED = 0x80000000, 0x00000001, 0x00000040
    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED if on else 0)
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))


class SleepGuard:
    def __init__(self):
        self._procs: list[subprocess.Popen] = []
        self._win = False
        self.active = False

    def commands(self) -> list[list[str]]:
        """The inhibit commands for this system (empty if it has none)."""
        pid = str(os.getpid())
        if sys.platform == "darwin":
            return [["caffeinate", "-i", "-s", "-w", pid]] if shutil.which("caffeinate") else []
        cmds = []
        if shutil.which("gnome-session-inhibit"):
            cmds.append(["gnome-session-inhibit", "--inhibit", "suspend:idle", "--reason", REASON, "sh", "-c", _WATCH, pid])
        if shutil.which("systemd-inhibit"):
            cmds.append(["systemd-inhibit", "--what=idle:sleep", "--who=Camera Deck", f"--why={REASON}", "--mode=block",
                         "sh", "-c", _WATCH, pid])
        return cmds

    def acquire(self) -> bool:
        """Start keeping the computer awake. True if at least one mechanism is active."""
        if self.active:
            return True
        try:
            if sys.platform.startswith("win"):
                self._win = _set_windows_state(True)
                self.active = self._win
                return self.active
            for cmd in self.commands():
                try:
                    self._procs.append(subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                        stdin=subprocess.DEVNULL, start_new_session=True))   # own group: killed as one
                except OSError:
                    continue
            self.active = bool(self._procs)
        except Exception:
            self.active = False
        return self.active

    def release(self) -> None:
        procs, self._procs = self._procs, []
        for p in procs:
            try:
                os.killpg(p.pid, signal.SIGTERM)                  # the inhibitor and its shell loop together
            except Exception:
                try:
                    p.terminate()
                except Exception:
                    pass
        if self._win:
            try:
                _set_windows_state(False)
            except Exception:
                pass
            self._win = False
        self.active = False
