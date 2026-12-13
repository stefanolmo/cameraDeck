import os

import pytest
from PySide6.QtWidgets import QApplication

from cameradeck.controller import CameraController
from cameradeck.simulator import SimulatedCamera
from helpers import pump


@pytest.fixture
def ctl():
    QApplication.instance() or QApplication([])
    c = CameraController()
    log = {"frames": 0, "caps": [], "settings": None, "msgs": [], "disc": None, "busy": []}
    c.frame.connect(lambda _i: log.__setitem__("frames", log["frames"] + 1))
    c.captured.connect(lambda p: log["caps"].append(p))
    c.settings.connect(lambda s: log.__setitem__("settings", s))
    c.message.connect(lambda t, k: log["msgs"].append((t, k)))
    c.disconnected.connect(lambda r: log.__setitem__("disc", r))
    c.busy.connect(log["busy"].append)
    c.log = log
    yield c
    c.disconnect_camera()
    c.wait()


def start(c, **kw):
    c.connect_camera(lambda: SimulatedCamera(fps=500, **kw))
    assert pump(lambda: c.is_connected and c.log["settings"])


def test_live_view_frames_and_settings(ctl):
    start(ctl)
    ctl.set_live_view(True)
    assert pump(lambda: ctl.log["frames"] > 5)
    ctl.set_setting("iso", "3200")
    assert pump(lambda: ctl.log["settings"]["iso"].value == "3200")


def test_capture_downloads_file(ctl, tmp_path):
    start(ctl)
    ctl.capture(str(tmp_path))
    assert pump(lambda: ctl.log["caps"])
    assert os.path.exists(ctl.log["caps"][0])
    assert ctl.log["busy"][:2] == [True, False]
    ctl.capture(None)
    assert pump(lambda: len(ctl.log["caps"]) == 2 and ctl.log["caps"][1] == "")


def test_bracketing_restores_exposure(ctl, tmp_path):
    start(ctl)
    ctl.set_setting("expcomp", "+0.3")
    ctl.bracket(str(tmp_path), [-1.0, 0.0, 1.0])
    assert pump(lambda: len(ctl.log["caps"]) == 3)
    assert pump(lambda: ctl.log["settings"]["expcomp"].value == "+0.3")
    # the three files exist and were shot at different exposures -> different sizes
    sizes = {os.path.getsize(p) for p in ctl.log["caps"]}
    assert len(sizes) == 3


def test_bad_value_reports_error_but_stays_connected(ctl):
    start(ctl)
    ctl.set_setting("iso", "999")
    assert pump(lambda: any(k == "error" for _, k in ctl.log["msgs"]))
    assert ctl.is_connected


def test_link_loss_ends_in_disconnect(ctl, monkeypatch):
    monkeypatch.setattr("cameradeck.controller.RECONNECT_TRIES", 1)
    n = {"i": 0}

    def factory():
        n["i"] += 1
        return SimulatedCamera(fps=500, fail_after=3 if n["i"] == 1 else 0)   # the reconnected camera is dead too

    ctl.connect_camera(factory)
    assert pump(lambda: ctl.is_connected)
    ctl.set_live_view(True)
    assert pump(lambda: ctl.log["disc"] == "connection lost", timeout=20)


def test_link_loss_then_successful_reconnect(ctl, monkeypatch):
    n = {"i": 0}

    def factory():
        n["i"] += 1
        return SimulatedCamera(fps=500, fail_after=3 if n["i"] == 1 else None)

    ctl.connect_camera(factory)
    assert pump(lambda: ctl.is_connected)
    ctl.set_live_view(True)
    assert pump(lambda: any(t == "reconnected" for t, _ in ctl.log["msgs"]), timeout=20)
    f0 = ctl.log["frames"]
    assert pump(lambda: ctl.log["frames"] > f0 + 5)
    assert ctl.is_connected and ctl.log["disc"] is None


def test_connect_failure_reports_reason():
    QApplication.instance() or QApplication([])
    from cameradeck.backend import CameraError
    c = CameraController()
    out = []
    c.disconnected.connect(out.append)

    def boom():
        raise CameraError("no route to host")

    c.connect_camera(boom)
    assert pump(lambda: out)
    assert out == ["no route to host"] and not c.is_connected


def test_touch_focus_command(ctl):
    made = []

    def factory():
        c = SimulatedCamera(fps=500)
        made.append(c)
        return c

    ctl.connect_camera(factory)
    assert pump(lambda: ctl.is_connected and ctl.log["settings"])
    ctl.focus_at(0.3, 0.6)
    assert pump(lambda: made[0].af_point == (0.3, 0.6))
    assert any("touch AF at 30%, 60%" in t for t, _ in ctl.log["msgs"])
    ctl.focus_at(2.0, 0.5)                                       # invalid: reported, link stays up
    assert pump(lambda: any("outside the image" in t for t, k in ctl.log["msgs"] if k == "error"))
    assert ctl.is_connected and made[0].af_point == (0.3, 0.6)


def test_battery_is_refreshed_during_live_view(ctl, monkeypatch):
    """Live view never idles, so the idle heartbeat never runs: the battery level must be polled on its own."""
    import cameradeck.controller as mod
    monkeypatch.setattr(mod, "BATTERY_POLL_S", 0.2)
    sims = []
    ctl.connect_camera(lambda: sims.append(SimulatedCamera(fps=200)) or sims[-1])
    assert pump(lambda: ctl.is_connected and ctl.log["settings"])
    assert ctl.log["settings"]["battery"].value == "87%"
    ctl.set_live_view(True)
    sims[0].values["battery"] = "63%"
    assert pump(lambda: ctl.log["settings"]["battery"].value == "63%")
