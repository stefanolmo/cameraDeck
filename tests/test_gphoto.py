"""The gphoto2 backend against a fake `gphoto2` module (no camera needed): checks config-name resolution,
reading/setting values, port selection, live view and capture/download logic."""
import types

import pytest

from cameradeck.backend import CameraError
from cameradeck.gphoto import GPhotoCamera, diagnose


class GPhoto2Error(Exception):
    def __init__(self, msg="", code=-1):
        super().__init__(msg)
        self.code = code


class Widget:
    def __init__(self, value, choices=(), ro=False):
        self.value, self.choices, self.ro = value, list(choices), ro

    def get_value(self): return self.value
    def set_value(self, v):
        if self.ro: raise GPhoto2Error("read only")
        if self.choices and v not in self.choices: raise GPhoto2Error("bad choice")
        self.value = v
    def count_choices(self): return len(self.choices)
    def get_choice(self, i): return self.choices[i]
    def get_readonly(self): return self.ro


class CamFile:
    def __init__(self, data): self.data = data
    def get_data_and_size(self): return memoryview(self.data)
    def save(self, path): open(path, "wb").write(self.data)


class FakeCamera:
    instances = []

    def __init__(self):
        self.cfg = {"iso": Widget("400", ["100", "400", "800"]), "shutterspeed2": Widget("1/125", ["1/60", "1/125"]),
                    "f-number": Widget("f/5.6", ["f/4", "f/5.6"]), "batterylevel": Widget("80%", ro=True),
                    "expprogram": Widget("M", ro=True), "viewfinder": Widget(0), "capturetarget": Widget("Memory card", ["Internal RAM", "Memory card"]),
                    "autofocusdrive": Widget(0)}
        self.port = None
        self.inited = self.exited = False
        self.captures = 0
        FakeCamera.instances.append(self)

    def set_port_info(self, p): self.port = p
    def set_abilities(self, a): self.abilities = a
    def init(self): self.inited = True
    def exit(self): self.exited = True
    def get_summary(self): return "Manufacturer: Nikon Corporation\nModel: Z 50_2\n  Serial Number: 'ABC123'\nDevice Version: 1.01"
    def get_single_config(self, name):
        if name not in self.cfg: raise GPhoto2Error("not found")
        return self.cfg[name]
    def set_single_config(self, name, w): self.cfg[name] = w
    def capture_preview(self): return CamFile(b"\xff\xd8preview\xff\xd9")
    def capture(self, _kind):
        self.captures += 1
        return types.SimpleNamespace(folder="/store_00010001/DCIM/100NCZ_2", name=f"DSC_{self.captures:04d}.JPG")
    def file_get(self, folder, name, _t): return CamFile(b"\xff\xd8fullimage")


class AbilitiesList:
    looked_up = None
    models = []
    def load(self): pass
    def lookup_model(self, m):
        AbilitiesList.looked_up = m
        AbilitiesList.models.append(m)
        return 0
    def __getitem__(self, i): return "abl0"


class PortList:
    last_path = None
    def load(self): pass
    def lookup_path(self, p):
        PortList.last_path = p
        return 0
    def __getitem__(self, i): return "port0"


@pytest.fixture
def gp():
    FakeCamera.instances.clear()
    return types.SimpleNamespace(Camera=FakeCamera, PortInfoList=PortList, CameraAbilitiesList=AbilitiesList, GPhoto2Error=GPhoto2Error,
                                 GP_CAPTURE_IMAGE=0, GP_FILE_TYPE_NORMAL=1, GP_EVENT_FILE_ADDED=3, GP_EVENT_TIMEOUT=1)


def test_connect_maps_settings_and_port(gp):
    cam = GPhotoCamera("192.168.1.1", gp_module=gp)
    info = cam.connect()
    assert PortList.last_path == "ptpip:192.168.1.1"
    assert AbilitiesList.looked_up == "PTP/IP Camera" and FakeCamera.instances[0].abilities == "abl0"
    assert info.model == "Z 50_2" and info.serial == "ABC123" and info.firmware == "1.01"
    s = cam.get_settings()
    assert set(s) == {"iso", "shutter", "aperture", "battery", "program"}      # shutterspeed2 resolved, wb etc. absent
    assert s["battery"].readonly and s["program"].readonly and not s["iso"].readonly
    assert s["shutter"].choices == ["1/60", "1/125"]


def test_usb_does_not_force_ptpip_driver(gp):
    AbilitiesList.looked_up = None
    GPhotoCamera("", gp_module=gp).connect()
    assert AbilitiesList.looked_up is None


def test_port_forms(gp):
    assert GPhotoCamera("", gp_module=gp).port == ""
    assert GPhotoCamera("ptpip:10.0.0.5", gp_module=gp).port == "ptpip:10.0.0.5"
    assert GPhotoCamera("usb:001,004", gp_module=gp).port == "usb:001,004"


def test_set_setting_and_errors(gp):
    cam = GPhotoCamera("", gp_module=gp)
    cam.connect()
    cam.set_setting("iso", "800")
    assert cam.get_settings()["iso"].value == "800"
    with pytest.raises(CameraError):
        cam.set_setting("iso", "9999")
    with pytest.raises(CameraError):
        cam.set_setting("wb", "Auto")                   # not available on this body


def test_live_view_capture_and_download(gp, tmp_path):
    cam = GPhotoCamera("", gp_module=gp)
    cam.connect()
    cam.set_live_view(True)
    assert FakeCamera.instances[0].cfg["viewfinder"].value == 1
    assert cam.preview().startswith(b"\xff\xd8")
    p = cam.capture(str(tmp_path))
    assert p.endswith("DSC_0001.JPG") and open(p, "rb").read().startswith(b"\xff\xd8")
    assert FakeCamera.instances[0].cfg["capturetarget"].value == "Internal RAM"
    assert FakeCamera.instances[0].cfg["viewfinder"].value == 1          # live view restored after the shot
    assert cam.capture(None) is None
    assert FakeCamera.instances[0].cfg["capturetarget"].value == "Memory card"
    cam.autofocus()
    cam.disconnect()
    assert FakeCamera.instances[0].exited


def test_connect_failure_is_camera_error(gp):
    def bad_init(self): raise GPhoto2Error("Could not claim the USB device")
    gp.Camera = type("C", (FakeCamera,), {"init": bad_init})
    with pytest.raises(CameraError, match="cannot connect"):
        GPhotoCamera("", gp_module=gp).connect()


def test_diagnose_text(gp, monkeypatch):
    import cameradeck.gphoto as g
    monkeypatch.setattr(g, "_load_gp", lambda: gp)
    out = diagnose("192.168.1.1")
    assert "Z 50_2" in out and "live view: OK" in out and "not available on this body/driver" in out


def test_old_libgphoto2_falls_back_to_generic_ptp_driver(gp):
    """Raspberry Pi OS ships a libgphoto2 that does not know the Z50II: -105 on USB -> retry with 'USB PTP Class Camera'."""
    AbilitiesList.models.clear()

    class OldLibCamera(FakeCamera):
        def init(self):
            if not hasattr(self, "abilities"):
                raise GPhoto2Error("Unknown model", -105)
            self.inited = True

    gp.Camera = OldLibCamera
    cam = GPhotoCamera("", gp_module=gp)
    info = cam.connect()
    assert AbilitiesList.models == ["USB PTP Class Camera"] and cam.generic_driver
    assert info.model == "Z 50_2" and "iso" in cam.get_settings()


def test_other_usb_errors_do_not_trigger_the_fallback(gp):
    AbilitiesList.models.clear()

    class Busy(FakeCamera):
        def init(self): raise GPhoto2Error("Could not claim the USB device", -53)

    gp.Camera = Busy
    with pytest.raises(CameraError, match="claim"):
        GPhotoCamera("", gp_module=gp).connect()
    assert AbilitiesList.models == []


def _jpeg(w, h):
    """Smallest byte string jpeg_size() can read: SOI + SOF0 header."""
    return b"\xff\xd8\xff\xc0\x00\x11\x08" + bytes([h >> 8, h & 255, w >> 8, w & 255]) + b"\x03" + b"\x00" * 9 + b"\xff\xd9"


def test_touch_focus_sends_pixel_coordinates_then_af(gp):
    FakeCamera.capture_preview = lambda self: CamFile(_jpeg(1024, 683))
    orig_init = FakeCamera.__init__
    import cameradeck.gphoto as gmod
    gmod.AF_SETTLE_S = 0

    def init(self):
        orig_init(self)
        self.cfg["changeafarea"] = Widget("0x0")
    FakeCamera.__init__ = init
    try:
        cam = GPhotoCamera("", gp_module=gp)
        cam.connect()
        with pytest.raises(CameraError, match="live view"):
            cam.focus_at(0.5, 0.5)                              # no frame seen yet: the frame size is unknown
        cam.preview()
        detail = cam.focus_at(0.5, 0.25)
        assert detail == "changeafarea 3000x1000 (grid 6000x4000, preview 1024x683)"          # shown in the app console, to calibrate the coordinates
        fake = FakeCamera.instances[0]
        assert fake.cfg["changeafarea"].value == "3000x1000"     # fractions of the camera grid, not of the preview
        assert fake.cfg["autofocusdrive"].value == 1
        cam.focus_at(1.0, 1.0)
        assert fake.cfg["changeafarea"].value == "5999x3999"     # clamped inside the grid
        with pytest.raises(CameraError, match="outside"):
            cam.focus_at(-0.1, 0.5)
        fake.cfg["changeafarea"].ro = True                      # camera refuses (e.g. not in live view)
        with pytest.raises(CameraError, match="AF area 3000x2000 .* failed"):
            cam.focus_at(0.5, 0.5)
    finally:
        FakeCamera.__init__ = orig_init
        del FakeCamera.capture_preview
        FakeCamera.capture_preview = lambda self: CamFile(b"\xff\xd8preview\xff\xd9")


def test_touch_focus_unavailable_without_af_area_control(gp):
    FakeCamera.capture_preview = lambda self: CamFile(_jpeg(640, 480))
    try:
        cam = GPhotoCamera("", gp_module=gp)
        cam.connect()
        cam.preview()
        with pytest.raises(CameraError, match="no AF-area control"):
            cam.focus_at(0.5, 0.5)
    finally:
        FakeCamera.capture_preview = lambda self: CamFile(b"\xff\xd8preview\xff\xd9")


class Dying(FakeCamera):
    """A camera that can be switched off: every query then fails like libgphoto2 does (-52 'Could not find the device')."""
    dead = False

    def _chk(self):
        if self.dead:
            raise GPhoto2Error("Could not find the requested device on the USB port", -52)

    def get_single_config(self, name):
        self._chk()
        return super().get_single_config(name)

    def set_single_config(self, name, w):
        self._chk()
        return super().set_single_config(name, w)

    def capture_preview(self):
        self._chk()
        return super().capture_preview()

    def capture(self, k):
        self._chk()
        return super().capture(k)


def test_a_vanished_camera_raises_camera_lost_everywhere(gp, tmp_path):
    """Regression: a dead USB device used to read as 'no settings' / 'no autofocus support' and was never noticed."""
    from cameradeck.backend import CameraLost
    gp.Camera = Dying
    cam = GPhotoCamera("", gp_module=gp)
    cam.connect()
    assert cam.get_settings()
    FakeCamera.instances[0].dead = True
    for call in (cam.get_settings, cam.preview, cam.autofocus, lambda: cam.capture(str(tmp_path)),
                 lambda: cam.set_setting("iso", "800")):
        with pytest.raises(CameraLost):
            call()
    cam.disconnect()                                           # must not raise on a dead device


def test_missing_control_is_not_a_lost_camera(gp):
    from cameradeck.backend import CameraLost
    gp.Camera = Dying
    cam = GPhotoCamera("", gp_module=gp)
    cam.connect()
    del FakeCamera.instances[0].cfg["autofocusdrive"]
    with pytest.raises(CameraError, match="no 'autofocusdrive' control") as ei:
        cam.autofocus()
    assert not isinstance(ei.value, CameraLost)


def test_empty_answers_from_a_dead_device_count_as_lost(gp):
    """If every config read comes back empty although settings were mapped at connect, the camera is not there."""
    from cameradeck.backend import CameraLost
    cam = GPhotoCamera("", gp_module=gp)
    cam.connect()
    cam._read = lambda name: None
    with pytest.raises(CameraLost):
        cam.get_settings()


def test_no_camera_attached_gives_an_understandable_error(gp):
    """Bridge reachable but nothing plugged into the Pi: libgphoto2 says -105 (also for the generic fallback)."""
    class Nothing(FakeCamera):
        def init(self): raise GPhoto2Error("Unknown model", -105)

    gp.Camera = Nothing
    with pytest.raises(CameraError, match="no camera found on USB.*cable"):
        GPhotoCamera("", gp_module=gp).connect()


def _quality_cam(gp, model_line, labels, current):
    class Q(FakeCamera):
        def __init__(self):
            super().__init__()
            self.cfg["imagequality"] = Widget(current, labels)
        def get_summary(self): return f"Manufacturer: Nikon Corporation\nModel: {model_line}\n  Serial Number: 'X'\nDevice Version: 1"
    gp.Camera = Q
    cam = GPhotoCamera("", gp_module=gp)
    cam.connect()
    return cam


def test_z50ii_quality_names_are_translated_both_ways(gp):
    """Measured on a real Z50II with libgphoto2 2.5.31: its labels are shifted (camera on JPEG Fine reports 'NEF (Raw)')."""
    from cameradeck.gphoto import Z50II_QUALITY_LIBRARY, Z50II_QUALITY_REAL
    cam = _quality_cam(gp, "Z 50_2", Z50II_QUALITY_LIBRARY, "NEF (Raw)")
    q = cam.get_settings()["quality"]
    assert q.value == "JPEG Fine" and q.choices == Z50II_QUALITY_REAL and not q.readonly
    cam.set_setting("quality", "RAW")
    assert cam.cam.cfg["imagequality"].value == "NEF+Fine"                 # code 0x07 = RAW on the real camera
    assert cam.get_settings()["quality"].value == "RAW"
    cam.set_setting("quality", "RAW + JPEG Fine")
    assert cam.cam.cfg["imagequality"].value == "Unknown value 000c"
    assert cam.get_settings()["quality"].value == "RAW + JPEG Fine"
    cam.set_setting("quality", "JPEG Normal")
    assert cam.cam.cfg["imagequality"].value == "JPEG Fine"                # code 0x02


def test_quality_names_untouched_for_other_bodies_or_a_library_that_knows_the_camera(gp):
    from cameradeck.gphoto import Z50II_QUALITY_LIBRARY
    other = _quality_cam(gp, "Z 50", Z50II_QUALITY_LIBRARY, "NEF (Raw)")           # original Z50: same labels, not remapped
    assert other.get_settings()["quality"].value == "NEF (Raw)"
    newer = _quality_cam(gp, "Z 50_2", ["JPEG Basic", "JPEG Normal", "JPEG Fine", "NEF (RAW)"], "NEF (RAW)")
    assert newer.get_settings()["quality"].choices[-1] == "NEF (RAW)"             # library already correct: leave alone
    newer.set_setting("quality", "JPEG Fine")
    assert newer.cam.cfg["imagequality"].value == "JPEG Fine"


def _dual_cam(gp, quality, files, events=None, listing_error=False):
    """`events`: what wait_for_event yields after the shot (list of file names announced); `files`: the card listing."""
    from cameradeck.gphoto import Z50II_QUALITY_LIBRARY
    asked = []
    pending = list(events or [])

    class Dual(FakeCamera):
        def __init__(self):
            super().__init__()
            self.cfg["imagequality"] = Widget(quality, Z50II_QUALITY_LIBRARY)
        def capture(self, _k):
            return types.SimpleNamespace(folder="/store_00010001/DCIM/100NCZ_2", name="DSC_0001.NEF")
        def wait_for_event(self, ms):
            if pending:
                return gp.GP_EVENT_FILE_ADDED, types.SimpleNamespace(folder="/store_00010001/DCIM/100NCZ_2", name=pending.pop(0))
            return gp.GP_EVENT_TIMEOUT, None
        def folder_list_files(self, folder):
            if listing_error:
                raise GPhoto2Error("Unsupported operation", -6)
            return [(n, "") for n in files]
        def file_get(self, folder, name, _t):
            asked.append(name)
            return CamFile(b"\xff\xd8" + name.encode())
    gp.Camera = Dual
    cam = GPhotoCamera("", gp_module=gp)
    cam.connect()
    return cam, asked


def test_raw_plus_jpeg_downloads_only_the_jpeg_and_leaves_the_raw_on_the_card(gp, tmp_path, monkeypatch):
    import cameradeck.gphoto as gmod
    monkeypatch.setattr(gmod, "JPEG_WAIT_S", 0.5)
    cam, asked = _dual_cam(gp, "Unknown value 000c", [], events=["DSC_0001.JPG"])          # = RAW + JPEG Fine on a Z50II
    path = cam.capture(str(tmp_path))
    assert asked == ["DSC_0001.JPG"] and path.endswith("DSC_0001.JPG")
    assert cam.cam.cfg["capturetarget"].value == "Memory card"          # both files are written to the card


def test_raw_plus_jpeg_uses_the_card_listing_when_no_event_arrives(gp, tmp_path, monkeypatch):
    import cameradeck.gphoto as gmod
    monkeypatch.setattr(gmod, "JPEG_WAIT_S", 0.3)
    cam, asked = _dual_cam(gp, "Unknown value 000c", ["DSC_0001.NEF", "DSC_0001.JPG"])
    assert cam.capture(str(tmp_path)).endswith("DSC_0001.JPG") and asked == ["DSC_0001.JPG"]


def test_unsupported_card_listing_does_not_fail_the_shot(gp, tmp_path, monkeypatch):
    """Seen on a real Z50II through the bridge: '[-6] Unsupported operation' aborted the capture."""
    import cameradeck.gphoto as gmod
    monkeypatch.setattr(gmod, "JPEG_WAIT_S", 0.3)
    cam, asked = _dual_cam(gp, "Unknown value 000c", [], listing_error=True)
    assert cam.capture(str(tmp_path)).endswith(".NEF") and asked == ["DSC_0001.NEF"]          # falls back, shot is kept


def test_raw_only_still_downloads_the_raw_without_using_the_card(gp, tmp_path):
    cam, asked = _dual_cam(gp, "NEF+Fine", ["DSC_0001.NEF"])             # = RAW only
    path = cam.capture(str(tmp_path))
    assert asked == ["DSC_0001.NEF"] and path.endswith(".NEF")
    assert cam.cam.cfg["capturetarget"].value == "Internal RAM"


def test_capture_without_download_never_reads_the_card_listing(gp):
    cam, asked = _dual_cam(gp, "Unknown value 000c", ["DSC_0001.NEF", "DSC_0001.JPG"])
    assert cam.capture(None) is None and asked == []
    assert cam.cam.cfg["capturetarget"].value == "Memory card"
