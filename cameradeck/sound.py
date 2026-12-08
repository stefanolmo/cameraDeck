"""Alarm sound without any audio library: a generated WAV played by whatever the system has (paplay / pw-play / aplay / afplay /
winsound), with the Qt beep as the last resort. Playing never blocks the GUI and never raises."""
from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import sys
import wave

RATE = 22050


def alarm_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".cameradeck", "alarm.wav")


def make_alarm_wav(path: str | None = None) -> str:
    """Two rising chirps (about 0.8 s) that cut through background noise; written once and reused."""
    path = path or alarm_path()
    if os.path.isfile(path) and os.path.getsize(path) > 1000:
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    frames = bytearray()
    for start, end in ((880.0, 1320.0), (1100.0, 1650.0)):
        n = int(RATE * 0.32)
        phase = 0.0
        for i in range(n):
            t = i / n
            phase += 2 * math.pi * (start + (end - start) * t) / RATE
            env = min(1.0, i / 300, (n - i) / 600)                  # short fade in/out: no clicks
            frames += struct.pack("<h", int(20000 * env * math.sin(phase)))
        frames += b"\x00\x00" * int(RATE * 0.08)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(frames))
    return path


def player_command(path: str) -> list[str] | None:
    """The command that plays `path` on this system, or None when there is no player."""
    if sys.platform == "darwin":
        return ["afplay", path] if shutil.which("afplay") else None
    for exe, extra in (("paplay", []), ("pw-play", []), ("aplay", ["-q"]), ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet"])):
        if shutil.which(exe):
            return [exe, *extra, path]
    return None


def play(path: str | None = None) -> bool:
    """Start playing `path` (default: the generated alarm). True if a sound was started."""
    try:
        path = path if path and os.path.isfile(path) else make_alarm_wav()
        if sys.platform.startswith("win"):
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            return True
        cmd = player_command(path)
        if cmd:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    except Exception:
        pass
    try:
        from PySide6.QtWidgets import QApplication
        QApplication.beep()
        return True
    except Exception:
        return False
