"""Wi-Fi setup hotspot: parsing of nmcli output, the offline -> hotspot -> join state machine, and the web page (fake nmcli)."""
import urllib.error
import urllib.parse
import urllib.request

import pytest

from cameradeck import wifisetup as ws


class FakeNM:
    def __init__(self):
        self.is_online = False
        self.nets = [ws.Network("Home", 80, "WPA2"), ws.Network("Cafe", 40, ""), ws.Network("Far", 10, "WPA2")]
        self.profiles = set()
        self.ap = False
        self.calls = []
        self.accept = {"Home": "secret-pw"}          # ssid -> password the "router" accepts
        self.stations_n = 0
        self.ap_works = True

    def online(self): return self.is_online
    def wifi_profiles(self): return set(self.profiles)
    def scan(self): self.calls.append("scan"); return list(self.nets)
    def stations(self): return self.stations_n

    def start_ap(self, pw):
        self.calls.append("start_ap")
        self.ap = self.ap_works
        return self.ap_works

    def stop_ap(self): self.calls.append("stop_ap"); self.ap = False

    def join(self, ssid, pw, hidden):
        self.calls.append(f"join {ssid} hidden={hidden}")
        self.profiles.add(ssid)                      # nmcli creates the profile even when the password is wrong
        if self.accept.get(ssid) == pw:
            self.is_online = True
            return True, ""
        return False, "Secrets were required, but not provided"

    def forget(self, name): self.calls.append(f"forget {name}"); self.profiles.discard(name)


class Clock:
    t = 1000.0
    def __call__(self): return self.t


def make(nm=None, **kw):
    clock = Clock()
    nm = nm or FakeNM()
    m = ws.SetupManager(nm, "hotspotpw", grace=45, retry=300, port=0, host="127.0.0.1", clock=clock,
                        sleep=lambda s: setattr(clock, "t", clock.t + s), join_delay=0.0, **kw)
    return m, nm, clock


def test_split_t_handles_escapes():
    assert ws.split_t(r"My\:Net:78:WPA2") == ["My:Net", "78", "WPA2"]
    assert ws.split_t(r"a\\b::x") == ["a\\b", "", "x"]


def test_password_length_checked():
    with pytest.raises(ValueError):
        ws.SetupManager(FakeNM(), "short")


def test_hotspot_only_after_the_grace_period():
    m, nm, clock = make()
    m.tick()
    assert not m.ap_up                               # just went offline: boot may still be connecting
    clock.t += 44
    m.tick()
    assert not m.ap_up
    clock.t += 2
    m.tick()
    assert m.ap_up and nm.ap and nm.calls[:2] == ["scan", "start_ap"]        # scanned BEFORE the hotspot started
    assert m.server is not None
    m.close()


def test_no_hotspot_while_online_and_grace_restarts_after_a_blip():
    m, nm, clock = make()
    nm.is_online = True
    for _ in range(5):
        clock.t += 100
        m.tick()
    assert not m.ap_up
    nm.is_online = False
    m.tick()
    clock.t += 30
    nm.is_online = True
    m.tick()                                         # back before the grace ran out
    nm.is_online = False
    clock.t += 30
    m.tick()
    assert not m.ap_up                               # the 30 s offline were forgotten


def _enter(m, clock):
    m.tick()
    clock.t += 50
    m.tick()
    assert m.ap_up
    return f"http://127.0.0.1:{m.server.server_address[1]}"


def _post(url, **form):
    req = urllib.request.Request(url, urllib.parse.urlencode(form).encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def _wait(cond, t=3.0):
    import time
    end = time.time() + t
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


def test_page_lists_networks_and_escapes_them():
    m, nm, clock = make()
    nm.nets.append(ws.Network('<script>alert(1)</script>', 50, "WPA2"))
    base = _enter(m, clock)
    page = urllib.request.urlopen(base + "/anything/at/all", timeout=5).read().decode()   # captive-portal probes hit any path
    assert "Home" in page and "Cafe" in page
    assert "<script>alert" not in page and "&lt;script&gt;" in page
    m.close()


def test_join_success_closes_hotspot_and_server():
    m, nm, clock = make()
    base = _enter(m, clock)
    code, body = _post(base + "/connect", ssid="Home", password="secret-pw")
    assert code == 200 and "Connecting to Home" in body
    assert _wait(lambda: nm.is_online)
    assert _wait(lambda: m.server is None)
    assert not m.ap_up and not nm.ap
    assert "join Home hidden=False" in nm.calls


def test_wrong_password_deletes_profile_and_brings_hotspot_back_with_the_reason():
    m, nm, clock = make()
    base = _enter(m, clock)
    _post(base + "/connect", ssid="Home", password="wrong-password")
    assert _wait(lambda: "forget Home" in nm.calls)
    assert _wait(lambda: m.ap_up)
    assert nm.profiles == set()                      # no junk profile left behind
    page = urllib.request.urlopen(base + "/", timeout=5).read().decode()
    assert "Could not join" in page and "Secrets were required" in page
    m.close()


def test_hidden_network_and_validation():
    m, nm, clock = make()
    base = _enter(m, clock)
    code, body = _post(base + "/connect", ssid="Home", password="short")
    assert code == 400 and "8-63" in body and not any(c.startswith("join") for c in nm.calls)
    code, _ = _post(base + "/connect", ssid="", password="")
    assert code == 400
    _post(base + "/connect", ssid="NotInList", password="12345678")
    assert _wait(lambda: any(c.startswith("join NotInList hidden=True") for c in nm.calls))
    m.close()


def test_idle_hotspot_retries_known_networks_but_not_while_someone_is_connected():
    m, nm, clock = make()
    _enter(m, clock)
    nm.stations_n = 1
    clock.t += 400
    m.tick()
    assert m.ap_up and "stop_ap" not in nm.calls     # a phone is on the hotspot: leave it alone
    nm.stations_n = 0
    clock.t += 400
    m.tick()
    assert nm.calls.count("start_ap") == 2           # idle: tried the known networks, found none, hotspot came back
    assert m.ap_up
    nm.is_online = True                              # router back
    clock.t += 400
    m.tick()
    assert not m.ap_up and m.server is None
    m.close()


def test_failed_hotspot_start_does_not_loop():
    nm = FakeNM()
    nm.ap_works = False
    m, nm, clock = make(nm)
    m.tick()
    clock.t += 50
    m.tick()
    assert not m.ap_up and nm.calls.count("scan") == 1
    m.tick()
    assert nm.calls.count("scan") == 1               # waits a new grace period before trying again


def test_previously_known_networks_are_never_deleted():
    m, nm, clock = make()
    nm.profiles = {"OldHome", "Office"}                       # networks saved earlier
    nm.accept["Cafe"] = ""
    base = _enter(m, clock)
    _post(base + "/connect", ssid="Cafe", password="")
    assert _wait(lambda: nm.is_online)
    assert nm.profiles >= {"OldHome", "Office", "Cafe"}       # success: old ones kept, new one added
    assert not any(c.startswith("forget") for c in nm.calls)

    m2, nm2, clock2 = make()
    nm2.profiles = {"OldHome", "Office"}
    base2 = _enter(m2, clock2)
    _post(base2 + "/connect", ssid="Home", password="wrong-password")
    assert _wait(lambda: "forget Home" in nm2.calls)
    assert nm2.profiles == {"OldHome", "Office"}              # failure: only the profile of THIS attempt is removed
    m2.close()


def test_hotspot_stays_for_the_whole_session_by_default():
    """The default: no automatic retry of the known networks, nothing closes the hotspot while somebody is working."""
    clock = Clock()
    nm = FakeNM()
    m = ws.SetupManager(nm, "hotspotpw", grace=45, port=0, host="127.0.0.1", clock=clock, sleep=lambda s: None, join_delay=0.0)
    assert m.retry == 0
    base = _enter(m, clock)
    calls = list(nm.calls)
    for _ in range(20):
        clock.t += 3600                                   # hours with nobody visiting the page and no device counted
        nm.stations_n = 0
        m.tick()
    assert m.ap_up and m.server is not None and nm.calls == calls      # never stopped, never rescanned, no iw polling needed
    nm.is_online = True                                   # even if something else comes online, the hotspot is not taken away
    clock.t += 3600
    m.tick()
    assert m.ap_up and "stop_ap" not in nm.calls
    code, _ = _post(base + "/connect", ssid="Home", password="secret-pw")          # choosing a network is the way out
    assert code == 200
    assert _wait(lambda: m.server is None) and not m.ap_up
