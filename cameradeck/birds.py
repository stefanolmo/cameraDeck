"""Bird recognition for the desktop app: a small object detector (YOLOX-nano, COCO class "bird") plus the trigger logic.

No Qt in this module (the Qt side is `birdwatch.py`), so it is easy to test. The detector runs on the PC, on the live view frames, with
onnxruntime (`pip install onnxruntime`); the model file (3.6 MB, Apache-2.0, https://github.com/Megvii-BaseDetection/YOLOX) is downloaded
once, on request, to `~/.cameradeck/models/`.

What it can and cannot do (be honest about it in the UI): it finds a bird and a box around it, in about 10 ms on a normal CPU. It cannot
find the bird's EYE: COCO has no eye class. Focusing on the eye is therefore left to the camera's own subject detection (Z50II: AF-area mode
"Auto-area" + subject detection "Animals"), or approximated from the box (see `focus_point`).
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import urllib.request
from dataclasses import dataclass

import numpy as np

MODEL_URL = "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_nano.onnx"
MODEL_SHA256 = "c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d"
MODEL_SIZE = 3_659_407
INPUT = 416                    # the network input is 416x416
BIRD_CLASS = 14                # COCO: person 0 ... bench 13, bird 14
STRIDES = (8, 16, 32)
FOCUS_MODES = ("camera", "center", "head")


def default_model_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".cameradeck", "models", "yolox_nano.onnx")


class DetectorUnavailable(Exception):
    """onnxruntime or the model file is missing: the message says what to do."""


@dataclass
class Detection:
    x1: float                  # box as fractions (0..1) of the frame, origin top left
    y1: float
    x2: float
    y2: float
    score: float

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)

    @property
    def center(self) -> tuple[float, float]:
        return (self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2


# ---------------------------------------------------------------------------------------------------- the detector
def _grids(size: int = INPUT) -> tuple[np.ndarray, np.ndarray]:
    gs, ss = [], []
    for s in STRIDES:
        n = size // s
        xv, yv = np.meshgrid(np.arange(n), np.arange(n))
        g = np.stack((xv, yv), 2).reshape(-1, 2).astype(np.float32)
        gs.append(g)
        ss.append(np.full((g.shape[0], 1), s, dtype=np.float32))
    return np.concatenate(gs), np.concatenate(ss)


def nms(boxes: np.ndarray, scores: np.ndarray, iou: float = 0.45) -> list[int]:
    """Greedy non-maximum suppression; boxes are (n, 4) x1 y1 x2 y2."""
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        area_i = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
        area_r = (boxes[rest, 2] - boxes[rest, 0]) * (boxes[rest, 3] - boxes[rest, 1])
        order = rest[inter / np.maximum(area_i + area_r - inter, 1e-9) <= iou]
    return keep


class YoloxDetector:
    """YOLOX-nano through onnxruntime. `detect` takes an RGB uint8 image (h, w, 3) whose longer side is at most 416 px
    (the caller scales it: Qt does it better and faster than numpy) and returns the birds found."""

    def __init__(self, session=None, model_path: str | None = None, conf: float = 0.4):
        self.conf = conf
        if session is None:
            session = self._open(model_path or default_model_path())
        self.session = session
        self._input = session.get_inputs()[0].name
        self._grid, self._stride = _grids()

    @staticmethod
    def _open(path: str):
        try:
            import onnxruntime as ort
        except ImportError as e:
            raise DetectorUnavailable("onnxruntime is not installed: run  pip install onnxruntime  (in the Camera Deck environment)") from e
        if not os.path.isfile(path):
            raise DetectorUnavailable(f"detection model not found ({path}): use “Download model” in the Bird watch card")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2                      # leave the CPU to the GUI and the live view
        return ort.InferenceSession(path, sess_options=opts, providers=["CPUExecutionProvider"])

    def detect(self, rgb: np.ndarray, conf: float | None = None) -> list[Detection]:
        conf = self.conf if conf is None else conf
        h, w = rgb.shape[:2]
        if max(h, w) > INPUT:                              # callers should pre-scale; this keeps the API safe
            step = max(h, w) / INPUT
            ys = (np.arange(int(h / step)) * step).astype(int)
            xs = (np.arange(int(w / step)) * step).astype(int)
            rgb = rgb[ys][:, xs]
            h, w = rgb.shape[:2]
        canvas = np.full((INPUT, INPUT, 3), 114, dtype=np.float32)       # YOLOX pads bottom/right with 114
        canvas[:h, :w] = rgb[:, :, ::-1]                                  # the network was trained on BGR, 0..255, no normalisation
        x = np.ascontiguousarray(canvas.transpose(2, 0, 1)[None])
        out = np.array(self.session.run(None, {self._input: x})[0][0], dtype=np.float32)
        out[:, :2] = (out[:, :2] + self._grid) * self._stride
        out[:, 2:4] = np.exp(np.clip(out[:, 2:4], -10, 10)) * self._stride
        scores = out[:, 4] * out[:, 5 + BIRD_CLASS]
        m = scores >= conf
        if not m.any():
            return []
        cx, cy, bw, bh = out[m, 0], out[m, 1], out[m, 2], out[m, 3]
        boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], 1)
        sc = scores[m]
        res = []
        for i in nms(boxes, sc):
            x1, y1, x2, y2 = boxes[i]
            x1, x2 = np.clip([x1, x2], 0, w) / w
            y1, y2 = np.clip([y1, y2], 0, h) / h
            if x2 > x1 and y2 > y1:
                res.append(Detection(float(x1), float(y1), float(x2), float(y2), float(sc[i])))
        return res


# ---------------------------------------------------------------------------------------------------- model download
def download_model(dest: str | None = None, progress=None, url: str = MODEL_URL, sha256: str = MODEL_SHA256) -> str:
    """Download the model to `dest` (checked against its SHA-256). `progress(done_bytes, total_bytes)` is optional."""
    dest = dest or default_model_path()
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), suffix=".part")
    try:
        h = hashlib.sha256()
        with os.fdopen(fd, "wb") as f, urllib.request.urlopen(url, timeout=30) as r:
            total = int(r.headers.get("Content-Length") or MODEL_SIZE)
            done = 0
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        if h.hexdigest() != sha256:
            raise DetectorUnavailable("the downloaded model does not match its checksum: it was not installed")
        os.replace(tmp, dest)
        return dest
    except OSError as e:
        raise DetectorUnavailable(f"cannot download the model: {e}") from e
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------------------------------------------------------------------------------------------------- trigger logic
class BirdTrigger:
    """Decides when a stream of per-frame detections counts as 'a bird arrived': the same kind of detection in `confirm` consecutive
    frames (one-frame false alarms do not fire), big enough and sure enough, then silent for `cooldown` seconds (the camera is busy
    focusing and shooting, and one bird sitting there must not fire a hundred times)."""

    def __init__(self, confirm: int = 2, cooldown: float = 20.0, min_score: float = 0.7, min_area: float = 0.005):
        self.confirm, self.cooldown, self.min_score, self.min_area = confirm, cooldown, min_score, min_area
        self._streak = 0
        self._until = 0.0

    def reset(self) -> None:
        self._streak = 0
        self._until = 0.0

    def update(self, dets: list[Detection], now: float) -> Detection | None:
        if now < self._until:
            self._streak = 0
            return None
        ok = [d for d in dets if d.score >= self.min_score and d.area >= self.min_area]
        if not ok:
            self._streak = 0
            return None
        self._streak += 1
        if self._streak < max(1, self.confirm):
            return None
        self._streak = 0
        self._until = now + self.cooldown
        return max(ok, key=lambda d: d.score)


def focus_point(det: Detection, mode: str) -> tuple[float, float] | None:
    """Where to aim the camera's AF for a detected bird, as fractions of the frame; None = let the camera decide.
    'camera': no point, the camera's own subject/eye detection picks it. 'center': the middle of the box.
    'head': an ESTIMATE of the head/eye height (upper quarter of the box, horizontally centred): a guess, not eye detection."""
    if mode == "center":
        return det.center
    if mode == "head":
        return (det.x1 + det.x2) / 2, det.y1 + 0.25 * (det.y2 - det.y1)
    return None
