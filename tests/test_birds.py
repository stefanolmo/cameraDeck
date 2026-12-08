"""Bird watch: detector decoding, trigger logic, the date/time stamped detection picture, the watcher thread and the whole chain in the app."""
import datetime
import glob
import os
import time

import numpy as np
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QMessageBox

from cameradeck import birds, sound, theme
from cameradeck.birds import BIRD_CLASS, BirdTrigger, Detection, DetectorUnavailable, YoloxDetector, focus_point, nms
from cameradeck.birdwatch import BirdConfig, BirdWatcher, render_detection, save_detection, scale_for_detector
from cameradeck.mainwindow import MainWindow
from cameradeck.simulator import SimulatedCamera
from helpers import pump


# ---------------------------------------------------------------------------------------------------- detector decoding
class FakeSession:
    """Stands in for onnxruntime: returns a raw YOLOX output with chosen cells set."""

    def __init__(self, cells):
        self.cells = cells                     # list of (index, dx, dy, log_w, log_h, obj, bird_score, other_class_score)
        self.fed = None

    def get_inputs(self):
        class I:
            name = "images"
        return [I()]

    def run(self, _names, feed):
        self.fed = feed["images"]
        out = np.zeros((1, 3549, 85), dtype=np.float32)
        out[:, :, 4] = 0.0
        for idx, dx, dy, lw, lh, obj, bird, other in self.cells:
            out[0, idx, :4] = (dx, dy, lw, lh)
            out[0, idx, 4] = obj
            out[0, idx, 5 + BIRD_CLASS] = bird
            out[0, idx, 5] = other             # class 0 = person
        return [out]


def test_decoding_maps_a_cell_back_to_frame_fractions():
    gx, gy = 10, 20                            # stride-8 grid cell: centre at ((10+.5)*8, (20+.5)*8) = (84, 164) in the 416 canvas
    sess = FakeSession([(gy * 52 + gx, 0.5, 0.5, np.log(40 / 8), np.log(30 / 8), 0.9, 0.9, 0.0)])
    det = YoloxDetector(session=sess)
    img = np.zeros((277, 416, 3), np.uint8)    # a 3:2 frame already scaled to fit 416
    res = det.detect(img, 0.4)
    assert len(res) == 1
    d = res[0]
    assert d.score == pytest.approx(0.81, abs=1e-3)
    assert (d.x1, d.x2) == pytest.approx(((84 - 20) / 416, (84 + 20) / 416), abs=1e-4)
    assert (d.y1, d.y2) == pytest.approx(((164 - 15) / 277, min(1.0, (164 + 15) / 277)), abs=1e-4)
    assert sess.fed.shape == (1, 3, 416, 416) and sess.fed.dtype == np.float32


def test_network_gets_bgr_0_255_padded_with_114():
    sess = FakeSession([])
    img = np.zeros((100, 200, 3), np.uint8)
    img[:, :, 0] = 255                          # pure red in RGB
    YoloxDetector(session=sess).detect(img)
    x = sess.fed[0]
    assert x[2, 0, 0] == 255 and x[0, 0, 0] == 0          # BGR order: red ends up in channel 2
    assert x[0, 150, 300] == 114 and x[0, 50, 100] == 0   # padding value outside the image, none inside


def test_other_classes_and_low_scores_are_ignored_and_duplicates_merged():
    cells = [(5 * 52 + 5, 0.5, 0.5, np.log(5), np.log(5), 0.9, 0.0, 0.95),        # a person, not a bird
             (7 * 52 + 7, 0.5, 0.5, np.log(5), np.log(5), 0.3, 0.3, 0.0),         # 0.09: too weak
             (20 * 52 + 20, 0.5, 0.5, np.log(6), np.log(6), 0.9, 0.9, 0.0),       # bird
             (20 * 52 + 21, 0.5, 0.5, np.log(6), np.log(6), 0.8, 0.8, 0.0)]       # same bird, neighbouring cell
    res = YoloxDetector(session=FakeSession(cells)).detect(np.zeros((277, 416, 3), np.uint8), 0.4)
    assert len(res) == 1 and res[0].score == pytest.approx(0.81, abs=1e-3)


def test_nms_keeps_the_best_of_overlapping_boxes_and_distant_ones():
    boxes = np.array([[0, 0, 10, 10], [1, 1, 11, 11], [50, 50, 60, 60]], dtype=np.float32)
    assert nms(boxes, np.array([0.6, 0.9, 0.7], dtype=np.float32)) == [1, 2]


def test_missing_model_or_onnxruntime_gives_actionable_messages(tmp_path):
    with pytest.raises(DetectorUnavailable, match="not found.*Download model|Download model"):
        YoloxDetector(model_path=str(tmp_path / "nope.onnx"))


def _real_images():
    folder = os.environ.get("CAMERADECK_TEST_IMAGES") or os.path.join(os.path.dirname(__file__), "data")
    return sorted(p for ext in ("jpg", "jpeg", "png", "webp") for p in glob.glob(os.path.join(folder, f"*.{ext}")))


@pytest.mark.parametrize("path", _real_images() or [None])
def test_real_photos_of_birds_are_recognised(path):
    """Every image in tests/data (or CAMERADECK_TEST_IMAGES) shows a bird. Skipped without the model, onnxruntime or images."""
    if path is None:
        pytest.skip("no test photos (put photos of birds in tests/data)")
    model = os.environ.get("CAMERADECK_TEST_MODEL") or birds.default_model_path()
    try:
        det = YoloxDetector(model_path=model)
    except DetectorUnavailable as e:
        pytest.skip(str(e))
    img = QImage(path)
    assert not img.isNull()
    res = det.detect(scale_for_detector(img), 0.3)
    assert res, f"no bird found in {os.path.basename(path)}"
    best = max(res, key=lambda d: d.score)
    assert best.score >= 0.4 and 0.02 < best.area < 1.0
    assert 0 <= best.x1 < best.x2 <= 1 and 0 <= best.y1 < best.y2 <= 1


def test_robin_photo_best_detection_is_the_bird_and_the_pale_branch_stays_below_the_default_threshold():
    """tests/data/images.webp: a robin on a branch. The detector also boxes the dead branch at top left (score ~0.64): that is why the
    default minimum certainty is 70 %, and the trigger must pick the robin."""
    path = os.path.join(os.path.dirname(__file__), "data", "images.webp")
    model = os.environ.get("CAMERADECK_TEST_MODEL") or birds.default_model_path()
    if not os.path.isfile(path):
        pytest.skip("robin photo not present")
    try:
        det = YoloxDetector(model_path=model)
    except DetectorUnavailable as e:
        pytest.skip(str(e))
    res = det.detect(scale_for_detector(QImage(path)), 0.3)
    best = max(res, key=lambda d: d.score)
    assert best.score > 0.8 and best.x1 < 0.39 < best.x2 and best.y1 < 0.36 < best.y2          # the robin's eye lies inside its box
    assert all(d is best or d.score < 0.7 for d in res)                                        # nothing else passes the default 70 %
    t = BirdTrigger(confirm=1, cooldown=1)
    fired = t.update(res, 0)
    assert fired is best
    assert BirdConfig().conf == 0.70
    branch_only = [d for d in res if d is not best]
    assert BirdTrigger(confirm=1, cooldown=1).update(branch_only, 0) is None                    # a frame with only the branch: no alarm


def test_a_frame_without_birds_gives_nothing_with_the_real_model():
    model = os.environ.get("CAMERADECK_TEST_MODEL") or birds.default_model_path()
    try:
        det = YoloxDetector(model_path=model)
    except DetectorUnavailable as e:
        pytest.skip(str(e))
    assert det.detect(np.full((277, 416, 3), 90, np.uint8), 0.3) == []


# ---------------------------------------------------------------------------------------------------- trigger and focus point
def D(score=0.8, area=0.1):
    s = area ** 0.5
    return Detection(0.2, 0.2, 0.2 + s, 0.2 + s, score)


def test_trigger_needs_consecutive_frames_then_cools_down():
    t = BirdTrigger(confirm=3, cooldown=10, min_score=0.5, min_area=0.01)
    assert t.update([D()], 0) is None and t.update([D()], 1) is None
    best = t.update([D(0.9)], 2)
    assert best is not None and best.score == 0.9
    for now in (3, 5, 11.9):
        assert t.update([D()], now) is None                    # cooling down
    assert t.update([D()], 12.5) is None and t.update([D()], 13) is None
    assert t.update([D()], 13.5) is not None                   # fires again after the pause and 3 new frames


def test_one_frame_glitches_and_weak_or_tiny_birds_do_not_fire():
    t = BirdTrigger(confirm=2, cooldown=1, min_score=0.5, min_area=0.01)
    assert t.update([D()], 0) is None
    assert t.update([], 1) is None                             # the bird vanished: streak reset
    assert t.update([D()], 2) is None
    assert t.update([D(score=0.3)], 3) is None and t.update([D(area=0.001)], 4) is None


def test_focus_points():
    d = Detection(0.2, 0.4, 0.6, 0.8, 0.9)
    assert focus_point(d, "camera") is None and focus_point(d, "off") is None
    assert focus_point(d, "center") == pytest.approx((0.4, 0.6))
    assert focus_point(d, "head") == pytest.approx((0.4, 0.5))     # upper quarter of the box


# ---------------------------------------------------------------------------------------------------- the stamped picture
def test_detection_picture_has_date_time_and_goes_to_its_own_folder(tmp_path):
    frame = QImage(640, 427, QImage.Format_RGB32)
    frame.fill(QColor("#336699"))
    when = datetime.datetime(2026, 12, 9, 14, 3, 22, 481000)
    folder = tmp_path / "Birds" / "nested"                      # created on demand
    path = save_detection(str(folder), frame, [Detection(0.3, 0.3, 0.6, 0.7, 0.87)], when)
    assert os.path.basename(path) == "bird_20261209_140322_481.jpg" and os.path.getsize(path) > 2000
    saved = QImage(path)
    assert (saved.width(), saved.height()) == (640, 427)
    band = saved.copy(0, 427 - 40, 300, 40)                     # the bottom-left band carries the text on a dark background
    assert any(band.pixelColor(x, y).lightness() > 200 for x in range(0, 300, 2) for y in range(0, 40))
    assert saved.pixelColor(630, 5).blue() > 120                # the rest of the picture is untouched
    again = save_detection(str(folder), frame, [], when)        # same millisecond: never overwrites
    assert again != path and os.path.exists(path) and os.path.exists(again)


def test_stamp_text_changes_with_the_time():
    frame = QImage(640, 427, QImage.Format_RGB32)
    frame.fill(QColor("#336699"))
    a = render_detection(frame, [], datetime.datetime(2026, 1, 1, 10, 0, 0), False)
    b = render_detection(frame, [], datetime.datetime(2026, 1, 1, 10, 0, 1), False)
    assert a != b and a.size() == frame.size()


# ---------------------------------------------------------------------------------------------------- the watcher thread
class FakeDetector:
    def __init__(self, dets=None, fail=False):
        self.dets, self.fail, self.calls = dets if dets is not None else [Detection(0.3, 0.3, 0.6, 0.7, 0.9)], fail, 0

    def detect(self, rgb, conf=0.4):
        self.calls += 1
        if self.fail:
            raise RuntimeError("boom")
        assert rgb.dtype == np.uint8 and max(rgb.shape[:2]) <= 416
        return list(self.dets)


def _frame():
    img = QImage(960, 640, QImage.Format_RGB32)
    img.fill(QColor("#556677"))
    return img


def test_watcher_reports_detections_and_triggers_once(qtbot=None):
    w = BirdWatcher(lambda: FakeDetector())
    w.configure(BirdConfig(conf=0.4, confirm=2, cooldown=30))
    got, trig = [], []
    w.detections.connect(got.append)
    w.triggered.connect(lambda f, d, t: trig.append((f.width(), d.score, t)))
    w.start()
    end = time.time() + 5
    while time.time() < end and not trig:
        w.submit(_frame())
        pump(lambda: False, timeout=0.05)
    assert trig and trig[0][0] == 960 and trig[0][1] == 0.9 and isinstance(trig[0][2], datetime.datetime)
    n = len(trig)
    for _ in range(20):
        w.submit(_frame())
        pump(lambda: False, timeout=0.05)
    assert len(trig) == n                                       # cooldown: one bird, one trigger
    assert got and got[0][0].score == 0.9
    w.stop()
    assert not w.running


def test_watcher_missing_model_is_reported_and_a_failing_detector_does_not_kill_it():
    def no_model():
        raise DetectorUnavailable("detection model not found")
    w = BirdWatcher(no_model)
    errs = []
    w.error.connect(errs.append)
    w.start()
    assert pump(lambda: errs == ["detection model not found"]) and not w.running

    bad = BirdWatcher(lambda: FakeDetector(fail=True))
    errs2 = []
    bad.error.connect(errs2.append)
    bad.start()
    end = time.time() + 5
    while time.time() < end and not errs2:
        bad.submit(_frame())
        pump(lambda: False, timeout=0.05)
    assert errs2 and "boom" in errs2[0] and bad.running
    bad.stop()


# ---------------------------------------------------------------------------------------------------- sound
def test_alarm_wav_is_valid_and_player_is_found_or_skipped(tmp_path, monkeypatch):
    import wave
    p = sound.make_alarm_wav(str(tmp_path / "a.wav"))
    with wave.open(p) as w:
        assert w.getnchannels() == 1 and w.getframerate() == sound.RATE and 0.6 < w.getnframes() / sound.RATE < 1.2
    monkeypatch.setattr(sound.shutil, "which", lambda exe: "/usr/bin/" + exe if exe == "aplay" else None)
    monkeypatch.setattr(sound.sys, "platform", "linux")
    assert sound.player_command(p) == ["aplay", "-q", p]
    started = []
    monkeypatch.setattr(sound.subprocess, "Popen", lambda cmd, **k: started.append(cmd))
    assert sound.play(p) and started == [["aplay", "-q", p]]
    monkeypatch.setattr(sound.shutil, "which", lambda exe: None)
    assert sound.player_command(p) is None


# ---------------------------------------------------------------------------------------------------- the model download
def test_model_download_checks_the_checksum(tmp_path):
    import hashlib
    import http.server
    import threading
    payload = b"fake-model" * 1000

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/m.onnx"
    seen = []
    dest = str(tmp_path / "models" / "m.onnx")
    ok = birds.download_model(dest, lambda a, t: seen.append((a, t)), url, hashlib.sha256(payload).hexdigest())
    assert ok == dest and open(dest, "rb").read() == payload and seen[-1][0] == len(payload)
    other = str(tmp_path / "models" / "bad.onnx")
    with pytest.raises(DetectorUnavailable, match="checksum"):
        birds.download_model(other, None, url, "0" * 64)
    assert not os.path.exists(other) and not [f for f in os.listdir(tmp_path / "models") if f.endswith(".part")]
    srv.shutdown()


# ---------------------------------------------------------------------------------------------------- the whole chain in the app
@pytest.fixture
def win(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.STYLESHEET)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(sound, "play", lambda path=None: played.append(path) or True)
    played.clear()
    w = MainWindow(QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat))
    w._sim_factory = lambda: SimulatedCamera(fps=300)
    w._bird_factory = lambda: FakeDetector()
    w.save_dir = str(tmp_path / "pics")
    w.bird_dir = str(tmp_path / "birds")
    w.show()
    w.source_combo.setCurrentIndex(w.source_combo.findData("sim"))
    w.toggle_connection()
    assert pump(lambda: w.connected and w.settings)
    yield w
    w.close()


played: list = []


def test_bird_chain_saves_picture_sounds_focuses_and_shoots_without_downloading(win, tmp_path):
    cam_calls = []
    win.cam.autofocus = lambda: cam_calls.append("af")
    win.cam.capture = lambda dest: cam_calls.append(("capture", dest))
    win.download_chk.setChecked(False)                          # the camera's pictures stay on the card...
    win.bird_cool.setValue(2)
    win.bird_chk.setChecked(True)
    assert win.live_btn.isChecked()                             # detection switches the live view on
    assert pump(lambda: win.bird_count >= 1, timeout=10)
    assert pump(lambda: played != [] and cam_calls != [])
    pics = sorted(os.listdir(tmp_path / "birds"))
    assert pics and pics[0].startswith("bird_") and pics[0].endswith(".jpg")      # ...but the detection picture is always saved
    assert QImage(str(tmp_path / "birds" / pics[0])).width() == 960
    assert cam_calls[0] == "af" and cam_calls[1] == ("capture", None)             # focus first, then the shot, kept on the card
    assert not os.path.exists(tmp_path / "pics")                                  # nothing was downloaded
    assert "bird detected" in win.console.log.toPlainText() and "Last bird" in win.bird_status.text()
    win.bird_chk.setChecked(False)
    assert not win.birds.running


def test_bird_options_are_respected(win):
    calls = []
    win.cam.autofocus = lambda: calls.append("af")
    win.cam.focus_at = lambda x, y: calls.append(("focus_at", round(x, 2), round(y, 2)))
    win.cam.capture = lambda dest: calls.append(("capture", dest))
    win.bird_sound_chk.setChecked(False)
    win.bird_shoot_chk.setChecked(True)
    win.bird_shots.setValue(3)
    win.bird_focus.setCurrentIndex(win.bird_focus.findData("head"))
    win.bird_cool.setValue(60)
    win.bird_chk.setChecked(True)
    assert pump(lambda: len(calls) >= 4, timeout=10)
    assert calls[0] == ("focus_at", 0.45, 0.4)                 # head estimate: upper quarter of the fake box (0.3..0.6, 0.3..0.7)
    assert calls[1:4] == [("capture", win._dest())] * 3 and not played
    win.bird_chk.setChecked(False)
    calls.clear()
    win.bird_focus.setCurrentIndex(win.bird_focus.findData("off"))
    win.bird_shoot_chk.setChecked(False)
    win.bird_sound_chk.setChecked(True)
    win.bird_chk.setChecked(True)
    assert pump(lambda: played != [], timeout=10) and calls == []   # sound only: no focus, no shot


def test_busy_camera_skips_focus_and_shot_but_still_saves_the_picture(win, tmp_path):
    calls = []
    win.cam.autofocus = lambda: calls.append("af")
    win.cam.capture = lambda dest: calls.append("shot")
    win.shooting = True
    win.bird_chk.setChecked(True)
    assert pump(lambda: os.path.isdir(tmp_path / "birds") and os.listdir(tmp_path / "birds"), timeout=10)
    assert calls == [] and "camera was busy" in win.console.log.toPlainText()
    win.bird_chk.setChecked(False)
    win.shooting = False


def test_bird_watch_needs_live_view_connection_model_and_stops_with_them(win, tmp_path):
    win.bird_chk.setChecked(True)
    assert win.bird_chk.isChecked()
    win.live_btn.click()                                        # live view off -> nothing to watch
    assert not win.bird_chk.isChecked() and not win.birds.running
    win._bird_factory = None
    win.bird_chk.setChecked(True)                               # real detector, but no model on this machine
    assert not win.bird_chk.isChecked()
    assert ("onnxruntime" in win.bird_status.text() or "model" in win.bird_status.text())


def test_bird_preferences_persist(tmp_path):
    qs = QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat)
    w = MainWindow(qs)
    w.bird_conf.setValue(65)
    w.bird_cool.setValue(45)
    w.bird_focus.setCurrentIndex(w.bird_focus.findData("center"))
    w.bird_shots.setValue(4)
    w.bird_dir = str(tmp_path / "mybirds")
    w._save_prefs()
    w.close()
    w2 = MainWindow(QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat))
    assert (w2.bird_conf.value(), w2.bird_cool.value(), w2.bird_focus.currentData(), w2.bird_shots.value()) == (65, 45, "center", 4)
    assert w2.bird_dir == str(tmp_path / "mybirds") and str(tmp_path / "mybirds") in w2.bird_dir_label.text()
    w2.close()


# ---------------------------------------------------------------------------------------------------- keeping the computer awake
def test_sleep_guard_commands_and_release_on_linux(monkeypatch):
    from cameradeck import sleepguard
    monkeypatch.setattr(sleepguard.sys, "platform", "linux")
    monkeypatch.setattr(sleepguard.shutil, "which", lambda e: "/usr/bin/" + e if e in ("gnome-session-inhibit", "systemd-inhibit") else None)
    started, killed = [], []

    class P:
        def __init__(self, cmd, **kw):
            self.cmd, self.kw, self.pid = cmd, kw, 4000 + len(started)
            started.append(self)
    monkeypatch.setattr(sleepguard.subprocess, "Popen", P)
    monkeypatch.setattr(sleepguard.os, "killpg", lambda pid, sig: killed.append(pid))
    g = sleepguard.SleepGuard()
    assert g.acquire() and g.active
    assert [p.cmd[0] for p in started] == ["gnome-session-inhibit", "systemd-inhibit"]
    assert "suspend:idle" in started[0].cmd and "--what=idle:sleep" in started[1].cmd
    assert all(p.kw["start_new_session"] and p.cmd[-1] == str(os.getpid()) for p in started)    # watches this process's pid
    assert g.acquire() and len(started) == 2                    # a second call does not start more
    g.release()
    assert sorted(killed) == [4000, 4001] and not g.active
    g.release()                                                 # releasing twice is harmless


def test_sleep_guard_never_raises_and_reports_when_nothing_works(monkeypatch):
    from cameradeck import sleepguard
    monkeypatch.setattr(sleepguard.sys, "platform", "linux")
    monkeypatch.setattr(sleepguard.shutil, "which", lambda e: None)
    assert sleepguard.SleepGuard().acquire() is False           # no tool on this system
    monkeypatch.setattr(sleepguard.shutil, "which", lambda e: "/usr/bin/" + e)
    monkeypatch.setattr(sleepguard.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("no exec")))
    assert sleepguard.SleepGuard().acquire() is False
    monkeypatch.setattr(sleepguard.sys, "platform", "darwin")
    assert sleepguard.SleepGuard().commands() == [["caffeinate", "-i", "-s", "-w", str(os.getpid())]]


@pytest.mark.skipif(not __import__("shutil").which("systemd-inhibit"), reason="needs systemd-inhibit")
def test_sleep_guard_really_blocks_and_releases_with_systemd():
    """With the real tool: the inhibitor shows up in `systemd-inhibit --list` while held, and is gone after release."""
    import subprocess
    from cameradeck.sleepguard import SleepGuard
    g = SleepGuard()
    if not g.acquire():
        pytest.skip("cannot start systemd-inhibit here")
    try:
        time.sleep(1.0)
        listing = subprocess.run(["systemd-inhibit", "--list", "--no-pager"], capture_output=True, text=True).stdout
        if "Camera Deck" not in listing:
            pytest.skip("no logind in this environment")
    finally:
        g.release()
    time.sleep(1.0)
    after = subprocess.run(["systemd-inhibit", "--list", "--no-pager"], capture_output=True, text=True).stdout
    assert "Camera Deck" not in after


def test_bird_watch_holds_the_computer_awake_only_while_it_runs(win, monkeypatch):
    events = []

    class G:
        def acquire(self): events.append("acquire"); return True
        def release(self): events.append("release")
    win.sleep_guard = G()
    win.bird_chk.setChecked(True)
    assert events == ["acquire"]
    win.bird_chk.setChecked(False)
    assert events[-1] == "release"
    win.bird_chk.setChecked(True)
    win._on_bird_error("detector crashed")                      # an error also lets the computer sleep again
    assert events[-1] == "release" and not win.bird_chk.isChecked()
    win.bird_chk.setChecked(True)
    win.toggle_connection()                                     # disconnecting turns the watch (and the guard) off
    assert pump(lambda: events[-1] == "release")                # wait for the GUI to handle the disconnect, not just the worker
    win.bird_chk.setChecked(False)
