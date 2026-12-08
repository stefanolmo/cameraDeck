"""Viewfinder mode: the live view full screen with the controls laid over it, like the screen of a camera.

Everything is a child widget of the LiveView, drawn with plain translucent colours (Qt has no background blur): chips with the
state, round tool buttons on the left, autofocus and a big shutter on the right, the exposure along the bottom (click a value to
choose another), and the bird watch status. The main window hides its own chrome while the mode is on (`MainWindow.set_viewfinder`).
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QToolButton

from . import theme
from .backend import pretty_value
from .theme import icon

GLASS = "background: rgba(10,14,19,184); border: 1px solid rgba(255,255,255,40);"
CHIP = f"QLabel {{ {GLASS} border-radius: 20px; padding: 0 16px; color: {theme.TEXT}; }}"
HINT = "QLabel { background: transparent; color: #d9e1ea; font-size: 12px; }"
MARGIN = 20


class RoundButton(QToolButton):
    def __init__(self, parent, icon_name: str, tip: str, size: int = 46, checkable: bool = False):
        super().__init__(parent)
        self.setIcon(icon(icon_name))
        self.setIconSize(QSize(size // 2 - 2, size // 2 - 2))
        self.setFixedSize(size, size)
        self.setToolTip(tip)
        self.setCheckable(checkable)
        self.setCursor(Qt.PointingHandCursor)
        r = size // 2
        self.setStyleSheet(f"QToolButton {{ {GLASS} border-radius: {r}px; padding: 0; }}"
                           f"QToolButton:hover {{ background: rgba(44,56,71,210); }}"
                           f"QToolButton:checked {{ background: rgba(20,118,107,150); border: 1px solid {theme.ACCENT}; }}"
                           f"QToolButton:disabled {{ background: rgba(10,14,19,120); }}")


class ShutterButton(QAbstractButton):
    """The big ring-and-disc shutter button (painted: Qt has no such widget)."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(100, 100)
        self.setToolTip("Take a picture (Space)")
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on = self.isEnabled()
        ring = QColor("#ffffff" if on else "#5b6572")
        p.setBrush(QColor(10, 14, 19, 140))
        p.setPen(QPen(ring, 3))
        p.drawEllipse(QRectF(2, 2, 96, 96))
        inner = 34 if self.isDown() else 38
        p.setPen(Qt.NoPen)
        p.setBrush(ring)
        p.drawEllipse(QRectF(50 - inner, 50 - inner, inner * 2, inner * 2))


class ExposureButton(QToolButton):
    """One value of the exposure strip (caption above, value below); a click offers the other choices."""

    def __init__(self, parent, key: str, caption: str):
        super().__init__(parent)
        self.key, self.caption, self.value = key, caption, "—"
        self.setFixedSize(138, 62)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet("QToolButton { background: transparent; border: none; }"
                           "QToolButton:hover { background: rgba(255,255,255,18); border-radius: 10px; }")

    def paintEvent(self, _ev) -> None:
        super().paintEvent(_ev)
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        cap = QFont(self.font())
        cap.setPixelSize(10)
        cap.setLetterSpacing(QFont.AbsoluteSpacing, 1)
        p.setFont(cap)
        p.setPen(QColor(theme.MUTED))
        p.drawText(QRectF(0, 7, self.width(), 14), Qt.AlignHCenter, self.caption + (" ▾" if self.isEnabled() else ""))
        val = QFont(theme.MONO.split(",")[0].strip("'"))
        val.setPixelSize(26)
        val.setBold(True)
        p.setFont(val)
        warn = self.key == "expcomp" and self.value not in ("0", "—")
        p.setPen(QColor(theme.WARN if warn else theme.TEXT))
        p.drawText(QRectF(0, 22, self.width(), 36), Qt.AlignHCenter | Qt.AlignVCenter, self.value)


class Viewfinder(QObject):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.view = main.view
        self.active = False
        v = self.view

        def chip(text: str = "") -> QLabel:
            lab = QLabel(text, v)
            lab.setStyleSheet(CHIP)
            lab.setFixedHeight(40)
            return lab
        self.status = chip()
        self.wifi_chip = chip()
        self.batt_chip = chip()
        self.exit_btn = QPushButton("Exit  ·  V", v)
        self.exit_btn.setFixedHeight(40)
        self.exit_btn.setCursor(Qt.PointingHandCursor)
        self.exit_btn.setStyleSheet(f"QPushButton {{ {GLASS} border-radius: 20px; padding: 0 18px; font-weight: 600; }}"
                                    "QPushButton:hover { background: rgba(44,56,71,210); }")
        self.tools = {
            "grid": RoundButton(v, "grid", "Composition grid (G)", checkable=True),
            "hist": RoundButton(v, "bars", "Histogram", checkable=True),
            "peak": RoundButton(v, "peak", "Focus peaking", checkable=True),
            "zoom": RoundButton(v, "fit", "Reset zoom"),
            "birds": RoundButton(v, "bird", "Watch for birds", checkable=True),
        }
        self.af_btn = RoundButton(v, "target", "Autofocus (F)", size=58)
        self.shutter = ShutterButton(v)
        self.quality_chip = QLabel("", v)
        self.quality_chip.setStyleSheet("QLabel { background: rgba(10,14,19,184); border-radius: 6px; padding: 3px 9px; color: #d9e1ea; font-size: 11px; }")
        self.strip = QFrame(v)
        self.strip.setStyleSheet(f"QFrame {{ {GLASS} border-radius: 14px; }}")
        self.strip.setFixedHeight(76)
        lay = QHBoxLayout(self.strip)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(0)
        self.exposure: dict[str, ExposureButton] = {}
        for key, cap in (("shutter", "SHUTTER"), ("aperture", "APERTURE"), ("iso", "ISO"), ("expcomp", "EV")):
            b = ExposureButton(self.strip, key, cap)
            b.clicked.connect(lambda _=False, k=key, btn=b: self.pick(k, btn))
            self.exposure[key] = b
            lay.addWidget(b, 1)
        self.bird_chip = QLabel("", v)
        self.bird_chip.setStyleSheet(f"QLabel {{ {GLASS} border-radius: 14px; padding: 0 14px; color: {theme.TEXT}; }}")
        self.hint = QLabel("Space: shoot  ·  click the image: focus  ·  wheel: zoom", v)
        self.hint.setStyleSheet(HINT)
        self.widgets = [self.status, self.wifi_chip, self.batt_chip, self.exit_btn, *self.tools.values(), self.af_btn,
                        self.shutter, self.quality_chip, self.strip, self.bird_chip, self.hint]
        for w in self.widgets:
            w.hide()

        self.exit_btn.clicked.connect(lambda: main.set_viewfinder(False))
        self.af_btn.clicked.connect(main.autofocus)
        self.shutter.clicked.connect(main.shoot)
        self.tools["grid"].clicked.connect(lambda: main.grid_combo.setCurrentIndex((main.grid_combo.currentIndex() + 1) % main.grid_combo.count()))
        self.tools["hist"].clicked.connect(lambda: main.hist_chk.toggle())
        self.tools["peak"].clicked.connect(lambda: main.peak_chk.toggle())
        self.tools["zoom"].clicked.connect(self.view.reset_zoom)
        self.tools["birds"].clicked.connect(lambda: main.bird_chk.toggle())
        for chk in (main.hist_chk, main.peak_chk, main.bird_chk):
            chk.toggled.connect(self.sync)
        main.grid_combo.currentIndexChanged.connect(self.sync)
        v.installEventFilter(self)
        self._timer = QTimer(self, interval=500)
        self._timer.timeout.connect(self.refresh)

    # ---------------------------------------------------------------------------------------------- show / hide / place
    def set_active(self, on: bool) -> None:
        self.active = on
        for w in self.widgets:
            w.setVisible(on)
        if on:
            self.sync()
            self.refresh()
            self.reposition()
            for w in self.widgets:
                w.raise_()
            self._timer.start()
        else:
            self._timer.stop()

    def eventFilter(self, obj, ev) -> bool:
        if obj is self.view and ev.type() == QEvent.Resize and self.active:
            self.reposition()
        return False

    def reposition(self) -> None:
        w, h = self.view.width(), self.view.height()
        self.status.adjustSize()
        self.status.setFixedHeight(40)
        self.status.move(MARGIN, 18)
        x = w - MARGIN
        for chip in (self.exit_btn, self.batt_chip, self.wifi_chip):
            if chip.isHidden() and chip is not self.exit_btn:
                continue
            chip.adjustSize()
            chip.setFixedHeight(40)
            x -= chip.width()
            chip.move(x, 18)
            x -= 8
        tools = list(self.tools.values())
        total = len(tools) * 46 + (len(tools) - 1) * 8
        y = (h - total) // 2
        for b in tools:
            b.move(MARGIN, y)
            y += 54
        col = 58 + 16 + 100 + 10 + self.quality_chip.sizeHint().height()
        cx = w - 28 - 50
        y = (h - col) // 2
        self.af_btn.move(cx - 29, y)
        self.shutter.move(cx - 50, y + 58 + 16)
        self.quality_chip.adjustSize()
        self.quality_chip.move(cx - self.quality_chip.width() // 2, y + 58 + 16 + 100 + 10)
        sw = min(640, max(360, w - 760))
        self.strip.setFixedWidth(sw)
        self.strip.move((w - sw) // 2, h - 24 - 76)
        side = (w - sw) // 2 - MARGIN - 12                       # room left of the exposure strip
        if side >= 250:
            self.bird_chip.setFixedSize(min(330, side), 76)
            self.bird_chip.move(MARGIN, h - 24 - 76)
        else:                                                    # narrow window: stack it just above the strip
            self.bird_chip.setFixedSize(sw, 44)
            self.bird_chip.move((w - sw) // 2, h - 24 - 76 - 52)
        self.hint.adjustSize()
        room = self.active and sw + 2 * 330 < w                  # only where it does not run into the exposure strip
        self.hint.setVisible(room)
        if room:
            self.hint.move(w - MARGIN - self.hint.width(), h - 24 - self.hint.height() - 2)

    # ---------------------------------------------------------------------------------------------- state
    def sync(self, *_a) -> None:
        m = self.main
        for key, on in (("grid", m.grid_combo.currentIndex() != 0), ("hist", m.hist_chk.isChecked()),
                        ("peak", m.peak_chk.isChecked()), ("birds", m.bird_chk.isChecked())):
            self.tools[key].setChecked(on)
        self.shutter.setEnabled(m.shoot_btn.isEnabled())
        self.af_btn.setEnabled(m.af_btn.isEnabled())

    def refresh(self) -> None:
        m = self.main
        model = m.info.model if m.info else ""
        self.status.setText(f"●  Live view   {self.view.fps:.1f} fps" + (f"   ·   {model}" if model else ""))
        net = m.info.network if m.info and m.info.network else ""
        self.wifi_chip.setText(f"Wi-Fi: {net}" if net else "")
        self.wifi_chip.setVisible(self.active and bool(net))
        b = m.settings.get("battery")
        self.batt_chip.setText(b.value if b else "")
        self.batt_chip.setVisible(self.active and bool(b))
        self.update_birds()
        self.reposition()

    def update_settings(self, s: dict) -> None:
        for key, btn in self.exposure.items():
            st = s.get(key)
            btn.value = pretty_value(key, st.value) if st else "—"
            btn.setEnabled(bool(st) and not st.readonly and bool(st.choices))
            btn.update()
        q = s.get("quality")
        self.quality_chip.setText(q.value if q else "")
        self.quality_chip.setVisible(self.active and bool(q))
        if self.active:
            self.reposition()

    def update_birds(self) -> None:
        on = self.main.bird_chk.isChecked()
        self.bird_chip.setVisible(self.active and on)
        if on:
            self.bird_chip.setText(f"Birds: {self.main.bird_status.text()}")

    def pick(self, key: str, button: QToolButton) -> None:
        """Offer the other values of one exposure setting in a menu above the button."""
        st = self.main.settings.get(key)
        if not st or st.readonly or not st.choices:
            return
        menu = QMenu(self.view)
        for c in st.choices:
            act = menu.addAction(pretty_value(key, c))
            act.setCheckable(True)
            act.setChecked(c == st.value)
            act.triggered.connect(lambda _=False, v=c: self.main.cam.set_setting(key, v))
            if c == st.value:
                menu.setActiveAction(act)
        menu.popup(button.mapToGlobal(QPoint(0, -min(menu.sizeHint().height(), 420))))
