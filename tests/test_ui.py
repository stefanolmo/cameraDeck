import os

import pytest
from PySide6.QtCore import QSettings, Qt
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


def test_click_on_live_view_focuses_there(win):
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtTest import QTest
    win.live_btn.click()
    assert pump(lambda: win.view.image is not None)
    cam = win.cam._backend                                       # the simulator living in the worker thread
    pos = QPoint(int(win.view.width() * 0.3), int(win.view.height() * 0.6))
    want = win.view.widget_to_image(QPointF(pos))
    assert want is not None and abs(want[0] - 0.5) > 0.1         # an off-centre click, so the test can tell it apart from the default
    QTest.mouseClick(win.view, Qt.LeftButton, Qt.NoModifier, pos)
    assert pump(lambda: abs(cam.af_point[0] - want[0]) < 1e-6 and abs(cam.af_point[1] - want[1]) < 1e-6)
    assert pump(lambda: "touch AF at" in win.console.log.toPlainText())
    assert win.view.focus_mark is not None
    win.view.grab()                                              # the marker paints
    win.console.log.clear()                                      # switched off: clicks do nothing
    win.focus_chk.setChecked(False)
    QTest.mouseClick(win.view, Qt.LeftButton, Qt.NoModifier, QPoint(50, 50))
    pump(lambda: False, timeout=0.3)
    assert "touch AF" not in win.console.log.toPlainText()


def test_click_needs_live_view(win):
    win.view.clicked.emit(0.4, 0.4)                              # live view is off: ignored
    assert pump(lambda: False, timeout=0.3) is False
    assert "touch AF" not in win.console.log.toPlainText()


def test_image_to_widget_inverts_widget_to_image_even_when_zoomed(win):
    from PySide6.QtCore import QPointF
    win.live_btn.click()
    assert pump(lambda: win.view.image is not None)
    for zoom, centre in ((1.0, (0.5, 0.5)), (3.0, (0.3, 0.6))):
        win.view.zoom = zoom
        win.view.center = QPointF(*centre)
        p = QPointF(win.view.width() * 0.5, win.view.height() * 0.5)
        at = win.view.widget_to_image(p)
        back = win.view.image_to_widget(*at)
        assert back is not None and abs(back.x() - p.x()) < 1.0 and abs(back.y() - p.y()) < 1.0
    win.view.zoom = 8.0
    win.view.center = QPointF(0.9, 0.9)
    assert win.view.image_to_widget(0.1, 0.1) is None            # outside the zoomed window: no marker


def test_errors_surface_in_the_console_tab_and_status_bar(tmp_path):
    w = MainWindow(QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat))
    w._sim_factory = lambda: SimulatedCamera(fps=300, fail_after=0)      # every live view frame fails
    w.show()
    w.source_combo.setCurrentIndex(w.source_combo.findData("sim"))
    w.toggle_connection()
    assert pump(lambda: w.connected and w.settings)
    w.tabs.setCurrentIndex(0)                                            # looking at the Shots tab
    w.live_btn.click()
    assert pump(lambda: w.tabs.currentWidget() is w.console)
    assert "link lost" in w.statusBar().currentMessage()
    w.close()


def test_watchdog_explains_a_silent_live_view(tmp_path, monkeypatch):
    import cameradeck.mainwindow as mw
    monkeypatch.setattr(mw.QTimer, "singleShot", staticmethod(lambda ms, fn: fn()))   # fire the 6 s watchdog at once
    w = MainWindow(QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat))

    class Silent(SimulatedCamera):
        def preview(self):
            import time
            time.sleep(30)                                               # a camera that never answers

    w._sim_factory = lambda: Silent()
    w.show()
    w.source_combo.setCurrentIndex(w.source_combo.findData("sim"))
    w.toggle_connection()
    assert pump(lambda: w.connected)
    w.live_btn.click()
    pump(lambda: False, timeout=0.2)
    assert "no live view frame" in w.console.log.toPlainText()
    assert "journalctl" in w.console.log.toPlainText() and "No live view frames yet" in w.view.placeholder
    w.cam._stop.set()
    w.close()


def _edge_image(blur: int, w: int = 960, h: int = 640):
    import numpy as np
    x = np.zeros(w, dtype=np.float32)
    x[w // 2:] = 200.0
    if blur:
        k = np.ones(blur, dtype=np.float32) / blur
        x = np.convolve(np.pad(x, blur, mode="edge"), k, mode="same")[blur:-blur]
    row = np.clip(x + 30, 0, 255).astype(np.uint8)
    return np.repeat(np.repeat(row[None, :, None], h, 0), 3, 2)


def test_peaking_separates_sharp_from_blurred_edges():
    from cameradeck.liveview import peaking_mask
    sharp = peaking_mask(_edge_image(0)).sum()
    assert sharp > 500                                   # the sharp edge is flagged
    assert peaking_mask(_edge_image(3)).sum() < sharp * 0.1     # slight defocus (3 px ramp) is not
    assert peaking_mask(_edge_image(8)).sum() == 0       # strong defocus is not
    flat = _edge_image(0) * 0 + 100
    assert peaking_mask(flat).sum() == 0                 # no contrast, no peaking


def test_peaking_speed():
    import time
    from cameradeck.liveview import peaking_mask
    img = _edge_image(0)
    t = time.perf_counter()
    for _ in range(5):
        peaking_mask(img)
    assert (time.perf_counter() - t) / 5 < 0.15
