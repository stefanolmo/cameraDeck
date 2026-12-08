"""Wi-Fi setup hotspot for the bridge Pi: when the Pi cannot join any known network it opens its own hotspot, and a web page
(reached with a phone) lets you pick the new Wi-Fi and type its password.

Runs as root (systemd) on a machine with NetworkManager. Python standard library only; talks to the system through `nmcli`.

    python3 -m cameradeck.wifisetup --password-file /etc/cameradeck/setup-password

Behaviour
  * Watches the connection. Offline for `--grace` seconds (default 45, also covers boot) -> setup mode.
  * Setup mode: scans the visible networks FIRST (a single-radio Pi cannot scan while it is an access point), then starts the
    hotspot "CameraDeck-Setup" (WPA2, password from the file) and serves the page on http://10.42.0.1/.
  * Join: the hotspot is stopped and the new network is tried. Success -> done, the page server stops. Failure (wrong password,
    out of range) -> the half-made profile is deleted, the hotspot comes back and the page shows the error.
  * Once the hotspot is open it STAYS open for the whole working session: until a network is chosen on the page (or from the app's
    Wi-Fi window) or the Pi is restarted. Nothing switches it off behind your back while you work.
    Optional `--retry N` (seconds, default 0 = never): when nobody has been connected to the hotspot for N seconds the known
    networks are tried again (for an unattended Pi after a power cut), then the hotspot returns if that fails.
The page server only exists while the hotspot is up: it is never reachable from your normal network.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HELPER = "/usr/local/lib/cameradeck/nm-helper"      # root helper installed by install-pi.sh (see packaging/cameradeck-nm-helper)
AP_NAME = "CameraDeck-Setup"           # NetworkManager profile name and SSID of the hotspot
AP_ADDRESS = "10.42.0.1"               # what NetworkManager's "shared" mode uses for the hotspot interface


def log(msg: str) -> None:
    sys.stderr.write(f"wifisetup: {msg}\n")
    sys.stderr.flush()


def split_t(line: str) -> list[str]:
    """Split a line of `nmcli -t` output on ':' honouring its '\\:' and '\\\\' escapes."""
    out, cur, i = [], [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
        elif c == ":":
            out.append("".join(cur))
            cur = []
            i += 1
        else:
            cur.append(c)
            i += 1
    out.append("".join(cur))
    return out


def unescape_t(s: str) -> str:
    return "".join(split_t(s.replace(":", "\\:")))      # undo nmcli's backslash escapes inside a single value


class Network:
    def __init__(self, ssid: str, signal: int = 0, security: str = "", active: bool = False):
        self.ssid, self.signal, self.security, self.active = ssid, signal, security, active

    @property
    def open(self) -> bool:
        return self.security in ("", "--")


class NM:
    """Thin wrapper around nmcli. The tests replace it with a fake."""

    def __init__(self, ifname: str = ""):
        self.ifname = ifname

    def run(self, *args: str, timeout: float = 30.0) -> tuple[int, str]:
        try:
            p = subprocess.run(["nmcli", *args], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "timeout"
        except OSError as e:
            return 127, str(e)
        return p.returncode, (p.stdout if p.returncode == 0 else (p.stderr or p.stdout)).strip()

    def _helper(self, op: str, timeout: float = 90.0, **payload) -> tuple[int, str]:
        """Run a privileged operation through the root helper. The request, secrets included, goes on its STDIN: `sudo` logs
        command lines, so a password must never be in one."""
        payload.update(op=op, ifname=self.wifi_device())
        try:
            p = subprocess.run(["sudo", "-n", HELPER], input=json.dumps(payload), capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "timeout"
        except OSError as e:
            return 127, str(e)
        if p.returncode != 0:                                  # sudo itself refused (no rule, no helper): say what to do
            why = (p.stderr or p.stdout or "").strip()
            return p.returncode, f"{why or 'sudo refused'} — run install-pi.sh again to install the Wi-Fi helper"
        try:
            r = json.loads(p.stdout)
            return int(r["rc"]), str(r["out"])
        except (ValueError, KeyError, TypeError):
            return 1, "the Wi-Fi helper answered nonsense"

    def _priv(self, direct: list[str], op: str, timeout: float = 60.0, **payload) -> tuple[int, str]:
        """A command that changes connections. Tried directly first (works where polkit allows it: the password then only
        appears in this process's own argument list); when NetworkManager says the user lacks the right, through the root helper."""
        rc, out = self.run(*direct, timeout=timeout)
        if rc != 0 and os.geteuid() != 0 and any(w in out.lower() for w in ("privilege", "not authorized", "permission")):
            return self._helper(op, timeout, **payload)
        return rc, out

    def available(self) -> bool:
        return shutil.which("nmcli") is not None

    def wifi_device(self) -> str:
        if self.ifname:
            return self.ifname
        rc, out = self.run("-t", "-f", "DEVICE,TYPE", "device")
        for line in out.splitlines():
            dev, _, typ = line.partition(":")
            if typ == "wifi":
                return dev
        return "wlan0"

    def online(self) -> bool:
        """Is some Wi-Fi or Ethernet connection (other than our own hotspot) active?"""
        rc, out = self.run("-t", "-f", "NAME,TYPE", "connection", "show", "--active")
        for line in out.splitlines():
            parts = split_t(line)
            if len(parts) >= 2 and parts[0] != AP_NAME and parts[1] in ("802-11-wireless", "802-3-ethernet"):
                return True
        return False

    def wifi_profiles(self) -> set[str]:
        rc, out = self.run("-t", "-f", "NAME,TYPE", "connection", "show")
        names = set()
        for line in out.splitlines():
            parts = split_t(line)
            if len(parts) >= 2 and parts[1] == "802-11-wireless" and parts[0] != AP_NAME:
                names.add(parts[0])
        return names

    def scan(self, rescan: str = "yes") -> list[Network]:
        """Visible networks, strongest first. rescan: 'yes' = new radio scan (a few seconds), 'auto' = NetworkManager's
        cached list (instant, may be some seconds old)."""
        rc, out = self.run("-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list", "ifname", self.wifi_device(),
                           "--rescan", rescan, timeout=40)
        best: dict[str, Network] = {}
        for line in out.splitlines():
            parts = split_t(line)
            if len(parts) < 4 or not parts[1]:
                continue
            sig = int(parts[2]) if parts[2].isdigit() else 0
            active = parts[0].strip() == "*"
            cur = best.get(parts[1])
            if cur is None or sig > cur.signal or active:
                best[parts[1]] = Network(parts[1], sig, parts[3], active or (cur is not None and cur.active))
        return sorted(best.values(), key=lambda n: (not n.active, -n.signal))

    def known_ssids(self) -> dict[str, str]:
        """SSID -> profile name for every saved Wi-Fi network (the hotspot profile excluded)."""
        out: dict[str, str] = {}
        for name in sorted(self.wifi_profiles()):
            rc, text = self.run("-t", "-f", "802-11-wireless.ssid", "connection", "show", "id", name)
            ssid = unescape_t(text.partition(":")[2]) if rc == 0 else ""
            if ssid and (ssid not in out or name == ssid):
                out[ssid] = name
        return out

    def add_profile(self, ssid: str, password: str = "", hidden: bool = False) -> tuple[bool, str]:
        """Save a network (WPA/WPA2-PSK or open) WITHOUT joining it: the Pi will use it automatically when it is in range.
        An already saved network of the same name is updated instead of duplicated."""
        known = self.known_ssids()
        if ssid in known:
            args = ["connection", "modify", "id", known[ssid], "802-11-wireless.hidden", "yes" if hidden else "no",
                    "connection.autoconnect", "yes"]
            if password:
                args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
            return self._rc(self._priv(args, "modify", profile=known[ssid], password=password, hidden=hidden))
        else:
            args = ["connection", "add", "type", "wifi", "ifname", self.wifi_device(), "con-name", ssid, "ssid", ssid,
                    "connection.autoconnect", "yes"]
            if password:
                args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
            if hidden:
                args += ["802-11-wireless.hidden", "yes"]
        return self._rc(self._priv(args, "add", ssid=ssid, password=password, hidden=hidden))

    @staticmethod
    def _rc(res: tuple[int, str]) -> tuple[bool, str]:
        return res[0] == 0, res[1]

    def active_wifi_profile(self) -> str:
        rc, text = self.run("-t", "-f", "NAME,TYPE", "connection", "show", "--active")
        for line in text.splitlines():
            parts = split_t(line)
            if len(parts) >= 2 and parts[1] == "802-11-wireless" and parts[0] != AP_NAME:
                return parts[0]
        return ""

    def up(self, profile: str) -> tuple[bool, str]:
        return self._rc(self._priv(["connection", "up", "id", profile, "ifname", self.wifi_device()], "up", profile=profile))

    def start_ap(self, password: str) -> bool:
        dev = self.wifi_device()
        self.run("connection", "delete", "id", AP_NAME)
        rc, out = self.run("connection", "add", "type", "wifi", "ifname", dev, "con-name", AP_NAME, "autoconnect", "no",
                           "ssid", AP_NAME, "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg",
                           "ipv4.method", "shared", "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password)
        if rc != 0:
            log(f"cannot create the hotspot profile: {out}")
            return False
        rc, out = self.run("connection", "up", "id", AP_NAME, timeout=40)
        if rc != 0:
            log(f"cannot start the hotspot: {out}")
        return rc == 0

    def stop_ap(self) -> None:
        self.run("connection", "down", "id", AP_NAME)

    def join(self, ssid: str, password: str, hidden: bool) -> tuple[bool, str]:
        args = ["--wait", "40", "device", "wifi", "connect", ssid, "ifname", self.wifi_device()]
        if password:
            args += ["password", password]
        if hidden:
            args += ["hidden", "yes"]
        return self._rc(self._priv(args, "join", ssid=ssid, password=password, hidden=hidden))

    def forget(self, name: str) -> None:
        self._priv(["connection", "delete", "id", name], "forget", profile=name)

    def stations(self) -> int:
        """Devices currently connected to the hotspot (0 if it cannot be told)."""
        try:
            p = subprocess.run(["iw", "dev", self.wifi_device(), "station", "dump"], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return 0
        return p.stdout.count("Station ") if p.returncode == 0 else 0


def switch_network(nm, ssid: str, password: str = "", visible: set[str] | None = None, hidden: bool | None = None) -> tuple[bool, str]:
    """Move the Wi-Fi to `ssid`. A saved network is simply brought up; a new one is joined with `password`. `hidden` says whether
    it is a hidden network; None = decide from `visible` (the networks seen in a scan) and, if that was wrong ("No network with
    SSID ... found"), try once the other way. If the switch fails the half-made profile is removed and the previous network is
    brought back, so a wrong password does not strand the Pi."""
    prev = nm.active_wifi_profile()
    known = nm.known_ssids()
    if ssid in known and not password:
        ok, msg = nm.up(known[ssid])
    else:
        before = nm.wifi_profiles()
        guess = ssid not in (visible or set())
        ok, msg = nm.join(ssid, password, hidden=guess if hidden is None else hidden)
        if not ok and hidden is None and "no network with ssid" in msg.lower():
            ok, msg = nm.join(ssid, password, hidden=not guess)         # the scan was stale or lied: the other way
        if not ok:
            for name in nm.wifi_profiles() - before:
                nm.forget(name)
    if not ok and prev:
        nm.up(prev)
    return ok, msg


# ------------------------------------------------------------------------------------------------------- the page
PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Camera Deck Wi-Fi</title><style>
body{{margin:0;background:#0f1218;color:#e5e7eb;font:16px system-ui,sans-serif}}main{{max-width:30rem;margin:0 auto;padding:1.2rem}}
h1{{font-size:1.25rem;margin:.2rem 0 1rem}}h1 b{{color:#34d399}}label{{display:block;margin:.9rem 0 .3rem;color:#9ca3af;font-size:.85rem}}
input,button{{width:100%;box-sizing:border-box;padding:.75rem;border-radius:8px;border:1px solid #2a3140;background:#171c26;color:inherit;font:inherit}}
button{{background:#34d399;color:#06281c;border:0;font-weight:600;margin-top:1.1rem}}button.sec{{background:#171c26;color:#e5e7eb;border:1px solid #2a3140;margin-top:.6rem}}
.box{{padding:.8rem;border-radius:8px;margin:.8rem 0}}.err{{background:#3b1a1f;border:1px solid #f87171}}.ok{{background:#12301f;border:1px solid #34d399}}
small{{color:#9ca3af}}</style></head><body><main><h1>Camera <b>Deck</b> &middot; Wi-Fi</h1>{body}</main></body></html>"""


def render_index(nets: list[Network], error: str, status: str) -> str:
    box = ""
    if error:
        box += f'<div class="box err"><b>Could not join the network.</b><br>{html.escape(error)}<br><small>Check the password and try again.</small></div>'
    if status:
        box += f'<div class="box ok">{html.escape(status)}</div>'
    opts = "".join(f'<option value="{html.escape(n.ssid, quote=True)}">{html.escape(n.ssid)} ({n.signal}%'
                   f'{"" if n.open else ", secured"})</option>' for n in nets)
    return PAGE.format(body=f"""{box}
<p>This Raspberry Pi could not find a known Wi-Fi network. Choose the one it should use from now on.</p>
<form method="post" action="/connect">
<label>Network (pick from the list or type a hidden one)</label>
<input name="ssid" list="nets" required maxlength="32" autocomplete="off" autocapitalize="off"><datalist id="nets">{opts}</datalist>
<label>Password (empty for an open network)</label><input name="password" type="password" maxlength="63" autocomplete="off">
<button type="submit">Connect</button></form>
<form method="post" action="/rescan"><button class="sec" type="submit">Scan again</button></form>
<p><small>While connecting, this hotspot switches off and your phone leaves it. If the Pi succeeds, the hotspot stays gone:
reconnect the phone and the PC to the new network. If it fails, the hotspot comes back after about a minute and this page shows why.</small></p>""")


def render_wait(msg: str) -> str:
    return PAGE.format(body=f'<div class="box ok">{html.escape(msg)}</div>')


# ------------------------------------------------------------------------------------------------------- the manager
class SetupManager:
    def __init__(self, nm: NM, ap_password: str, grace: float = 45.0, retry: float = 0.0, port: int = 80,
                 host: str = "0.0.0.0", clock=time.monotonic, sleep=time.sleep, join_delay: float = 1.5):
        if not 8 <= len(ap_password) <= 63:
            raise ValueError("the hotspot password must be 8-63 characters")
        self.nm, self.ap_password = nm, ap_password
        self.grace, self.retry, self.port, self.host = grace, retry, port, host
        self.clock, self.sleep, self.join_delay = clock, sleep, join_delay
        self.lock = threading.RLock()
        self.ap_up = False
        self.networks: list[Network] = []
        self.error = ""
        self.status = ""
        self.last_activity = 0.0
        self.offline_since: float | None = None
        self.server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ---- state machine, one call per poll
    def tick(self) -> None:
        now = self.clock()
        with self.lock:
            if self.ap_up:
                if not self.retry:                         # sticky: stay a hotspot for the whole session
                    return
                if self.nm.online():                       # somebody else brought us online (e.g. Ethernet)
                    log("online again: closing the hotspot")
                    self._leave_setup()
                    return
                if self.nm.stations() > 0:
                    self.last_activity = now
                elif now - self.last_activity >= self.retry:
                    self._retry_known(now)
                return
            if self.nm.online():
                self.offline_since = None
                return
            if self.offline_since is None:
                self.offline_since = now
            if now - self.offline_since >= self.grace:
                self._enter_setup(now)

    def _enter_setup(self, now: float) -> None:
        log("no network: starting the setup hotspot")
        self.networks = self.nm.scan()                    # before the hotspot: one radio cannot scan while in AP mode
        if not self._start_ap(now):
            self.offline_since = now                      # try again after another grace period, not every poll

    def _start_ap(self, now: float) -> bool:
        if not self.nm.start_ap(self.ap_password):
            return False
        self.ap_up = True
        self.last_activity = now
        self._serve()
        return True

    def _leave_setup(self) -> None:
        self.nm.stop_ap()
        self.ap_up = False
        self._unserve()
        self.offline_since = None

    def _retry_known(self, now: float) -> None:
        log("nobody used the hotspot: trying the known networks again")
        self.nm.stop_ap()
        self.ap_up = False
        deadline = self.clock() + 25
        while self.clock() < deadline:
            if self.nm.online():
                self._unserve()
                return
            self.sleep(1.0)
        self.networks = self.nm.scan()
        self._start_ap(self.clock())

    # ---- actions from the page
    def rescan(self) -> None:
        with self.lock:
            self.nm.stop_ap()
            self.ap_up = False
            self.networks = self.nm.scan()
            self._start_ap(self.clock())

    def join(self, ssid: str, password: str) -> None:
        """Called from a helper thread after the HTTP answer has been sent (the hotspot is about to disappear)."""
        with self.lock:
            hidden = ssid not in {n.ssid for n in self.networks}
            before = self.nm.wifi_profiles()
            self.nm.stop_ap()
            self.ap_up = False
            ok, msg = self.nm.join(ssid, password, hidden)
            if ok:
                log(f"joined {ssid!r}")
                self.error, self.status = "", ""
                self._unserve()
                self.offline_since = None
                return
            log(f"could not join {ssid!r}: {msg}")
            for name in self.nm.wifi_profiles() - before:      # do not keep a profile with a wrong password
                self.nm.forget(name)
            self.error = msg or "connection failed"
            self._start_ap(self.clock())

    # ---- web server (exists only while the hotspot is up)
    def _serve(self) -> None:
        if self.server is not None:
            return
        mgr = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "CameraDeckWifi/1"

            def log_message(self, *a):
                pass

            def _send(self, body: str, status: int = 200) -> None:
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):                              # every path: phones probe odd URLs to detect captive portals
                mgr.last_activity = mgr.clock()
                if urlsplit(self.path).path == "/api/networks":
                    return self._send(json.dumps([{"ssid": n.ssid, "signal": n.signal} for n in mgr.networks]))
                self._send(render_index(mgr.networks, mgr.error, mgr.status))

            def do_POST(self):
                mgr.last_activity = mgr.clock()
                n = min(int(self.headers.get("Content-Length") or 0), 4096)
                form = parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
                path = urlsplit(self.path).path
                if path == "/rescan":
                    threading.Thread(target=mgr.rescan, daemon=True).start()
                    return self._send(render_wait("Scanning: the hotspot restarts in about 15 seconds. Reconnect your phone "
                                                  "to CameraDeck-Setup and reload this page."))
                if path == "/connect":
                    ssid = (form.get("ssid") or [""])[0].strip()
                    pw = (form.get("password") or [""])[0]
                    problem = ("Enter the network name." if not ssid or len(ssid.encode()) > 32 else
                               "A password must be 8-63 characters." if pw and not 8 <= len(pw) <= 63 else "")
                    if problem:
                        mgr.error = problem
                        return self._send(render_index(mgr.networks, mgr.error, ""), 400)
                    mgr.error = ""
                    mgr.status = ""
                    threading.Timer(mgr.join_delay, mgr.join, (ssid, pw)).start()
                    return self._send(render_wait(f"Connecting to {ssid}… The hotspot is switching off now. If it comes back "
                                                  "in about a minute, the connection failed: reconnect the phone to "
                                                  "CameraDeck-Setup and reload this page to see why. Otherwise reconnect the "
                                                  "phone and the PC to your network."))
                self._send(render_index(mgr.networks, mgr.error, mgr.status), 404)

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.server.daemon_threads = True
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()
        log(f"setup page on http://{AP_ADDRESS}:{self.port}/")

    def _unserve(self) -> None:
        srv, self.server = self.server, None
        if srv is not None:
            threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()), daemon=True).start()

    def close(self) -> None:
        self._unserve()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cameradeck-wifisetup", description="Wi-Fi setup hotspot for the bridge Pi")
    ap.add_argument("--password-file", required=True, help="file with the hotspot password (8-63 characters)")
    ap.add_argument("--grace", type=float, default=45.0, help="seconds offline before the hotspot starts")
    ap.add_argument("--retry", type=float, default=0.0,
                    help="0 (default) = once the hotspot is open it stays open until a network is chosen or the Pi restarts; "
                         "N = after N seconds without any device connected, try the known networks again")
    ap.add_argument("--port", type=int, default=80)
    ap.add_argument("--ifname", default="", help="Wi-Fi interface (default: the first one NetworkManager reports)")
    args = ap.parse_args(argv)
    with open(args.password_file) as f:
        password = f.read().strip()
    mgr = SetupManager(NM(args.ifname), password, args.grace, args.retry, args.port)
    log(f"watching the connection (hotspot after {args.grace:.0f} s offline)")
    try:
        while True:
            try:
                mgr.tick()
            except Exception as e:                       # keep watching whatever happens
                log(f"error: {type(e).__name__}: {e}")
            time.sleep(3.0)
    except KeyboardInterrupt:
        pass
    finally:
        mgr.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
