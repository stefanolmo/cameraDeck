"""CameraController: owns one backend on a worker thread (libgphoto2 is not thread-safe and every call blocks).

The GUI talks to it only through slots-like methods (`connect_camera`, `set_setting`, `capture`...) that enqueue
commands, and listens to its Qt signals. Live view frames are pulled in a loop whenever nothing else is queued.
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from .backend import CameraBackend, CameraError, nearest_choice, parse_number

MAX_PREVIEW_ERRORS = 4         # consecutive failed frames before the link is considered lost
RECONNECT_TRIES = 3
HEARTBEAT_S = 3.0
BATTERY_POLL_S = 30.0          # live view never idles, so the heartbeat never runs: read the battery on its own


class CameraController(QObject):
    connected = Signal(object)            # CameraInfo
    disconnected = Signal(str)            # reason ("" = requested by the user)
    frame = Signal(QImage)
    settings = Signal(object)             # dict[str, Setting]
    failed = Signal()                     # a capture command raised an error
    captured = Signal(str)                # path of the downloaded file ("" = stored on the card only)
    busy = Signal(bool)                   # a capture / bracket is in progress
    message = Signal(str, str)            # text, kind: info | error | msg | tx
    live_changed = Signal(bool)
    fps = Signal(float)

    _last_settings = None

    def __init__(self, parent=None):
        super().__init__(parent)
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._factory: Callable[[], CameraBackend] | None = None
        self._backend: CameraBackend | None = None
        self.is_connected = False
        self.live = False
        self._stop = threading.Event()

    # ------------------------------------------------------------------------------------------------ public API
    def connect_camera(self, factory: Callable[[], CameraBackend]) -> None:
        """`factory` builds the backend; it runs in the worker thread so the GUI never blocks on a slow Wi-Fi handshake."""
        if self._thread and self._thread.is_alive():
            return
        self._factory = factory
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="camera", daemon=True)
        self._thread.start()

    def disconnect_camera(self) -> None:
        self._q.put(("quit",))

    def wait(self, timeout: float = 3.0) -> None:
        if self._thread:
            self._thread.join(timeout)

    def set_live_view(self, on: bool) -> None:
        self.live = on
        self._q.put(("live", on))

    def set_setting(self, key: str, value: str) -> None:
        self._q.put(("set", key, value))

    def refresh_settings(self) -> None:
        self._q.put(("refresh",))

    def autofocus(self) -> None:
        self._q.put(("af",))

    def focus_at(self, x: float, y: float) -> None:
        """Touch autofocus at fractions (x, y) of the live view image."""
        self._q.put(("focus", x, y))

    def capture(self, dest_dir: str | None) -> None:
        self._q.put(("capture", dest_dir))

    def bracket(self, dest_dir: str | None, offsets: list[float]) -> None:
        """Exposure bracketing: one shot per exposure-compensation offset (EV), then the original value is restored."""
        self._q.put(("bracket", dest_dir, offsets))

    # ------------------------------------------------------------------------------------------------ worker
    def _info(self, text: str, kind: str = "info") -> None:
        self.message.emit(text, kind)

    def _run(self) -> None:
        try:
            self._backend = self._factory()
            info = self._backend.connect()
        except CameraError as e:
            self.disconnected.emit(str(e))
            return
        except Exception as e:                                    # backend construction bugs must not kill the GUI
            self.disconnected.emit(f"{type(e).__name__}: {e}")
            return
        self.is_connected = True
        self.connected.emit(info)
        self._push_settings()
        reason = ""
        errors = 0
        n, t_fps = 0, time.monotonic()
        last_poll = time.monotonic()
        last_batt = time.monotonic()
        bad_reconnects = 0
        try:
            while True:
                try:
                    cmd = self._q.get(timeout=0.0 if (self.live and errors == 0) else 0.05)
                except queue.Empty:
                    cmd = None
                if cmd is not None:
                    if cmd[0] == "quit":
                        break
                    try:
                        self._handle(cmd)
                        errors = 0
                    except CameraError as e:
                        self._info(str(e), "error")
                        if cmd[0] in ("capture", "bracket"):
                            self.failed.emit()
                    except Exception as e:                        # a bug in a command must not kill the link
                        self._info(f"internal error: {type(e).__name__}: {e}", "error")
                    continue
                if not self.live:
                    # idle heartbeat: keeps the Wi-Fi session alive, notices a dropped link, and mirrors changes made on the camera dials
                    if time.monotonic() - last_poll >= HEARTBEAT_S:
                        last_poll = time.monotonic()
                        ok = self._push_settings()
                        errors = 0 if ok else errors + 1
                        bad_reconnects = 0 if ok else bad_reconnects
                        if errors >= 2:
                            if bad_reconnects < RECONNECT_TRIES and self._reconnect():
                                errors, bad_reconnects = 0, bad_reconnects + 1
                            else:
                                reason = "connection lost"
                                break
                    continue
                if time.monotonic() - last_batt >= BATTERY_POLL_S:
                    last_batt = time.monotonic()
                    self._poll_battery()
                try:
                    data = self._backend.preview()
                    img = QImage.fromData(data)
                    if not img.isNull():
                        self.frame.emit(img)
                        n += 1
                        bad_reconnects = 0
                    errors = 0
                except CameraError as e:
                    errors += 1
                    if errors == 1:
                        self._info(str(e), "error")
                    time.sleep(0.2)
                if errors >= MAX_PREVIEW_ERRORS:
                    if bad_reconnects < RECONNECT_TRIES and self._reconnect():
                        errors, bad_reconnects = 0, bad_reconnects + 1     # a "successful" reconnect to a dead link must not loop forever
                    else:
                        reason = "connection lost"
                        break
                now = time.monotonic()
                if now - t_fps >= 1.0:
                    self.fps.emit(n / (now - t_fps))
                    n, t_fps = 0, now
        finally:
            try:
                self._backend.disconnect()
            except Exception:
                pass
            self.is_connected = False
            self.live = False
            self.disconnected.emit(reason)

    def _reconnect(self) -> bool:
        self._info("link lost, trying to reconnect…", "msg")
        tries = getattr(self._backend, "reconnect_tries", RECONNECT_TRIES)
        for i in range(tries):
            try:
                self._backend.disconnect()
                time.sleep(1.0 + i)
                self._backend = self._factory()
                self._backend.connect()
                if self.live:
                    self._backend.set_live_view(True)
                self._info("reconnected", "info")
                self._push_settings()
                return True
            except Exception as e:
                self._info(f"reconnect {i + 1}/{tries} failed: {e}", "error")
        return False

    def _poll_battery(self) -> None:
        try:
            b = self._backend.get_battery()
        except CameraError:
            return                                              # the preview loop notices a dead link on its own
        if b is not None and self._last_settings is not None:
            cur = self._last_settings.get("battery")
            if cur is None or cur.value != b.value:
                self._last_settings = {**self._last_settings, "battery": b}
                self.settings.emit(self._last_settings)

    def _push_settings(self) -> bool:
        try:
            self._last_settings = self._backend.get_settings()
            self.settings.emit(self._last_settings)
            return True
        except CameraError as e:
            self._info(str(e), "error")
            return False

    def _handle(self, cmd: tuple) -> None:
        b = self._backend
        op = cmd[0]
        if op == "live":
            b.set_live_view(cmd[1])
            self.live_changed.emit(cmd[1])
        elif op == "set":
            self._info(f"{cmd[1]} = {cmd[2]}", "tx")
            b.set_setting(cmd[1], cmd[2])
            self._push_settings()
        elif op == "refresh":
            self._push_settings()
        elif op == "af":
            self._info("autofocus", "tx")
            b.autofocus()
        elif op == "focus":
            self._info(f"touch AF at {cmd[1] * 100:.0f}%, {cmd[2] * 100:.0f}%", "tx")
            detail = b.focus_at(cmd[1], cmd[2])
            if detail:
                self._info(detail, "info")
        elif op == "capture":
            self._shoot(cmd[1])
        elif op == "bracket":
            self._bracket(cmd[1], cmd[2])

    def _shoot(self, dest: str | None) -> str | None:
        self.busy.emit(True)
        try:
            self._info("shutter", "tx")
            path = self._backend.capture(dest)
            self.captured.emit(path or "")
            return path
        finally:
            self.busy.emit(False)

    def _bracket(self, dest: str | None, offsets: list[float]) -> None:
        b = self._backend
        cur = b.get_settings().get("expcomp")
        if cur is None or cur.readonly or not cur.choices:
            raise CameraError("exposure compensation is not adjustable on this camera: bracketing needs it (mode P/A/S)")
        original = cur.value
        base = parse_number(original) or 0.0
        self.busy.emit(True)
        try:
            for off in offsets:
                val = nearest_choice(cur.choices, base + off)
                if val is None:
                    raise CameraError(f"no exposure compensation close to {base + off:+.1f} EV")
                self._info(f"bracket {off:+.1f} EV  ({val})", "tx")
                b.set_setting("expcomp", val)
                path = b.capture(dest)
                self.captured.emit(path or "")
        finally:
            try:
                b.set_setting("expcomp", original)
            except CameraError as e:
                self._info(f"could not restore exposure compensation: {e}", "error")
            self._push_settings()
            self.busy.emit(False)
