"""Camera bridge server: runs on the machine the camera is plugged into (e.g. a Raspberry Pi) and exposes it over HTTP.

Python standard library only (plus python3-gphoto2 for a real camera): no Qt, nothing to compile, light enough for a
Raspberry Pi 3A+. Camera Deck connects to it with the "Raspberry Pi bridge" source (`remote.py`).

    python3 -m cameradeck.server --port 8080 --token-file /etc/cameradeck/token

API (JSON unless noted; every request needs `Authorization: Bearer <token>` when a token is set)
    GET  /api/info        {"api": 1, "model", "serial", "firmware", "transport", "wifi"}   (connects to the camera if needed)
    GET  /api/settings    {key: {"value", "choices", "readonly"}}
    POST /api/settings    {"key", "value"}
    GET  /api/preview     one live view frame (image/jpeg)
    POST /api/capture     {"download": bool}  -> the picture (application/octet-stream, X-Filename) or {"stored": true}
    POST /api/autofocus
    POST /api/liveview    {"on": bool}
    GET  /                the web interface (a single self-contained page; the page itself needs no token, its API calls do)
    GET  /api/stream      live view as multipart/x-mixed-replace MJPEG (one camera reader shared by all viewers)
    GET  /api/status      {"viewers", "live", "error", "job": {...}}
    POST /api/job         {"type": "timelapse", "interval", "count"} | {"type": "bracket", "offsets": [..]} | {"type": "stop"}
                          runs on the bridge; the pictures stay on the camera's memory card (nothing is downloaded)
    POST /api/focus       {"x", "y"}  touch autofocus, fractions 0..1 of the live view image
    GET  /api/wifi        ?rescan=1 for a fresh radio scan -> {"current", "networks": [{"ssid", "signal" 0-100, "security",
                          "known", "active", "visible"}]}   (needs NetworkManager)
    GET  /api/wifi/result {"state": "idle"|"switching"|"done"|"failed", "ssid", "message"}  outcome of the last switch (readable again
                          once the Pi is back on a network the client can reach, e.g. after a failed attempt)
    POST /api/wifi/add    {"ssid", "password"?, "hidden"?}  save a network (WPA/WPA2 or open) without joining it; answers when done
    POST /api/wifi/connect {"ssid", "password"?, "hidden"?}  answers at once, then (1 s later) switches this machine to that network:
                          the connection to the bridge drops and the client must join the same network

One lock serialises all camera access (libgphoto2 is not thread-safe). If the camera disappears (cable pulled, camera
off) the next request reconnects. Errors come back as HTTP 502 with {"error": "..."}.
"""
from __future__ import annotations

import argparse
import dataclasses
import hmac
import json
import os
import shutil
import sys
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import urlsplit

from .backend import CameraBackend, CameraError, CameraLost, pretty_value
from .jobs import JobRunner
from .wifisetup import NM, switch_network

API_VERSION = 1
MAX_BODY = 64 * 1024


def wifi_name() -> str:
    """SSID of the Wi-Fi this machine is connected to ("" if wired, not on Wi-Fi, or it cannot be told)."""
    from .wifisetup import split_t
    for cmd in (["nmcli", "-t", "-f", "ACTIVE,SSID", "device", "wifi"], ["iwgetid", "-r"]):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode != 0:
            continue
        if cmd[0] == "iwgetid":
            return p.stdout.strip()
        for line in p.stdout.splitlines():
            parts = split_t(line)
            if len(parts) >= 2 and parts[0] == "yes":
                return parts[1]
        return ""
    return ""


def log(msg: str) -> None:
    sys.stderr.write(msg + "\n")                    # stderr = journalctl for the systemd service
    sys.stderr.flush()


FRAME_MIN_S = 0.04              # live view stream cap: 25 frames/s


class Bridge:
    """Owns the camera connection; every operation goes through `call` so access is serialised and self-healing.

    It also owns the single live view reader for the web interface: any number of browsers get the latest frame, the camera
    is read once per frame, and a command (shutter, autofocus, a setting) is let in between two frames."""

    def __init__(self, factory: Callable[[], CameraBackend]):
        self.factory = factory
        self.lock = threading.RLock()
        self.cam: CameraBackend | None = None
        self.info = None
        self._wl = threading.Lock()
        self._waiting = 0                          # commands queued for the camera lock: the frame reader steps aside for them
        self._cond = threading.Condition()
        self._frame: bytes | None = None
        self._seq = 0
        self._viewers = 0
        self._producer: threading.Thread | None = None
        self._reset_live = False
        self.stream_error = ""
        self.live_api = False                      # live view explicitly switched on through /api/liveview (desktop app)
        self.jobs = JobRunner(self.call)

    def _ensure(self) -> CameraBackend:
        if self.cam is None:
            try:
                cam = self.factory()
                self.info = cam.connect()
            except CameraError as e:
                log(f"camera connect failed: {e}")
                raise
            self.cam = cam
            log(f"camera connected: {self.info.model} ({self.info.transport})")
        return self.cam

    def _drop(self) -> None:
        cam, self.cam = self.cam, None
        if cam is not None:
            try:
                cam.disconnect()
            except Exception:
                pass

    def call(self, fn: Callable[[CameraBackend], object], _producer: bool = False):
        if not _producer:
            with self._wl:
                self._waiting += 1
        try:
            self.lock.acquire()
        finally:
            if not _producer:
                with self._wl:
                    self._waiting -= 1
        try:
            cam = self._ensure()
            try:
                return fn(cam)
            except CameraLost as e:                   # switched off / cable pulled: the connection object is dead
                log(f"camera lost: {e}")
                self._drop()
                raise
            except CameraError as err:
                try:                                  # a refused command, or a camera that stopped answering?
                    cam.get_settings()
                except CameraError as probe:
                    log(f"camera not answering after an error ({probe}): dropping the connection")
                    self._drop()
                raise err
        finally:
            self.lock.release()

    # ---- live view shared by the browsers
    def viewer_add(self) -> None:
        with self._cond:
            self._viewers += 1
            if self._producer is None or not self._producer.is_alive():
                self._producer = threading.Thread(target=self._produce, name="liveview", daemon=True)
                self._producer.start()

    def viewer_remove(self) -> None:
        with self._cond:
            self._viewers -= 1

    def viewers(self) -> int:
        return self._viewers

    def wait_frame(self, seq: int, timeout: float = 5.0) -> tuple[bytes | None, int]:
        with self._cond:
            self._cond.wait_for(lambda: self._seq != seq, timeout)
            return (self._frame, self._seq) if self._seq != seq else (None, seq)

    def _produce(self) -> None:
        errors = 0

        def grab(c):
            if self._reset_live:                      # after a shot or a reconnect the camera may have left live view
                c.set_live_view(False)
                self._reset_live = False
            c.set_live_view(True)
            return c.preview()

        while True:
            with self._cond:
                if self._viewers <= 0:
                    self._producer = None            # under the lock: a viewer arriving now starts a fresh reader
                    break
            if self._waiting:
                time.sleep(0.01)
                continue
            t0 = time.monotonic()
            try:
                frame = self.call(grab, _producer=True)
                errors = 0
                self.stream_error = ""
                with self._cond:
                    self._frame, self._seq = frame, self._seq + 1
                    self._cond.notify_all()
            except CameraError as e:
                errors += 1
                self._reset_live = True
                self.stream_error = str(e)
                time.sleep(min(2.0, 0.3 * errors))
                continue
            except Exception as e:
                log(f"live view reader: {type(e).__name__}: {e}")
                time.sleep(1.0)
                continue
            dt = time.monotonic() - t0
            if dt < FRAME_MIN_S:
                time.sleep(FRAME_MIN_S - dt)
        with self._cond:
            idle = self._viewers <= 0
        if idle and not self.live_api:                # the last browser left: do not leave the camera in live view
            try:
                self.call(lambda c: c.set_live_view(False), _producer=True)
            except CameraError:
                pass
        self.stream_error = ""

    def close(self) -> None:
        self.jobs.stop()
        with self.lock:
            self._drop()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"                     # keep-alive: one TCP connection for the whole live view
    server_version = "CameraDeckBridge/1"

    def log_message(self, fmt, *args):
        if getattr(self.server, "verbose", False):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---- plumbing
    def _send(self, status: int, body: bytes, ctype: str = "application/json", headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status: int = 200) -> None:
        self._send(status, json.dumps(obj).encode())

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("request too large")
        raw = self.rfile.read(n) if n else b""
        data = json.loads(raw) if raw else {}
        if not isinstance(data, dict):
            raise ValueError("JSON object expected")
        return data

    def _authorised(self) -> bool:
        tok = self.server.token
        if not tok:
            return True
        got = self.headers.get("Authorization", "")
        return hmac.compare_digest(got.encode(), f"Bearer {tok}".encode())

    def _dispatch(self, method: str) -> None:
        try:
            body = self._body() if method == "POST" else {}      # always consume the body: keeps the connection in sync
            name = self.path.split("?")[0].strip("/").replace("/", "_")
            if not (method == "GET" and name in ("", "ui")) and not self._authorised():      # only the web page itself is public
                return self._json({"error": "invalid or missing token"}, 401)
            route = getattr(self, "_" + method.lower() + "_" + name, None)
            if route is None:
                return self._json({"error": "not found"}, 404)
            route(body)
        except CameraError as e:
            self._log_error(method, f"camera error: {e}")
            self._json({"error": str(e)}, 502)
        except (ValueError, KeyError, TypeError) as e:
            self._log_error(method, f"bad request: {e}")
            self._json({"error": f"bad request: {e}"}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:                                     # never kill the connection thread silently
            import traceback
            self._log_error(method, traceback.format_exc().rstrip())
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def _log_error(self, method: str, text: str) -> None:
        """Failures always go to stderr (= journalctl for the service), whatever --verbose says."""
        log(f"{method} {self.path}: {text}")

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    # ---- routes
    def _get_api_info(self, _):
        br = self.server.bridge
        # A client (re)connecting must never be handed a stale connection: really talk to the camera. If that finds it
        # dead the connection is dropped and the second attempt builds a fresh one (this is what lets a camera that was
        # switched off and on again come back without restarting anything).
        try:
            br.call(lambda c: c.get_settings())
        except CameraLost:
            br.call(lambda c: c.get_settings())
        self._json({"api": API_VERSION, **dataclasses.asdict(br.info), "wifi": wifi_name()})

    def _get_(self, _):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "index.html")
        try:
            with open(path, "rb") as f:
                page = f.read()
        except OSError:
            return self._json({"error": "web interface not installed"}, 404)
        self._send(200, page, "text/html; charset=utf-8", {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    _get_ui = _get_

    def _get_api_settings(self, _):
        s = self.server.bridge.call(lambda c: c.get_settings())
        # "labels": human-readable form of the raw values the camera uses (1/800 for 0.0012s...); only where it differs
        self._json({k: {"value": v.value, "choices": v.choices, "readonly": v.readonly,
                        "labels": {c: pretty_value(k, c) for c in [v.value, *v.choices] if pretty_value(k, c) != c}}
                    for k, v in s.items()})

    def _get_api_status(self, _):
        br = self.server.bridge
        self._json({"viewers": br.viewers(), "live": br.live_api or br.viewers() > 0, "error": br.stream_error,
                    "job": br.jobs.status()})

    def _post_api_job(self, body):
        jobs = self.server.bridge.jobs
        if body.get("type") == "stop":
            jobs.stop()
        else:
            jobs.start(body)
        self._json({"ok": True, "job": jobs.status()})

    def _get_api_stream(self, _):
        br = self.server.bridge
        # ?raw=1 (the web page): same framing but a neutral content type. Safari handles multipart/x-mixed-replace specially even
        # for fetch(), which breaks the page's own frame parser; browsers showing the URL in an <img> use the plain endpoint.
        raw = "raw=1" in urlsplit(self.path).query
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream" if raw else "multipart/x-mixed-replace; boundary=frame")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        br.viewer_add()
        seq = 0
        try:
            while not getattr(self.server, "stopping", False):
                frame, seq = br.wait_frame(seq, 5.0)
                if frame is None:
                    continue
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(frame))
                self.wfile.write(frame)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                                              # the browser went away
        finally:
            br.viewer_remove()

    def _post_api_settings(self, body):
        key, value = str(body["key"]), str(body["value"])
        self.server.bridge.call(lambda c: c.set_setting(key, value))
        self._json({"ok": True})

    def _get_api_preview(self, _):
        data = self.server.bridge.call(lambda c: c.preview())
        self._send(200, data, "image/jpeg")

    def _post_api_capture(self, body):               # {"download": false} keeps the picture on the camera (what the web page sends)
        if not body.get("download", True):
            self.server.bridge.call(lambda c: c.capture(None))
            return self._json({"stored": True})
        tmp = tempfile.mkdtemp(prefix="cameradeck-")
        try:
            path = self.server.bridge.call(lambda c: c.capture(tmp))
            if not path:
                raise CameraError("the camera did not return a file")
            with open(path, "rb") as f:
                data = f.read()
            self._send(200, data, "application/octet-stream", {"X-Filename": os.path.basename(path)})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _post_api_autofocus(self, _):
        self.server.bridge.call(lambda c: c.autofocus())
        self._json({"ok": True})

    def _post_api_focus(self, body):
        x, y = float(body["x"]), float(body["y"])
        detail = self.server.bridge.call(lambda c: c.focus_at(x, y))
        self._json({"ok": True, "detail": detail or ""})

    def _nm(self):
        nm = self.server.nm
        if not nm.available():
            raise CameraError("this machine has no NetworkManager (nmcli): its Wi-Fi cannot be managed from here")
        return nm

    def _get_api_wifi(self, _):
        nm = self._nm()
        fresh = "rescan=1" in urlsplit(self.path).query
        nets = nm.scan("yes" if fresh else "auto")
        known = nm.known_ssids()
        rows = [{"ssid": n.ssid, "signal": n.signal, "security": n.security, "known": n.ssid in known,
                 "active": n.active, "visible": True} for n in nets]
        seen = {n.ssid for n in nets}
        rows += [{"ssid": s, "signal": 0, "security": "", "known": True, "active": False, "visible": False}
                 for s in sorted(set(known) - seen)]                       # saved but out of range
        current = next((r["ssid"] for r in rows if r["active"]), "") or wifi_name()
        self._json({"current": current, "networks": rows})

    def _get_api_wifi_result(self, _):
        self._json(dict(self.server.wifi_state))

    def _post_api_wifi_add(self, body):
        nm = self._nm()
        ssid, password, hidden = str(body["ssid"]), str(body.get("password", "")), bool(body.get("hidden", False))
        if not ssid or len(ssid.encode()) > 32:
            raise ValueError("invalid network name")
        if password and not 8 <= len(password) <= 63:
            raise ValueError("a Wi-Fi password must be 8-63 characters")
        with self.server.wifi_lock:
            updated = ssid in nm.known_ssids()
            ok, msg = nm.add_profile(ssid, password, hidden)
        if not ok:
            raise CameraError(f"cannot save the network: {msg}")
        log(f"wifi network {ssid!r} {'updated' if updated else 'saved'}")
        self._json({"ok": True, "updated": updated})

    def _post_api_wifi_connect(self, body):
        nm = self._nm()
        ssid, password = str(body["ssid"]), str(body.get("password", ""))
        hidden = None if body.get("hidden") is None else bool(body["hidden"])     # None = decide from a scan
        if not ssid or len(ssid.encode()) > 32:
            raise ValueError("invalid network name")
        if password and not 8 <= len(password) <= 63:
            raise ValueError("a Wi-Fi password must be 8-63 characters")
        srv = self.server
        known = ssid in nm.known_ssids()
        srv.wifi_state = {"state": "switching", "ssid": ssid, "message": ""}

        def work():
            with srv.wifi_lock:
                time.sleep(srv.wifi_delay)                    # let this answer reach the client before the link goes away
                visible = {n.ssid for n in nm.scan("auto")}
                if hidden is None and ssid not in visible and ssid not in nm.known_ssids():
                    visible = {n.ssid for n in nm.scan("yes")}      # the cache may be stale: never call a network "hidden" on its word
                ok, msg = switch_network(nm, ssid, password, visible, hidden)
                srv.wifi_state = {"state": "done" if ok else "failed", "ssid": ssid,
                                  "message": "" if ok else (msg or "the connection could not be established")}
                log(f"wifi switch to {ssid!r}: " + ("ok" if ok else f"FAILED ({msg}); previous network restored"))

        threading.Thread(target=work, daemon=True).start()
        self._json({"ok": True, "known": known})

    def _post_api_liveview(self, body):
        on = bool(body["on"])
        self.server.bridge.live_api = on
        self.server.bridge.call(lambda c: c.set_live_view(on))
        self._json({"ok": True})


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, bridge: Bridge, token: str = "", verbose: bool = False, nm=None):
        super().__init__(addr, _Handler)
        self.bridge, self.token, self.verbose = bridge, token, verbose
        self.nm = nm or NM()
        self.wifi_lock = threading.Lock()
        self.wifi_state = {"state": "idle", "ssid": "", "message": ""}
        self.wifi_delay = 1.0
        self.stopping = False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cameradeck-server", description="HTTP bridge for a camera attached to this machine")
    ap.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all interfaces)")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--camera", default="", metavar="ADDRESS",
                    help="gphoto2 port: empty = first USB camera (default), or 'ptpip:IP', 'usb:001,004'")
    ap.add_argument("--token", default=os.environ.get("CAMERADECK_TOKEN", ""), help="shared secret clients must send")
    ap.add_argument("--token-file", help="read the shared secret from this file")
    ap.add_argument("--sim", action="store_true", help="serve the built-in simulator instead of a camera (needs PySide6)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    token = args.token
    if args.token_file:
        with open(args.token_file) as f:
            token = f.read().strip()
    if args.sim:
        from .simulator import SimulatedCamera
        from PySide6.QtWidgets import QApplication
        _app = QApplication.instance() or QApplication([])      # the simulator paints with Qt
        factory: Callable[[], CameraBackend] = SimulatedCamera
    else:
        from .gphoto import GPhotoCamera
        factory = lambda: GPhotoCamera(args.camera)             # noqa: E731
    bridge = Bridge(factory)
    srv = BridgeServer((args.host, args.port), bridge, token, args.verbose)
    print(f"cameradeck bridge listening on {args.host}:{srv.server_address[1]}  "
          f"({'token required' if token else 'NO TOKEN: anyone on the network can control the camera'})", flush=True)
    try:
        bridge.call(lambda c: None)
        print(f"camera: {bridge.info.model} ({bridge.info.transport})", flush=True)
    except CameraError as e:
        print(f"camera not available yet ({e}); will retry on the first request", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.stopping = True
        srv.server_close()
        bridge.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
