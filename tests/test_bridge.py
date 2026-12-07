"""Bridge server + remote client end to end on localhost, with the simulator as the camera."""
import json
import http.client
import os
import threading

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from cameradeck.backend import CameraError
from cameradeck.mainwindow import MainWindow
from cameradeck.remote import RemoteCamera, split_address
from cameradeck.server import Bridge, BridgeServer
from cameradeck.simulator import SimulatedCamera
from helpers import pump


@pytest.fixture
def srv():
    made = []

    def factory():
        c = SimulatedCamera(fps=500)
        made.append(c)
        return c

    bridge = Bridge(factory)
    server = BridgeServer(("127.0.0.1", 0), bridge, token="s3cret")
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    server.cams = made
    server.addr = f"127.0.0.1:{server.server_address[1]}"
    yield server
    server.shutdown()
    server.server_close()
    bridge.close()


def test_split_address():
    assert split_address("pi.local") == ("pi.local", 8080)
    assert split_address("http://10.0.0.5:9000/") == ("10.0.0.5", 9000)
    assert split_address("raspberrypi.local:8080") == ("raspberrypi.local", 8080)


def test_full_backend_over_http(srv, tmp_path):
    cam = RemoteCamera(srv.addr, "s3cret")
    info = cam.connect()
    assert "Z50II" in info.model and "bridge" in info.transport and info.transport.endswith("simulator")
    s = cam.get_settings()
    assert s["iso"].value == "400" and "800" in s["iso"].choices and s["program"].readonly
    cam.set_setting("iso", "1600")
    assert cam.get_settings()["iso"].value == "1600"
    with pytest.raises(CameraError, match="invalid value"):
        cam.set_setting("iso", "123")
    cam.set_live_view(True)
    assert cam.preview()[:2] == b"\xff\xd8"
    cam.autofocus()
    p = cam.capture(str(tmp_path))
    assert os.path.basename(p) == "DSC_0001.JPG" and open(p, "rb").read()[:2] == b"\xff\xd8"
    p2 = cam.capture(str(tmp_path))                              # same name from the server must not overwrite
    assert p2 != p and os.path.exists(p) and os.path.exists(p2)
    assert cam.capture(None) is None
    cam.disconnect()
    assert len(srv.cams) == 1                                    # one camera connection, reused for all requests


def test_token_is_enforced(srv):
    with pytest.raises(CameraError, match="token"):
        RemoteCamera(srv.addr, "wrong").connect()
    with pytest.raises(CameraError, match="token"):
        RemoteCamera(srv.addr, "").connect()
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1])
    c.request("GET", "/api/info")
    assert c.getresponse().status == 401


def test_bad_requests(srv):
    h = {"Authorization": "Bearer s3cret", "Content-Type": "application/json"}
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1])
    c.request("GET", "/api/nothing", headers=h)
    r = c.getresponse()
    r.read()
    assert r.status == 404
    c.request("POST", "/api/settings", "{not json", h)           # same keep-alive connection keeps working after errors
    r = c.getresponse()
    r.read()
    assert r.status == 400
    c.request("POST", "/api/settings", json.dumps({"key": "iso"}), h)
    r = c.getresponse()
    assert r.status == 400 and "error" in json.loads(r.read())


def test_camera_unplugged_reconnects(srv):
    cam = RemoteCamera(srv.addr, "s3cret")
    cam.connect()
    srv.cams[0].connected = False                                # cable pulled: every call raises "not connected"
    with pytest.raises(CameraError):
        cam.preview()
    # the bridge noticed the camera is gone, dropped the connection and builds a fresh one on the next request
    assert cam.preview()[:2] == b"\xff\xd8"
    assert len(srv.cams) == 2


def test_unreachable_bridge_is_camera_error():
    with pytest.raises(CameraError, match="unreachable"):
        RemoteCamera("127.0.0.1:9", timeout=1.0).connect()


def test_gui_with_bridge_source(srv, tmp_path):
    QApplication.instance() or QApplication([])
    w = MainWindow(QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat))
    w.save_dir = str(tmp_path / "pics")
    w.show()
    w.source_combo.setCurrentIndex(w.source_combo.findData("bridge"))
    assert w.address.text() == "raspberrypi.local:8080"          # default for this source, not the Wi-Fi one
    assert w._token_action.isVisible()                           # token field only shows for this source
    w.address.setText(srv.addr)
    w.token.setText("s3cret")
    w.toggle_connection()
    assert pump(lambda: w.connected and w.settings)
    assert "bridge" in w.model_label.text()
    w.live_btn.click()
    assert pump(lambda: w.view.image is not None)
    w.shoot_btn.click()
    assert pump(lambda: w.shot_list.count() == 1)
    w.rows["iso"].plus.click()
    assert pump(lambda: w.settings["iso"].value == "800")
    w.close()
    # addresses are remembered per source
    w2 = MainWindow(QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat))
    assert w2.source_combo.currentData() == "bridge" and w2.address.text() == srv.addr and w2.token.text() == "s3cret"
    w2.source_combo.setCurrentIndex(w2.source_combo.findData("wifi"))
    assert w2.address.text() == "192.168.1.1"
    w2.close()


def test_server_side_does_not_need_qt():
    """The Raspberry Pi has no PySide6: server, client and gphoto driver must import without it."""
    import subprocess
    import sys
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    code = (f"import sys; sys.path.insert(0, {root!r}); sys.modules['PySide6'] = None; "
            "import cameradeck.server, cameradeck.remote, cameradeck.gphoto, cameradeck.backend; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert r.stdout.strip() == "ok", r.stderr


def test_touch_focus_over_the_bridge(srv):
    cam = RemoteCamera(srv.addr, "s3cret")
    cam.connect()
    cam.focus_at(0.1, 0.9)
    assert srv.cams[0].af_point == (0.1, 0.9)
    with pytest.raises(CameraError, match="outside"):
        cam.focus_at(5, 5)
    with pytest.raises(CameraError):
        RemoteCamera(srv.addr, "wrong").focus_at(0.5, 0.5)


def test_server_logs_failures_to_stderr(srv, capsys):
    cam = RemoteCamera(srv.addr, "s3cret")
    cam.connect()
    srv.cams[0].connected = False
    with pytest.raises(CameraError):
        cam.preview()
    err = capsys.readouterr().err
    assert "GET /api/preview: camera error: camera not connected" in err


def test_camera_switched_off_while_idle_and_back_on(srv, capsys):
    """The reported bug: camera off while nobody was using it, then on again. The bridge kept the dead connection and every
    request failed forever. Now a client connecting really queries the camera, drops the dead connection and builds a new one."""
    first = RemoteCamera(srv.addr, "s3cret")
    first.connect()
    srv.cams[0].connected = False                                 # camera switched off, nothing noticed it
    app = RemoteCamera(srv.addr, "s3cret")                        # the app's Connect button
    info = app.connect()
    assert "Z50II" in info.model and len(srv.cams) == 2           # a fresh camera object, not the dead one
    assert app.preview()[:2] == b"\xff\xd8" and app.get_settings()["iso"].value == "400"
    assert "camera lost" in capsys.readouterr().err


def test_dead_connection_is_dropped_on_first_failure(srv):
    cam = RemoteCamera(srv.addr, "s3cret")
    cam.connect()
    srv.cams[0].connected = False
    with pytest.raises(CameraError):
        cam.preview()
    srv.cams[0].connected = True                                  # even if the old object would work again: it was dropped
    assert cam.preview()[:2] == b"\xff\xd8" and len(srv.cams) == 2


def test_refused_command_keeps_the_connection(srv):
    cam = RemoteCamera(srv.addr, "s3cret")
    cam.connect()
    with pytest.raises(CameraError, match="invalid value"):
        cam.set_setting("iso", "123")
    cam.get_settings()
    assert len(srv.cams) == 1                                     # a refused command is not a lost camera


def test_remote_camera_waits_longer_for_the_camera_to_return():
    assert RemoteCamera("pi.local").reconnect_tries >= 5


def test_wifi_name_is_reported_to_the_client(srv, monkeypatch):
    from cameradeck import server as srvmod
    monkeypatch.setattr(srvmod, "wifi_name", lambda: "Casa Mia")
    info = RemoteCamera(srv.addr, "s3cret").connect()
    assert info.network == "Casa Mia"
    monkeypatch.setattr(srvmod, "wifi_name", lambda: "")
    assert RemoteCamera(srv.addr, "s3cret").connect().network == ""          # wired / unknown: nothing shown


def test_wifi_name_parses_nmcli_and_survives_missing_tools(monkeypatch):
    import subprocess
    from cameradeck import server as srvmod

    def fake(out):
        return lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, out, "")
    monkeypatch.setattr(subprocess, "run", fake("no:Other\nyes:My\\:Net\n"))
    assert srvmod.wifi_name() == "My:Net"
    monkeypatch.setattr(subprocess, "run", fake("no:Other\n"))
    assert srvmod.wifi_name() == ""

    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    monkeypatch.setattr(subprocess, "run", missing)
    assert srvmod.wifi_name() == ""


def test_bridge_without_camera_is_reported_as_such(srv):
    srv.bridge.factory = lambda: (_ for _ in ()).throw(CameraError("no camera found on USB: connect it"))
    srv.bridge.close()
    with pytest.raises(CameraError, match="bridge answers, but it has no camera: no camera found"):
        RemoteCamera(srv.addr, "s3cret").connect()
    with pytest.raises(CameraError, match="token"):
        RemoteCamera(srv.addr, "wrong").connect()          # a bad token keeps its own message
