from PySide6.QtWidgets import QApplication

from cameradeck.timelapse import Intervalometer
from helpers import pump


def make():
    QApplication.instance() or QApplication([])
    t = Intervalometer()
    ev = {"shoot": 0, "skipped": [], "fin": []}
    t.shoot.connect(lambda: ev.__setitem__("shoot", ev["shoot"] + 1))
    t.skipped.connect(ev["skipped"].append)
    t.finished.connect(ev["fin"].append)
    return t, ev


def test_runs_count_shots_then_completes():
    t, ev = make()
    t.shoot.connect(t.shot_done)                     # an instantaneous camera
    t.start(0.5, 3)
    assert pump(lambda: ev["fin"], timeout=5)
    assert ev["shoot"] == 3 and ev["fin"] == ["completed"] and t.done == 3


def test_busy_camera_skips_instead_of_queueing():
    t, ev = make()
    t.set_busy(True)
    t.start(0.5, 0)
    assert pump(lambda: len(ev["skipped"]) >= 2, timeout=5)
    assert ev["shoot"] == 0
    t.stop()
    assert ev["fin"] == ["stopped"] and not t.running


def test_failed_shots_still_end_the_sequence():
    t, ev = make()
    t.shoot.connect(t.shot_failed)
    t.start(0.5, 2)
    assert pump(lambda: ev["fin"], timeout=5)
    assert ev["shoot"] == 2 and t.done == 0


def test_start_delay():
    t, ev = make()
    t.start(0.5, 1, start_delay=0.6)
    assert not pump(lambda: ev["shoot"], timeout=0.4)
    assert pump(lambda: ev["shoot"], timeout=3)
    t.stop()
