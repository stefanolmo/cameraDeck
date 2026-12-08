"""Web interface served by the bridge: public page / token-protected API, shared MJPEG stream, jobs that run on the Pi."""
import http.client
import json
import threading
import time

import pytest

from cameradeck.backend import CameraError, CameraInfo, Setting
from cameradeck.jobs import JobRunner
from cameradeck.server import Bridge, BridgeServer
from cameradeck.simulator import SimulatedCamera


@pytest.fixture
def srv():
    bridge = Bridge(SimulatedCamera)
    server = BridgeServer(("127.0.0.1", 0), bridge, token="tok")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.addr = ("127.0.0.1", server.server_address[1])
    yield server
    server.stopping = True
    server.shutdown()
    server.server_close()
    bridge.close()


def _get(srv, path, token="tok", read=True):
    c = http.client.HTTPConnection(*srv.addr, timeout=5)
    c.request("GET", path, headers={"Authorization": f"Bearer {token}"} if token else {})
    r = c.getresponse()
    return r, (r.read() if read else b"")


def test_page_is_public_but_the_api_needs_the_token(srv):
    r, body = _get(srv, "/", token=None)
    assert r.status == 200 and b"Camera" in body and r.getheader("Content-Type").startswith("text/html")
    assert _get(srv, "/ui", token=None)[0].status == 200
    assert _get(srv, "/api/status", token=None)[0].status == 401
    assert _get(srv, "/api/stream", token=None)[0].status == 401
    assert _get(srv, "/api/status")[0].status == 200


def test_page_has_no_external_resources():
    """On the Pi's own hotspot there is no internet: the page must be self-contained."""
    import os
    import re
    html = open(os.path.join(os.path.dirname(__file__), "..", "cameradeck", "web", "index.html"), encoding="utf-8").read()
    assert not re.findall(r'(?:src|href)\s*=\s*["\']https?://', html) and "//cdn" not in html and "googleapis" not in html


def test_settings_carry_readable_labels(srv):
    r, body = _get(srv, "/api/settings")
    s = json.loads(body)
    assert s["iso"]["value"] == "400" and "labels" in s["iso"]
    from cameradeck.backend import pretty_value
    assert pretty_value("shutter", "0.0012s") == "1/800"


def test_stream_is_multipart_jpeg_and_shared(srv):
    def read_frames(n):
        c = http.client.HTTPConnection(*srv.addr, timeout=10)
        c.request("GET", "/api/stream", headers={"Authorization": "Bearer tok"})
        r = c.getresponse()
        assert r.getheader("Content-Type").startswith("multipart/x-mixed-replace")
        out = []
        for _ in range(n):
            line = r.readline()
            while not line.strip().startswith(b"--frame"):          # skips the CRLF that ends the previous part
                line = r.readline()
            headers = {}
            while True:
                h = r.readline().strip()
                if not h:
                    break
                k, _, v = h.partition(b":")
                headers[k.lower()] = v.strip()
            assert headers[b"content-type"] == b"image/jpeg"
            data = r.read(int(headers[b"content-length"]))
            assert data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"
            out.append(len(data))
        c.close()
        return out
    results = []
    t = threading.Thread(target=lambda: results.append(read_frames(3)))
    t.start()
    assert len(read_frames(3)) == 3
    t.join(10)
    assert results and len(results[0]) == 3
    assert srv.bridge.viewers() <= 2


def test_last_viewer_leaving_stops_the_reader_and_switches_live_view_off(srv):
    c = http.client.HTTPConnection(*srv.addr, timeout=5)
    c.request("GET", "/api/stream", headers={"Authorization": "Bearer tok"})
    c.getresponse().read(500)
    c.close()                                           # browser closed
    end = time.time() + 6
    while srv.bridge._producer is not None and time.time() < end:
        time.sleep(0.05)
    assert srv.bridge._producer is None and srv.bridge.viewers() == 0


def test_shutter_is_served_between_frames_while_streaming(srv):
    c = http.client.HTTPConnection(*srv.addr, timeout=10)
    c.request("GET", "/api/stream", headers={"Authorization": "Bearer tok"})
    c.getresponse().read(500)
    t0 = time.monotonic()
    r, body = _get(srv, "/api/status")
    cc = http.client.HTTPConnection(*srv.addr, timeout=10)
    cc.request("POST", "/api/capture", json.dumps({"download": False}), {"Authorization": "Bearer tok", "Content-Type": "application/json"})
    resp = cc.getresponse()
    assert resp.status == 200 and json.loads(resp.read()) == {"stored": True}
    assert time.monotonic() - t0 < 3                      # not starved by the frame reader
    c.close()


class FakeBridgeCall:
    """Stands in for Bridge.call: a camera with exposure compensation that records what it is told."""

    def __init__(self, fail_on=None):
        self.log, self.exp = [], "0"
        self.fail_on = fail_on
        self.t = 0.0

    def __call__(self, fn):
        class Cam:
            def get_settings(s):
                return {"expcomp": Setting("expcomp", self.exp, ["-2", "-1", "0", "+1", "+2"])}
            def set_setting(s, k, v):
                self.log.append(f"set {k}={v}"); self.exp = v
            def capture(s, dest):
                if self.fail_on == len([x for x in self.log if x == "shot"]):
                    raise CameraError("card full")
                self.log.append("shot"); self.t += 0.01
                assert dest is None                     # the web interface never downloads
        return fn(Cam())


def _wait(runner, timeout=5):
    end = time.time() + timeout
    while runner.running and time.time() < end:
        time.sleep(0.01)
    return runner.status()


def test_bracket_job_shoots_each_offset_keeps_pictures_on_the_card_and_restores_the_value():
    call = FakeBridgeCall()
    j = JobRunner(call)
    j.start({"type": "bracket", "offsets": [-1, 0, 1]})
    st = _wait(j)
    assert st["state"] == "done" and st["done"] == 3
    assert call.log == ["set expcomp=-1", "shot", "set expcomp=0", "shot", "set expcomp=+1", "shot", "set expcomp=0"]


def test_timelapse_job_counts_shots_and_can_be_stopped():
    call = FakeBridgeCall()
    j = JobRunner(call)
    j.start({"type": "timelapse", "interval": 0.5, "count": 2})
    assert _wait(j, 6)["state"] == "done" and call.log.count("shot") == 2
    j.start({"type": "timelapse", "interval": 0.5, "count": 50})
    time.sleep(0.8)
    j.stop()
    st = _wait(j)
    assert st["state"] == "stopped" and 1 <= st["done"] < 50


def test_job_errors_are_reported_and_validation_rejects_bad_input():
    call = FakeBridgeCall(fail_on=1)
    j = JobRunner(call)
    j.start({"type": "bracket", "offsets": [-1, 0, 1]})
    st = _wait(j)
    assert st["state"] == "error" and "card full" in st["message"] and call.exp == "0"      # value restored even after the error
    for bad in ({"type": "timelapse", "interval": 0.1, "count": 5}, {"type": "timelapse", "interval": 5, "count": 0},
                {"type": "bracket", "offsets": []}, {"type": "bracket", "offsets": [9]}, {"type": "nope"}):
        with pytest.raises(ValueError):
            j.start(bad)
    j.start({"type": "timelapse", "interval": 0.5, "count": 100})
    with pytest.raises(CameraError, match="already running"):
        j.start({"type": "bracket", "offsets": [0]})
    j.stop()
    _wait(j)


def test_jobs_over_http(srv):
    def post(body):
        c = http.client.HTTPConnection(*srv.addr, timeout=5)
        c.request("POST", "/api/job", json.dumps(body), {"Authorization": "Bearer tok", "Content-Type": "application/json"})
        r = c.getresponse()
        return r.status, json.loads(r.read())
    assert post({"type": "bracket", "offsets": [-1, 1]})[0] == 200
    end = time.time() + 6
    while time.time() < end:
        st = json.loads(_get(srv, "/api/status")[1])["job"]
        if st["state"] != "running":
            break
        time.sleep(0.05)
    assert st["state"] == "done" and st["done"] == 2
    code, body = post({"type": "timelapse", "interval": 0.1, "count": 3})
    assert code == 400 and "interval" in body["error"]


def test_page_stream_uses_a_neutral_content_type_and_the_same_framing(srv):
    c = http.client.HTTPConnection(*srv.addr, timeout=5)
    c.request("GET", "/api/stream?raw=1", headers={"Authorization": "Bearer tok"})
    r = c.getresponse()
    assert r.getheader("Content-Type") == "application/octet-stream" and r.getheader("X-Content-Type-Options") == "nosniff"
    head = r.read(120)
    assert head.startswith(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ")      # the page's parser relies on this
    c.close()


def test_phone_layout_elements_and_wide_layout_are_both_in_the_page():
    """The page has the phone layer (bottom bar, settings sheet with tabs, pick list, Wi-Fi tab) and still the wide two-column layout."""
    import os
    html = open(os.path.join(os.path.dirname(__file__), "..", "cameradeck", "web", "index.html"), encoding="utf-8").read()
    for ident in ("ph-shoot", "ph-af", "ph-live", "ph-gear", "chips", "tabs", "sheet-close", "pick", "pick-list", "wifi-list", "wifi-scan", "dim",
                  "shoot", "af", "rows", "tl-go", "br-go", "live", "grid"):
        assert f'id="{ident}"' in html, ident
    for tab in ("exposure", "timelapse", "bracket", "view", "wifi"):
        assert f'data-tab="{tab}"' in html
    assert "/api/wifi/connect" in html and "@media(max-width:899px)" in html and "min-width:900px" in html
    assert html.count("<canvas") == 1                                   # one live view for both layouts, never two streams
