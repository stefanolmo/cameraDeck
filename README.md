# Camera Deck

Remote control and **live view** for the **Nikon Z50II** (and, in principle, any camera libgphoto2 can talk to) over Wi-Fi.
Same stack and look as [CNC Deck](https://github.com/stefanolmo/cncgrbl): Python 3 + Qt6 (PySide6), dark interface, built-in
simulator so everything can be developed and tested without hardware.

<p align="center"><img src="docs/splash.png" alt="Camera Deck - splash screen" width="640"></p>

<p align="center"><img src="docs/main.png" alt="Camera Deck - live view on the simulator" width="900"></p>

## ⚠ Read this first: what is and is not verified

- Everything runs and is tested against the **built-in simulator** (`cameradeck --sim`) and against a **fake gphoto2 module** (unit tests).
- The real-camera driver (`cameradeck/gphoto.py`) was **not tested on a physical Z50II** – it was written without a camera at hand.
  Nikon bodies differ in the config names they expose, so each setting is mapped to a list of candidate names and the first one present wins.
- The weakest link is the **Wi-Fi transport**. Nikon's official Wi-Fi remote path is SnapBridge (proprietary). libgphoto2 speaks
  PTP/IP, which works with several Nikon bodies, but I cannot promise it works with the Z50II's Wi-Fi in your firmware. **Before anything
  else, run the diagnostic** (it tells you in 5 seconds whether the plan works):

```bash
cameradeck --diagnose 192.168.1.1       # Wi-Fi (join the camera's access point first)
cameradeck --diagnose                   # USB cable
```

It prints the model, which settings were found, and whether live view returns JPEG frames. Send me that output if something is missing.

## Features

| | |
|---|---|
| Live view | JPEG frames pulled in a worker thread (the UI never blocks), FPS counter, zoom (wheel) / pan (drag) / reset (double-click) |
| Aids | composition grid (thirds, centre cross, diagonals), luma histogram, **clipping warning**, **focus peaking** |
| Exposure | shutter, aperture, ISO, exposure compensation, white balance, quality, focus mode (−/+ buttons and wheel step through the camera's own list of values); mode dial and battery shown read-only. Values changed on the camera are mirrored back every 3 s |
| Capture | SHOOT, autofocus, self-timer, download to PC *or* leave on the card (much faster over Wi-Fi, especially RAW), thumbnails strip |
| Timelapse | intervalometer with progress; if the camera is still busy the shot is **skipped and reported**, never queued, so a slow link cannot build a backlog |
| Bracketing | 3/5/7 shots, 0.3–2 EV step, through exposure compensation; the original value is restored even if a shot fails |
| Robustness | idle heartbeat, automatic reconnect on link loss (bounded, no infinite loops), errors in the console instead of dialogs |
| Shortcuts | `Space` shoot · `F` autofocus · `L` live view · `G` cycle grid · `F11` full screen |
| Simulator | fake Z50II whose picture reacts to ISO/shutter/aperture/EV (histogram and clipping behave), drops the link on demand in tests |

## Installation (Ubuntu)

```bash
./install.sh            # venv in ~/.local/share/cameradeck (reuses the apt python3-gphoto2), "cameradeck" launcher, menu entry
cameradeck --sim        # try everything without a camera
cameradeck --no-splash  # skip the 3 second splash screen (or CAMERADECK_NO_SPLASH=1)
cameradeck              # real camera: choose "Wi-Fi (PTP/IP)", address 192.168.1.1, Connect
```

Without installing: `sudo apt install python3-gphoto2 && pip install -r requirements.txt && python3 -m cameradeck`
(use `pip install PySide6-Essentials numpy` only if you don't need a real camera).

### Connecting the Z50II over Wi-Fi

1. On the camera: *Network menu → Connect to smart device / Wi-Fi connection* (the exact wording changes with the firmware) and enable the camera's access point.
2. Join that network from the PC (the camera is normally `192.168.1.1`).
3. Close SnapBridge on any phone that is paired with the camera – most bodies accept only one client.
4. `cameradeck --diagnose 192.168.1.1`, then Connect from the GUI.

Tips: the Wi-Fi link is slow. Use **JPEG Basic/Normal** or untick *Download pictures* for timelapses; keep the interval ≥ 5 s with downloads.
The camera may switch the live view off when its auto-power-off timer fires: disable it for remote sessions.
Remote autofocus and live view over PTP depend on the body and on the libgphoto2 version – `sudo apt install libgphoto2-6` from a recent Ubuntu is the best bet.

## If the Wi-Fi/PTP-IP route does not work: suggested alternatives

| Option | Live view | Control | Notes |
|---|---|---|---|
| **USB cable + gphoto2** (already supported: source *USB cable*) | JPEG preview | full | Most reliable libgphoto2 path; use it to confirm the app itself works with your camera |
| **Raspberry Pi as a Wi-Fi bridge**: camera on USB → Pi runs gphoto2 + a tiny HTTP/WebSocket server → this app talks to the Pi | JPEG preview | full | Robust and long range, the Pi can also power the camera and store files. Needs a new `CameraBackend` (HTTP client, ~100 lines: the interface is in `backend.py`) |
| **HDMI clean output → capture dongle (UVC) or HDMI-Wi-Fi transmitter** | 1080p, low latency, no JPEG recompression | none (combine with one of the above) | Best image quality for live view; Qt Multimedia or ffmpeg/OpenCV would show it |
| **Z50II as USB webcam (UVC)** | 1080p | none | Zero setup on Linux, wired only |
| **Web UI** (FastAPI + WebSocket/MJPEG, browser or phone as the remote) | yes | yes | Natural next step if you use the Pi bridge: the same server serves the phone |

My recommendation: validate with `--diagnose` over **USB first**, then Wi-Fi. If Wi-Fi fails, go for the Pi bridge rather than fighting
with a proprietary protocol.

## Development

```bash
pip install -e .[dev]
python -m pytest        # backend helpers, simulator, controller threads (incl. link loss), fake-gphoto2, timelapse, offscreen UI
QT_QPA_PLATFORM=offscreen python3 -m cameradeck --screenshot docs/main.png   # regenerate the screenshot
QT_QPA_PLATFORM=offscreen python3 docs/make_screenshots.py                     # regenerate docs/splash.png
```

Architecture: `backend.py` (interface + exposure helpers) → `simulator.py` / `gphoto.py` (implementations) → `controller.py`
(one worker thread owns the backend; Qt signals out, command queue in) → `mainwindow.py` + `liveview.py` + `timelapse.py` (GUI).
To support another transport or camera, implement `CameraBackend` (7 methods) and add it to `_make_factory` in `mainwindow.py`.

## Not implemented

Video recording, bulb/long exposures, touch-AF by clicking on the image (the click position is already emitted by the widget:
`LiveView.clicked`), RAW preview, camera menu settings beyond those listed, Windows/macOS packaging (the code is portable, but libgphoto2 is not
convenient there).
