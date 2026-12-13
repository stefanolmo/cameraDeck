"""Camera backend interface shared by the real driver (gphoto2 / PTP-IP) and the built-in simulator.

Everything the GUI knows about a camera goes through `CameraBackend`; the GUI never touches gphoto2 directly,
so the whole application can be developed and tested without a camera (`--sim`).
"""
from __future__ import annotations

import abc
import math
import re
from dataclasses import dataclass, field


class CameraError(Exception):
    """Any failure talking to the camera (link lost, camera busy, unsupported feature...)."""


class CameraLost(CameraError):
    """The camera itself is gone (switched off, cable pulled, link dropped), as opposed to refusing one command.
    The connection object is dead: the owner must drop it and connect again from scratch."""


# Logical setting keys used by the GUI -> label, and which are read-only.
SETTING_LABELS = {
    "iso": "ISO",
    "shutter": "Shutter",
    "aperture": "Aperture",
    "wb": "White balance",
    "expcomp": "Exp. comp.",
    "quality": "Image quality",
    "focusmode": "Focus mode",
    "program": "Mode",
    "battery": "Battery",
}
READONLY = {"program", "battery"}
EXPOSURE_KEYS = ("shutter", "aperture", "iso", "expcomp")


@dataclass
class Setting:
    key: str
    value: str = ""
    choices: list[str] = field(default_factory=list)
    readonly: bool = False

    @property
    def label(self) -> str:
        return SETTING_LABELS.get(self.key, self.key)


@dataclass
class CameraInfo:
    model: str
    serial: str = ""
    firmware: str = ""
    transport: str = ""
    network: str = ""          # Wi-Fi the bridge machine is on (RemoteCamera only)


class CameraBackend(abc.ABC):
    """One connected (or connectable) camera. All methods are blocking; the controller calls them from one worker thread."""

    name = "backend"

    @abc.abstractmethod
    def connect(self) -> CameraInfo: ...

    @abc.abstractmethod
    def disconnect(self) -> None: ...

    @abc.abstractmethod
    def preview(self) -> bytes:
        """One live view frame as JPEG bytes."""

    @abc.abstractmethod
    def get_settings(self) -> dict[str, Setting]: ...

    @abc.abstractmethod
    def set_setting(self, key: str, value: str) -> None: ...

    @abc.abstractmethod
    def capture(self, dest_dir: str | None) -> str | None:
        """Take a picture. With `dest_dir` the file is downloaded there and its path returned;
        with None it stays on the camera card and None is returned."""

    @abc.abstractmethod
    def autofocus(self) -> None: ...

    def get_battery(self) -> "Setting | None":
        """Just the battery level (cheap enough to poll during live view); backends may override with a single query."""
        return self.get_settings().get("battery")

    def set_live_view(self, on: bool) -> None:
        """Hook for cameras that must be told to start/stop the live view stream."""

    def focus_at(self, x: float, y: float) -> str | None:
        """Touch autofocus: move the AF area to (x, y), given as fractions 0..1 of the live view image
        (0,0 = top left), then focus there. Needs live view on. May return a short description of what was sent."""
        raise CameraError("touch autofocus is not supported by this camera/backend")


def check_unit_xy(x: float, y: float) -> None:
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        raise CameraError(f"focus point ({x:.3f}, {y:.3f}) is outside the image")


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) read from a JPEG's SOF marker, without decoding it. None if not found."""
    i, n = 2, len(data)
    if data[:2] != b"\xff\xd8":
        return None
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        m = data[i + 1]
        if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7 or m == 0xFF:
            i += 1 if m == 0xFF else 2
            continue
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            return (data[i + 7] << 8 | data[i + 8], data[i + 5] << 8 | data[i + 6])
        i += 2 + (data[i + 2] << 8 | data[i + 3])
    return None


# ---------------------------------------------------------------------------------------------------- exposure helpers
def parse_shutter(s: str) -> float | None:
    """'1/125' -> 0.008, '0.5' / '0.5s' -> 0.5, '2"' -> 2.0. None for 'Bulb', 'Time' and unparsable values."""
    s = s.strip().lower().replace('"', "").replace("s", "").strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", s)
    if m:
        d = float(m.group(2))
        return float(m.group(1)) / d if d else None
    try:
        return float(s)
    except ValueError:
        return None


def parse_number(s: str) -> float | None:
    """'f/5.6' -> 5.6, '+0.7' -> 0.7, 'ISO 400' -> 400. None if there is no number."""
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s.replace(",", "."))
    return float(m.group(0)) if m else None


def nearest_choice(choices: list[str], target: float) -> str | None:
    """The choice whose numeric value is closest to `target` (used by exposure bracketing)."""
    best, best_d = None, 1e9
    for c in choices:
        v = parse_number(c)
        if v is not None and abs(v - target) < best_d:
            best, best_d = c, abs(v - target)
    return best


def step_choice(choices: list[str], current: str, delta: int) -> str | None:
    """Neighbouring entry of `current` in `choices` (wheel / +/- buttons). Does not wrap around."""
    if not choices:
        return None
    try:
        i = choices.index(current)
    except ValueError:
        return choices[0]
    j = min(max(i + delta, 0), len(choices) - 1)
    return choices[j]


# ---------------------------------------------------------------------------------------------------- display helpers
_STD_DENOMS = [8000, 6400, 5000, 4000, 3200, 2500, 2000, 1600, 1250, 1000, 800, 640, 500, 400, 320, 250, 200, 160,
               125, 100, 80, 60, 50, 40, 30, 25, 20, 15, 13, 10, 8, 6, 5, 4, 3]


def pretty_value(key: str, raw: str) -> str:
    """Human-readable form of a camera value; the raw string is what gets sent back to the camera.
    Nikon bodies report the shutter as '0.0012s' (= 1/800) and exposure compensation as '0.666' (= +0.7 EV)."""
    if key == "shutter":
        t = parse_shutter(raw)
        if t is None or t <= 0:
            return raw
        if t < 0.3:
            n = min(_STD_DENOMS, key=lambda d: abs(math.log(d * t)))      # nearest 1/3-stop value, in log space
            return f"1/{n}"
        return f"{t:.1f}s" if t < 1 else f"{t:g}s"
    if key == "expcomp":
        v = parse_number(raw)
        if v is None:
            return raw
        return "0" if abs(v) < 0.05 else f"{v:+.1f}"
    return raw
