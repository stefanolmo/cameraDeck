"""Intervalometer: fires `shoot` every `interval` seconds, `count` times (0 = until stopped).

Pure scheduling logic, independent from the camera: the main window connects `shoot` to the controller and calls
`shot_done()` when the picture has been stored. If the camera is still busy when the next shot is due (interval shorter
than exposure + transfer) that shot is skipped and reported, never queued, so a slow Wi-Fi link cannot build a backlog.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, QTimer, Signal


class Intervalometer(QObject):
    shoot = Signal()
    progress = Signal(int, int, float)     # shots done, total (0 = unlimited), seconds to next shot
    skipped = Signal(int)                  # shot number that was skipped because the camera was busy
    finished = Signal(str)                 # "completed" | "stopped"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.interval = 5.0
        self.count = 0
        self.running = False
        self.done = 0
        self.failed = 0
        self.issued = 0
        self._busy = False
        self._next = 0.0
        self._timer = QTimer(self, interval=100)
        self._timer.timeout.connect(self._tick)

    def start(self, interval: float, count: int, start_delay: float = 0.0) -> None:
        if self.running:
            return
        self.interval, self.count = max(0.1, interval), max(0, count)
        self.done = self.issued = self.failed = 0
        self.running = True
        self._next = time.monotonic() + start_delay
        self._timer.start()
        self._emit_progress()

    def stop(self) -> None:
        if self.running:
            self._finish("stopped")

    def set_busy(self, busy: bool) -> None:
        self._busy = busy

    def shot_done(self) -> None:
        """Call when a shot requested by this intervalometer has been captured."""
        if not self.running:
            return
        self.done += 1
        if self.count and self.done + self.failed >= self.count:
            self._finish("completed")
        else:
            self._emit_progress()

    def shot_failed(self) -> None:
        """A requested shot errored out: counts towards the total so the sequence still ends."""
        if not self.running:
            return
        self.failed += 1
        if self.count and self.done + self.failed >= self.count:
            self._finish("completed")

    def _finish(self, how: str) -> None:
        self._timer.stop()
        self.running = False
        self._emit_progress()
        self.finished.emit(how)

    def _emit_progress(self) -> None:
        self.progress.emit(self.done, self.count, max(0.0, self._next - time.monotonic()) if self.running else 0.0)

    def _tick(self) -> None:
        if not self.running:
            return
        now = time.monotonic()
        if now >= self._next:
            self._next += self.interval
            if self._next < now:                                   # we fell far behind (e.g. suspended): do not burst
                self._next = now + self.interval
            if self._busy:
                self.skipped.emit(self.issued + 1)
            elif not self.count or self.issued < self.count:
                self.issued += 1
                self.shoot.emit()
        self._emit_progress()
