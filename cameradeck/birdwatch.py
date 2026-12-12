"""Qt side of the bird watch: runs the detector on the live view frames in a worker thread and reports detections and triggers;
also draws the date/time stamped detection picture that is always saved, whatever the camera's own save settings are."""
from __future__ import annotations

import datetime
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from .birds import INPUT, BirdTrigger, Detection, DetectorUnavailable, YoloxDetector, download_model

DETECT_FPS = 6.0                 # detector rate: a bird does not need more, and the GUI and the live view keep the rest of the CPU


@dataclass
class BirdConfig:
    conf: float = 0.70                   # minimum detector score (a pale branch scores ~0.64, perched birds 0.85-0.94 on the test photos)
    min_area: float = 0.005              # minimum box size, as a fraction of the frame
    confirm: int = 2                     # consecutive frames with a bird before it fires
    cooldown: float = 20.0               # seconds of silence after a trigger
    sound: bool = True
    sound_file: str = ""                 # "" = the built-in alarm
    af: bool = True                      # focus before EVERY picture; off = hands off, the user chooses
    af_mode: str = "center"              # "center": aim at the centre of the bird's box; "camera": just autofocus, the camera picks the subject
    shoot: bool = True
    shots: int = 1
    folder: str = ""                     # where the date/time stamped detection pictures go
    draw_boxes: bool = True


def scale_for_detector(img: QImage) -> np.ndarray:
    """RGB uint8 array whose longer side is 416 px (Qt's smooth scaling keeps small birds visible)."""
    s = img.scaled(INPUT, INPUT, Qt.KeepAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_RGB888)
    h, w, bpl = s.height(), s.width(), s.bytesPerLine()
    buf = np.frombuffer(s.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return buf[:, : w * 3].reshape(h, w, 3).copy()


class BirdWatcher(QObject):
    """submit(frame) any time; the worker takes the newest frame, never a queue (a slow PC drops frames, it does not lag)."""
    detections = Signal(object)          # list[Detection] for the latest analysed frame (empty list = no bird)
    triggered = Signal(QImage, object, object)      # frame, best Detection, datetime
    status = Signal(str)
    error = Signal(str)

    def __init__(self, detector_factory: Callable[[], object] | None = None, parent=None):
        super().__init__(parent)
        self._factory = detector_factory or YoloxDetector
        self.cfg = BirdConfig()
        self.trigger = BirdTrigger()
        self._lock = threading.Lock()
        self._frame: QImage | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.running = False
        self.analysed = 0

    # ---- control
    def configure(self, cfg: BirdConfig) -> None:
        self.cfg = cfg
        t = self.trigger
        t.confirm, t.cooldown, t.min_score, t.min_area = cfg.confirm, cfg.cooldown, cfg.conf, cfg.min_area

    def start(self) -> None:
        if self.running:
            return
        self.trigger.reset()
        self._stop.clear()
        self.running = True
        self._thread = threading.Thread(target=self._run, name="birds", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t and t is not threading.current_thread():
            t.join(3.0)
        self._thread = None
        with self._lock:
            self._frame = None
        self.detections.emit([])

    def submit(self, img: QImage) -> None:
        if not self.running:
            return
        with self._lock:
            self._frame = img
        self._wake.set()

    # ---- worker
    def _run(self) -> None:
        try:
            det = self._factory()
        except DetectorUnavailable as e:
            self.running = False
            self.error.emit(str(e))
            return
        except Exception as e:                              # a model that cannot be loaded must not kill the app
            self.running = False
            self.error.emit(f"cannot start the bird detector: {type(e).__name__}: {e}")
            return
        self.status.emit("Watching for birds…")
        last = 0.0
        while not self._stop.is_set():
            self._wake.wait(0.5)
            self._wake.clear()
            if self._stop.is_set():
                break
            gap = 1.0 / DETECT_FPS - (time.monotonic() - last)
            if gap > 0:
                time.sleep(gap)
            with self._lock:
                frame, self._frame = self._frame, None
            if frame is None or frame.isNull():
                continue
            last = time.monotonic()
            try:
                found = det.detect(scale_for_detector(frame), self.cfg.conf)
            except Exception as e:
                self.error.emit(f"bird detection failed: {type(e).__name__}: {e}")
                time.sleep(1.0)
                continue
            self.analysed += 1
            self.detections.emit(found)
            best = self.trigger.update(found, time.monotonic())
            if best is not None:
                self.triggered.emit(frame.copy(), best, datetime.datetime.now())


# ---------------------------------------------------------------------------------------------------- detection picture
def render_detection(frame: QImage, dets: list[Detection], when: datetime.datetime, draw_boxes: bool = True) -> QImage:
    """The live view frame with the date and time written on it (and, optionally, the bird's box and score)."""
    img = frame.convertToFormat(QImage.Format_RGB32)
    w, h = img.width(), img.height()
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    if draw_boxes:
        p.setPen(QPen(QColor("#fbbf24"), max(2, w // 320)))
        p.setBrush(Qt.NoBrush)
        for d in dets:
            r = QRectF(d.x1 * w, d.y1 * h, (d.x2 - d.x1) * w, (d.y2 - d.y1) * h)
            p.drawRect(r)
    f = QFont("DejaVu Sans")
    f.setBold(True)
    f.setPixelSize(max(14, h // 22))
    p.setFont(f)
    stamp = when.strftime("%Y-%m-%d  %H:%M:%S")
    if dets:
        stamp += f"   bird {max(d.score for d in dets) * 100:.0f}%"
    m = p.fontMetrics()
    pad = max(6, h // 90)
    band = QRectF(0, h - m.height() - 2 * pad, m.horizontalAdvance(stamp) + 4 * pad, m.height() + 2 * pad)
    p.fillRect(band, QColor(0, 0, 0, 170))
    p.setPen(QColor("#ffffff"))
    p.drawText(QPointF(2 * pad, h - pad - m.descent()), stamp)
    p.end()
    return img


def save_detection(folder: str, frame: QImage, dets: list[Detection], when: datetime.datetime, draw_boxes: bool = True) -> str:
    """Write the stamped JPEG into `folder` (created if needed) and return its path; never overwrites."""
    os.makedirs(folder, exist_ok=True)
    base = os.path.join(folder, "bird_" + when.strftime("%Y%m%d_%H%M%S_") + f"{when.microsecond // 1000:03d}")
    path, n = base + ".jpg", 1
    while os.path.exists(path):
        path, n = f"{base}_{n}.jpg", n + 1
    if not render_detection(frame, dets, when, draw_boxes).save(path, "JPEG", 92):
        raise OSError(f"cannot write {path}")
    return path


class ModelDownloader(QObject):
    """Downloads the detection model in a thread (the GUI stays alive) and reports progress."""
    progress = Signal(int, int)
    done = Signal(str)
    failed = Signal(str)

    def start(self, dest: str | None = None) -> None:
        def work():
            try:
                self.done.emit(download_model(dest, lambda a, b: self.progress.emit(a, b)))
            except DetectorUnavailable as e:
                self.failed.emit(str(e))
            except Exception as e:
                self.failed.emit(f"{type(e).__name__}: {e}")
        threading.Thread(target=work, name="model-download", daemon=True).start()
