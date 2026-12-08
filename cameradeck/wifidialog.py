"""Window listing the Wi-Fi networks seen by the Raspberry Pi bridge (with signal strength) and switching it to another one.

Opened from the Wi-Fi button in the toolbar (bridge source only). It is a separate window, not a panel of the main window.
All network calls run in short-lived threads: the bridge scans the radio for a few seconds and the GUI must not freeze.
"""
from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QVBoxLayout)

from . import theme

SIGNAL_ROLE = Qt.UserRole
VISIBLE_ROLE = Qt.UserRole + 1
REFRESH_MS = 10_000
BARS = 4


def signal_level(signal: int) -> int:
    """0..4 filled bars for a 0-100 signal percentage."""
    if signal <= 0:
        return 0
    return min(BARS, 1 + signal // 25) if signal < 100 else BARS


def signal_color(signal: int) -> str:
    return "#34d399" if signal >= 60 else "#fbbf24" if signal >= 35 else "#f87171"


class SignalDelegate(QStyledItemDelegate):
    """Paints four ascending bars plus the percentage; 'out of range' for saved networks that are not visible."""

    def paint(self, p: QPainter, option, index) -> None:
        super().paint(p, option, index)                     # selection / hover background (the item text is empty)
        sig = index.data(SIGNAL_ROLE) or 0
        visible = bool(index.data(VISIBLE_ROLE))
        r: QRect = option.rect
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        lit = signal_level(sig) if visible else 0
        col = QColor(signal_color(sig))
        for i in range(BARS):
            h = 5 + 4 * i
            x = r.left() + 10 + i * 7
            p.setBrush(col if i < lit else QColor("#2a3140"))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRect(x, r.bottom() - 7 - h, 5, h), 1.5, 1.5)
        p.setPen(QColor(theme.TEXT if visible else theme.MUTED))
        p.drawText(QRect(r.left() + 44, r.top(), r.width() - 44, r.height()), Qt.AlignVCenter | Qt.AlignLeft,
                   f"{sig}%" if visible else "out of range")
        p.restore()


class WifiDialog(QDialog):
    loaded = Signal(object)          # dict from the bridge
    load_failed = Signal(str)
    switched = Signal(str)           # ssid the bridge was told to join

    COLS = ["Signal", "Network", "Security", "Status"]

    def __init__(self, client_factory: Callable[[], object], parent=None):
        """`client_factory` builds a fresh client with wifi_list(rescan) / wifi_connect(ssid, password) (a RemoteCamera);
        each background call gets its own, so nothing is shared with the live view connection."""
        super().__init__(parent)
        self.setWindowTitle("Raspberry Pi Wi-Fi")
        self.resize(560, 420)
        self._factory = client_factory
        self._nets: list[dict] = []
        self._busy = False
        self._switched = False
        self._closing = False

        self.current = QLabel("Reading the Pi's networks…")
        self.current.setStyleSheet("font-size: 14px;")
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setItemDelegateForColumn(0, SignalDelegate(self.table))
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 150)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.note = QLabel("")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        self.refresh_btn = QPushButton("Scan")
        self.refresh_btn.setToolTip("Ask the Pi for a fresh radio scan (takes a few seconds)")
        self.connect_btn = QPushButton("Switch to this network")
        self.connect_btn.setObjectName("primary")
        self.connect_btn.setEnabled(False)
        close = QPushButton("Close")
        row = QHBoxLayout()
        row.addWidget(self.refresh_btn)
        row.addStretch(1)
        row.addWidget(self.connect_btn)
        row.addWidget(close)
        lay = QVBoxLayout(self)
        lay.addWidget(self.current)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.note)
        lay.addLayout(row)

        self.loaded.connect(self._on_loaded)
        self.load_failed.connect(self._on_failed)
        self.switched.connect(self._on_switched)
        self.refresh_btn.clicked.connect(lambda: self.refresh(rescan=True))
        self.connect_btn.clicked.connect(self.switch_selected)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemDoubleClicked.connect(lambda _: self.switch_selected())
        close.clicked.connect(self.close)
        self._timer = QTimer(self, interval=REFRESH_MS)
        self._timer.timeout.connect(lambda: self.refresh(rescan=False))

    # ---------------------------------------------------------------------------------------------- loading
    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._closing = False
        if self._switched:                                  # reopened after a switch: the old list is meaningless, read again
            self._switched, self._busy = False, False
        self.refresh(rescan=False)
        self._timer.start()

    def closeEvent(self, e) -> None:
        self._closing = True
        self._timer.stop()
        super().closeEvent(e)

    def refresh(self, rescan: bool = False) -> None:
        if self._busy or self._closing:
            return
        self._busy = True
        self.refresh_btn.setEnabled(False)
        if rescan:
            self.note.setText("Scanning…")

        def work():
            try:
                data = self._factory().wifi_list(rescan)
            except Exception as ex:                         # network errors, bridge without NetworkManager...
                self.load_failed.emit(str(ex))
                return
            self.loaded.emit(data)

        threading.Thread(target=work, daemon=True).start()

    def _on_loaded(self, data: dict) -> None:
        self._busy = False
        self.refresh_btn.setEnabled(True)
        self._nets = list(data.get("networks", []))
        cur = data.get("current") or ""
        self.current.setText(f"The Pi is on <b>{cur}</b>" if cur else "The Pi is not on a Wi-Fi network")
        self.note.setText("Saved networks are used automatically when they are in range. Switching drops this connection: "
                          "put the PC on the same network, then press Connect again.")
        keep = self.selected_ssid()
        self.table.setRowCount(0)
        order = sorted(self._nets, key=lambda n: (not n.get("active"), not n.get("visible", True), -int(n.get("signal", 0))))
        for n in order:
            r = self.table.rowCount()
            self.table.insertRow(r)
            sig_item = QTableWidgetItem("")
            sig_item.setData(SIGNAL_ROLE, int(n.get("signal", 0)))
            sig_item.setData(VISIBLE_ROLE, bool(n.get("visible", True)))
            sec = n.get("security") or ""
            status = "Connected" if n.get("active") else "Saved" if n.get("known") else ""
            name_item = QTableWidgetItem(n["ssid"])
            name_item.setData(Qt.UserRole, n["ssid"])
            if n.get("active"):
                name_item.setForeground(QColor(theme.ACCENT))
            for c, item in enumerate((sig_item, name_item, QTableWidgetItem("open" if not sec and n.get("visible", True) else sec),
                                      QTableWidgetItem(status))):
                self.table.setItem(r, c, item)
            if n["ssid"] == keep:
                self.table.selectRow(r)
        self._update_buttons()

    def _on_failed(self, msg: str) -> None:
        self._busy = False
        self.refresh_btn.setEnabled(True)
        self.current.setText("Cannot read the Pi's networks")
        self.note.setText(msg)

    # ---------------------------------------------------------------------------------------------- switching
    def selected_ssid(self) -> str:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        return self.table.item(rows[0].row(), 1).data(Qt.UserRole) if rows else ""

    def _net(self, ssid: str) -> dict | None:
        return next((n for n in self._nets if n["ssid"] == ssid), None)

    def _update_buttons(self) -> None:
        n = self._net(self.selected_ssid())
        self.connect_btn.setEnabled(bool(n) and not n.get("active") and not self._busy)

    def switch_selected(self) -> None:
        ssid = self.selected_ssid()
        n = self._net(ssid)
        if not n or n.get("active"):
            return
        password = ""
        secured = (n.get("security") or "") not in ("", "--")
        if not n.get("known") and not n.get("visible", True):
            return
        if secured and not n.get("known"):
            password, ok = QInputDialog.getText(self, "Wi-Fi password", f"Password for “{ssid}”:", QLineEdit.Password)
            if not ok:
                return
        if QMessageBox.question(self, "Switch Wi-Fi",
                                f"The Pi will leave “{self.current.text().replace('<b>', '').replace('</b>', '')}” and join “{ssid}”.\n\n"
                                "The connection to the camera drops. Put the PC on the same network and connect again.\n"
                                "If the Pi cannot join (wrong password, out of range) it returns to the previous network.\n\nContinue?"
                                ) != QMessageBox.Yes:
            return
        self._busy = True
        self.connect_btn.setEnabled(False)
        self.note.setText(f"Asking the Pi to join “{ssid}”…")

        def work():
            try:
                self._factory().wifi_connect(ssid, password)
            except Exception as ex:
                self.load_failed.emit(str(ex))
                return
            self.switched.emit(ssid)

        threading.Thread(target=work, daemon=True).start()

    def _on_switched(self, ssid: str) -> None:
        self.current.setText(f"Switching to <b>{ssid}</b>…")
        self.note.setText("The Pi is changing network. Connect the PC to the same network, wait about 20 seconds, then press "
                          "Connect in the main window. If it does not come back within a couple of minutes it fell back to its "
                          "previous network (or opened its CameraDeck-Setup hotspot).")
        self._timer.stop()
        self.table.setRowCount(0)
        self._switched = self._busy = True                  # the list is stale until the user reopens the window
        self.refresh_btn.setEnabled(False)
