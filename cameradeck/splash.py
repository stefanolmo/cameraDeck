"""Animated splash screen, same layout and palette as CNC Deck's: an aperture iris opening on a lens, Wi-Fi waves
radiating out and an autofocus box locking, title, credits, version and a progress line."""
from __future__ import annotations

import math

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient)
from PySide6.QtWidgets import QApplication, QWidget

from . import theme

W, H = 780, 440
CREDITS = "Stefano Ciurleo & Claude Code - 2026"
CX, CY, R = W * 0.79, H * 0.5, 100.0          # lens centre and outer radius


def _ease(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


class SplashScreen(QWidget):
    finished = Signal()

    def __init__(self, version: str, duration_ms: int = 3000, parent=None):
        super().__init__(parent)
        self.version = version
        self.duration = duration_ms
        self.t = 0.0                       # elapsed milliseconds (set_time() overrides it for stills)
        self.setWindowFlags(Qt.SplashScreen | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(W, H)
        self._clock = QElapsedTimer()
        self._tick = QTimer(self, interval=16)
        self._tick.timeout.connect(self._advance)

    # ------------------------------------------------------------------ control
    def start(self) -> None:
        scr = QApplication.primaryScreen()
        if scr is not None:
            g = scr.availableGeometry()
            self.move(g.center().x() - W // 2, g.center().y() - H // 2)
        self.show()
        self.raise_()
        self._clock.start()
        self._tick.start()

    def _advance(self) -> None:
        self.t = float(self._clock.elapsed())
        if self.t >= self.duration:
            self._tick.stop()
            self.close()
            self.finished.emit()
            return
        self.update()

    def set_time(self, ms: float) -> None:
        """Freeze the animation at `ms` (used for screenshots and tests)."""
        self.t = ms
        self.update()

    # ------------------------------------------------------------------ painting
    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        k = self.t / max(self.duration, 1)
        fade_in = _ease(self.t / 350.0)
        fade_out = 1.0 - _ease((self.t - (self.duration - 300)) / 300.0)
        p.setOpacity(max(0.0, min(fade_in, fade_out)))
        self._paint_card(p)
        self._paint_grid(p)
        self._paint_waves(p, k)
        self._paint_lens(p, _ease(k / 0.7))
        self._paint_focus(p, _ease((k - 0.55) / 0.3))
        self._paint_text(p)
        self._paint_progress(p, k)
        p.end()

    def _paint_card(self, p: QPainter) -> None:
        rect = QRectF(8, 8, W - 16, H - 16)
        path = QPainterPath()
        path.addRoundedRect(rect, 22, 22)
        glow = QRadialGradient(QPointF(CX, CY), W * 0.62)
        glow.setColorAt(0, QColor(45, 212, 191, 38))
        glow.setColorAt(1, QColor(45, 212, 191, 0))
        g = QLinearGradient(0, 0, 0, H)
        g.setColorAt(0, QColor("#141b24"))
        g.setColorAt(1, QColor("#0a0e13"))
        p.fillPath(path, g)
        p.fillPath(path, QBrush(glow))
        p.setPen(QPen(QColor(theme.BORDER), 1.5))
        p.drawPath(path)
        p.setClipPath(path)

    def _paint_grid(self, p: QPainter) -> None:
        """Viewfinder rule-of-thirds grid behind the lens, fading towards the text side."""
        p.setPen(QPen(QColor(255, 255, 255, 16), 1))
        x0, x1, y0, y1 = W * 0.5, W - 30, 30, H - 30
        for i in range(1, 6):
            x = x0 + (x1 - x0) * i / 6
            p.drawLine(QPointF(x, y0), QPointF(x, y1))
        for i in range(1, 4):
            y = y0 + (y1 - y0) * i / 4
            p.drawLine(QPointF(x0, y), QPointF(x1, y))
        fade = QLinearGradient(0, 0, W * 0.55, 0)
        fade.setColorAt(0, QColor("#0e1319"))
        fade.setColorAt(1, QColor(14, 19, 25, 0))
        p.fillRect(QRectF(0, 0, W * 0.55, H), fade)

    def _paint_waves(self, p: QPainter, k: float) -> None:
        """Wi-Fi arcs leaving the top-right of the lens, three pulses chasing each other."""
        o = QPointF(CX + R * 0.78, CY - R * 0.78)
        for i in range(3):
            ph = (k * 2.2 - i * 0.28) % 1.0
            r = 22 + 70 * ph
            a = int(200 * math.sin(math.pi * ph)) if k * 2.2 - i * 0.28 > 0 else 0
            c = QColor(theme.ACCENT)
            c.setAlpha(max(0, a))
            p.setPen(QPen(c, 2.6, Qt.SolidLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            p.drawArc(QRectF(o.x() - r, o.y() - r, 2 * r, 2 * r), 20 * 16, 50 * 16)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT))
        p.drawEllipse(o, 4, 4)

    def _paint_lens(self, p: QPainter, open_: float) -> None:
        c = QPointF(CX, CY)
        halo = QRadialGradient(c, R * 1.25)
        halo.setColorAt(0, QColor(45, 212, 191, 60))
        halo.setColorAt(1, QColor(45, 212, 191, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(halo))
        p.drawEllipse(c, R * 1.25, R * 1.25)
        body = QRadialGradient(QPointF(CX - R * 0.3, CY - R * 0.35), R * 1.3)
        body.setColorAt(0, QColor("#2a3544"))
        body.setColorAt(1, QColor("#10161d"))
        p.setBrush(QBrush(body))
        p.setPen(QPen(QColor(theme.BORDER), 2))
        p.drawEllipse(c, R, R)
        p.setBrush(Qt.NoBrush)
        for r, col, w in ((R * 0.86, "#3c4b5f", 1.5), (R * 0.74, theme.ACCENT_DIM, 2.5), (R * 0.62, "#222c38", 1.5)):
            p.setPen(QPen(QColor(col), w))
            p.drawEllipse(c, r, r)
        # knurled focus ring: short ticks between the two outer rings
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        for i in range(60):
            a = i * math.tau / 60
            p.drawLine(QPointF(CX + R * 0.88 * math.cos(a), CY + R * 0.88 * math.sin(a)),
                       QPointF(CX + R * 0.96 * math.cos(a), CY + R * 0.96 * math.sin(a)))
        # iris: 7 blades; the aperture opens (open_ 0 -> 1) while the blades rotate
        n, ro = 7, R * 0.6
        hole = ro * (0.14 + 0.66 * open_)
        rot = (1.0 - open_) * 0.9
        p.setClipPath(self._circle(c, ro), Qt.IntersectClip)
        p.fillRect(QRectF(CX - ro, CY - ro, 2 * ro, 2 * ro), QColor("#05080b"))
        for i in range(n):
            a0 = rot + i * math.tau / n
            a1 = a0 + math.tau / n * 1.35
            path = QPainterPath(QPointF(CX + hole * math.cos(a0 + 1.2), CY + hole * math.sin(a0 + 1.2)))
            path.lineTo(CX + ro * 1.6 * math.cos(a0), CY + ro * 1.6 * math.sin(a0))
            path.lineTo(CX + ro * 1.6 * math.cos(a1), CY + ro * 1.6 * math.sin(a1))
            path.lineTo(CX + hole * math.cos(a1 + 0.2), CY + hole * math.sin(a1 + 0.2))
            path.closeSubpath()
            g = QLinearGradient(c, QPointF(CX + ro * math.cos(a0), CY + ro * math.sin(a0)))
            g.setColorAt(0, QColor("#1d2631"))
            g.setColorAt(1, QColor("#0d1319"))
            p.setBrush(QBrush(g))
            p.setPen(QPen(QColor("#2a3544"), 1))
            p.drawPath(path)
        # what the lens sees through the opening: a cool-to-warm glow
        see = QRadialGradient(c, max(hole, 1.0))
        see.setColorAt(0, QColor(255, 236, 170, int(230 * open_)))
        see.setColorAt(1, QColor(45, 212, 191, int(120 * open_)))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(see))
        p.drawEllipse(c, hole * 0.92, hole * 0.92)
        p.setClipPath(self._circle(c, 1e4))
        p.setClipRect(QRectF(0, 0, W, H))
        # specular highlight
        p.setBrush(QColor(255, 255, 255, 120))
        p.drawEllipse(QPointF(CX - R * 0.42, CY - R * 0.46), 7, 4)

    @staticmethod
    def _circle(c: QPointF, r: float) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(c, r, r)
        return path

    def _paint_focus(self, p: QPainter, lock: float) -> None:
        """Autofocus box closing in on the lens and turning green when locked."""
        if lock <= 0:
            return
        half = R * (1.35 - 0.2 * lock)
        col = QColor(theme.OK if lock > 0.95 else theme.WARN)
        col.setAlpha(int(230 * min(1.0, lock * 2)))
        p.setPen(QPen(col, 2.4, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        L = 20
        for sx in (-1, 1):
            for sy in (-1, 1):
                x, y = CX + sx * half, CY + sy * half
                p.drawLine(QPointF(x, y), QPointF(x - sx * L, y))
                p.drawLine(QPointF(x, y), QPointF(x, y - sy * L))

    def _paint_text(self, p: QPainter) -> None:
        x = 58
        f = QFont("sans", 42, QFont.Black)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)
        p.setFont(f)
        p.setPen(QColor("#f1f5f9"))
        p.drawText(QPointF(x, H * 0.47), "Camera")
        w = p.fontMetrics().horizontalAdvance("Camera ")
        p.setPen(QColor(theme.ACCENT))
        p.drawText(QPointF(x + w, H * 0.47), "Deck")
        p.setPen(Qt.NoPen)
        g = QLinearGradient(x, 0, x + 230, 0)
        g.setColorAt(0, QColor(theme.ACCENT))
        g.setColorAt(1, QColor(45, 212, 191, 0))
        p.setBrush(QBrush(g))
        p.drawRoundedRect(QRectF(x, H * 0.47 + 16, 230, 3), 1.5, 1.5)
        p.setFont(QFont("sans", 11))
        p.setPen(QColor(theme.MUTED))
        p.drawText(QPointF(x + 2, H * 0.47 + 50), CREDITS)
        p.setFont(QFont("sans", 10, QFont.DemiBold))
        p.setPen(QColor(theme.ACCENT))
        p.drawText(QPointF(x + 2, H * 0.47 + 76), f"Version {self.version}")
        p.setFont(QFont("sans", 8))
        p.setPen(QColor(255, 255, 255, 70))
        p.drawText(QPointF(x + 2, H - 38), "Nikon remote control  ·  live view over Wi-Fi")

    def _paint_progress(self, p: QPainter, k: float) -> None:
        x0, x1, y = 58.0, W - 58.0, H - 24.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 18))
        p.drawRoundedRect(QRectF(x0, y, x1 - x0, 3), 1.5, 1.5)
        g = QLinearGradient(x0, 0, x1, 0)
        g.setColorAt(0, QColor(theme.ACCENT))
        g.setColorAt(1, QColor("#38bdf8"))
        p.setBrush(QBrush(g))
        p.drawRoundedRect(QRectF(x0, y, (x1 - x0) * min(k, 1.0), 3), 1.5, 1.5)
