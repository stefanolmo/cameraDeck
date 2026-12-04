import os

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from cameradeck import theme
from cameradeck.mainwindow import MainWindow
from cameradeck.simulator import SimulatedCamera
from helpers import pump


@pytest.fixture
def win(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.STYLESHEET)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    qs = QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)
    w = MainWindow(qs)
    w._sim_factory = lambda: SimulatedCamera(fps=300)
    w.save_dir = str(tmp_path / "pics")
    w.show()
    w.source_combo.setCurrentIndex(w.source_combo.findData("sim"))
    w.toggle_connection()
    assert pump(lambda: w.connected and w.settings)
    yield w
    w.close()


def test_connect_state_and_controls(win):
    assert win.badge.state == "Ready"
    assert win.shoot_btn.isEnabled() and win.rows["iso"].combo.currentText() == "400"
    assert not win.rows["program"].combo.isEnabled()                # read-only mode dial
    assert "Z50II" in win.model_label.text() and "87%" in win.battery_label.text()


def test_setting_change_reaches_camera(win):
    win.rows["iso"].plus.click()
    assert pump(lambda: win.settings["iso"].value == "800")
    win.rows["iso"].minus.click()
    win.rows["iso"].minus.click()
    assert pump(lambda: win.settings["iso"].value == "200")


def test_live_view_and_overlays(win):
    win.live_btn.click()
    assert pump(lambda: win.view.image is not None)
    assert win.badge.state == "Live"
    assert win.view.hist.max() == 1.0
    win.peak_chk.setChecked(True)
    f = win.view.image
    assert pump(lambda: win.view._peak_img is not None)
    win.view.grab()                                                  # painting must not raise
    win.live_btn.click()
    assert pump(lambda: win.view.image is None)


def test_shoot_saves_and_lists_thumbnail(win):
    win.shoot_btn.click()
    assert pump(lambda: win.shot_list.count() == 1)
    assert os.path.exists(win.shots[0]) and win.shots[0].startswith(win.save_dir)
    win.download_chk.setChecked(False)
    win.shoot_btn.click()
    assert pump(lambda: "stored on the camera card" in win.console.log.toPlainText())
    assert win.shot_list.count() == 1


def test_bracket_button(win):
    win.br_shots.setCurrentIndex(1)                                  # 5 shots
    win.br_btn.click()
    assert pump(lambda: win.shot_list.count() == 5)
    assert win.settings["expcomp"].value == "0"


def test_timelapse_runs_and_stops(win):
    win.tl_interval.setValue(0.5)
    win.tl_count.setValue(3)
    win.tl_btn.click()
    assert win.badge.state == "Timelapse" and not win.shoot_btn.isEnabled()
    assert pump(lambda: not win.tl.running, timeout=10)
    assert win.shot_list.count() == 3 and win.tl_btn.text().strip() == "Start timelapse"
    assert pump(lambda: win.badge.state == "Ready")


def test_disconnect_resets_ui(win):
    win.connect_btn.click()
    assert pump(lambda: not win.connected and win.badge.state == "Disconnected")
    assert not win.shoot_btn.isEnabled() and win.source_combo.isEnabled()


def test_connect_error_shown(tmp_path):
    app = QApplication.instance() or QApplication([])
    from cameradeck.backend import CameraError
    w = MainWindow(QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat))

    def boom():
        raise CameraError("host unreachable")

    w._sim_factory = boom
    w.source_combo.setCurrentIndex(w.source_combo.findData("sim"))
    w.toggle_connection()
    assert pump(lambda: w.badge.state == "Error")
    assert "host unreachable" in w.console.log.toPlainText() and w.connect_btn.isEnabled()
    w.close()


def test_prefs_persist(tmp_path):
    app = QApplication.instance() or QApplication([])
    qs = QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat)
    w = MainWindow(qs)
    w.source_combo.setCurrentIndex(w.source_combo.findData("wifi"))
    w.address.setText("10.1.2.3")
    w.close()
    w2 = MainWindow(QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat))
    assert w2.source_combo.currentData() == "wifi" and w2.address.text() == "10.1.2.3"
    w2.close()


def test_splash_paints_and_finishes():
    from PySide6.QtGui import QImage
    from cameradeck.splash import H, W, SplashScreen
    s = SplashScreen("9.9.9", duration_ms=50)
    done = []
    s.finished.connect(lambda: done.append(1))
    for ms in (0, 500, 1500, 2900):                       # every animation phase must paint without raising
        s.set_time(ms)
        img = QImage(W, H, QImage.Format_ARGB32)
        img.fill(0)
        s.render(img)
    s.start()
    assert pump(lambda: done, timeout=3)
    s.close()


def test_row_shows_pretty_text_but_sends_raw(win):
    from cameradeck.backend import Setting
    row = win.rows["shutter"]
    row.update_from(Setting("shutter", "0.0012s", ["0.0010s", "0.0012s", "0.0015s"]))
    assert [row.combo.itemText(i) for i in range(3)] == ["1/1000", "1/800", "1/640"]
    got = []
    row.changed.connect(lambda k, v: got.append((k, v)))
    row.plus.click()
    assert got == [("shutter", "0.0015s")] and row.combo.currentText() == "1/640"
