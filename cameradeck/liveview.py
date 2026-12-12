"""Live view widget: letterboxed frame, zoom/pan, composition grid, histogram, focus peaking, clipping warning."""
from __future__ import annotations

import time

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from . import theme

GRIDS = ["Off", "Thirds", "Center cross", "Thirds + diagonals"]


def image_to_rgb(img: QImage, width: int) -> np.ndarray:
    """Downscale to `width` and return an (h, w, 3) uint8 array (copy)."""
    small = img.scaledToWidth(width, Qt.FastTransformation).convertToFormat(QImage.Format_RGB888)
    h, w, bpl = small.height(), small.width(), small.bytesPerLine()
    buf = np.frombuffer(small.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return buf[:, : w * 3].reshape(h, w, 3).copy()


def histogram(rgb: np.ndarray, bins: int = 64) -> tuple[np.ndarray, float, float]:
    """(luma histogram normalised to 0..1, % of pixels clipped to white, % clipped to black)."""
    luma = rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    h, _ = np.histogram(luma, bins=bins, range=(0, 256))
    n = max(1, luma.size)
    return h / max(1, h.max()), 100.0 * float((luma >= 250).sum()) / n, 100.0 * float((luma <= 5).sum()) / n


PEAK_WIDTH = 960          # peaking is computed at this width: a coarser image hides slight defocus


def _window(g: np.ndarray, radius: int, fn) -> np.ndarray:
    """Separable sliding max/min over (2*radius+1)^2 pixels."""
    out = g
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (radius, radius)
        p = np.pad(out, pad, mode="edge")
        n = out.shape[axis]
        acc = None
        for k in range(2 * radius + 1):
            sl = p[k:k + n, :] if axis == 0 else p[:, k:k + n]
            acc = sl if acc is None else fn(acc, sl)
        out = acc
    return out


def peaking_mask(rgb: np.ndarray, sharpness: float = 0.5, min_contrast: float = 22.0) -> np.ndarray:
    """Focus peaking: pixels on an edge that is both contrasty and STEEP.

    Edge strength alone cannot tell a sharp edge from a blurred one (a defocused high-contrast edge still has a big
    gradient). The discriminator is how much of the local contrast is crossed in a single pixel step:
    ~1 for an in-focus edge, falling quickly as the edge smears over several pixels.
    `sharpness` (0..1) is the fraction required: higher = stricter."""
    g = rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    step = np.zeros_like(g)
    dx = np.abs(g[:, 1:] - g[:, :-1])
    dy = np.abs(g[1:, :] - g[:-1, :])
    step[:, 1:] = dx
    step[:, :-1] = np.maximum(step[:, :-1], dx)
    step[1:, :] = np.maximum(step[1:, :], dy)
    step[:-1, :] = np.maximum(step[:-1, :], dy)
    contrast = _window(g, 3, np.maximum) - _window(g, 3, np.minimum)       # local range over a 7x7 neighbourhood
    return (contrast >= min_contrast) & (step >= sharpness * contrast)


class LiveView(QWidget):
    clicked = Signal(float, float)           # normalised image coordinates of a click (0..1)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(480, 320)
        self.setMouseTracking(True)
        self.image: QImage | None = None
        self.grid = 1
        self.show_hist = True
        self.show_peaking = False
        self.peak_sharpness = 0.5             # 0..1, higher = only the steepest edges
        self.show_clip = True
        self.fps = 0.0
        self.zoom = 1.0
        self.center = QPointF(0.5, 0.5)       # visible centre in image coordinates (0..1)
        self.hist = np.zeros(64)
        self.clip_hi = self.clip_lo = 0.0
        self._peak_img: QImage | None = None
        self._drag: QPointF | None = None
        self._moved = False
        self.placeholder = "Live view off"
        self.click_to_focus = True
        self.focus_mark: tuple[float, float, float] | None = None    # (x, y, deadline) of the last touch-AF request
        self.focus_pin: tuple[float, float] | None = None     # focus point chosen by hand while the bird watch runs, kept on screen
        self.hud_mode = False                 # viewfinder mode: the HUD widgets carry the fps, the histogram moves to the top centre
        self.birds: list[tuple[float, float, float, float, float]] = []   # (x1, y1, x2, y2, score) of the birds in the latest analysed frame
        self._birds_until = 0.0
        self.setCursor(Qt.CrossCursor)

    # ---------------------------------------------------------------------------------------------- data in
    def set_frame(self, img: QImage) -> None:
        self.image = img
        if self.show_hist or self.show_peaking or self.show_clip:
            rgb = image_to_rgb(img, 320)
            self.hist, self.clip_hi, self.clip_lo = histogram(rgb)
            if self.show_peaking:
                m = peaking_mask(image_to_rgb(img, min(PEAK_WIDTH, img.width())), self.peak_sharpness)
                a = np.zeros(m.shape + (4,), dtype=np.uint8)
                a[m] = (248, 113, 113, 230)
                self._peak_img = QImage(a.data, m.shape[1], m.shape[0], m.shape[1] * 4, QImage.Format_RGBA8888).copy()
            else:
                self._peak_img = None
        self.update()

    def clear(self, text: str = "Live view off") -> None:
        self.image = None
        self._peak_img = None
        self.placeholder = text
        self.update()

    def reset_zoom(self) -> None:
        self.zoom = 1.0
        self.center = QPointF(0.5, 0.5)
        self.update()

    # ---------------------------------------------------------------------------------------------- geometry
    def _view_rect(self) -> QRectF:
        """Widget rectangle in which the *whole* (unzoomed) image is letterboxed."""
        if self.image is None:
            return QRectF(self.rect())
        iw, ih = self.image.width(), self.image.height()
        s = min(self.width() / iw, self.height() / ih)
        w, h = iw * s, ih * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _source_rect(self) -> QRectF:
        iw, ih = self.image.width(), self.image.height()
        w, h = iw / self.zoom, ih / self.zoom
        x = min(max(self.center.x() * iw - w / 2, 0), iw - w)
        y = min(max(self.center.y() * ih - h / 2, 0), ih - h)
        return QRectF(x, y, w, h)

    def widget_to_image(self, pos: QPointF) -> tuple[float, float] | None:
        if self.image is None:
            return None
        v, s = self._view_rect(), self._source_rect()
        if not v.contains(pos):
            return None
        ix = s.x() + (pos.x() - v.x()) / v.width() * s.width()
        iy = s.y() + (pos.y() - v.y()) / v.height() * s.height()
        return ix / self.image.width(), iy / self.image.height()

    def image_to_widget(self, nx: float, ny: float) -> QPointF | None:
        """Inverse of widget_to_image; None if the point is outside the visible (zoomed) part."""
        if self.image is None:
            return None
        v, s = self._view_rect(), self._source_rect()
        ix, iy = nx * self.image.width(), ny * self.image.height()
        if not s.contains(QPointF(ix, iy)):
            return None
        return QPointF(v.x() + (ix - s.x()) / s.width() * v.width(), v.y() + (iy - s.y()) / s.height() * v.height())

    def mark_focus(self, nx: float, ny: float, seconds: float = 1.6) -> None:
        """Show where a touch-AF request was sent (a bracket that fades out)."""
        self.focus_mark = (nx, ny, time.monotonic() + seconds)
        self.update()
        QTimer.singleShot(int(seconds * 1000) + 60, self.update)

    def set_birds(self, dets) -> None:
        """Boxes of the birds the detector sees (list of Detection, [] to clear); they disappear by themselves after 1.2 s."""
        self.birds = [(d.x1, d.y1, d.x2, d.y2, d.score) for d in dets]
        self._birds_until = time.monotonic() + 1.2
        self.update()
        if dets:
            QTimer.singleShot(1300, self.update)

    def set_focus_pin(self, nx: float | None, ny: float | None = None) -> None:
        """Keep a marker where the user chose the focus (None clears it)."""
        self.focus_pin = None if nx is None else (nx, ny)
        self.update()

    def set_click_to_focus(self, on: bool) -> None:
        self.click_to_focus = on
        self.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)

    # ---------------------------------------------------------------------------------------------- painting
    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#06090c"))
        if self.image is None:
            p.setPen(QColor(theme.MUTED))
            f = QFont(self.font())
            f.setPointSize(13)
            p.setFont(f)
            p.drawText(self.rect(), Qt.AlignCenter, self.placeholder)
            return
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        v, s = self._view_rect(), self._source_rect()
        p.drawImage(v, self.image, s)
        if self._peak_img is not None:
            p.drawImage(v, self._peak_img, QRectF(s.x() / self.image.width() * self._peak_img.width(),
                                                  s.y() / self.image.height() * self._peak_img.height(),
                                                  s.width() / self.image.width() * self._peak_img.width(),
                                                  s.height() / self.image.height() * self._peak_img.height()))
        self._paint_grid(p, v)
        self._paint_focus_mark(p)
        self._paint_pin(p)
        self._paint_birds(p)
        self._paint_info(p, v)

    def _paint_grid(self, p: QPainter, v: QRectF) -> None:
        if self.grid == 0:
            return
        p.setPen(QPen(QColor(255, 255, 255, 110), 1))
        x0, y0, w, h = v.x(), v.y(), v.width(), v.height()
        if self.grid in (1, 3):
            for i in (1, 2):
                p.drawLine(QPointF(x0 + w * i / 3, y0), QPointF(x0 + w * i / 3, y0 + h))
                p.drawLine(QPointF(x0, y0 + h * i / 3), QPointF(x0 + w, y0 + h * i / 3))
        if self.grid == 3:
            p.drawLine(QPointF(x0, y0), QPointF(x0 + w, y0 + h))
            p.drawLine(QPointF(x0 + w, y0), QPointF(x0, y0 + h))
        if self.grid == 2:
            cx, cy = x0 + w / 2, y0 + h / 2
            p.drawLine(QPointF(cx - 24, cy), QPointF(cx + 24, cy))
            p.drawLine(QPointF(cx, cy - 24), QPointF(cx, cy + 24))

    def _paint_birds(self, p: QPainter) -> None:
        if not self.birds or time.monotonic() > self._birds_until:
            return
        p.save()
        p.setPen(QPen(QColor("#34d399"), 2))
        p.setBrush(Qt.NoBrush)
        for x1, y1, x2, y2, score in self.birds:
            a, b = self.image_to_widget(x1, y1), self.image_to_widget(x2, y2)
            if a is None or b is None:
                continue
            p.drawRect(QRectF(a, b))
            p.drawText(QPointF(a.x() + 4, a.y() + 15), f"bird {score * 100:.0f}%")
        p.restore()

    def _paint_pin(self, p: QPainter) -> None:
        pt = self.image_to_widget(*self.focus_pin) if self.focus_pin else None
        if pt is None:
            return
        p.save()
        p.setPen(QPen(QColor(theme.WARN), 1.6, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(pt.x() - 22, pt.y() - 18, 44, 36))
        p.setPen(QPen(QColor(theme.WARN), 1.6))
        p.drawLine(QPointF(pt.x() - 5, pt.y()), QPointF(pt.x() + 5, pt.y()))
        p.drawLine(QPointF(pt.x(), pt.y() - 5), QPointF(pt.x(), pt.y() + 5))
        p.restore()

    def _paint_focus_mark(self, p: QPainter) -> None:
        if self.focus_mark is None:
            return
        nx, ny, deadline = self.focus_mark
        left = deadline - time.monotonic()
        pt = self.image_to_widget(nx, ny) if left > 0 else None
        if pt is None:
            return
        col = QColor(theme.WARN)
        col.setAlpha(int(255 * min(1.0, left / 0.5)))
        p.setPen(QPen(col, 2.4, Qt.SolidLine, Qt.RoundCap))
        hw, hh, L = 30, 24, 10
        for sx in (-1, 1):
            for sy in (-1, 1):
                x, y = pt.x() + sx * hw, pt.y() + sy * hh
                p.drawLine(QPointF(x, y), QPointF(x - sx * L, y))
                p.drawLine(QPointF(x, y), QPointF(x, y - sy * L))

    def _paint_info(self, p: QPainter, v: QRectF) -> None:
        f = QFont(theme.MONO.split(",")[0].strip("'"))
        f.setPixelSize(11)
        p.setFont(f)
        tag = f"{self.fps:4.1f} fps" + (f"   {self.zoom:.1f}×" if self.zoom > 1.01 else "")
        p.setPen(QColor(theme.TEXT))
        if not self.hud_mode:
            p.fillRect(QRectF(v.x() + 8, v.y() + 8, 8.0 + 7 * len(tag), 20), QColor(0, 0, 0, 140))
            p.drawText(QPointF(v.x() + 12, v.y() + 22), tag)
        if self.show_hist:
            hw, hh = (170.0, 56.0) if self.hud_mode else (170.0, 70.0)
            r = (QRectF(v.center().x() - hw / 2, v.y() + 18, hw, hh) if self.hud_mode
                 else QRectF(v.right() - hw - 10, v.bottom() - hh - 10, hw, hh))
            p.fillRect(r, QColor(0, 0, 0, 150))
            n = len(self.hist)
            pts = [QPointF(r.left(), r.bottom())]
            pts += [QPointF(r.left() + r.width() * i / (n - 1), r.bottom() - 4 - (hh - 10) * float(self.hist[i])) for i in range(n)]
            pts.append(QPointF(r.right(), r.bottom()))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(45, 212, 191, 170))
            p.drawPolygon(QPolygonF(pts))
        if self.show_clip and (self.clip_hi > 0.5 or self.clip_lo > 5.0):
            msgs = []
            if self.clip_hi > 0.5:
                msgs.append(f"highlights clipped {self.clip_hi:.1f}%")
            if self.clip_lo > 5.0:
                msgs.append(f"shadows clipped {self.clip_lo:.0f}%")
            p.setPen(QColor(theme.WARN))
            text = "  ·  ".join(msgs)
            if self.hud_mode:
                p.drawText(QRectF(v.x(), v.y() + 80, v.width(), 18), Qt.AlignHCenter, text)
            else:
                p.drawText(QPointF(v.x() + 12, v.bottom() - 14), text)

    # ---------------------------------------------------------------------------------------------- interaction
    def wheelEvent(self, ev) -> None:
        if self.image is None:
            return
        old = self.zoom
        self.zoom = min(8.0, max(1.0, self.zoom * (1.2 if ev.angleDelta().y() > 0 else 1 / 1.2)))
        if self.zoom == 1.0:
            self.center = QPointF(0.5, 0.5)
        elif old != self.zoom:
            at = self.widget_to_image(ev.position())
            if at:
                self.center = QPointF(at[0] + (self.center.x() - at[0]) * old / self.zoom,
                                      at[1] + (self.center.y() - at[1]) * old / self.zoom)
        self.update()

    def mousePressEvent(self, ev) -> None:
        self._drag, self._moved = ev.position(), False

    def mouseMoveEvent(self, ev) -> None:
        if self._drag is not None and self.image is not None and self.zoom > 1.0:
            d = ev.position() - self._drag
            v = self._view_rect()
            s = self._source_rect()
            self.center = QPointF(self.center.x() - d.x() / v.width() * s.width() / self.image.width(),
                                  self.center.y() - d.y() / v.height() * s.height() / self.image.height())
            self._drag = ev.position()
            self._moved = True
            self.update()

    def mouseReleaseEvent(self, ev) -> None:
        if self._drag is not None and not self._moved:
            at = self.widget_to_image(ev.position())
            if at:
                self.clicked.emit(*at)
        self._drag = None

    def mouseDoubleClickEvent(self, _ev) -> None:
        self.reset_zoom()
