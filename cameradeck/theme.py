"""Dark theme (same palette as CNC Deck) and procedurally drawn vector icons."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

BG = "#0e1217"
PANEL = "#141a21"
CARD = "#1a222c"
CARD_HI = "#222c38"
BORDER = "#2a3544"
TEXT = "#d9e1ea"
MUTED = "#7f8d9f"
ACCENT = "#2dd4bf"
ACCENT_DIM = "#14766b"
OK = "#34d399"
RUN = "#4aa8ff"
WARN = "#fbbf24"
DANGER = "#f87171"
AXIS = {"X": "#f87171", "Y": "#4ade80", "Z": "#60a5fa"}
MONO = "'JetBrains Mono','Ubuntu Mono','DejaVu Sans Mono','Liberation Mono',monospace"

STATE_COLORS = {
    "Ready": OK, "Live": RUN, "Busy": WARN, "Timelapse": "#a78bfa", "Error": DANGER,
    "Disconnected": MUTED, "Connecting": WARN,
}

STYLESHEET = f"""
* {{ font-size: 13px; }}
QWidget {{ background: {BG}; color: {TEXT}; }}
QMainWindow, QDialog {{ background: {BG}; }}
QToolTip {{ background: {CARD_HI}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
QFrame#card {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 10px; }}
QFrame#card QLabel, QFrame#card QCheckBox, QFrame#card QSlider {{ background: transparent; }}
QLabel#cardTitle {{ color: {MUTED}; font-size: 11px; font-weight: 700; letter-spacing: 1.5px; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#mono {{ font-family: {MONO}; }}
QPushButton, QToolButton {{
    background: {CARD_HI}; border: 1px solid {BORDER}; border-radius: 7px; padding: 6px 12px; color: {TEXT};
}}
QPushButton:hover, QToolButton:hover {{ background: #2c3847; border-color: #3c4b5f; }}
QPushButton:pressed, QToolButton:pressed {{ background: {ACCENT_DIM}; border-color: {ACCENT}; }}
QPushButton:disabled, QToolButton:disabled {{ color: #4d5866; background: #171e26; border-color: #202a36; }}
QPushButton#primary {{ background: {ACCENT}; color: #04211d; border: none; font-weight: 700; }}
QPushButton#primary:hover {{ background: #5eead4; }}
QPushButton#primary:disabled {{ background: #1c3a37; color: #4b7a74; }}
QPushButton#danger {{ background: #5b1f24; border-color: #8f3038; }}
QPushButton#danger:hover {{ background: #7a2a31; }}
QPushButton:checked, QToolButton:checked {{ background: {ACCENT_DIM}; border-color: {ACCENT}; }}
QToolButton#run {{ background: #14532d; border-color: #1f7a45; }}
QToolButton#run:hover {{ background: #1a6b3b; }}
QToolButton#run:disabled {{ background: #17221d; border-color: #1f2d26; }}
QToolButton#stopb {{ background: #5b1f24; border-color: #8f3038; }}
QToolButton#stopb:hover {{ background: #7a2a31; }}
QToolButton#stopb:disabled {{ background: #231a1c; border-color: #31232a; }}
QToolButton#jog {{ padding: 0; border-radius: 9px; background: #232e3b; }}
QToolButton#jog:pressed {{ background: {ACCENT}; }}
QComboBox, QLineEdit, QDoubleSpinBox, QSpinBox {{
    background: #10161d; border: 1px solid {BORDER}; border-radius: 6px; padding: 4px 8px;
    selection-background-color: {ACCENT_DIM};
}}
QComboBox:focus, QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus {{ border-color: {ACCENT}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {CARD}; border: 1px solid {BORDER}; selection-background-color: {ACCENT_DIM}; outline: 0; }}
QSlider::groove:horizontal {{ height: 4px; background: {BORDER}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}
QPlainTextEdit, QTextEdit, QTableWidget {{
    background: #0b0f14; border: 1px solid {BORDER}; border-radius: 8px;
    font-family: {MONO}; font-size: 12px; selection-background-color: {ACCENT_DIM};
}}
QListWidget {{ background: #0b0f14; border: 1px solid {BORDER}; border-radius: 8px; padding: 3px; outline: 0; }}
QListWidget::item {{ padding: 4px 6px; border-radius: 5px; }}
QListWidget::item:selected {{ background: {ACCENT_DIM}; color: {TEXT}; }}
QListWidget::item:hover {{ background: #18212b; }}
QListWidget::indicator {{ width: 15px; height: 15px; border-radius: 4px; border: 1px solid {BORDER}; background: #10161d; }}
QListWidget::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QTabWidget::pane {{ border: 1px solid {BORDER}; border-radius: 8px; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 7px 16px; border: none; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QHeaderView::section {{ background: {CARD}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER}; padding: 5px; }}
QTableWidget {{ gridline-color: #1c2530; alternate-background-color: #0e141a; }}
QProgressBar {{ background: #10161d; border: 1px solid {BORDER}; border-radius: 6px; text-align: center; height: 16px; color: {TEXT}; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 5px; }}
QStatusBar {{ background: {PANEL}; border-top: 1px solid {BORDER}; }}
QStatusBar::item {{ border: none; }}
QToolBar {{ background: {PANEL}; border: none; border-bottom: 1px solid {BORDER}; spacing: 6px; padding: 6px 8px; }}
QToolBar QToolButton {{ padding: 6px 10px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; }}
QScrollBar::handle:vertical {{ background: #2c3847; border-radius: 5px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #3d4d60; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; }}
QScrollBar::handle:horizontal {{ background: #2c3847; border-radius: 5px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid {BORDER}; background: #10161d; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QMenu {{ background: {CARD}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; border-radius: 4px; }}
QMenu::item:selected {{ background: {ACCENT_DIM}; }}
QSplitter::handle {{ background: {BG}; }}
QMessageBox {{ background: {CARD}; }}
QFrame#sidebar {{ background: {PANEL}; border: none; border-right: 1px solid {BORDER}; }}
QFrame#sidebar QToolButton {{ background: transparent; }}
QToolButton#nav {{ background: transparent; border: none; border-left: 3px solid transparent; border-radius: 10px; color: {MUTED}; padding: 8px 2px; font-size: 11px; }}
QToolButton#nav:hover {{ background: #18212b; color: {TEXT}; border-color: transparent; }}
QToolButton#nav:checked {{ background: {CARD}; border-left: 3px solid {ACCENT}; color: {ACCENT}; }}
QToolButton#nav:disabled {{ background: transparent; color: #4d5866; border-left: 3px solid transparent; }}
QFrame#inspector {{ background: {BG}; border: none; border-left: 1px solid {BORDER}; }}
QLabel#pageTitle {{ font-size: 19px; font-weight: 700; background: transparent; }}
QFrame#controlBar {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#controlBar QLabel {{ background: transparent; }}
QFrame#lcd {{ background: #0b0f14; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame#lcd QLabel {{ background: transparent; }}
QLabel#lcdCap {{ color: {MUTED}; font-size: 10px; letter-spacing: 1px; }}
QLabel#lcdVal {{ font-family: {MONO}; font-size: 22px; font-weight: 600; }}
QLabel#errorBar {{ background: #2a1517; border: 1px solid #8f3038; border-radius: 8px; padding: 8px 12px; color: #fecaca; font-family: {MONO}; font-size: 12px; }}
QFrame#emptyCard {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#emptyCard QLabel {{ background: transparent; }}
QLabel#emptyTitle {{ font-size: 18px; font-weight: 600; background: transparent; }}
QListWidget#birdList::item {{ padding: 5px 6px; }}
QSpinBox#vb, QDoubleSpinBox#vb {{ padding-right: 8px; }}
QSpinBox#vb::up-button, QSpinBox#vb::down-button, QDoubleSpinBox#vb::up-button, QDoubleSpinBox#vb::down-button {{ width: 0px; height: 0px; border: none; }}
"""


def _icon(draw, color: str = TEXT, size: int = 64) -> QIcon:
    icon = QIcon()
    for col, mode in ((color, QIcon.Normal), ("#4d5866", QIcon.Disabled)):
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(size / 24, size / 24)
        pen = QPen(QColor(col), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        draw(p, QColor(col))
        p.end()
        icon.addPixmap(pm, mode)
    return icon


def _poly(p, pts, close=False, fill=None):
    path = QPainterPath(QPointF(*pts[0]))
    for pt in pts[1:]:
        path.lineTo(*pt)
    if close:
        path.closeSubpath()
    if fill is not None:
        p.fillPath(path, fill)
    else:
        p.drawPath(path)


def _play(p, c): _poly(p, [(7, 4.5), (19, 12), (7, 19.5)], True, c)
def _stop(p, c): p.fillRect(QRectF(6, 6, 12, 12), c)
def _shutter(p, c):
    p.drawEllipse(QPointF(12, 12), 9, 9)
    for i in range(6):
        a = i * math.pi / 3
        p.drawLine(QPointF(12 + 3 * math.cos(a), 12 + 3 * math.sin(a)), QPointF(12 + 9 * math.cos(a + 1.0), 12 + 9 * math.sin(a + 1.0)))
def _camera(p, c): p.drawRoundedRect(QRectF(3, 7, 18, 12), 2.5, 2.5); p.drawEllipse(QPointF(12, 13), 3.6, 3.6); _poly(p, [(8, 7), (9.5, 4.5), (14.5, 4.5), (16, 7)])
def _eye(p, c):
    path = QPainterPath(QPointF(2, 12)); path.quadTo(12, 2, 22, 12); path.quadTo(12, 22, 2, 12)
    p.drawPath(path); p.drawEllipse(QPointF(12, 12), 3, 3)
def _target(p, c): p.drawEllipse(QPointF(12, 12), 6, 6); _poly(p, [(12, 2), (12, 7)]); _poly(p, [(12, 17), (12, 22)]); _poly(p, [(2, 12), (7, 12)]); _poly(p, [(17, 12), (22, 12)])
def _clock(p, c): p.drawEllipse(QPointF(12, 12), 9, 9); _poly(p, [(12, 6.5), (12, 12), (16, 14)])
def _folder(p, c): _poly(p, [(3, 7), (3, 19), (21, 19), (21, 9), (11, 9), (9, 6), (3, 6)], True)
def _plug(p, c): _poly(p, [(9, 3), (9, 8)]); _poly(p, [(15, 3), (15, 8)]); p.drawRoundedRect(QRectF(6, 8, 12, 6), 2, 2); _poly(p, [(12, 14), (12, 21)])
def _grid(p, c): _poly(p, [(3, 3), (21, 3), (21, 21), (3, 21)], True); _poly(p, [(9, 3), (9, 21)]); _poly(p, [(15, 3), (15, 21)]); _poly(p, [(3, 9), (21, 9)]); _poly(p, [(3, 15), (21, 15)])
def _layers(p, c): _poly(p, [(12, 4), (21, 9), (12, 14), (3, 9)], True); _poly(p, [(3, 13), (12, 18), (21, 13)]); _poly(p, [(3, 17), (12, 22), (21, 17)])
def _fit(p, c): _poly(p, [(4, 9), (4, 4), (9, 4)]); _poly(p, [(15, 4), (20, 4), (20, 9)]); _poly(p, [(20, 15), (20, 20), (15, 20)]); _poly(p, [(9, 20), (4, 20), (4, 15)])
def _save(p, c): _poly(p, [(5, 4), (17, 4), (20, 7), (20, 20), (5, 20)], True); _poly(p, [(8, 4), (8, 9), (16, 9), (16, 4)]); _poly(p, [(8, 20), (8, 14), (16, 14), (16, 20)])
def _reload(p, c): p.drawArc(QRectF(4, 4, 16, 16), 30 * 16, 300 * 16); _poly(p, [(17.5, 1.5), (20, 7), (14.5, 7.5)], True, c)
def _wifi(p, c):
    p.drawArc(QRectF(8, 15, 8, 8), 45 * 16, 90 * 16)
    p.drawArc(QRectF(4, 11, 16, 16), 45 * 16, 90 * 16)
    p.drawArc(QRectF(0, 7, 24, 24), 45 * 16, 90 * 16)
    p.drawPoint(QPointF(12, 19.5))
def _sliders(p, c): _poly(p, [(4, 7), (14, 7)]); _poly(p, [(18, 7), (20, 7)]); _poly(p, [(4, 17), (6, 17)]); _poly(p, [(10, 17), (20, 17)]); _poly(p, [(14, 5), (14, 9)]); _poly(p, [(8, 15), (8, 19)])
def _bird(p, c):
    path = QPainterPath(QPointF(3, 14))
    path.cubicTo(7, 14, 9, 11, 11, 7)
    path.cubicTo(13, 8, 14, 10, 14, 12)
    path.cubicTo(17, 12, 19, 11, 21, 9)
    path.cubicTo(20, 15, 16, 19, 10, 19)
    path.cubicTo(7, 19, 5, 17, 3, 14)
    p.drawPath(path)
def _expand(p, c): _poly(p, [(4, 9), (4, 4), (9, 4)]); _poly(p, [(15, 4), (20, 4), (20, 9)]); _poly(p, [(20, 15), (20, 20), (15, 20)]); _poly(p, [(9, 20), (4, 20), (4, 15)]); _poly(p, [(4, 4), (9, 9)]); _poly(p, [(20, 4), (15, 9)]); _poly(p, [(20, 20), (15, 15)]); _poly(p, [(4, 20), (9, 15)])
def _bars(p, c): _poly(p, [(5, 20), (5, 10)]); _poly(p, [(10, 20), (10, 4)]); _poly(p, [(15, 20), (15, 12)]); _poly(p, [(20, 20), (20, 15)])
def _peak(p, c): _poly(p, [(3, 19), (9, 7), (13, 14), (16, 10), (21, 19)], True)
def _minus(p, c): _poly(p, [(6, 12), (18, 12)])
def _plus(p, c): _poly(p, [(6, 12), (18, 12)]); _poly(p, [(12, 6), (12, 18)])


_FUNCS = {n[1:]: f for n, f in globals().items() if n.startswith("_") and callable(f) and n[1:] in (
    "play stop shutter camera eye target clock folder plug grid layers fit save reload minus plus wifi sliders bird expand bars peak").split()}


def icon(name: str, color: str = TEXT) -> QIcon:
    return _icon(_FUNCS[name], color)
