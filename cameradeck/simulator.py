"""Built-in camera simulator (`cameradeck --sim`): a fake Z50II that renders a moving synthetic scene.

The picture reacts to ISO / shutter / aperture / exposure compensation like a real exposure would, so the live
view, the histogram and exposure bracketing can be tried and tested without a camera. It is also what the
automated tests run against.
"""
from __future__ import annotations

import math
import os
import time

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPen, QPolygonF

from .backend import CameraBackend, CameraError, CameraInfo, CameraLost, Setting, check_unit_xy, parse_number, parse_shutter

SHUTTERS = ["30", "15", "8", "4", "2", "1", "1/2", "1/4", "1/8", "1/15", "1/30", "1/60", "1/125", "1/250", "1/500",
            "1/1000", "1/2000", "1/4000", "1/8000"]
APERTURES = ["1.8", "2", "2.8", "4", "5.6", "8", "11", "16", "22"]
ISOS = ["100", "200", "400", "800", "1600", "3200", "6400", "12800", "25600"]
WBS = ["Auto", "Daylight", "Shade", "Cloudy", "Incandescent", "Fluorescent", "Flash", "Preset"]
EXPCOMPS = [f"{v / 3:+.1f}".replace("+0.0", "0") for v in range(-15, 16)]   # -5.0 … +5.0 in 1/3 EV
QUALITIES = ["JPEG Basic", "JPEG Normal", "JPEG Fine", "NEF (RAW)", "NEF + JPEG Fine"]
FOCUSMODES = ["AF-S", "AF-C", "AF-A", "MF"]


def exposure_gain(shutter: str, aperture: str, iso: str, expcomp: str) -> float:
    """Linear brightness factor; 1.0 = 'correct' exposure for the simulated scene (≈ 1/125 s, f/5.6, ISO 400)."""
    t = parse_shutter(shutter) or 1 / 125
    n = parse_number(aperture) or 5.6
    s = parse_number(iso) or 400
    c = parse_number(expcomp) or 0.0
    return (t * (s / 400.0) / (n * n)) / ((1 / 125) / (5.6 * 5.6)) * 2.0 ** c


class SimulatedCamera(CameraBackend):
    name = "simulator"

    def __init__(self, fps: float = 30.0, size: tuple[int, int] = (960, 640), fail_after: int | None = None):
        self.fps = fps
        self.size = size
        self.fail_after = fail_after          # tests: raise CameraError after N previews (simulates Wi-Fi dropping)
        self.connected = False
        self._t0 = time.monotonic()
        self._shots = 0
        self._n_previews = 0
        self._af_until = 0.0
        self.af_point = (0.5, 0.5)            # where the last (touch) autofocus was requested
        self.values = {"iso": "400", "shutter": "1/125", "aperture": "5.6", "wb": "Auto", "expcomp": "0",
                       "quality": "JPEG Fine", "focusmode": "AF-S", "program": "M", "battery": "87%"}
        self._choices = {"iso": ISOS, "shutter": SHUTTERS, "aperture": APERTURES, "wb": WBS, "expcomp": EXPCOMPS,
                         "quality": QUALITIES, "focusmode": FOCUSMODES}

    # ------------------------------------------------------------------------------------------------ connection
    def connect(self) -> CameraInfo:
        time.sleep(0.05)
        self.connected = True
        self._t0 = time.monotonic()
        return CameraInfo("Nikon Z50II (simulator)", "SIM000001", "1.00", "simulator")

    def disconnect(self) -> None:
        self.connected = False

    def _need(self) -> None:
        if not self.connected:
            raise CameraLost("camera not connected")

    # ------------------------------------------------------------------------------------------------ settings
    def get_settings(self) -> dict[str, Setting]:
        self._need()
        return {k: Setting(k, v, list(self._choices.get(k, [])), readonly=k not in self._choices)
                for k, v in self.values.items()}

    def set_setting(self, key: str, value: str) -> None:
        self._need()
        if key not in self._choices:
            raise CameraError(f"{key} is read-only")
        if value not in self._choices[key]:
            raise CameraError(f"invalid value {value!r} for {key}")
        self.values[key] = value

    # ------------------------------------------------------------------------------------------------ images
    def _render(self, w: int, h: int, t: float) -> QImage:
        g = exposure_gain(self.values["shutter"], self.values["aperture"], self.values["iso"], self.values["expcomp"])

        def col(r, gr, b) -> QColor:
            f = lambda v: int(max(0, min(255, v * g)))   # noqa: E731
            return QColor(f(r), f(gr), f(b))

        img = QImage(w, h, QImage.Format_RGB32)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        sky = QLinearGradient(0, 0, 0, h * 0.62)
        sky.setColorAt(0, col(70, 120, 200))
        sky.setColorAt(1, col(210, 190, 160))
        p.fillRect(QRectF(0, 0, w, h * 0.62), sky)
        p.fillRect(QRectF(0, h * 0.62, w, h * 0.38), col(52, 70, 50))
        p.setPen(Qt.NoPen)
        p.setBrush(col(255, 236, 170))                       # sun (bright: clips when over-exposed)
        p.drawEllipse(QPointF(w * (0.2 + 0.05 * math.sin(t * 0.3)), h * 0.2), h * 0.07, h * 0.07)
        p.setBrush(col(86, 92, 110))                         # mountains
        p.drawPolygon(QPolygonF([QPointF(0, h * 0.62), QPointF(w * 0.22, h * 0.34), QPointF(w * 0.38, h * 0.5),
                                 QPointF(w * 0.6, h * 0.28), QPointF(w * 0.85, h * 0.52), QPointF(w, h * 0.4),
                                 QPointF(w, h * 0.62)]))
        x = (t * 80) % (w + 200) - 100                        # something moving, so the live view is visibly live
        p.setBrush(col(200, 60, 50))
        p.drawRoundedRect(QRectF(x, h * 0.74, 90, 34), 8, 8)
        p.setBrush(col(30, 30, 34))
        p.drawEllipse(QPointF(x + 20, h * 0.74 + 36), 10, 10)
        p.drawEllipse(QPointF(x + 70, h * 0.74 + 36), 10, 10)
        # fine detail so that focus peaking has something to bite on
        p.setPen(QPen(col(20, 30, 20), 1))
        for i in range(0, w, 14):
            p.drawLine(i, int(h * 0.86), i + 6, int(h * 0.97))
        if time.monotonic() < self._af_until:                # AF confirmation box
            p.setPen(QPen(QColor("#34d399"), 3))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(w * (self.af_point[0] - 0.08), h * (self.af_point[1] - 0.1), w * 0.16, h * 0.2))
        p.setPen(QColor(255, 255, 255, 190))
        f = QFont("DejaVu Sans")
        f.setPixelSize(max(11, h // 36))
        p.setFont(f)
        p.drawText(12, h - 12, f"SIMULATOR  {self.values['shutter']}s  f/{self.values['aperture']}  ISO {self.values['iso']}")
        p.end()
        return img

    @staticmethod
    def _jpeg(img: QImage, quality: int) -> bytes:
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.WriteOnly)
        img.save(buf, "JPEG", quality)
        return bytes(ba)

    def preview(self) -> bytes:
        self._need()
        self._n_previews += 1
        if self.fail_after is not None and self._n_previews > self.fail_after:
            raise CameraLost("link lost (simulated)")
        time.sleep(1.0 / self.fps)
        return self._jpeg(self._render(*self.size, time.monotonic() - self._t0), 75)

    def capture(self, dest_dir: str | None) -> str | None:
        self._need()
        time.sleep(0.08)
        self._shots += 1
        if dest_dir is None:
            return None
        os.makedirs(dest_dir, exist_ok=True)
        q = self.values["quality"]
        path = os.path.join(dest_dir, f"DSC_{self._shots:04d}.{'NEF' if q.startswith('NEF') and '+' not in q else 'JPG'}")
        data = self._jpeg(self._render(1920, 1280, time.monotonic() - self._t0), 92)
        with open(path, "wb") as f:
            f.write(data)                                    # a ".NEF" from the simulator is just a JPEG in disguise
        return path

    def autofocus(self) -> None:
        self._need()
        time.sleep(0.15)
        self._af_until = time.monotonic() + 1.2

    def focus_at(self, x: float, y: float) -> None:
        self._need()
        check_unit_xy(x, y)
        self.af_point = (x, y)
        self.autofocus()

