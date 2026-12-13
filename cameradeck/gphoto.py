"""Real camera backend: libgphoto2 through the `python-gphoto2` bindings.

Transports
  * Wi-Fi  -> PTP/IP, port string ``ptpip:<camera address>`` (the camera's own access point is normally 192.168.1.1)
  * USB    -> empty address, the first camera libgphoto2 finds

NOTE (honest disclaimer): this module could not be tested against a physical Z50II. Config names differ between
Nikon bodies and libgphoto2 versions, so each logical setting is mapped to a list of candidate names and the first
one the camera actually has is used. Run `cameradeck --diagnose ptpip:<ip>` to dump what your camera exposes.
"""
from __future__ import annotations

import os
import time

from .backend import CameraBackend, CameraError, CameraInfo, CameraLost, Setting, check_unit_xy, jpeg_size

# logical key -> candidate gphoto2 config names, in order of preference
CONFIG_NAMES = {
    "iso": ["iso"],
    "shutter": ["shutterspeed2", "shutterspeed"],
    "aperture": ["f-number", "aperture"],
    "wb": ["whitebalance"],
    "expcomp": ["exposurecompensation", "exposurecompensation2"],
    "quality": ["imagequality"],
    "focusmode": ["focusmode", "focusmode2"],
    "program": ["expprogram", "autoexposuremodedial"],
    "battery": ["batterylevel"],
}
READONLY_KEYS = {"program", "battery"}
# libgphoto2 error codes that mean "the camera is gone" (GP_ERROR_IO, _IO_READ, _IO_WRITE, _IO_USB_FIND), not "command refused"
LOST_CODES = {-7, -34, -35, -52}

# Coordinate space of Nikon 'changeafarea' on the Z50II, measured on the real camera: 2000x1400 lands on the upper-left
# thirds intersection, 3000x2000 at the centre, 5000x3500 near the bottom-right corner => about 6000x4000 (3:2).
# It is independent of the live view JPEG size. Override with CAMERADECK_AF_FRAME=WxH.
AF_GRID = (6000, 4000)
AF_SETTLE_S = 0.4
JPEG_WAIT_S = 8.0          # RAW+JPEG: how long to wait for the second file to appear on the card


# Image quality on the Z50II. libgphoto2 2.5.31 (Raspberry Pi OS) predates this body and labels its codes with the names of an
# older Nikon generation: the property (0x5004) works, only the NAMES are wrong. Measured on a real Z50II by setting each entry
# and reading the camera's display. It is applied only when the library presents exactly this list, so a newer libgphoto2 that
# names the codes correctly is left alone.
Z50II_QUALITY_LIBRARY = ["JPEG Basic", "JPEG Fine", "NEF (Raw)", "NEF+Fine",
                         "Unknown value 0008", "Unknown value 000a", "Unknown value 000c"]
Z50II_QUALITY_REAL = ["JPEG Basic", "JPEG Normal", "JPEG Fine", "RAW",
                      "RAW + JPEG Basic", "RAW + JPEG Normal", "RAW + JPEG Fine"]


def _load_gp():
    try:
        import gphoto2 as gp
        return gp
    except ImportError as e:                                    # pragma: no cover - depends on the system
        raise CameraError("python-gphoto2 is not installed (sudo apt install python3-gphoto2, or pip install gphoto2)") from e


class GPhotoCamera(CameraBackend):
    name = "gphoto2"

    def __init__(self, address: str = "", gp_module=None):
        """`address`: '' = USB, '192.168.1.1' = PTP/IP, or a full gphoto2 port such as 'ptpip:192.168.1.1' / 'usb:001,004'."""
        self.address = address.strip()
        self.gp = gp_module or _load_gp()
        self.cam = None
        self._names: dict[str, str] = {}                         # logical key -> config name that exists on this body
        self._live = False
        self._frame_size: tuple[int, int] | None = None          # size of the last live view frame (coordinates of touch AF)
        self.generic_driver = False                             # True if the model-specific driver was missing
        self.model = ""

    @property
    def port(self) -> str:
        a = self.address
        if not a:
            return ""
        return a if ":" in a else f"ptpip:{a}"

    # ---------------------------------------------------------------------------------------------------- connection
    def _open(self, generic_usb: bool = False):
        """Create and init a gphoto2 Camera. `generic_usb` names the generic PTP-class driver explicitly."""
        gp = self.gp
        cam = gp.Camera()
        if self.port:
            pil = gp.PortInfoList()
            pil.load()
            cam.set_port_info(pil[pil.lookup_path(self.port)])
            if self.port.startswith("ptpip:"):
                # a network port cannot be auto-detected (error -105 "Unknown model"): the driver must be named
                abl = gp.CameraAbilitiesList()
                abl.load()
                cam.set_abilities(abl[abl.lookup_model("PTP/IP Camera")])
        elif generic_usb:
            abl = gp.CameraAbilitiesList()
            abl.load()
            cam.set_abilities(abl[abl.lookup_model("USB PTP Class Camera")])
        cam.init()
        return cam

    def connect(self) -> CameraInfo:
        gp = self.gp
        try:
            try:
                self.cam = self._open()
            except gp.GPhoto2Error as e:
                if self.port or getattr(e, "code", None) != -105:
                    raise
                # "Unknown model": this libgphoto2 is older than the camera (common on Raspberry Pi OS). Every PTP camera
                # also matches the generic PTP-class driver, which supports capture, preview and config.
                self.cam = self._open(generic_usb=True)
                self.generic_driver = True
            summary = str(self.cam.get_summary())
        except gp.GPhoto2Error as e:
            self.cam = None
            if not self.port and getattr(e, "code", None) in (-105, -52):       # nothing answered on any USB port
                raise CameraError("no camera found on USB: connect it with the USB cable, switch it on, "
                                  f"and check its USB mode is not 'mass storage' [gphoto2 {e.code}]") from e
            raise CameraError(f"cannot connect to {self.port or 'USB camera'}: {e}") from e
        info = CameraInfo("Nikon camera", transport=self.port or "usb")
        self.model = ""
        for line in summary.splitlines():
            k, _, v = line.partition(":")
            k, v = k.strip().lower(), v.strip()
            if k == "model" and v:
                info.model = self.model = v
            elif k in ("serial number", "serialnumber"):
                info.serial = v.strip("'")
            elif k in ("device version", "deviceversion"):
                info.firmware = v
        self._names = {}
        for key, cands in CONFIG_NAMES.items():
            for n in cands:
                if self._widget(n) is not None:
                    self._names[key] = n
                    break
        return info

    def _err(self, e: Exception, what: str) -> CameraError:
        """CameraLost if the libgphoto2 error says the device is gone, else a plain CameraError."""
        lost = getattr(e, "code", None) in LOST_CODES
        return (CameraLost if lost else CameraError)(f"{what}: {e}")

    def disconnect(self) -> None:
        if self.cam is not None:
            try:
                self.set_live_view(False)
                self.cam.exit()
            except (self.gp.GPhoto2Error, CameraError):
                pass
            self.cam = None

    def _need(self):
        if self.cam is None:
            raise CameraError("camera not connected")
        return self.cam

    # ---------------------------------------------------------------------------------------------------- config tree
    def _widget(self, name: str):
        """Config widget `name`, or None if this camera does not have it."""
        cam = self.cam
        try:
            if hasattr(cam, "get_single_config"):                # fast path: one PTP query, no full tree download over Wi-Fi
                return cam.get_single_config(name)
            return cam.get_config().get_child_by_name(name)      # very old bindings: walk the full tree
        except self.gp.GPhoto2Error as e:
            if getattr(e, "code", None) in LOST_CODES:           # a dead device must not look like "this camera has no such setting"
                raise self._err(e, f"camera not answering ({name})") from e
            return None

    def _read(self, name: str):
        w = self._widget(name)
        if w is None:
            return None
        try:
            val = str(w.get_value())
        except self.gp.GPhoto2Error as e:
            if getattr(e, "code", None) in LOST_CODES:
                raise self._err(e, f"camera not answering ({name})") from e
            return None
        choices = []
        try:
            choices = [str(w.get_choice(i)) for i in range(w.count_choices())]
        except self.gp.GPhoto2Error:
            pass
        return val, choices, w

    def _choices_of(self, w) -> list[str]:
        try:
            return [str(w.get_choice(i)) for i in range(w.count_choices())]
        except self.gp.GPhoto2Error:
            return []

    def _quality_map(self, choices: list[str]) -> dict[str, str] | None:
        """library label -> real label, when this is a Z50II seen through an old libgphoto2 (see Z50II_QUALITY_*)."""
        norm = "".join(c for c in self.model.lower() if c.isalnum())
        if "z502" in norm and choices == Z50II_QUALITY_LIBRARY:
            return dict(zip(Z50II_QUALITY_LIBRARY, Z50II_QUALITY_REAL))
        return None

    def get_settings(self) -> dict[str, Setting]:
        self._need()
        out: dict[str, Setting] = {}
        for key, name in self._names.items():
            r = self._read(name)
            if r is None:
                continue
            val, choices, w = r
            qmap = self._quality_map(choices) if key == "quality" else None
            if qmap:
                val, choices = qmap.get(val, val), list(Z50II_QUALITY_REAL)
            ro = key in READONLY_KEYS
            try:
                ro = ro or bool(w.get_readonly())
            except (self.gp.GPhoto2Error, AttributeError):
                pass
            out[key] = Setting(key, val, choices, readonly=ro or not choices)
        if self._names and not out:
            raise CameraLost("the camera does not answer any query")
        return out

    def get_battery(self):
        self._need()
        name = self._names.get("battery")
        r = self._read(name) if name else None
        return Setting("battery", r[0], r[1], readonly=True) if r else None

    def set_setting(self, key: str, value: str) -> None:
        cam = self._need()
        name = self._names.get(key)
        if name is None:
            raise CameraError(f"this camera has no '{key}' setting")
        w = self._widget(name)
        if key == "quality" and w is not None:
            qmap = self._quality_map(self._choices_of(w))
            if qmap:
                value = {v: k for k, v in qmap.items()}.get(value, value)
        try:
            w.set_value(value)
            try:
                cam.set_single_config(name, w)
            except AttributeError:
                cfg = cam.get_config()
                cfg.get_child_by_name(name).set_value(value)
                cam.set_config(cfg)
        except self.gp.GPhoto2Error as e:
            raise self._err(e, f"cannot set {key}={value}") from e

    def _set_raw(self, name: str, value, what: str) -> None:
        """Set a raw config; raises CameraError (CameraLost if the device is gone) with `what` in the message."""
        w = self._widget(name)
        if w is None:
            raise CameraError(f"{what}: this camera/driver has no '{name}' control")
        try:
            w.set_value(value)
            self._need().set_single_config(name, w)
        except (self.gp.GPhoto2Error, AttributeError) as e:
            raise self._err(e, f"{what} failed") from e

    def _try_set(self, name: str, value) -> bool:
        """Best-effort set of a raw config (viewfinder, capturetarget...). Returns False if the camera refuses."""
        try:
            w = self._widget(name)
            if w is None:
                return False
            w.set_value(value)
            self._need().set_single_config(name, w)
            return True
        except self.gp.GPhoto2Error as e:
            if getattr(e, "code", None) in LOST_CODES:
                raise self._err(e, f"camera not answering ({name})") from e
            return False
        except AttributeError:
            return False

    # ---------------------------------------------------------------------------------------------------- live view
    def set_live_view(self, on: bool) -> None:
        if self.cam is None or on == self._live:
            return
        self._try_set("viewfinder", 1 if on else 0)               # Nikon: required before capture_preview on some bodies
        self._live = on

    def preview(self) -> bytes:
        cam = self._need()
        gp = self.gp
        try:
            cf = cam.capture_preview()
            data = bytes(cf.get_data_and_size())
            self._frame_size = jpeg_size(data) or self._frame_size
            return data
        except gp.GPhoto2Error as e:
            raise self._err(e, "live view") from e

    # ---------------------------------------------------------------------------------------------------- shooting
    def autofocus(self) -> None:
        self._need()
        self._set_raw("autofocusdrive", 1, "autofocus")

    def focus_at(self, x: float, y: float) -> str | None:
        """Nikon 'changeafarea' (works in live view only) takes integer 'XxY' in live view image pixels, then AF drive.
        `CAMERADECK_AF_FRAME=WxH` overrides the frame size used for the conversion (calibration experiments)."""
        self._need()
        check_unit_xy(x, y)
        if self._frame_size is None:
            raise CameraError("touch autofocus needs the live view running (no frame received yet)")
        if "changeafarea" not in self._extra_names():
            raise CameraError("this camera/driver has no AF-area control ('changeafarea'): set the AF point on the camera")
        w, h = AF_GRID                      # measured on a Z50II: NOT the preview JPEG size (see AF_GRID)
        forced = os.environ.get("CAMERADECK_AF_FRAME", "")
        if "x" in forced:
            try:
                w, h = (int(v) for v in forced.lower().split("x"))
            except ValueError:
                pass
        px, py = min(int(x * w), w - 1), min(int(y * h), h - 1)
        pw, ph = self._frame_size
        detail = f"changeafarea {px}x{py} (grid {w}x{h}, preview {pw}x{ph}{', forced' if forced else ''})"
        self._set_raw("changeafarea", f"{px}x{py}", f"AF area {px}x{py} (grid {w}x{h})")
        time.sleep(AF_SETTLE_S)             # the camera needs a moment to move the box before the AF drive uses it
        self.autofocus()
        return detail

    def _extra_names(self) -> set[str]:
        """Config names outside CONFIG_NAMES that were probed (cached)."""
        if not hasattr(self, "_extras"):
            self._extras = {n for n in ("changeafarea",) if self._widget(n) is not None}
        return self._extras

    def _raw_plus_jpeg(self) -> bool:
        """Is the camera set to record a RAW and a JPEG for every shot?"""
        name = self._names.get("quality")
        r = self._read(name) if name else None
        if r is None:
            return False
        val, choices, _ = r
        qmap = self._quality_map(choices)
        val = (qmap or {}).get(val, val).upper()
        return "+" in val and ("RAW" in val or "NEF" in val)

    def _find_jpeg(self, folder: str, raw_name: str) -> tuple[str, str] | None:
        """(folder, name) of the JPEG saved with `raw_name`, or None.

        The camera announces each file it writes as an 'object added' event: the same mechanism that told libgphoto2 about the
        RAW, so it works wherever the first file was reported. Listing the card folder is only the second try: some bodies
        answer it with 'Unsupported operation'. Never raises: a missing JPEG must not fail the shot."""
        gp, cam = self.gp, self._need()
        stem = os.path.splitext(raw_name)[0].lower()

        def is_match(n: str) -> bool:
            return os.path.splitext(n)[0].lower() == stem and n.lower().endswith((".jpg", ".jpeg"))

        deadline = time.monotonic() + JPEG_WAIT_S
        try:
            while time.monotonic() < deadline:
                kind, data = cam.wait_for_event(500)
                if kind == gp.GP_EVENT_FILE_ADDED and is_match(str(data.name)):
                    return str(data.folder), str(data.name)
        except (gp.GPhoto2Error, AttributeError):
            pass                                                # no event support: try the listing
        try:
            for entry in cam.folder_list_files(folder):
                n = str(entry[0] if isinstance(entry, (tuple, list)) else entry)
                if is_match(n):
                    return folder, n
        except (gp.GPhoto2Error, AttributeError):
            pass
        return None

    def capture(self, dest_dir: str | None) -> str | None:
        cam = self._need()
        gp = self.gp
        step = "setup"
        try:
            # RAW+JPEG with download: both files must land on the CARD (the RAW stays there), the PC gets the JPEG.
            dual = dest_dir is not None and self._raw_plus_jpeg()
            self._try_set("capturetarget", "Internal RAM" if dest_dir is not None and not dual else "Memory card")
            was_live = self._live
            step = "shutter release"
            path = cam.capture(gp.GP_CAPTURE_IMAGE)
            step = "download"
            if dest_dir is None:
                return None
            folder, name = path.folder, path.name
            if dual and not name.lower().endswith((".jpg", ".jpeg")):
                folder, name = self._find_jpeg(folder, name) or (folder, name)      # none found: fall back to the reported file
            os.makedirs(dest_dir, exist_ok=True)
            target = os.path.join(dest_dir, name)
            if os.path.exists(target):
                base, ext = os.path.splitext(name)
                target = os.path.join(dest_dir, f"{base}_{int(time.time())}{ext}")
            cam.file_get(folder, name, gp.GP_FILE_TYPE_NORMAL).save(target)
            if was_live:
                self._live = False
                self.set_live_view(True)                           # some bodies drop the viewfinder after a shot
            return target
        except gp.GPhoto2Error as e:
            raise self._err(e, f"capture failed at {step}") from e


def diagnose(address: str) -> str:
    """Text dump of everything the camera exposes through gphoto2 (for `cameradeck --diagnose`)."""
    cam = GPhotoCamera(address)
    info = cam.connect()
    lines = [f"model={info.model} serial={info.serial} firmware={info.firmware} transport={info.transport}", "",
             "mapped settings:"]
    for k, s in cam.get_settings().items():
        lines.append(f"  {k:10s} = {s.value!r:20}  ({len(s.choices)} choices){'  [read-only]' if s.readonly else ''}")
    unmapped = [k for k in CONFIG_NAMES if k not in cam._names]
    if unmapped:
        lines.append(f"not available on this body/driver: {', '.join(unmapped)}")
    try:
        ok = cam.preview()[:2] == b"\xff\xd8"
        lines.append("live view: " + ("OK" if ok else "frame is not a JPEG"))
    except CameraError as e:
        lines.append(f"live view: FAILED ({e})")
    cam.disconnect()
    return "\n".join(lines)
