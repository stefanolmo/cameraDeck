"""Client side of the camera bridge (`server.py`): a CameraBackend that talks HTTP to a Raspberry Pi (or any machine)
the camera is plugged into. Standard library only."""
from __future__ import annotations

import http.client
import json
import os

from .backend import CameraBackend, CameraError, CameraInfo, Setting

DEFAULT_PORT = 8080
API_VERSION = 1


def split_address(address: str) -> tuple[str, int]:
    """'pi.local' -> ('pi.local', 8080); 'http://10.0.0.5:9000/' -> ('10.0.0.5', 9000)."""
    a = address.strip().replace("http://", "").strip("/")
    host, sep, port = a.rpartition(":")
    if not sep or not port.isdigit():
        return a, DEFAULT_PORT
    return host, int(port)


class RemoteCamera(CameraBackend):
    name = "bridge"
    reconnect_tries = 8          # the controller keeps retrying ~40 s: time to switch the camera back on

    def __init__(self, address: str, token: str = "", timeout: float = 15.0):
        self.host, self.port = split_address(address)
        if not self.host:
            raise CameraError("bridge address is empty")
        self.token = token.strip()
        self.timeout = timeout
        self._conn: http.client.HTTPConnection | None = None

    # ---------------------------------------------------------------------------------------------------- transport
    def _request(self, method: str, path: str, body: dict | None = None, timeout: float | None = None,
                 retry: bool = True) -> tuple[http.client.HTTPResponse, bytes]:
        """One request over a persistent connection. A stale keep-alive connection is retried once, but never for a
        capture (`retry=False`): repeating a shutter release would take a second picture."""
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        for attempt in (0, 1):
            try:
                if self._conn is None:
                    self._conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
                self._conn.timeout = timeout or self.timeout
                if self._conn.sock is not None:
                    self._conn.sock.settimeout(timeout or self.timeout)
                self._conn.request(method, path, payload, headers)
                resp = self._conn.getresponse()
                data = resp.read()
                break
            except (OSError, http.client.HTTPException) as e:
                self._reset()
                if attempt == 0 and retry:
                    continue
                raise CameraError(f"bridge {self.host}:{self.port} unreachable: {e}") from e
        if resp.status != 200:
            msg = ""
            try:
                msg = json.loads(data).get("error", "")
            except (ValueError, AttributeError):
                pass
            if resp.status == 401:
                raise CameraError("bridge refused the token (check the token field)")
            raise CameraError(msg or f"bridge error HTTP {resp.status}")
        return resp, data

    def _json(self, method: str, path: str, body: dict | None = None, **kw) -> dict:
        _, data = self._request(method, path, body, **kw)
        try:
            return json.loads(data)
        except ValueError as e:
            raise CameraError("bridge sent an invalid reply") from e

    def _reset(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    # ---------------------------------------------------------------------------------------------------- CameraBackend
    def connect(self) -> CameraInfo:
        try:
            d = self._json("GET", "/api/info", timeout=30.0)     # the bridge may have to (re)connect to the camera
        except CameraError as e:
            if "unreachable" in str(e) or "token" in str(e):
                raise
            raise CameraError(f"the bridge answers, but it has no camera: {e}") from e
        if d.get("api") != API_VERSION:
            raise CameraError(f"bridge speaks API {d.get('api')}, this app needs {API_VERSION}: update both")
        return CameraInfo(d.get("model", "camera"), d.get("serial", ""), d.get("firmware", ""),
                          f"bridge {self.host}:{self.port} / {d.get('transport', '')}", d.get("wifi", ""))

    def disconnect(self) -> None:
        try:
            self.set_live_view(False)
        except CameraError:
            pass
        self._reset()

    def preview(self) -> bytes:
        _, data = self._request("GET", "/api/preview", timeout=8.0)
        return data

    def get_settings(self) -> dict[str, Setting]:
        d = self._json("GET", "/api/settings")
        return {k: Setting(k, v["value"], list(v["choices"]), bool(v["readonly"])) for k, v in d.items()}

    def set_setting(self, key: str, value: str) -> None:
        self._json("POST", "/api/settings", {"key": key, "value": value})

    def autofocus(self) -> None:
        self._json("POST", "/api/autofocus", {}, timeout=20.0)

    def set_live_view(self, on: bool) -> None:
        self._json("POST", "/api/liveview", {"on": on})

    def focus_at(self, x: float, y: float) -> str | None:
        return self._json("POST", "/api/focus", {"x": x, "y": y}, timeout=20.0).get("detail") or None

    # ---- the bridge machine's Wi-Fi (not part of CameraBackend; used by the Wi-Fi window)
    def wifi_list(self, rescan: bool = False) -> dict:
        return self._json("GET", "/api/wifi" + ("?rescan=1" if rescan else ""), timeout=45.0)

    def wifi_result(self) -> dict:
        return self._json("GET", "/api/wifi/result", timeout=8.0)

    def wifi_add(self, ssid: str, password: str = "", hidden: bool = False) -> dict:
        return self._json("POST", "/api/wifi/add", {"ssid": ssid, "password": password, "hidden": hidden}, timeout=30.0)

    def wifi_connect(self, ssid: str, password: str = "", hidden: bool | None = None) -> dict:
        body = {"ssid": ssid, "password": password}
        if hidden is not None:
            body["hidden"] = hidden
        return self._json("POST", "/api/wifi/connect", body, timeout=15.0)

    def capture(self, dest_dir: str | None) -> str | None:
        resp, data = self._request("POST", "/api/capture", {"download": dest_dir is not None}, timeout=120.0, retry=False)
        if dest_dir is None:
            return None
        name = os.path.basename(resp.getheader("X-Filename") or "capture.jpg")     # never trust a path from the network
        os.makedirs(dest_dir, exist_ok=True)
        target = os.path.join(dest_dir, name)
        base, ext = os.path.splitext(name)
        n = 1
        while os.path.exists(target):
            target = os.path.join(dest_dir, f"{base}_{n}{ext}")
            n += 1
        with open(target, "wb") as f:
            f.write(data)
        return target
