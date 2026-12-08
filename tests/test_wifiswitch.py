"""Switching the bridge machine's Wi-Fi: nmcli parsing, switch logic with fallback, the bridge API and the app's Wi-Fi window."""
import json
import subprocess
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication

from cameradeck import wifisetup as ws
from cameradeck.remote import RemoteCamera
from cameradeck.server import Bridge, BridgeServer
from cameradeck.simulator import SimulatedCamera
from cameradeck.wifidialog import WifiDialog, signal_level
from helpers import pump


class FakeNM:
    """Just enough of NM for the bridge: two saved networks, three visible ones."""

    def __init__(self):
        self.nets = [ws.Network("Home", 82, "WPA2", True), ws.Network("Studio", 41, "WPA2"), ws.Network("OpenCafe", 20, "")]
        self.saved = {"Home": "Home", "Garage": "Garage 1"}          # ssid -> profile name (Garage is out of range)
        self.active = "Home"
        self.calls = []
        self.good_passwords = {"Studio": "studio-pw"}
        self.rescans = []
        self.has_nmcli = True

    def available(self): return self.has_nmcli
    def scan(self, rescan="yes"): self.rescans.append(rescan); return list(self.nets)
    def known_ssids(self): return dict(self.saved)
    def active_wifi_profile(self): return self.active
    def wifi_profiles(self): return set(self.saved.values())

    def up(self, profile):
        self.calls.append(f"up {profile}")
        if profile == "Garage 1":
            return False, "no suitable device"
        self.active = profile
        return True, ""

    def join(self, ssid, pw, hidden):
        self.calls.append(f"join {ssid} hidden={hidden}")
        self.saved.setdefault(ssid, ssid)                           # nmcli saves the profile even when the password is wrong
        if self.good_passwords.get(ssid, "") == pw:
            self.active = ssid
            return True, ""
        return False, "Secrets were required, but not provided"

    def forget(self, name):
        self.calls.append(f"forget {name}")
        self.saved = {k: v for k, v in self.saved.items() if v != name}


def test_scan_parses_in_use_signal_and_escapes(monkeypatch):
    out = " :Other:30:WPA2\n*:My\\:Net:77:WPA2\n :My\\:Net:40:WPA2\n :Open:55:\n"
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, out, ""))
    nets = ws.NM("wlan0").scan("auto")
    assert [(n.ssid, n.signal, n.active) for n in nets] == [("My:Net", 77, True), ("Open", 55, False), ("Other", 30, False)]
    assert nets[1].open and not nets[0].open


def test_signal_levels():
    assert [signal_level(s) for s in (0, 1, 24, 25, 49, 50, 74, 75, 99, 100)] == [0, 1, 1, 2, 2, 3, 3, 4, 4, 4]


def test_switch_to_saved_network_just_brings_it_up():
    nm = FakeNM()
    nm.saved["Studio"] = "Studio"
    ok, _ = ws.switch_network(nm, "Studio")
    assert ok and nm.calls == ["up Studio"] and nm.active == "Studio"


def test_wrong_password_removes_the_profile_and_restores_the_old_network():
    nm = FakeNM()
    ok, msg = ws.switch_network(nm, "Studio", "wrong-password", {"Studio"})
    assert not ok and "Secrets" in msg
    assert nm.calls == ["join Studio hidden=False", "forget Studio", "up Home"]
    assert "Studio" not in nm.saved and nm.active == "Home"        # saved networks untouched, back on the old one


def test_hidden_network_is_joined_as_hidden_and_failed_saved_network_falls_back():
    nm = FakeNM()
    ws.switch_network(nm, "Nowhere", "12345678", {"Home"})
    assert "join Nowhere hidden=True" in nm.calls
    nm2 = FakeNM()
    ok, _ = ws.switch_network(nm2, "Garage")                        # saved but unreachable
    assert not ok and nm2.calls == ["up Garage 1", "up Home"]


@pytest.fixture
def srv():
    nm = FakeNM()
    server = BridgeServer(("127.0.0.1", 0), Bridge(SimulatedCamera), token="tok", nm=nm)
    server.wifi_delay = 0
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    server.addr = f"127.0.0.1:{server.server_address[1]}"
    server.nm_fake = nm
    yield server
    server.shutdown()
    server.server_close()


def test_api_lists_visible_and_saved_out_of_range_networks(srv):
    cam = RemoteCamera(srv.addr, "tok")
    d = cam.wifi_list()
    assert d["current"] == "Home"
    byname = {n["ssid"]: n for n in d["networks"]}
    assert byname["Home"]["active"] and byname["Home"]["known"] and byname["Home"]["signal"] == 82
    assert not byname["Studio"]["known"] and byname["Studio"]["visible"]
    assert byname["Garage"] == {"ssid": "Garage", "signal": 0, "security": "", "known": True, "active": False, "visible": False}
    assert srv.nm_fake.rescans == ["auto"]
    cam.wifi_list(rescan=True)
    assert srv.nm_fake.rescans[-1] == "yes"


def test_api_switch_answers_first_then_switches(srv):
    cam = RemoteCamera(srv.addr, "tok")
    assert cam.wifi_connect("Studio", "studio-pw") == {"ok": True, "known": False}
    end = time.time() + 3
    while srv.nm_fake.active != "Studio" and time.time() < end:
        time.sleep(0.02)
    assert srv.nm_fake.active == "Studio"


def test_api_validation_and_missing_networkmanager(srv):
    cam = RemoteCamera(srv.addr, "tok")
    with pytest.raises(Exception, match="8-63"):
        cam.wifi_connect("Studio", "short")
    with pytest.raises(Exception, match="invalid network name"):
        cam.wifi_connect("", "")
    srv.nm_fake.has_nmcli = False
    with pytest.raises(Exception, match="no NetworkManager"):
        cam.wifi_list()
    with pytest.raises(Exception, match="token"):
        RemoteCamera(srv.addr, "bad").wifi_list()


class FakeClient:
    def __init__(self, store):
        self.store = store

    def wifi_list(self, rescan=False):
        self.store["listed"] = self.store.get("listed", 0) + 1
        return {"current": "Home", "networks": [
            {"ssid": "Studio", "signal": 41, "security": "WPA2", "known": False, "active": False, "visible": True},
            {"ssid": "Home", "signal": 82, "security": "WPA2", "known": True, "active": True, "visible": True},
            {"ssid": "Garage", "signal": 0, "security": "", "known": True, "active": False, "visible": False}]}

    def wifi_connect(self, ssid, password=""):
        self.store["connect"] = (ssid, password)
        return {"ok": True}


def test_dialog_lists_networks_with_signal_and_switches(monkeypatch):
    from PySide6.QtWidgets import QInputDialog, QMessageBox
    store = {}
    dlg = WifiDialog(lambda: FakeClient(store))
    dlg.show()
    assert pump(lambda: dlg.table.rowCount() == 3)
    names = [dlg.table.item(r, 1).text() for r in range(3)]
    assert names == ["Home", "Studio", "Garage"]                         # connected first, then by signal, out of range last
    assert dlg.table.item(0, 3).text() == "Connected" and dlg.table.item(2, 3).text() == "Saved"
    assert "Home" in dlg.current.text()
    dlg.table.selectRow(0)
    assert not dlg.connect_btn.isEnabled()                               # already connected
    dlg.table.selectRow(1)
    assert dlg.connect_btn.isEnabled()
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("studio-pw", True)))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    got = []
    dlg.switched.connect(got.append)
    dlg.switch_selected()
    assert pump(lambda: got == ["Studio"])
    assert store["connect"] == ("Studio", "studio-pw")
    assert "Switching to" in dlg.current.text()
    dlg.close()


def test_dialog_declining_changes_nothing_and_shows_errors(monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    store = {}
    dlg = WifiDialog(lambda: FakeClient(store))
    dlg.show()
    assert pump(lambda: dlg.table.rowCount() == 3)
    dlg.table.selectRow(2)                                               # saved network: no password prompt
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))
    dlg.switch_selected()
    assert "connect" not in store
    dlg.close()

    class Broken:
        def wifi_list(self, rescan=False): raise RuntimeError("bridge unreachable")

    bad = WifiDialog(lambda: Broken())
    bad.show()
    assert pump(lambda: "unreachable" in bad.note.text())
    assert "Cannot read" in bad.current.text()
    bad.close()


def test_main_window_shows_the_wifi_button_only_for_the_bridge():
    from PySide6.QtCore import QSettings
    from cameradeck.mainwindow import MainWindow
    w = MainWindow(QSettings("cameradeck-test-wifi", "t"))
    w.show()
    w.source_combo.setCurrentIndex(w.source_combo.findData("sim"))
    assert not w._wifi_action.isVisible()
    w.source_combo.setCurrentIndex(w.source_combo.findData("bridge"))
    assert w._wifi_action.isVisible()
    w.close()
