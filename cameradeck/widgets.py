"""Reusable widgets: cards, state badge, stepper rows for camera settings, console."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QToolButton,
                               QVBoxLayout, QWidget)

from . import theme
from .backend import Setting, pretty_value, step_choice
from .theme import icon


class Card(QFrame):
    def __init__(self, title: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(14, 12, 14, 14)
        self._lay.setSpacing(10)
        if title:
            t = QLabel(title.upper())
            t.setObjectName("cardTitle")
            self._lay.addWidget(t)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        self._lay.addLayout(self.body)


class StateBadge(QLabel):
    LABELS = {"Disconnected": "Not connected", "Connecting": "Connecting…", "Ready": "Ready", "Live": "Live view",
              "Busy": "Shooting…", "Timelapse": "Timelapse", "Error": "Error"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumWidth(120)
        self.state = ""
        self.set_state("Disconnected")

    def set_state(self, state: str, text: str | None = None) -> None:
        self.state = state
        col = theme.STATE_COLORS.get(state, theme.MUTED)
        self.setText(text or self.LABELS.get(state, state))
        c = QColor(col)
        self.setStyleSheet(
            f"background: rgba({c.red()},{c.green()},{c.blue()},38); color: {col}; border: 1px solid {col};"
            f"border-radius: 13px; padding: 5px 14px; font-weight: 700; letter-spacing: 0.5px;")


class SettingRow(QWidget):
    """label  [−] [ combo ] [+]  — the −/+ buttons (and the mouse wheel) step through the camera's own list of values."""
    changed = Signal(str, str)           # key, new value

    def __init__(self, key: str, label: str, parent=None):
        super().__init__(parent)
        self.key = key
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.label = QLabel(label)
        self.label.setObjectName("muted")
        self.label.setFixedWidth(88)
        self.minus = QToolButton()
        self.minus.setIcon(icon("minus"))
        self.plus = QToolButton()
        self.plus.setIcon(icon("plus"))
        for b in (self.minus, self.plus):
            b.setFixedSize(30, 30)
            b.setStyleSheet("padding: 0;")
        self.combo = QComboBox()
        self.combo.setMinimumWidth(110)
        self.combo.setFocusPolicy(Qt.StrongFocus)
        self.combo.wheelEvent = lambda ev: self._step(-1 if ev.angleDelta().y() > 0 else 1)   # wheel up = next value
        lay.addWidget(self.label)
        lay.addStretch(1)
        lay.addWidget(self.minus)
        lay.addWidget(self.combo)
        lay.addWidget(self.plus)
        self.minus.clicked.connect(lambda: self._step(-1))
        self.plus.clicked.connect(lambda: self._step(1))
        self.combo.activated.connect(lambda i: self.changed.emit(self.key, self.combo.itemData(i)))
        self._value = ""

    def _raw(self) -> list[str]:
        return [self.combo.itemData(i) for i in range(self.combo.count())]

    def _step(self, d: int) -> None:
        raw = self._raw()
        v = step_choice(raw, self.combo.currentData(), d)
        if v is not None and v != self.combo.currentData():
            self.combo.setCurrentIndex(raw.index(v))
            self.changed.emit(self.key, v)

    def update_from(self, s: Setting | None) -> None:
        """Mirror the camera's state without emitting `changed` (it would echo back to the camera).
        The combo shows readable text but keeps the camera's own string as item data."""
        self.setEnabled(s is not None)
        if s is None:
            return
        self._value = s.value
        choices = s.choices or [s.value]
        self.combo.blockSignals(True)
        if self._raw() != choices:
            self.combo.clear()
            for c in choices:
                self.combo.addItem(pretty_value(self.key, c), c)
        if s.value in choices:
            self.combo.setCurrentIndex(choices.index(s.value))
        else:                                                   # current value is not in the list: show it anyway
            self.combo.addItem(pretty_value(self.key, s.value), s.value)
            self.combo.setCurrentIndex(self.combo.count() - 1)
        self.combo.blockSignals(False)
        ro = s.readonly
        self.combo.setEnabled(not ro)
        self.minus.setEnabled(not ro)
        self.plus.setEnabled(not ro)


class Console(QWidget):
    COLORS = {"tx": theme.ACCENT, "rx": "#aab6c4", "info": theme.RUN, "error": theme.DANGER, "msg": theme.WARN}

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(3000)
        clear = QPushButton("Clear")
        clear.clicked.connect(self.log.clear)
        lay.addWidget(self.log, 1)
        lay.addWidget(clear, 0, Qt.AlignRight)

    def append(self, text: str, kind: str = "rx") -> None:
        col = self.COLORS.get(kind, "#aab6c4")
        prefix = {"tx": "› ", "error": "✖ ", "info": "ℹ ", "msg": "✱ "}.get(kind, "  ")
        esc = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self.log.appendHtml(f'<span style="color:{col}; white-space:pre;">{prefix}{esc}</span>')
        sb = self.log.verticalScrollBar()
        sb.setValue(sb.maximum())


class SwitchCheckBox(QCheckBox):
    """A QCheckBox drawn as an on/off switch (the master toggles: Qt has no switch widget, so it is painted)."""

    def sizeHint(self) -> QSize:
        return QSize(48, 26)

    def minimumSizeHint(self) -> QSize:
        return QSize(48, 26)

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, en = self.isChecked(), self.isEnabled()
        track = QColor(theme.ACCENT if on else theme.BORDER)
        if not en:
            track = QColor("#202a36")
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(1, 1, 46, 24), 12, 12)
        p.setBrush(QColor("#04211d" if on else theme.TEXT) if en else QColor("#4d5866"))
        x = 25 if on else 5
        p.drawEllipse(QRectF(x, 5, 18, 18).adjusted(0, -2, 0, -2))


class LcdPanel(QFrame):
    """Shutter / aperture / ISO / exposure compensation as big read-outs, like the top LCD of a camera."""
    FIELDS = (("shutter", "SHUTTER"), ("aperture", "APERTURE"), ("iso", "ISO"), ("expcomp", "EV"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("lcd")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 6, 18, 6)
        lay.setSpacing(22)
        self.vals: dict[str, QLabel] = {}
        for key, cap in self.FIELDS:
            col = QVBoxLayout()
            col.setSpacing(0)
            c = QLabel(cap)
            c.setObjectName("lcdCap")
            v = QLabel("—")
            v.setObjectName("lcdVal")
            v.setMinimumWidth(78)
            col.addWidget(c)
            col.addWidget(v)
            lay.addLayout(col)
            self.vals[key] = v

    def update_from(self, settings: dict | None) -> None:
        for key, lab in self.vals.items():
            s = (settings or {}).get(key)
            lab.setText(pretty_value(key, s.value) if s else "—")
            lab.setStyleSheet(f"color: {theme.WARN};" if key == "expcomp" and s and pretty_value(key, s.value) not in ("0", "") else "")


class EmptyState(QWidget):
    """Shown in place of the live view while no camera is connected: what to do, or what went wrong."""
    retry = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignCenter)
        outer.setSpacing(16)
        self.icon_lbl = QLabel()
        self.icon_lbl.setAlignment(Qt.AlignCenter)
        self.icon_lbl.setPixmap(icon("camera", "#4d5866").pixmap(64, 64))
        self.title = QLabel("Camera not connected")
        self.title.setObjectName("emptyTitle")
        self.title.setAlignment(Qt.AlignCenter)
        self.card = QFrame()
        self.card.setObjectName("emptyCard")
        self.card.setFixedWidth(520)
        self.steps = QVBoxLayout(self.card)
        self.steps.setContentsMargins(18, 14, 18, 14)
        self.steps.setSpacing(11)
        self.retry_btn = QPushButton("Connect")
        self.retry_btn.setMinimumHeight(36)
        self.retry_btn.setFixedWidth(160)
        self.retry_btn.clicked.connect(self.retry)
        for wdg in (self.icon_lbl, self.title):
            outer.addWidget(wdg, 0, Qt.AlignCenter)
        outer.addWidget(self.card, 0, Qt.AlignCenter)
        outer.addWidget(self.retry_btn, 0, Qt.AlignCenter)
        self.set_state("sim", "", False)

    @staticmethod
    def plan(source: str, reason: str) -> list[tuple[str, str, str]]:
        """(badge, kind, text) for each step: kind is 'ok', 'bad' or 'todo'."""
        r = reason.lower()
        if "has no camera" in r or "no camera found" in r:
            return [("✓", "ok", "The bridge answers on the Pi"),
                    ("2", "bad", "The Pi sees no camera: plug the USB cable in and switch the camera on"),
                    ("3", "todo", "Press Retry. In the camera's USB menu choose PTP, not mass storage")]
        if "unreachable" in r or "refused the token" in r or "token" in r:
            first = "The bridge refused the token: paste it again from /etc/cameradeck/token" if "token" in r else \
                    "The bridge does not answer: check the address and that the PC is on the Pi's network"
            return [("✕", "bad", first), ("2", "todo", "Check that the cameradeck-bridge service runs on the Pi"), ("3", "todo", "Press Retry")]
        if source == "bridge":
            return [("1", "todo", "Enter the Pi's address and the token in the toolbar"), ("2", "todo", "Press Connect"),
                    ("3", "todo", "Start the live view")]
        if source == "usb":
            return [("1", "todo", "Connect the camera with the USB cable and switch it on"),
                    ("2", "todo", "In the camera's USB menu choose PTP, not mass storage"), ("3", "todo", "Press Connect")]
        if source == "wifi":
            return [("1", "todo", "Switch the camera's Wi-Fi on and join its network"), ("2", "todo", "Enter its address (usually 192.168.1.1)"),
                    ("3", "todo", "Press Connect")]
        return [("1", "todo", "Press Connect to start the built-in simulator"), ("2", "todo", "Everything works without a camera"),
                ("3", "todo", "Choose a real source when you are ready")]

    def set_state(self, source: str, reason: str, connecting: bool) -> None:
        self.title.setText("Connecting…" if connecting else ("Connection failed" if reason else "Camera not connected"))
        def drop(w) -> None:                           # detached at once: deleteLater alone leaves the old text painted under the new
            w.hide()
            w.setParent(None)
            w.deleteLater()
        while self.steps.count():
            it = self.steps.takeAt(0)
            if it.layout():
                while it.layout().count():
                    w = it.layout().takeAt(0).widget()
                    if w:
                        drop(w)
            elif it.widget():
                drop(it.widget())
        colors = {"ok": (theme.OK, "#06281c"), "bad": (theme.DANGER, "#2b0b0b"), "todo": (theme.BORDER, theme.TEXT)}
        for badge, kind, text in self.plan(source, reason):
            row = QHBoxLayout()
            b = QLabel(badge)
            b.setAlignment(Qt.AlignCenter)
            b.setFixedSize(24, 24)
            bg, fg = colors[kind]
            b.setStyleSheet(f"background: {bg}; color: {fg}; border-radius: 12px; font-weight: 700;")
            t = QLabel(text)
            t.setWordWrap(True)
            if kind == "todo":
                t.setStyleSheet(f"color: {theme.MUTED}; background: transparent;")
            row.addWidget(b, 0, Qt.AlignTop)
            row.addWidget(t, 1)
            self.steps.addLayout(row)
        self.retry_btn.setText("Retry" if reason else "Connect")
        self.retry_btn.setEnabled(not connecting)
