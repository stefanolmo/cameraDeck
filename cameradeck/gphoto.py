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

from .backend import CameraBackend, CameraError, CameraInfo, Setting, check_unit_xy, jpeg_size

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
            raise CameraError(f"cannot connect to {self.port or 'USB camera'}: {e}") from e
        info = CameraInfo("Nikon camera", transport=self.port or "usb")
        for line in summary.splitlines():
            k, _, v = line.partition(":")
            k, v = k.strip().lower(), v.strip()
            if k == "model" and v:
                info.model = v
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

    def disconnect(self) -> None:
        if self.cam is not None:
            try:
                self.set_live_view(False)
                self.cam.exit()
            except self.gp.GPhoto2Error:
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
        if hasattr(cam, "get_single_config"):                    # fast path: one PTP query, no full tree download over Wi-Fi
            try:
                return cam.get_single_config(name)
            except self.gp.GPhoto2Error:
                return None
        try:                                                     # very old bindings: walk the full tree
            return cam.get_config().get_child_by_name(name)
        except self.gp.GPhoto2Error:
            return None

    def _read(self, name: str):
        w = self._widget(name)
        if w is None:
            return None
        try:
            val = str(w.get_value())
        except self.gp.GPhoto2Error:
            return None
        choices = []
        try:
            choices = [str(w.get_choice(i)) for i in range(w.count_choices())]
        except self.gp.GPhoto2Error:
            pass
        return val, choices, w

    def get_settings(self) -> dict[str, Setting]:
        self._need()
        out: dict[str, Setting] = {}
        for key, name in self._names.items():
            r = self._read(name)
            if r is None:
                continue
            val, choices, w = r
            ro = key in READONLY_KEYS
            try:
                ro = ro or bool(w.get_readonly())
            except (self.gp.GPhoto2Error, AttributeError):
                pass
            out[key] = Setting(key, val, choices, readonly=ro or not choices)
        return out

    def set_setting(self, key: str, value: str) -> None:
        cam = self._need()
        name = self._names.get(key)
        if name is None:
            raise CameraError(f"this camera has no '{key}' setting")
        w = self._widget(name)
        try:
            w.set_value(value)
            try:
                cam.set_single_config(name, w)
            except AttributeError:
                cfg = cam.get_config()
                cfg.get_child_by_name(name).set_value(value)
                cam.set_config(cfg)
        except self.gp.GPhoto2Error as e:
            raise CameraError(f"cannot set {key}={value}: {e}") from e

    def _try_set(self, name: str, value) -> bool:
        """Best-effort set of a raw config (viewfinder, capturetarget...). Returns False if the camera refuses."""
        try:
            w = self._widget(name)
            if w is None:
                return False
            w.set_value(value)
            self._need().set_single_config(name, w)
            return True
        except (self.gp.GPhoto2Error, AttributeError):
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
            raise CameraError(f"live view: {e}") from e

    # ---------------------------------------------------------------------------------------------------- shooting
    def autofocus(self) -> None:
        self._need()
        if not self._try_set("autofocusdrive", 1):
            raise CameraError("this camera/driver does not support remote autofocus (use half-press on the camera)")

    def focus_at(self, x: float, y: float) -> None:
        """Nikon 'changeafarea' (works in live view only) takes integer 'XxY' in live view image pixels, then AF drive."""
        cam = self._need()
        check_unit_xy(x, y)
        if self._frame_size is None:
            raise CameraError("touch autofocus needs the live view running (no frame received yet)")
        if "changeafarea" not in self._extra_names():
            raise CameraError("this camera/driver has no AF-area control ('changeafarea'): set the AF point on the camera")
        w, h = self._frame_size
        px, py = min(int(x * w), w - 1), min(int(y * h), h - 1)
        wd = self._widget("changeafarea")
        try:
            wd.set_value(f"{px}x{py}")
            cam.set_single_config("changeafarea", wd)
        except (self.gp.GPhoto2Error, AttributeError) as e:
            raise CameraError(f"cannot set the AF area to {px}x{py} (frame {w}x{h}): {e}") from e
        self.autofocus()

    def _extra_names(self) -> set[str]:
        """Config names outside CONFIG_NAMES that were probed (cached)."""
        if not hasattr(self, "_extras"):
            self._extras = {n for n in ("changeafarea",) if self._widget(n) is not None}
        return self._extras

    def capture(self, dest_dir: str | None) -> str | None:
        cam = self._need()
        gp = self.gp
        try:
            self._try_set("capturetarget", "Memory card" if dest_dir is None else "Internal RAM")
            was_live = self._live
            path = cam.capture(gp.GP_CAPTURE_IMAGE)
            if dest_dir is None:
                return None
            os.makedirs(dest_dir, exist_ok=True)
            target = os.path.join(dest_dir, path.name)
            if os.path.exists(target):
                base, ext = os.path.splitext(path.name)
                target = os.path.join(dest_dir, f"{base}_{int(time.time())}{ext}")
            cam.file_get(path.folder, path.name, gp.GP_FILE_TYPE_NORMAL).save(target)
            if was_live:
                self._live = False
                self.set_live_view(True)                           # some bodies drop the viewfinder after a shot
            return target
        except gp.GPhoto2Error as e:
            raise CameraError(f"capture failed: {e}") from e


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
