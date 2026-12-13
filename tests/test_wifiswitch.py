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
        self.fresh_only = []                       # networks the cached scan ("auto") does not list yet, a fresh one ("yes") does
        self.no_network_unless_hidden = set()      # ssids that nmcli can only join with "hidden yes"
        self.no_network_if_hidden = set()          # ssids that nmcli cannot join when told "hidden yes" (the real HNO case)

    def available(self): return self.has_nmcli
    def scan(self, rescan="yes"):
        self.rescans.append(rescan)
        return list(self.nets) + (list(self.fresh_only) if rescan == "yes" else [])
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
        if (ssid in self.no_network_if_hidden and hidden) or (ssid in self.no_network_unless_hidden and not hidden):
            return False, f"Error: No network with SSID '{ssid}' found."
        self.saved.setdefault(ssid, ssid)                           # nmcli saves the profile even when the password is wrong
        if self.good_passwords.get(ssid, "") == pw:
            self.active = ssid
            return True, ""
        return False, "Secrets were required, but not provided"

    def forget(self, name):
        self.calls.append(f"forget {name}")
        self.saved = {k: v for k, v in self.saved.items() if v != name}

    def add_profile(self, ssid, pw, hidden):
        self.calls.append(f"add {ssid} pw={pw!r} hidden={hidden}")
        if ssid == "Refused":
            return False, "Insufficient privileges"
        self.saved[ssid] = self.saved.get(ssid, ssid)
        return True, ""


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


@pytest.fixture(autouse=True)
def fast_result_polling(monkeypatch):
    import cameradeck.wifidialog as wd
    monkeypatch.setattr(wd, "RESULT_POLL_S", 0.05)
    monkeypatch.setattr(wd, "RESULT_WAIT_S", 3.0)


class FakeClient:
    def __init__(self, store):
        self.store = store

    def wifi_result(self):
        if "result" in self.store:
            return self.store["result"]
        raise RuntimeError("unreachable")                   # a successful switch: the Pi left this network

    def wifi_add(self, ssid, password="", hidden=False):
        if ssid == "Refused":
            raise RuntimeError("cannot save the network: Insufficient privileges")
        self.store["add"] = (ssid, password, hidden)
        return {"ok": True, "updated": ssid == "Home"}

    def wifi_list(self, rescan=False):
        self.store["listed"] = self.store.get("listed", 0) + 1
        return {"current": "Home", "networks": [
            {"ssid": "Studio", "signal": 41, "security": "WPA2", "known": False, "active": False, "visible": True},
            {"ssid": "Home", "signal": 82, "security": "WPA2", "known": True, "active": True, "visible": True},
            {"ssid": "Garage", "signal": 0, "security": "", "known": True, "active": False, "visible": False}]}

    def wifi_connect(self, ssid, password="", hidden=None):
        self.store["connect"] = (ssid, password)
        self.store["connect_hidden"] = hidden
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


# ---------------------------------------------------------------------------------------------------- adding a network
def _run_recorder(monkeypatch, saved_profiles=None):
    """NM whose nmcli calls are recorded; `connection show` answers like a Pi with the given saved networks."""
    nm = ws.NM("wlan0")
    calls = []
    saved = saved_profiles or {}

    def run(*args, timeout=30.0, sudo=False):
        calls.append(args)
        if args[:4] == ("-t", "-f", "NAME,TYPE", "connection"):
            return 0, "\n".join(f"{n}:802-11-wireless" for n in saved)
        if args[:3] == ("-t", "-f", "802-11-wireless.ssid"):
            return 0, "802-11-wireless.ssid:" + saved.get(args[-1], args[-1])
        return 0, ""
    monkeypatch.setattr(nm, "run", run)
    return nm, calls


def test_add_profile_builds_the_right_nmcli_commands(monkeypatch):
    nm, calls = _run_recorder(monkeypatch)
    assert nm.add_profile("Studio", "studio-pw", False) == (True, "")
    add = [c for c in calls if c[:2] == ("connection", "add")][0]
    assert add[add.index("ssid") + 1] == "Studio" and add[add.index("wifi-sec.psk") + 1] == "studio-pw"
    assert "wifi-sec.key-mgmt" in add and "802-11-wireless.hidden" not in add and add[add.index("ifname") + 1] == "wlan0"

    nm, calls = _run_recorder(monkeypatch)
    nm.add_profile("Secret", "12345678", True)
    add = [c for c in calls if c[:2] == ("connection", "add")][0]
    assert add[add.index("802-11-wireless.hidden") + 1] == "yes"

    nm, calls = _run_recorder(monkeypatch)
    nm.add_profile("OpenCafe", "", False)
    add = [c for c in calls if c[:2] == ("connection", "add")][0]
    assert "wifi-sec.psk" not in add and "wifi-sec.key-mgmt" not in add               # an open network has no security block


def test_add_profile_updates_an_existing_saved_network_instead_of_duplicating(monkeypatch):
    nm, calls = _run_recorder(monkeypatch, {"Home": "Home"})
    nm.add_profile("Home", "new-password", False)
    assert not [c for c in calls if c[:2] == ("connection", "add")]
    mod = [c for c in calls if c[:2] == ("connection", "modify")][0]
    assert mod[:4] == ("connection", "modify", "id", "Home") and mod[mod.index("wifi-sec.psk") + 1] == "new-password"


def test_api_adds_a_network_without_switching(srv):
    cam = RemoteCamera(srv.addr, "tok")
    assert cam.wifi_add("Studio", "studio-pw", True) == {"ok": True, "updated": False}
    assert cam.wifi_add("Home", "other-pw-1", False)["updated"] is True
    nm = srv.nm_fake
    assert "add Studio pw='studio-pw' hidden=True" in nm.calls
    assert nm.active == "Home" and not any(c.startswith(("join", "up")) for c in nm.calls)      # the Pi stayed where it was
    with pytest.raises(Exception, match="8-63"):
        cam.wifi_add("Studio", "short")
    with pytest.raises(Exception, match="Insufficient privileges"):
        cam.wifi_add("Refused", "12345678")


def test_add_dialog_validates_and_reports_what_was_chosen(monkeypatch):
    from cameradeck.wifidialog import AddNetworkDialog
    d = AddNetworkDialog()
    assert not d.save_btn.isEnabled() and "name" in d.problem.text()
    d.ssid.setText("  My Net ")
    assert not d.switch_btn.isEnabled() and "8 to 63" in d.problem.text()
    d.password.setText("1234567")
    assert not d.save_btn.isEnabled()
    d.password.setText("12345678")
    assert d.save_btn.isEnabled() and d.switch_btn.isEnabled()
    d.hidden.setChecked(True)
    d.security.setCurrentIndex(1)                                                      # open network: no password needed
    assert not d.password.isEnabled() and d.save_btn.isEnabled()
    d.save_btn.click()
    assert d.values() == {"ssid": "My Net", "password": "", "hidden": True, "switch": False}
    d2 = AddNetworkDialog()
    d2.ssid.setText("Other")
    d2.password.setText("longenough")
    d2.show_pw.setChecked(True)
    assert d2.password.echoMode() == d2.password.EchoMode.Normal
    d2.switch_btn.click()
    assert d2.values() == {"ssid": "Other", "password": "longenough", "hidden": False, "switch": True}


def test_dialog_adds_a_network_without_switching_and_shows_failures(monkeypatch):
    store = {}
    dlg = WifiDialog(lambda: FakeClient(store))
    dlg.show()
    assert pump(lambda: dlg.table.rowCount() == 3)
    monkeypatch.setattr(dlg, "_ask_new_network", lambda: {"ssid": "Studio", "password": "studio-pw", "hidden": True, "switch": False})
    dlg.add_btn.click()
    assert pump(lambda: "Saved" in dlg.note.text() and "Studio" in dlg.note.text())
    assert store["add"] == ("Studio", "studio-pw", True) and "connect" not in store      # no switch, no confirmation
    assert dlg.add_btn.isEnabled() and not dlg._adding
    monkeypatch.setattr(dlg, "_ask_new_network", lambda: {"ssid": "Home", "password": "x" * 8, "hidden": False, "switch": False})
    dlg.add_btn.click()
    assert pump(lambda: "Updated" in dlg.note.text())
    monkeypatch.setattr(dlg, "_ask_new_network", lambda: {"ssid": "Refused", "password": "12345678", "hidden": False, "switch": False})
    dlg.add_btn.click()
    assert pump(lambda: "Insufficient privileges" in dlg.note.text()) and dlg.add_btn.isEnabled()
    monkeypatch.setattr(dlg, "_ask_new_network", lambda: None)                         # cancelled: nothing happens
    store.clear()
    dlg.add_btn.click()
    assert store == {}
    dlg.close()


def test_dialog_add_and_switch_asks_for_confirmation_then_joins(monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    store = {}
    dlg = WifiDialog(lambda: FakeClient(store))
    dlg.show()
    assert pump(lambda: dlg.table.rowCount() == 3)
    monkeypatch.setattr(dlg, "_ask_new_network", lambda: {"ssid": "Hidden1", "password": "pw-hidden1", "hidden": True, "switch": True})
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))
    dlg.add_btn.click()
    assert "connect" not in store and "add" not in store                               # declined: nothing was sent
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    got = []
    dlg.switched.connect(got.append)
    dlg.add_btn.click()
    assert pump(lambda: got == ["Hidden1"]) and store["connect"] == ("Hidden1", "pw-hidden1")
    assert not dlg.add_btn.isEnabled()                                                 # the list is stale until reopened
    dlg.close()


# ---------------------------------------------------------------------------------------------------- the outcome of a switch
def test_api_reports_the_outcome_of_a_switch(srv):
    cam = RemoteCamera(srv.addr, "tok")
    assert cam.wifi_result()["state"] == "idle"
    cam.wifi_connect("Studio", "wrong-password")
    end = time.time() + 3
    while cam.wifi_result()["state"] == "switching" and time.time() < end:
        time.sleep(0.02)
    r = cam.wifi_result()
    assert r["state"] == "failed" and r["ssid"] == "Studio" and "Secrets were required" in r["message"]
    assert srv.nm_fake.active == "Home"                                                   # back on the old network
    cam.wifi_connect("Studio", "studio-pw")
    end = time.time() + 3
    while cam.wifi_result()["state"] != "done" and time.time() < end:
        time.sleep(0.02)
    assert cam.wifi_result() == {"state": "done", "ssid": "Studio", "message": ""}


def test_dialog_shows_why_a_switch_failed_and_becomes_usable_again(monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    store = {}
    dlg = WifiDialog(lambda: FakeClient(store))
    dlg.show()
    assert pump(lambda: dlg.table.rowCount() == 3)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(dlg, "_ask_new_network", lambda: {"ssid": "Studio", "password": "bad-password", "hidden": False, "switch": True})
    store["result"] = {"state": "failed", "ssid": "Studio", "message": "Secrets were required, but not provided"}
    dlg.add_btn.click()
    assert pump(lambda: "could NOT join" in dlg.note.text())
    assert "Secrets were required" in dlg.note.text() and "previous network" in dlg.note.text()
    assert pump(lambda: dlg.add_btn.isEnabled() and dlg.refresh_btn.isEnabled() and not dlg._switched)      # not stuck "switching"
    pump(lambda: False, timeout=0.6)                    # the list refresh that follows must not wipe the reason
    assert "Secrets were required" in dlg.note.text()
    dlg.close()


def test_dialog_after_a_successful_switch_waits_quietly_for_the_pc_to_follow(monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    store = {}
    dlg = WifiDialog(lambda: FakeClient(store))                  # no "result": the Pi is unreachable, as after a real switch
    dlg.show()
    assert pump(lambda: dlg.table.rowCount() == 3)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(dlg, "_ask_new_network", lambda: {"ssid": "Studio", "password": "studio-pw", "hidden": False, "switch": True})
    dlg.add_btn.click()
    assert pump(lambda: "Switching to" in dlg.current.text())
    time.sleep(0.4)
    assert "Switching to" in dlg.current.text() and not dlg.add_btn.isEnabled()          # no false error while unreachable
    store["result"] = {"state": "done", "ssid": "Studio", "message": ""}                  # the PC joined the same network
    assert pump(lambda: "joined" in dlg.current.text())
    dlg.close()


def test_saving_a_network_says_it_will_not_be_used_until_the_current_one_is_lost(monkeypatch):
    store = {}
    dlg = WifiDialog(lambda: FakeClient(store))
    dlg.show()
    assert pump(lambda: dlg.table.rowCount() == 3)
    monkeypatch.setattr(dlg, "_ask_new_network", lambda: {"ssid": "Studio", "password": "studio-pw", "hidden": False, "switch": False})
    dlg.add_btn.click()
    assert pump(lambda: "does NOT leave its current network" in dlg.note.text())
    dlg.close()


# ---------------------------------------------------------------------------------------------------- hidden or not: do not trust a stale scan
def test_a_network_missing_from_the_cached_scan_is_looked_up_with_a_fresh_scan_before_calling_it_hidden(srv):
    """The real case: 'HNO' was visible but not yet in NetworkManager's cache; the Pi tried "hidden yes" and nmcli failed."""
    nm = srv.nm_fake
    nm.fresh_only = [ws.Network("HNO", 70, "WPA2")]
    nm.no_network_if_hidden = {"HNO"}
    nm.good_passwords["HNO"] = "pw-of-hno1"
    cam = RemoteCamera(srv.addr, "tok")
    cam.wifi_connect("HNO", "pw-of-hno1")
    end = time.time() + 4
    while cam.wifi_result()["state"] == "switching" and time.time() < end:
        time.sleep(0.02)
    assert cam.wifi_result()["state"] == "done"
    assert "join HNO hidden=False" in nm.calls and "join HNO hidden=True" not in nm.calls
    assert "yes" in nm.rescans                                                            # a fresh radio scan was made


def test_wrong_guess_is_retried_the_other_way_but_an_explicit_flag_is_respected():
    nm = FakeNM()
    nm.no_network_unless_hidden = {"Secret"}
    nm.good_passwords["Secret"] = "secret-pw1"
    ok, _ = ws.switch_network(nm, "Secret", "secret-pw1", {"Secret"})                     # guessed visible, really hidden
    assert ok and nm.calls == ["join Secret hidden=False", "join Secret hidden=True"]
    nm2 = FakeNM()
    nm2.no_network_if_hidden = {"Plain"}
    nm2.good_passwords["Plain"] = "plain-pw12"
    ok, _ = ws.switch_network(nm2, "Plain", "plain-pw12", set())                          # guessed hidden, really visible
    assert ok and nm2.calls == ["join Plain hidden=True", "join Plain hidden=False"]
    nm3 = FakeNM()
    nm3.no_network_if_hidden = {"Plain"}
    ok, msg = ws.switch_network(nm3, "Plain", "plain-pw12", {"Plain"}, hidden=True)      # the user said hidden: no second guess
    assert not ok and nm3.calls[:1] == ["join Plain hidden=True"] and "join Plain hidden=False" not in nm3.calls


def test_ticking_hidden_in_the_add_dialog_sends_the_flag_and_unticked_lets_the_pi_decide(monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    store = {}
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    for ticked, expected in ((True, True), (False, None)):
        dlg = WifiDialog(lambda: FakeClient(store))
        dlg.show()
        assert pump(lambda: dlg.table.rowCount() == 3)
        monkeypatch.setattr(dlg, "_ask_new_network", lambda t=ticked: {"ssid": "HNO", "password": "pw-of-hno1", "hidden": t, "switch": True})
        dlg.add_btn.click()
        assert pump(lambda: "connect" in store)
        assert store["connect_hidden"] is expected
        store.clear()
        dlg.close()


# ---------------------------------------------------------------------------------------------------- no secrets on a command line
def test_privileged_calls_go_through_the_helper_with_the_secret_on_stdin_only(monkeypatch):
    """Seen in a real journal: `sudo ... nmcli ... password <the password>`. Never again: sudo logs command lines, stdin is not logged."""
    import json as _json
    nm = ws.NM("wlan0")
    seen = []

    def run(*args, timeout=30.0):
        return 4, "Error: Insufficient privileges"                    # polkit refuses the service user
    monkeypatch.setattr(nm, "run", run)
    monkeypatch.setattr(ws.os, "geteuid", lambda: 1000)

    def fake_subprocess_run(cmd, **kw):
        seen.append((cmd, kw.get("input")))
        return subprocess.CompletedProcess(cmd, 0, _json.dumps({"rc": 0, "out": ""}), "")
    monkeypatch.setattr(ws.subprocess, "run", fake_subprocess_run)
    ok, _ = nm.join("HNO", "Austra-secret-1!", True)
    assert ok
    cmd, stdin = seen[-1]
    assert cmd == ["sudo", "-n", ws.HELPER]                                 # nothing but the helper's path on the command line
    assert "Austra-secret-1!" not in " ".join(cmd)
    req = _json.loads(stdin)
    assert req["op"] == "join" and req["ssid"] == "HNO" and req["password"] == "Austra-secret-1!" and req["hidden"] is True
    nm.add_profile("Other", "another-secret1", False)
    assert _json.loads(seen[-1][1])["op"] == "add" and "another-secret1" not in " ".join(seen[-1][0])


def test_helper_missing_or_sudo_refusing_gives_an_actionable_message(monkeypatch):
    nm = ws.NM("wlan0")
    monkeypatch.setattr(nm, "run", lambda *a, **k: (4, "Insufficient privileges"))
    monkeypatch.setattr(ws.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(ws.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "sudo: a password is required"))
    ok, msg = nm.join("X", "12345678", False)
    assert not ok and "a password is required" in msg and "install-pi.sh" in msg


def _load_helper():
    import importlib.machinery
    import importlib.util
    import os
    path = os.path.join(os.path.dirname(__file__), "..", "packaging", "cameradeck-nm-helper")
    loader = importlib.machinery.SourceFileLoader("nm_helper", path)
    spec = importlib.util.spec_from_loader("nm_helper", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _helper_run(helper, monkeypatch, request, profiles=("Home",)):
    import io
    import json as _json
    ran = []

    def fake_run(argv, **kw):
        ran.append(argv)
        if argv[1:4] == ["-t", "-f", "NAME,TYPE"]:
            return subprocess.CompletedProcess(argv, 0, "".join(f"{p}:802-11-wireless\n" for p in profiles) + "lo:loopback\n", "")
        return subprocess.CompletedProcess(argv, 0, "ok", "")
    monkeypatch.setattr(helper.subprocess, "run", fake_run)
    monkeypatch.setattr(helper.sys, "stdin", io.StringIO(_json.dumps(request)))
    out = io.StringIO()
    monkeypatch.setattr(helper.sys, "stdout", out)
    try:
        helper.main()
    except SystemExit:
        pass
    return _json.loads(out.getvalue()), [a for a in ran if a[1:4] != ["-t", "-f", "NAME,TYPE"]]


def test_helper_builds_nmcli_commands_and_rejects_anything_else(monkeypatch):
    h = _load_helper()
    ans, ran = _helper_run(h, monkeypatch, {"op": "join", "ssid": "HNO", "password": "12345678", "hidden": True, "ifname": "wlan0"})
    assert ans == {"rc": 0, "out": "ok"}
    assert ran == [["/usr/bin/nmcli", "--wait", "40", "device", "wifi", "connect", "HNO", "ifname", "wlan0", "password", "12345678", "hidden", "yes"]]
    ans, ran = _helper_run(h, monkeypatch, {"op": "up", "profile": "Home"})
    assert ran == [["/usr/bin/nmcli", "connection", "up", "id", "Home", "ifname", "wlan0"]]
    ans, ran = _helper_run(h, monkeypatch, {"op": "forget", "profile": "Home"})
    assert ran == [["/usr/bin/nmcli", "connection", "delete", "id", "Home"]]
    for bad in ({"op": "join", "ssid": "x" * 40, "password": "12345678"},                 # SSID too long
                {"op": "join", "ssid": "A", "password": "short"},                         # bad password
                {"op": "join", "ssid": "A", "password": "12345678", "ifname": "wlan0; rm -rf /"},
                {"op": "forget", "profile": "lo"},                                        # not a Wi-Fi profile
                {"op": "forget", "profile": "CameraDeck-Setup"},                          # never the hotspot
                {"op": "up", "profile": "Nonexistent"},
                {"op": "reboot"}, {"op": "join"}):
        ans, ran = _helper_run(h, monkeypatch, bad)
        assert ans["rc"] != 0 and ran == [], bad                                           # refused, nothing was executed
    ans, ran = _helper_run(h, monkeypatch, {"op": "add", "ssid": "Open", "hidden": False})
    assert "wifi-sec.psk" not in ran[0] and "802-11-wireless.hidden" not in ran[0]


def test_installer_replaces_the_broad_sudoers_rule_with_the_helper_only():
    import os
    text = open(os.path.join(os.path.dirname(__file__), "..", "packaging", "install-pi.sh")).read()
    assert "NOPASSWD: /usr/local/lib/cameradeck/nm-helper" in text and "NOPASSWD: /usr/bin/nmcli" not in text
    assert "rm -f /etc/sudoers.d/cameradeck-nmcli" in text                                # the old rule is removed
    assert os.access(os.path.join(os.path.dirname(__file__), "..", "packaging", "cameradeck-nm-helper"), os.X_OK)
