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


# ---------------------------------------------------------------------------------------------------- sidebar layout
def test_sidebar_switches_the_pages_of_the_right_hand_panel(win):
    from cameradeck.mainwindow import NAV
    assert win.inspector.count() == len(NAV) == len(win.nav)
    assert win.inspector.currentIndex() == 0 and win.nav["capture"].isChecked()
    for i, (key, _l, _i) in enumerate(NAV):
        win.nav[key].click()
        assert win.inspector.currentIndex() == i and win.nav[key].isChecked()
    assert win.rows["iso"].isVisibleTo(win.inspector.widget(1)) and win.tl_btn.isVisibleTo(win.inspector.widget(2))
    assert win.br_btn.isVisibleTo(win.inspector.widget(3)) and win.bird_chk.isVisibleTo(win.inspector.widget(4))


def test_pages_that_need_a_camera_are_greyed_out_until_connected(win):
    from cameradeck.mainwindow import NEEDS_CAMERA
    assert all(win.nav[k].isEnabled() for k in NEEDS_CAMERA) and win.nav["capture"].isEnabled()
    win.nav["birds"].click()
    win.toggle_connection()                                    # disconnect
    assert pump(lambda: win.view_stack.currentWidget() is win.empty)                 # wait for the GUI, not just the worker
    assert not any(win.nav[k].isEnabled() for k in NEEDS_CAMERA) and win.nav["capture"].isEnabled()
    assert win.inspector.currentIndex() == 0 and win.nav["capture"].isChecked()       # moved off a page that needs the camera


def test_not_connected_panel_replaces_the_live_view_and_explains_the_failure(win):
    assert win.view_stack.currentWidget() is win.view
    win.toggle_connection()
    assert pump(lambda: win.view_stack.currentWidget() is win.empty)
    assert win.empty.title.text() == "Camera not connected"
    win._on_disconnected("the bridge answers, but it has no camera: no camera found on USB: plug it in")
    assert win.empty.title.text() == "Connection failed" and win.empty.retry_btn.text() == "Retry"
    texts = [w.text() for w in win.empty.card.findChildren(type(win.empty.title))]
    assert any("sees no camera" in t for t in texts) and any(t == "✓" for t in texts)
    assert win.error_bar.isVisibleTo(win) and "no camera" in win.error_bar.text()
    assert win.tabs.currentWidget() is win.console                                   # the log is in front, like in the design
    assert not win.live_btn.isEnabled() and not win.shoot_btn.isEnabled()


def test_empty_state_plans_for_each_source_and_error():
    from cameradeck.widgets import EmptyState
    kinds = lambda src, why: [k for _b, k, _t in EmptyState.plan(src, why)]
    assert kinds("usb", "") == ["todo"] * 3 and kinds("bridge", "") == ["todo"] * 3
    assert kinds("bridge", "bridge answers, but it has no camera") == ["ok", "bad", "todo"]
    assert kinds("bridge", "bridge x:8080 unreachable: timed out")[0] == "bad"
    assert "token" in EmptyState.plan("bridge", "bridge refused the token")[0][2]


def test_lcd_readouts_follow_the_camera_and_use_readable_values(win):
    assert win.lcd.vals["shutter"].text() == "1/125" and win.lcd.vals["iso"].text() == "400" and win.lcd.vals["aperture"].text() == "5.6"
    win.rows["iso"].plus.click()
    assert pump(lambda: win.lcd.vals["iso"].text() == "800")
    win.toggle_connection()
    assert pump(lambda: all(v.text() == "—" for v in win.lcd.vals.values()))                       # no stale values after disconnecting


def test_bird_detections_are_listed_newest_first_and_open_the_folder(win, tmp_path, monkeypatch):
    import datetime
    from PySide6.QtGui import QColor, QImage
    from cameradeck.birds import Detection
    frame = QImage(320, 213, QImage.Format_RGB32)
    frame.fill(QColor("#335577"))
    for sec in (10, 20, 30):
        win._add_bird_item(frame, Detection(0.2, 0.2, 0.6, 0.6, 0.8), datetime.datetime(2026, 1, 1, 12, 0, sec), f"/x/bird_{sec}.jpg")
    assert win.bird_list.count() == 3 and "12:00:30" in win.bird_list.item(0).text() and "bird_30.jpg" in win.bird_list.item(0).text()
    for i in range(60):
        win._add_bird_item(frame, Detection(0.2, 0.2, 0.6, 0.6, 0.8), datetime.datetime(2026, 1, 1, 13, 0, 0), None)
    assert win.bird_list.count() == 50                                               # the list is bounded
    opened = []
    from cameradeck import mainwindow
    monkeypatch.setattr(mainwindow.QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url.toLocalFile()) or True))
    win.bird_dir = str(tmp_path / "newbirds")
    win.bird_open_btn.click()
    assert opened == [str(tmp_path / "newbirds")] and os.path.isdir(tmp_path / "newbirds")


def test_bird_sliders_and_value_boxes_stay_in_step(win):
    from PySide6.QtWidgets import QSlider
    slider = win.bird_conf.parentWidget().findChildren(QSlider)[0]
    slider.setValue(55)
    assert win.bird_conf.value() == 55
    win.bird_conf.setValue(80)
    assert slider.value() == 80
    area = win.bird_area.parentWidget().findChildren(QSlider)[1]
    area.setValue(25)                                                               # tenths of a percent
    assert win.bird_area.value() == 2.5
    win.bird_area.setValue(0.7)
    assert area.value() == 7


# ---------------------------------------------------------------------------------------------------- viewfinder mode
def test_viewfinder_hides_the_chrome_shows_the_hud_and_restores_everything(win):
    chrome = [win.toolbar, win.side, win.panel, win.tabs, win.control_bar, win.view_controls_w]
    assert all(not w.isHidden() for w in chrome)
    margins = win.centre_layout.contentsMargins()
    win.set_viewfinder(True)
    assert win.vf.active and win.view.hud_mode and win.live_btn.isChecked()
    assert all(w.isHidden() for w in chrome) and win.isFullScreen()
    assert all(not w.isHidden() for w in (win.vf.shutter, win.vf.af_btn, win.vf.strip, win.vf.exit_btn, *win.vf.tools.values()))
    assert win.centre_layout.contentsMargins().left() == 0
    win.set_viewfinder(False)
    assert not win.vf.active and not win.view.hud_mode and not win.isFullScreen()
    assert all(not w.isHidden() for w in chrome) and win.centre_layout.contentsMargins() == margins
    assert all(w.isHidden() for w in win.vf.widgets)


def test_viewfinder_needs_a_connection_and_ends_with_it(win):
    win.set_viewfinder(True)
    win.toggle_connection()
    assert pump(lambda: not win.vf.active)                       # disconnecting leaves the mode by itself
    assert not win.isFullScreen() and not win.toolbar.isHidden()
    win.set_viewfinder(True)
    assert not win.vf.active                                     # not connected: nothing happens


def test_viewfinder_controls_work_and_stay_in_step_with_the_normal_ones(win, monkeypatch):
    calls = []
    win.cam.capture = lambda dest: calls.append(("capture", dest))
    win.cam.autofocus = lambda: calls.append("af")
    win.set_viewfinder(True)
    win.vf.shutter.click()
    win.vf.af_btn.click()
    assert calls == [("capture", win._dest()), "af"]
    hist = win.hist_chk.isChecked()
    win.vf.tools["hist"].click()
    assert win.hist_chk.isChecked() == (not hist) and win.vf.tools["hist"].isChecked() == (not hist)
    win.peak_chk.setChecked(True)                                # changed elsewhere: the round button follows
    assert win.vf.tools["peak"].isChecked()
    g = win.grid_combo.currentIndex()
    win.vf.tools["grid"].click()
    assert win.grid_combo.currentIndex() == (g + 1) % win.grid_combo.count()
    win.shooting = True
    win._refresh_ui()
    assert not win.vf.shutter.isEnabled()                        # busy camera: no second shot
    win.shooting = False
    win.set_viewfinder(False)


def test_viewfinder_exposure_strip_shows_values_and_offers_the_other_choices(win, monkeypatch):
    from PySide6.QtWidgets import QMenu
    win.set_viewfinder(True)
    assert [b.value for b in win.vf.exposure.values()] == ["1/125", "5.6", "400", "0"]
    assert win.vf.exposure["shutter"].isEnabled()                  # the simulator is in M: all four can be changed
    menus = []
    monkeypatch.setattr(QMenu, "popup", lambda self, pos=None: menus.append(self))
    sets = []
    win.cam.set_setting = lambda k, v: sets.append((k, v))
    win.vf.exposure["iso"].click()
    assert len(menus) == 1 and [a.text() for a in menus[0].actions()][:3] == ["100", "200", "400"]
    assert [a.text() for a in menus[0].actions() if a.isChecked()] == ["400"]
    menus[0].actions()[3].trigger()                               # 800
    assert sets == [("iso", "800")]
    win.set_viewfinder(False)


def test_viewfinder_layout_has_no_overlaps_in_a_narrow_and_a_wide_window(win):
    from PySide6.QtCore import QRect
    win.bird_chk.setChecked(True)
    win.set_viewfinder(True)
    for w_, h_ in ((800, 800), (1440, 900), (1920, 1080)):
        win.view.resize(w_, h_)
        win.vf.reposition()
        v = QRect(0, 0, w_, h_)
        boxes = {"strip": win.vf.strip, "bird": win.vf.bird_chip, "shutter": win.vf.shutter, "af": win.vf.af_btn, "status": win.vf.status}
        geo = {k: b.geometry() for k, b in boxes.items()}
        assert all(v.contains(g) for g in geo.values()), (w_, geo)
        for a, b in (("strip", "bird"), ("strip", "shutter"), ("bird", "shutter"), ("af", "shutter")):
            assert not geo[a].intersects(geo[b]), (w_, a, b, geo)
    win.view.grab()                                               # painting the viewfinder state must not raise
    win.set_viewfinder(False)
