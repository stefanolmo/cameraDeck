"""Reusable widgets: cards, state badge, stepper rows for camera settings, console."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QToolButton,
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
