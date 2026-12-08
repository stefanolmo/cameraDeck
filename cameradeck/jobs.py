"""Timelapse and exposure bracketing that run ON the bridge machine, for the web interface.

A browser (a phone that locks its screen, a closed tab) must not interrupt a timelapse, so the schedule lives here. Pictures always
stay on the camera's memory card: nothing is downloaded. Standard library only; the desktop app keeps its own intervalometer.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from .backend import CameraError, nearest_choice, parse_number

MAX_SHOTS = 9999
MAX_BRACKET = 9


class JobRunner:
    """One job at a time. `call` is `Bridge.call`: it serialises camera access and heals a lost connection."""

    def __init__(self, call: Callable, clock=time.monotonic, sleep=time.sleep):
        self._call, self._clock, self._sleep = call, clock, sleep
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._st: dict = {"type": "", "state": "idle", "done": 0, "total": 0, "skipped": 0, "message": ""}

    # ---- public
    def status(self) -> dict:
        with self._lock:
            return dict(self._st)

    @property
    def running(self) -> bool:
        return self._st["state"] == "running"

    def start(self, spec: dict) -> None:
        kind = spec.get("type")
        if kind == "timelapse":
            interval = float(spec["interval"])
            count = int(spec["count"])
            if not 0.5 <= interval <= 3600:
                raise ValueError("interval must be between 0.5 and 3600 seconds")
            if not 1 <= count <= MAX_SHOTS:
                raise ValueError(f"shots must be between 1 and {MAX_SHOTS}")
            target, args, total = self._timelapse, (interval, count), count
        elif kind == "bracket":
            offsets = [float(v) for v in spec["offsets"]]
            if not 1 <= len(offsets) <= MAX_BRACKET or any(abs(v) > 5 for v in offsets):
                raise ValueError(f"1 to {MAX_BRACKET} offsets between -5 and +5 EV")
            target, args, total = self._bracket, (offsets,), len(offsets)
        else:
            raise ValueError("unknown job type")
        with self._lock:
            if self._st["state"] == "running":
                raise CameraError("a timelapse / bracketing is already running: stop it first")
            self._stop.clear()
            self._st = {"type": kind, "state": "running", "done": 0, "total": total, "skipped": 0, "message": ""}
            self._thread = threading.Thread(target=self._run, args=(target, args), daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def wait(self, timeout: float = 5.0) -> None:
        t = self._thread
        if t:
            t.join(timeout)

    # ---- worker
    def _set(self, **kw) -> None:
        with self._lock:
            self._st.update(kw)

    def _run(self, target, args) -> None:
        try:
            target(*args)
            self._set(state="stopped" if self._stop.is_set() else "done")
        except CameraError as e:
            self._set(state="error", message=str(e))
        except Exception as e:                                     # never leave a job "running" after a bug
            self._set(state="error", message=f"{type(e).__name__}: {e}")

    def _timelapse(self, interval: float, count: int) -> None:
        t0 = self._clock()
        slot = 0
        done = 0
        while done < count and not self._stop.is_set():
            due = t0 + slot * interval
            while self._clock() < due and not self._stop.is_set():
                self._sleep(min(0.1, max(0.0, due - self._clock())))
            if self._stop.is_set():
                break
            self._call(lambda c: c.capture(None))                    # stays on the card
            done += 1
            self._set(done=done)
            nxt = int((self._clock() - t0) // interval) + 1          # shots that took longer than the interval skip slots, never queue
            self._set(skipped=self._st["skipped"] + max(0, nxt - (slot + 1)))
            slot = max(slot + 1, nxt)

    def _bracket(self, offsets: list[float]) -> None:
        cur = self._call(lambda c: c.get_settings()).get("expcomp")
        if cur is None or cur.readonly or not cur.choices:
            raise CameraError("exposure compensation is not adjustable on this camera: bracketing needs it (mode P/A/S)")
        original, base = cur.value, parse_number(cur.value) or 0.0
        try:
            for i, off in enumerate(offsets):
                if self._stop.is_set():
                    break
                val = nearest_choice(cur.choices, base + off)
                if val is None:
                    raise CameraError(f"no exposure compensation close to {base + off:+.1f} EV")
                self._call(lambda c, v=val: c.set_setting("expcomp", v))
                self._call(lambda c: c.capture(None))
                self._set(done=i + 1)
        finally:
            try:
                self._call(lambda c: c.set_setting("expcomp", original))
            except CameraError as e:
                self._set(message=f"could not restore exposure compensation: {e}")
