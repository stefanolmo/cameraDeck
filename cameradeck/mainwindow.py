"""Main window: connection toolbar, live view, camera controls, timelapse, bracketing, shot strip, console."""
from __future__ import annotations

import datetime
import os

from PySide6.QtCore import QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QImage, QKeySequence, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QSpinBox, QSplitter, QTabWidget, QToolBar, QToolButton,
                               QVBoxLayout, QWidget)

from . import __version__
from . import sound
from .backend import CameraInfo, Setting, parse_shutter
from .birds import YoloxDetector, default_model_path, focus_point
from .birdwatch import BirdConfig, BirdWatcher, ModelDownloader, save_detection
from .sleepguard import SleepGuard
from .controller import CameraController
from .liveview import GRIDS, LiveView
from .theme import icon
from .timelapse import Intervalometer
from .widgets import Card, Console, SettingRow, StateBadge

APP_NAME = "Camera Deck"
SOURCES = [("Simulator", "sim"), ("USB cable", "usb"), ("Raspberry Pi bridge", "bridge"), ("Wi-Fi (PTP/IP)", "wifi")]
DEFAULT_ADDRESS = "192.168.1.1"       # the camera's own access point
DEFAULT_BRIDGE = "raspberrypi.local:8080"
BIRD_FOCUS = [("Do not focus", "off"), ("Camera decides (its bird / eye detection)", "camera"),
              ("Centre of the bird", "center"), ("Upper part of the box (rough guess)", "head")]
ROWS = [("shutter", "Shutter"), ("aperture", "Aperture"), ("iso", "ISO"), ("expcomp", "Exp. comp."),
        ("wb", "White balance"), ("quality", "Quality"), ("focusmode", "Focus mode"), ("program", "Mode")]


def default_save_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Pictures", "CameraDeck")


def default_bird_dir() -> str:
    return os.path.join(default_save_dir(), "Birds")


def _tool_button(ic: QIcon, tip: str) -> QToolButton:
    b = QToolButton()
    b.setIcon(ic)
    b.setToolTip(tip)
    b.setFixedSize(34, 34)
    return b


class MainWindow(QMainWindow):
    def __init__(self, qsettings: QSettings | None = None):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(1360, 860)
        self.qs = qsettings or QSettings("cameradeck", "cameradeck")
        self.cam = CameraController(self)
        self.tl = Intervalometer(self)
        self.settings: dict[str, Setting] = {}
        self.info: CameraInfo | None = None
        self.shots: list[str] = []
        self.shooting = False
        self.connecting = False
        self._closing = False
        self._timer_left = 0
        self._self_timer = QTimer(self, interval=1000)
        self._self_timer.timeout.connect(self._self_timer_tick)
        self._sim_factory = None                      # tests can inject a custom simulator here
        self._bird_factory = None                     # tests can inject a fake bird detector here
        self.bird_count = 0
        self.sleep_guard = SleepGuard()               # keeps the computer awake while the bird watch is on
        self.birds = BirdWatcher(lambda: self._bird_factory() if self._bird_factory else self._make_detector(), self)
        self._src: str | None = None                  # source currently shown in the toolbar
        self._addr = {"wifi": DEFAULT_ADDRESS, "bridge": DEFAULT_BRIDGE}   # last address typed for each source

        self._build_toolbar()
        self._build_central()
        self._build_shortcuts()
        self._connect_signals()
        self._load_prefs()
        self._refresh_ui()
        self.statusBar().showMessage("Choose a source and press Connect — or use the Simulator to try everything without a camera.")

    # ================================================================================================ UI construction
    def _build_toolbar(self) -> None:
        tb = QToolBar()
        tb.setMovable(False)
        tb.setIconSize(QSize(20, 20))
        self.addToolBar(tb)
        title = QLabel(f" <b>{APP_NAME}</b>")
        title.setStyleSheet("font-size: 15px; background: transparent;")
        tb.addWidget(title)
        tb.addSeparator()
        self.source_combo = QComboBox()
        for label, data in SOURCES:
            self.source_combo.addItem(label, data)
        self.address = QLineEdit(DEFAULT_ADDRESS)
        self.address.setFixedWidth(150)
        self.address.setPlaceholderText("camera IP address")
        self.address.setToolTip("Camera IP address (in the camera's own Wi-Fi network it is normally 192.168.1.1)")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.Password)
        self.token.setFixedWidth(120)
        self.token.setPlaceholderText("token")
        self.token.setToolTip("Shared secret printed by the bridge (cameradeck-server --token / /etc/cameradeck/token)")
        self.connect_btn = QPushButton(" Connect")
        self.connect_btn.setObjectName("primary")
        self.connect_btn.setIcon(icon("plug", "#04211d"))
        self.connect_btn.setMinimumWidth(120)
        tb.addWidget(self.source_combo)
        tb.addWidget(self.address)
        self._token_action = tb.addWidget(self.token)
        tb.addWidget(self.connect_btn)
        self.wifi_btn = QToolButton()
        self.wifi_btn.setIcon(icon("wifi"))
        self.wifi_btn.setToolTip("Wi-Fi networks seen by the Raspberry Pi, with signal strength; switch the Pi to another one")
        self._wifi_action = tb.addWidget(self.wifi_btn)
        self._wifi_dialog = None
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        self.model_label = QLabel("")
        self.model_label.setObjectName("muted")
        self.battery_label = QLabel("")
        self.badge = StateBadge()
        for w in (self.model_label, self.battery_label, self.badge):
            tb.addWidget(w)
            tb.addWidget(QLabel(" "))

    def _build_central(self) -> None:
        # ---- left: live view above shots / console
        self.view = LiveView()
        self.shot_list = QListWidget()
        self.shot_list.setViewMode(QListWidget.IconMode)
        self.shot_list.setIconSize(QSize(150, 100))
        self.shot_list.setResizeMode(QListWidget.Adjust)
        self.shot_list.setMovement(QListWidget.Static)
        self.shot_list.setWrapping(False)
        self.shot_list.setFlow(QListWidget.LeftToRight)
        self.shot_list.setHorizontalScrollMode(QListWidget.ScrollPerPixel)
        self.shot_list.itemDoubleClicked.connect(lambda it: QDesktopServices.openUrl(QUrl.fromLocalFile(it.data(Qt.UserRole))))
        self.console = Console()
        self.tabs = QTabWidget()
        self.tabs.addTab(self.shot_list, "Shots")
        self.tabs.addTab(self.console, "Console")
        left = QSplitter(Qt.Vertical)
        left.addWidget(self.view)
        left.addWidget(self.tabs)
        left.setStretchFactor(0, 5)
        left.setStretchFactor(1, 1)
        left.setSizes([640, 170])

        # ---- right: control cards
        col = QWidget()
        cl = QVBoxLayout(col)
        cl.setContentsMargins(8, 8, 8, 8)
        cl.setSpacing(12)
        cl.addWidget(self._card_capture())
        cl.addWidget(self._card_exposure())
        cl.addWidget(self._card_liveview())
        cl.addWidget(self._card_timelapse())
        cl.addWidget(self._card_bracket())
        cl.addWidget(self._card_birds())
        cl.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(col)
        scroll.setMinimumWidth(400)
        scroll.setMaximumWidth(440)

        split = QSplitter(Qt.Horizontal)
        split.addWidget(left)
        split.addWidget(scroll)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        self.setCentralWidget(split)

    def _card_capture(self) -> Card:
        c = Card("Capture")
        self.shoot_btn = QPushButton(" SHOOT")
        self.shoot_btn.setObjectName("primary")
        self.shoot_btn.setIcon(icon("shutter", "#04211d"))
        self.shoot_btn.setMinimumHeight(52)
        self.shoot_btn.setStyleSheet("font-size: 17px;")
        self.shoot_btn.setToolTip("Take a picture (Space)")
        self.af_btn = QPushButton(" Autofocus")
        self.af_btn.setIcon(icon("target"))
        self.af_btn.setMinimumHeight(52)
        self.af_btn.setToolTip("Autofocus (F)")
        row = QHBoxLayout()
        row.addWidget(self.shoot_btn, 2)
        row.addWidget(self.af_btn, 1)
        c.body.addLayout(row)
        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Self-timer"))
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(0, 60)
        self.delay_spin.setSuffix(" s")
        r2.addWidget(self.delay_spin)
        r2.addStretch(1)
        c.body.addLayout(r2)
        self.download_chk = QCheckBox("Download pictures to this computer")
        self.download_chk.setChecked(True)
        self.download_chk.setToolTip("Off = pictures stay only on the camera's memory card (much faster over Wi-Fi, especially with RAW)")
        c.body.addWidget(self.download_chk)
        r3 = QHBoxLayout()
        self.dir_label = QLabel()
        self.dir_label.setObjectName("muted")
        self.dir_label.setWordWrap(True)
        self.dir_btn = _tool_button(icon("folder"), "Choose the destination folder")
        r3.addWidget(self.dir_label, 1)
        r3.addWidget(self.dir_btn)
        c.body.addLayout(r3)
        self.save_dir = default_save_dir()
        return c

    def _card_exposure(self) -> Card:
        c = Card("Exposure & settings")
        self.rows: dict[str, SettingRow] = {}
        for key, label in ROWS:
            r = SettingRow(key, label)
            r.changed.connect(self.cam.set_setting)
            self.rows[key] = r
            c.body.addWidget(r)
        self.exp_hint = QLabel("")
        self.exp_hint.setObjectName("muted")
        self.exp_hint.setWordWrap(True)
        c.body.addWidget(self.exp_hint)
        return c

    def _card_liveview(self) -> Card:
        c = Card("Live view")
        self.live_btn = QPushButton(" Start live view")
        self.live_btn.setIcon(icon("eye"))
        self.live_btn.setCheckable(True)
        self.live_btn.setMinimumHeight(38)
        self.live_btn.setToolTip("Live view on/off (L)")
        c.body.addWidget(self.live_btn)
        r = QHBoxLayout()
        r.addWidget(QLabel("Grid"))
        self.grid_combo = QComboBox()
        self.grid_combo.addItems(GRIDS)
        self.grid_combo.setCurrentIndex(1)
        r.addWidget(self.grid_combo, 1)
        fit = _tool_button(icon("fit"), "Reset zoom (double-click on the image). Mouse wheel = zoom, drag = pan")
        fit.clicked.connect(self.view.reset_zoom)
        r.addWidget(fit)
        c.body.addLayout(r)
        self.hist_chk = QCheckBox("Histogram")
        self.hist_chk.setChecked(True)
        self.focus_chk = QCheckBox("Click on the image to focus")
        self.focus_chk.setChecked(True)
        self.focus_chk.setToolTip("Touch autofocus: click where the camera should focus (live view must be on). Drag = pan when zoomed")
        self.peak_chk = QCheckBox("Focus peaking (red = sharp edges)")
        self.clip_chk = QCheckBox("Clipping warning")
        self.clip_chk.setChecked(True)
        for w in (self.focus_chk, self.hist_chk, self.peak_chk, self.clip_chk):
            c.body.addWidget(w)
        return c

    def _card_timelapse(self) -> Card:
        c = Card("Timelapse")
        g = QHBoxLayout()
        self.tl_interval = QDoubleSpinBox()
        self.tl_interval.setRange(0.5, 3600)
        self.tl_interval.setValue(5.0)
        self.tl_interval.setSuffix(" s")
        self.tl_count = QSpinBox()
        self.tl_count.setRange(0, 99999)
        self.tl_count.setValue(20)
        self.tl_count.setSpecialValueText("∞")
        g.addWidget(QLabel("Every"))
        g.addWidget(self.tl_interval)
        g.addWidget(QLabel("Shots"))
        g.addWidget(self.tl_count)
        c.body.addLayout(g)
        self.tl_btn = QPushButton(" Start timelapse")
        self.tl_btn.setIcon(icon("clock"))
        c.body.addWidget(self.tl_btn)
        self.tl_bar = QProgressBar()
        self.tl_bar.setTextVisible(True)
        self.tl_bar.setFormat("idle")
        self.tl_bar.setRange(0, 1)
        c.body.addWidget(self.tl_bar)
        self.tl_hint = QLabel("")
        self.tl_hint.setObjectName("muted")
        self.tl_hint.setWordWrap(True)
        c.body.addWidget(self.tl_hint)
        return c

    def _card_bracket(self) -> Card:
        c = Card("Exposure bracketing")
        r = QHBoxLayout()
        self.br_shots = QComboBox()
        for n in (3, 5, 7):
            self.br_shots.addItem(f"{n} shots", n)
        self.br_step = QComboBox()
        for s in (0.3, 0.7, 1.0, 2.0):
            self.br_step.addItem(f"± {s:g} EV step", s)
        self.br_step.setCurrentIndex(2)
        r.addWidget(self.br_shots)
        r.addWidget(self.br_step)
        c.body.addLayout(r)
        self.br_btn = QPushButton(" Shoot bracket")
        self.br_btn.setIcon(icon("layers"))
        c.body.addWidget(self.br_btn)
        return c

    def _card_birds(self) -> Card:
        c = Card("Bird watch")
        self.bird_chk = QCheckBox("Watch for birds in the live view")
        self.bird_chk.setToolTip("Needs the live view. A detector on this computer looks for birds about 6 times a second.")
        c.body.addWidget(self.bird_chk)
        self.bird_status = QLabel("Off")
        self.bird_status.setObjectName("muted")
        self.bird_status.setWordWrap(True)
        c.body.addWidget(self.bird_status)
        self.bird_model_btn = QPushButton(" Download detection model (3.6 MB)")
        self.bird_model_btn.setVisible(False)
        self.bird_model_btn.setIcon(icon("save"))
        c.body.addWidget(self.bird_model_btn)

        def row(label, widget):
            r = QHBoxLayout()
            r.addWidget(QLabel(label))
            r.addStretch(1)
            r.addWidget(widget)
            c.body.addLayout(r)
        self.bird_conf = QSpinBox()
        self.bird_conf.setRange(20, 95)
        self.bird_conf.setValue(70)
        self.bird_conf.setSuffix(" %")
        self.bird_conf.setToolTip("Minimum certainty of the detector. Lower = more birds found, more false alarms (a pale branch scored 64 % on a test photo).")
        row("Minimum certainty", self.bird_conf)
        self.bird_area = QDoubleSpinBox()
        self.bird_area.setRange(0.1, 60.0)
        self.bird_area.setValue(0.5)
        self.bird_area.setDecimals(1)
        self.bird_area.setSuffix(" % of frame")
        self.bird_area.setToolTip("Ignore birds smaller than this share of the picture (far away, or a speck).")
        row("Minimum size", self.bird_area)
        self.bird_confirm = QSpinBox()
        self.bird_confirm.setRange(1, 6)
        self.bird_confirm.setValue(2)
        self.bird_confirm.setSuffix(" frames")
        self.bird_confirm.setToolTip("A bird must be seen in this many consecutive analysed frames before anything happens.")
        row("Confirm after", self.bird_confirm)
        self.bird_cool = QSpinBox()
        self.bird_cool.setRange(2, 600)
        self.bird_cool.setValue(20)
        self.bird_cool.setSuffix(" s")
        self.bird_cool.setToolTip("Pause after a detection, so one bird sitting there does not fire again and again.")
        row("Pause after a bird", self.bird_cool)

        self.bird_sound_chk = QCheckBox("Sound alarm")
        self.bird_sound_chk.setChecked(True)
        self.bird_sound_test = QPushButton("Test")
        self.bird_sound_test.setFixedWidth(60)
        self.bird_sound_file_btn = _tool_button(icon("folder"), "Choose your own sound file (WAV); empty = built-in alarm")
        r = QHBoxLayout()
        r.addWidget(self.bird_sound_chk)
        r.addStretch(1)
        r.addWidget(self.bird_sound_file_btn)
        r.addWidget(self.bird_sound_test)
        c.body.addLayout(r)
        self.bird_sound_file = ""
        self.bird_focus = QComboBox()
        for label, data in BIRD_FOCUS:
            self.bird_focus.addItem(label, data)
        self.bird_focus.setCurrentIndex(1)
        self.bird_focus.setToolTip(
            "Camera decides: the camera focuses by itself, on the bird's eye if its subject detection is on "
            "(Z50II menu: AF-area mode = Auto-area, Subject detection = Animals).\n"
            "Centre / Upper part: this program aims the AF point at the detected box. The detector finds birds, "
            "not eyes, and cannot tell which end is the head: use these only if the camera's own detection is not available.")
        c.body.addWidget(QLabel("Focus on the bird"))
        c.body.addWidget(self.bird_focus)
        self.bird_shoot_chk = QCheckBox("Take a picture")
        self.bird_shoot_chk.setChecked(True)
        self.bird_shots = QSpinBox()
        self.bird_shots.setRange(1, 10)
        self.bird_shots.setSuffix(" shot(s)")
        r = QHBoxLayout()
        r.addWidget(self.bird_shoot_chk)
        r.addStretch(1)
        r.addWidget(self.bird_shots)
        c.body.addLayout(r)
        self.bird_dir_label = QLabel("")
        self.bird_dir_label.setObjectName("muted")
        self.bird_dir_label.setWordWrap(True)
        self.bird_dir_btn = QPushButton(" Detection pictures folder…")
        self.bird_dir_btn.setIcon(icon("folder"))
        self.bird_dir_btn.setToolTip("Every detection is saved here as a JPEG with date and time, whatever the settings for the camera's pictures")
        self.bird_box_chk = QCheckBox("Draw the bird's box on the detection pictures")
        self.bird_box_chk.setChecked(True)
        c.body.addWidget(self.bird_dir_btn)
        c.body.addWidget(self.bird_dir_label)
        c.body.addWidget(self.bird_box_chk)
        self.bird_dir = default_bird_dir()
        return c

    def _build_shortcuts(self) -> None:
        def act(text, keys, fn):
            a = QAction(text, self)
            a.setShortcut(QKeySequence(keys))
            a.setShortcutContext(Qt.ApplicationShortcut)
            a.triggered.connect(fn)
            self.addAction(a)
        act("Shoot", Qt.Key_Space, self.shoot)
        act("Autofocus", Qt.Key_F, self.autofocus)
        act("Live view", Qt.Key_L, lambda: self.live_btn.isEnabled() and self.live_btn.click())
        act("Grid", Qt.Key_G, lambda: self.grid_combo.setCurrentIndex((self.grid_combo.currentIndex() + 1) % self.grid_combo.count()))
        act("Fullscreen", Qt.Key_F11, lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen())

    def _connect_signals(self) -> None:
        c = self.cam
        c.connected.connect(self._on_connected)
        c.disconnected.connect(self._on_disconnected)
        c.frame.connect(self._on_frame)
        c.settings.connect(self._on_settings)
        c.captured.connect(self._on_captured)
        c.failed.connect(self._on_failed)
        c.busy.connect(self._on_busy)
        c.message.connect(self._on_message)
        c.fps.connect(lambda f: setattr(self.view, "fps", f))
        self.connect_btn.clicked.connect(self.toggle_connection)
        self.wifi_btn.clicked.connect(self.open_wifi_window)
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        self.shoot_btn.clicked.connect(self.shoot)
        self.af_btn.clicked.connect(self.autofocus)
        self.live_btn.toggled.connect(self._toggle_live)
        self.grid_combo.currentIndexChanged.connect(lambda i: (setattr(self.view, "grid", i), self.view.update()))
        self.view.clicked.connect(self._on_view_click)
        self.focus_chk.toggled.connect(self.view.set_click_to_focus)
        self.hist_chk.toggled.connect(lambda v: setattr(self.view, "show_hist", v))
        self.peak_chk.toggled.connect(lambda v: setattr(self.view, "show_peaking", v))
        self.clip_chk.toggled.connect(lambda v: setattr(self.view, "show_clip", v))
        self.dir_btn.clicked.connect(self.choose_dir)
        self.tl_btn.clicked.connect(self.toggle_timelapse)
        self.tl.shoot.connect(lambda: self._request_capture())
        self.tl.progress.connect(self._on_tl_progress)
        self.tl.skipped.connect(lambda n: self.console.append(f"timelapse: shot {n} skipped, camera still busy (interval too short?)", "msg"))
        self.tl.finished.connect(self._on_tl_finished)
        self.tl_interval.valueChanged.connect(self._update_tl_hint)
        self.br_btn.clicked.connect(self.shoot_bracket)
        self.bird_chk.toggled.connect(self._toggle_birds)
        self.bird_model_btn.clicked.connect(self._download_bird_model)
        self.bird_sound_test.clicked.connect(lambda: sound.play(self.bird_sound_file))
        self.bird_sound_file_btn.clicked.connect(self._choose_bird_sound)
        self.bird_dir_btn.clicked.connect(self._choose_bird_dir)
        for w in (self.bird_conf, self.bird_area, self.bird_confirm, self.bird_cool):
            w.valueChanged.connect(lambda _=None: self._apply_bird_cfg())
        self.birds.detections.connect(self.view.set_birds)
        self.birds.triggered.connect(self._on_bird)
        self.birds.error.connect(self._on_bird_error)
        self.birds.status.connect(self.bird_status.setText)

    # ================================================================================================ preferences
    def _load_prefs(self) -> None:
        q = self.qs
        self._addr = {"wifi": q.value("address_wifi", q.value("address", DEFAULT_ADDRESS)),
                      "bridge": q.value("address_bridge", DEFAULT_BRIDGE)}
        self.token.setText(q.value("token", ""))
        i = self.source_combo.findData(q.value("source", "sim"))
        self.source_combo.setCurrentIndex(max(0, i))
        self._on_source_changed()
        self.save_dir = q.value("save_dir", default_save_dir())
        self.download_chk.setChecked(str(q.value("download", "true")).lower() == "true")
        self.grid_combo.setCurrentIndex(int(q.value("grid", 1)))
        self._set_dir_label()
        self.bird_conf.setValue(int(q.value("bird_conf", 70)))
        self.bird_area.setValue(float(q.value("bird_area", 0.5)))
        self.bird_confirm.setValue(int(q.value("bird_confirm", 2)))
        self.bird_cool.setValue(int(q.value("bird_cool", 20)))
        self.bird_sound_chk.setChecked(str(q.value("bird_sound", "true")).lower() == "true")
        self.bird_sound_file = str(q.value("bird_sound_file", ""))
        self.bird_focus.setCurrentIndex(max(0, self.bird_focus.findData(q.value("bird_focus", "camera"))))
        self.bird_shoot_chk.setChecked(str(q.value("bird_shoot", "true")).lower() == "true")
        self.bird_shots.setValue(int(q.value("bird_shots", 1)))
        self.bird_box_chk.setChecked(str(q.value("bird_box", "true")).lower() == "true")
        self.bird_dir = str(q.value("bird_dir", default_bird_dir()))
        self._set_bird_dir_label()
        self.bird_model_btn.setVisible(not self._model_ready())

    def _save_prefs(self) -> None:
        q = self.qs
        q.setValue("source", self.source_combo.currentData())
        if self._src in self._addr:
            self._addr[self._src] = self.address.text()
        q.setValue("address_wifi", self._addr["wifi"])
        q.setValue("address_bridge", self._addr["bridge"])
        q.setValue("token", self.token.text())
        q.setValue("save_dir", self.save_dir)
        q.setValue("download", self.download_chk.isChecked())
        q.setValue("grid", self.grid_combo.currentIndex())
        q.setValue("bird_conf", self.bird_conf.value())
        q.setValue("bird_area", self.bird_area.value())
        q.setValue("bird_confirm", self.bird_confirm.value())
        q.setValue("bird_cool", self.bird_cool.value())
        q.setValue("bird_sound", self.bird_sound_chk.isChecked())
        q.setValue("bird_sound_file", self.bird_sound_file)
        q.setValue("bird_focus", self.bird_focus.currentData())
        q.setValue("bird_shoot", self.bird_shoot_chk.isChecked())
        q.setValue("bird_shots", self.bird_shots.value())
        q.setValue("bird_box", self.bird_box_chk.isChecked())
        q.setValue("bird_dir", self.bird_dir)

    # ================================================================================================ connection
    def _on_source_changed(self) -> None:
        new = self.source_combo.currentData()
        if self._src in self._addr:
            self._addr[self._src] = self.address.text()          # remember what was typed for the source we leave
        self._src = new
        self.address.setText(self._addr.get(new, ""))
        self.address.setPlaceholderText({"wifi": "camera IP address", "bridge": "pi-address[:port]"}.get(new, ""))
        self._refresh_ui()

    @property
    def connected(self) -> bool:
        return self.cam.is_connected

    def _make_factory(self):
        src, addr = self.source_combo.currentData(), self.address.text().strip()
        if src == "sim":
            if self._sim_factory:
                return self._sim_factory
            from .simulator import SimulatedCamera
            return SimulatedCamera
        if src == "bridge":
            from .remote import RemoteCamera
            tok = self.token.text().strip()
            return lambda: RemoteCamera(addr, tok)
        from .gphoto import GPhotoCamera
        return lambda: GPhotoCamera(addr if src == "wifi" else "")

    def open_wifi_window(self) -> None:
        """The Pi's Wi-Fi window (its own dialog, not a panel). Uses the address and token currently in the toolbar."""
        from .remote import RemoteCamera
        from .wifidialog import WifiDialog
        addr = self.address.text().strip()
        if self._wifi_dialog is None:
            self._wifi_dialog = WifiDialog(lambda: RemoteCamera(self.address.text().strip(), self.token.text().strip()), self)
            self._wifi_dialog.switched.connect(lambda s: self.console.append(
                f"asked the Pi to switch Wi-Fi to \"{s}\": connect the PC to the same network and press Connect again", "msg"))
        if not addr:
            QMessageBox.information(self, "Wi-Fi", "Enter the bridge address first.")
            return
        self._wifi_dialog.show()
        self._wifi_dialog.raise_()
        self._wifi_dialog.activateWindow()

    def toggle_connection(self) -> None:
        if self.connecting:
            return
        if self.connected:
            self.tl.stop()
            self.cam.disconnect_camera()
            return
        self.connecting = True
        self.badge.set_state("Connecting")
        self.console.append(f"connecting to {self.source_combo.currentText()}…", "info")
        self._refresh_ui()
        self.cam.connect_camera(self._make_factory())

    def _on_connected(self, info: CameraInfo) -> None:
        self.connecting = False
        self.info = info
        self.model_label.setText(f"{info.model}  ·  {info.transport}" + (f"  ·  Wi-Fi: {info.network}" if info.network else ""))
        self.console.append(f"connected: {info.model} {info.serial} fw {info.firmware} via {info.transport}" + (f" (Pi on Wi-Fi \"{info.network}\")" if info.network else ""), "info")
        self.badge.set_state("Ready")
        self._save_prefs()
        self._refresh_ui()

    def _on_disconnected(self, reason: str) -> None:
        self.bird_chk.setChecked(False)
        self.connecting = False
        self.shooting = False
        self.tl.stop()
        self._self_timer.stop()
        self.info = None
        self.settings = {}
        self.model_label.setText("")
        self.battery_label.setText("")
        self.live_btn.blockSignals(True)
        self.live_btn.setChecked(False)
        self.live_btn.blockSignals(False)
        self.view.clear("Not connected" if not reason else f"Not connected\n{reason}")
        self.badge.set_state("Error" if reason else "Disconnected", "Connection failed" if reason else None)
        self.console.append(f"disconnected{': ' + reason if reason else ''}", "error" if reason else "info")
        if reason:
            self.statusBar().showMessage(reason, 15000)
        for r in self.rows.values():
            r.update_from(None)
        self._refresh_ui()

    # ================================================================================================ camera -> GUI
    def _on_settings(self, s: dict) -> None:
        self.settings = s
        for key, row in self.rows.items():
            row.update_from(s.get(key))
        b = s.get("battery")
        self.battery_label.setText(f"🔋 {b.value}" if b else "")
        prog = s.get("program")
        sh = s.get("shutter")
        if prog and sh and sh.readonly:
            self.exp_hint.setText(f"Mode {prog.value}: shutter/aperture are locked by the camera. Turn the mode dial to M (or A/S) to control them from here.")
        elif prog and prog.value != "M":
            self.exp_hint.setText(f"Mode {prog.value}: some exposure values are decided by the camera.")
        else:
            self.exp_hint.setText("")
        self._refresh_ui()

    def _on_message(self, text: str, kind: str) -> None:
        self.console.append(text, kind)
        if kind == "error":                                  # failures must not hide in a tab nobody is looking at
            self.statusBar().showMessage(text, 12000)
            self.tabs.setCurrentWidget(self.console)

    def _live_watchdog(self) -> None:
        if self.live_btn.isChecked() and self.view.image is None and self.connected:
            self.view.placeholder = "No live view frames yet.\nSee the Console tab and the camera / bridge log."
            self.view.update()
            self.console.append("no live view frame after 6 s: the camera or the bridge is not delivering images "
                                "(on the Pi: journalctl -u cameradeck-bridge -n 30 --no-pager)", "error")
            self.tabs.setCurrentWidget(self.console)

    def _on_frame(self, img: QImage) -> None:
        if self.live_btn.isChecked():
            self.view.set_frame(img)
            self.birds.submit(img)

    def _on_busy(self, b: bool) -> None:
        self.shooting = b
        self.tl.set_busy(b)
        if self.connected:
            self.badge.set_state("Busy" if b else self._idle_state())
        self._refresh_ui()

    def _idle_state(self) -> str:
        return "Timelapse" if self.tl.running else ("Live" if self.live_btn.isChecked() else "Ready")

    def _on_captured(self, path: str) -> None:
        if path:
            self.shots.append(path)
            self._add_thumb(path)
            self.console.append(f"saved {path}", "info")
        else:
            self.console.append("picture stored on the camera card", "info")
        if self.tl.running:
            self.tl.shot_done()

    def _on_failed(self) -> None:
        if self.tl.running:
            self.tl.shot_failed()

    def _add_thumb(self, path: str) -> None:
        img = QImage(path)
        it = QListWidgetItem(os.path.basename(path))
        it.setData(Qt.UserRole, path)
        it.setToolTip(path)
        if img.isNull():                                    # RAW files cannot be decoded by Qt
            pm = QPixmap(150, 100)
            pm.fill(Qt.darkGray)
            it.setIcon(QIcon(pm))
        else:
            it.setIcon(QIcon(QPixmap.fromImage(img.scaled(150, 100, Qt.KeepAspectRatio, Qt.SmoothTransformation))))
        self.shot_list.addItem(it)
        self.shot_list.scrollToItem(it)

    # ================================================================================================ actions
    def _dest(self) -> str | None:
        if not self.download_chk.isChecked():
            return None
        d = os.path.join(self.save_dir, datetime.date.today().isoformat())
        return d

    def shoot(self) -> None:
        if not self.connected or self.shooting or self._self_timer.isActive():
            return
        if self.delay_spin.value() > 0:
            self._timer_left = self.delay_spin.value()
            self._self_timer.start()
            self._self_timer_tick()
        else:
            self._request_capture()

    def _self_timer_tick(self) -> None:
        if self._timer_left <= 0:
            self._self_timer.stop()
            self.statusBar().clearMessage()
            self._request_capture()
            return
        self.statusBar().showMessage(f"Self-timer: {self._timer_left} s")
        self._timer_left -= 1

    def _request_capture(self) -> None:
        if self.connected:
            self.cam.capture(self._dest())

    def _on_view_click(self, nx: float, ny: float) -> None:
        """Touch AF: a click on the live view image asks the camera to focus at that point."""
        if not (self.view.click_to_focus and self.connected and self.live_btn.isChecked() and not self.shooting):
            return
        self.view.mark_focus(nx, ny)
        self.cam.focus_at(nx, ny)

    def autofocus(self) -> None:
        if self.connected and not self.shooting:
            self.cam.autofocus()

    def shoot_bracket(self) -> None:
        if not self.connected or self.shooting or self.tl.running:
            return
        n, step = self.br_shots.currentData(), self.br_step.currentData()
        offsets = [(i - (n - 1) / 2) * step for i in range(n)]
        self.cam.bracket(self._dest(), offsets)

    def _toggle_live(self, on: bool) -> None:
        self.cam.set_live_view(on)
        if not on:
            self.bird_chk.setChecked(False)               # no frames, nothing to watch
        self.live_btn.setText(" Stop live view" if on else " Start live view")
        if on:
            self.view.placeholder = "Waiting for the first frame…"
            self.view.update()
            QTimer.singleShot(6000, self._live_watchdog)
        else:
            self.view.clear()
        if self.connected and not self.shooting:
            self.badge.set_state(self._idle_state())

    # ================================================================================================ bird watch
    def _make_detector(self):
        return YoloxDetector()                          # runs in the worker thread: must not touch widgets (conf comes with each call)

    def _bird_cfg(self) -> BirdConfig:
        return BirdConfig(conf=self.bird_conf.value() / 100, min_area=self.bird_area.value() / 100, confirm=self.bird_confirm.value(),
                          cooldown=float(self.bird_cool.value()), sound=self.bird_sound_chk.isChecked(), sound_file=self.bird_sound_file,
                          focus=self.bird_focus.currentData(), shoot=self.bird_shoot_chk.isChecked(), shots=self.bird_shots.value(),
                          folder=self.bird_dir, draw_boxes=self.bird_box_chk.isChecked())

    def _apply_bird_cfg(self) -> None:
        self.birds.configure(self._bird_cfg())

    def _set_bird_dir_label(self) -> None:
        self.bird_dir_label.setText(f"Detection pictures: {self.bird_dir}")

    def _choose_bird_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Folder for the bird detection pictures", self.bird_dir)
        if d:
            self.bird_dir = d
            self._set_bird_dir_label()

    def _choose_bird_sound(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Alarm sound (WAV)", os.path.dirname(self.bird_sound_file) or os.path.expanduser("~"),
                                           "Sound files (*.wav *.ogg *.mp3 *.flac);;All files (*)")
        self.bird_sound_file = f                      # cancelling keeps the previous choice only if one was set
        if f:
            self.console.append(f"alarm sound: {f}", "info")

    def _model_ready(self) -> bool:
        return self._bird_factory is not None or os.path.isfile(default_model_path())

    def _toggle_birds(self, on: bool) -> None:
        if not on:
            self.birds.stop()
            self.sleep_guard.release()
            self.bird_status.setText("Off")
            self.view.set_birds([])
            return
        if not self.connected:
            self._bird_refuse("Connect the camera first.")
            return
        if self._bird_factory is None:
            import importlib.util
            if importlib.util.find_spec("onnxruntime") is None:
                self._bird_refuse("The bird detector needs onnxruntime:  pip install onnxruntime  (in the Camera Deck environment).")
                return
        if not self._model_ready():
            self.bird_model_btn.setVisible(True)
            self._bird_refuse("The detection model is not installed yet: press “Download detection model”.")
            return
        if not self.live_btn.isChecked():
            self.live_btn.setChecked(True)             # detection works on live view frames
        self._apply_bird_cfg()
        self.bird_status.setText("Starting the detector…")
        self.birds.start()
        if self.sleep_guard.acquire():
            self.console.append("keeping the computer awake while the bird watch is on", "info")
        else:
            self.console.append("could not stop the computer from sleeping: disable the automatic suspend in the system settings "
                                "(the detection stops if the computer sleeps)", "msg")

    def _bird_refuse(self, why: str) -> None:
        self.bird_chk.blockSignals(True)
        self.bird_chk.setChecked(False)
        self.bird_chk.blockSignals(False)
        self.bird_status.setText(why)
        self.console.append(why, "error")

    def _on_bird_error(self, msg: str) -> None:
        self.bird_chk.blockSignals(True)
        self.bird_chk.setChecked(False)
        self.bird_chk.blockSignals(False)
        self.birds.stop()
        self.sleep_guard.release()
        self.bird_status.setText(msg)
        self.console.append(msg, "error")

    def _download_bird_model(self) -> None:
        self.bird_model_btn.setEnabled(False)
        self._model_dl = ModelDownloader(self)
        self._model_dl.progress.connect(lambda a, t: self.bird_status.setText(f"Downloading the model… {100 * a // max(1, t)} %"))
        self._model_dl.done.connect(self._model_downloaded)
        self._model_dl.failed.connect(self._model_download_failed)
        self.bird_status.setText("Downloading the model…")
        self._model_dl.start()

    def _model_downloaded(self, path: str) -> None:
        self.bird_model_btn.setEnabled(True)
        self.bird_model_btn.setVisible(False)
        self.bird_status.setText("Model installed. Switch “Watch for birds” on.")
        self.console.append(f"bird detection model installed: {path}", "info")

    def _model_download_failed(self, msg: str) -> None:
        self.bird_model_btn.setEnabled(True)
        self.bird_status.setText(msg)
        self.console.append(msg, "error")

    def _on_bird(self, frame: QImage, det, when) -> None:
        """A bird was confirmed: save the stamped picture (always), then alarm, focus and shoot as configured."""
        cfg = self._bird_cfg()
        self.bird_count += 1
        try:
            path = save_detection(cfg.folder or default_bird_dir(), frame, [det], when, cfg.draw_boxes)
            self.console.append(f"bird detected ({det.score * 100:.0f} %): {path}", "info")
        except OSError as e:
            self.console.append(f"cannot save the detection picture: {e}", "error")
        self.bird_status.setText(f"Last bird {when:%H:%M:%S} ({det.score * 100:.0f} %) — {self.bird_count} so far")
        if cfg.sound:
            sound.play(cfg.sound_file)
        if not self.connected:
            return
        if self.shooting or self._self_timer.isActive():
            self.console.append("bird detected while the camera was busy: focus / picture skipped", "msg")
            return
        if cfg.focus != "off":
            pt = focus_point(det, cfg.focus)
            if pt is None:
                self.cam.autofocus()
            else:
                self.view.mark_focus(*pt)
                self.cam.focus_at(*pt)
        if cfg.shoot:
            for _ in range(cfg.shots):
                self.cam.capture(self._dest())            # the camera's own saving rules (download or card) apply here

    def choose_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Destination folder", self.save_dir)
        if d:
            self.save_dir = d
            self._set_dir_label()
            self._save_prefs()

    def _set_dir_label(self) -> None:
        self.dir_label.setText(self.save_dir)

    # ---- timelapse
    def toggle_timelapse(self) -> None:
        if self.tl.running:
            self.tl.stop()
            return
        if not self.connected:
            return
        n = self.tl_count.value()
        if self.download_chk.isChecked() and self.settings.get("quality") and ("NEF" in self.settings["quality"].value or "RAW" in self.settings["quality"].value.upper()) \
                and self.tl_interval.value() < 10:
            if QMessageBox.question(self, "Timelapse",
                                    "RAW files are large and Wi-Fi is slow: with an interval under 10 s many shots will be skipped.\n"
                                    "Continue anyway?") != QMessageBox.Yes:
                return
        self.tl.start(self.tl_interval.value(), n)
        self.tl_btn.setText(" Stop timelapse")
        self.badge.set_state("Timelapse")
        self.console.append(f"timelapse: every {self.tl_interval.value():g} s, {n or 'unlimited'} shots", "info")
        self._refresh_ui()

    def _on_tl_progress(self, done: int, total: int, nxt: float) -> None:
        if self.tl.running:
            self.tl_bar.setRange(0, total or 0)
            self.tl_bar.setValue(done if total else 0)
            self.tl_bar.setFormat(f"{done}/{total or '∞'}   next in {nxt:.0f} s")
        else:
            self.tl_bar.setRange(0, 1)
            self.tl_bar.setValue(0)
            self.tl_bar.setFormat("idle")

    def _on_tl_finished(self, how: str) -> None:
        self.tl_btn.setText(" Start timelapse")
        self.console.append(f"timelapse {how}: {self.tl.done} shots", "info")
        if self.connected:
            self.badge.set_state(self._idle_state())
        self._refresh_ui()

    def _update_tl_hint(self) -> None:
        iv = self.tl_interval.value()
        sh = self.settings.get("shutter")
        t = parse_shutter(sh.value) if sh else None
        msg = ""
        if t is not None and iv < t + 1.0:
            msg = f"Interval is too close to the exposure time ({sh.value} s): shots will be skipped."
        elif self.source_combo.currentData() in ("wifi", "bridge") and self.download_chk.isChecked() and iv < 5:
            msg = "Over Wi-Fi each download takes a few seconds: prefer ≥ 5 s, or switch off 'Download pictures'."
        self.tl_hint.setText(msg)

    # ================================================================================================ enable/disable
    def _refresh_ui(self) -> None:
        ok = self.connected
        src = self.source_combo.currentData()
        net = src in ("wifi", "bridge")
        self.address.setEnabled(net and not ok and not self.connecting)
        self.token.setEnabled(src == "bridge" and not ok and not self.connecting)
        self._token_action.setVisible(src == "bridge")
        self._wifi_action.setVisible(src == "bridge")
        self.source_combo.setEnabled(not ok and not self.connecting)
        self.connect_btn.setText(" Disconnect" if ok else (" Connecting…" if self.connecting else " Connect"))
        self.connect_btn.setEnabled(not self.connecting)
        idle = ok and not self.shooting
        tl = self.tl.running
        self.shoot_btn.setEnabled(idle and not tl)
        self.af_btn.setEnabled(idle)
        self.live_btn.setEnabled(ok)
        self.br_btn.setEnabled(idle and not tl)
        self.tl_btn.setEnabled(ok)
        self.delay_spin.setEnabled(ok)
        for r in self.rows.values():
            if not ok:
                r.setEnabled(False)
        self._update_tl_hint()

    # ================================================================================================ lifecycle
    def closeEvent(self, ev) -> None:
        self._closing = True
        self.birds.stop()
        self.sleep_guard.release()
        self._save_prefs()
        self.tl.stop()
        if self.cam.is_connected:
            self.cam.disconnect_camera()
            self.cam.wait(3.0)
        super().closeEvent(ev)
