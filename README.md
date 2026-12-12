# Camera Deck

Remote control and **live view** for the **Nikon Z50II** (and, in principle, any camera libgphoto2 can talk to): over USB, or wirelessly through a Raspberry Pi bridge.
Same stack and look as [CNC Deck](https://github.com/stefanolmo/cncgrbl): Python 3 + Qt6 (PySide6), dark interface, built-in
simulator so everything can be developed and tested without hardware.

<p align="center"><img src="docs/splash.png" alt="Camera Deck - splash screen" width="640"></p>

<p align="center"><img src="docs/main.png" alt="Camera Deck - live view on the simulator" width="900"></p>

## What is verified (Nikon Z50II, firmware V1.02)

| Path | Result on a real Z50II |
|---|---|
| **USB cable** (libgphoto2) | ✅ live view, all exposure settings, shooting, autofocus |
| **Wi-Fi, direct PTP/IP** | ❌ the camera connects but only offers *file download* ("No Image Capture", every property query answers PTP error 2005, live view "Unsupported operation"). It is Nikon's transfer mode: no software built on libgphoto2 can remote-control the camera this way |
| **Raspberry Pi bridge** (camera on USB → Pi → Wi-Fi → this app) | the code is tested end to end on localhost against the simulator; **not yet tried on a real Pi + camera** |

So for wireless use, the camera goes on **USB to a Raspberry Pi** and Camera Deck talks to the Pi over Wi-Fi (see below).
Check any camera with `cameradeck --diagnose` (USB) or `cameradeck --diagnose 192.168.1.67` (Wi-Fi): it prints the model, which
settings were found and whether live view returns JPEG frames.

## Features

| | |
|---|---|
| Live view | JPEG frames pulled in a worker thread (the UI never blocks), FPS counter, zoom (wheel) / pan (drag) / reset (double-click) |
| Touch AF | **click on the live view to focus there** (Nikon `changeafarea` + AF drive; live view must be on, works through the bridge too); an amber bracket shows where the request went. **Not yet tried on a real Z50II** |
| Aids | composition grid (thirds, centre cross, diagonals), luma histogram, **clipping warning**, **focus peaking** |
| Exposure | shutter, aperture, ISO, exposure compensation, white balance, quality, focus mode (−/+ buttons and wheel step through the camera's own list of values); mode dial and battery shown read-only. Values changed on the camera are mirrored back every 3 s |
| Capture | SHOOT, autofocus, self-timer, download to PC *or* leave on the card (much faster over Wi-Fi, especially RAW), thumbnails strip |
| Timelapse | intervalometer with progress; if the camera is still busy the shot is **skipped and reported**, never queued, so a slow link cannot build a backlog |
| Bracketing | 3/5/7 shots, 0.3–2 EV step, through exposure compensation; the original value is restored even if a shot fails |
| Wireless | **Raspberry Pi bridge**: camera on the Pi's USB, app over Wi-Fi; stdlib-only HTTP server with token, auto-reconnect when the camera is unplugged |
| Robustness | idle heartbeat, automatic reconnect on link loss (bounded, no infinite loops), errors in the console instead of dialogs |
| Shortcuts | `Space` shoot · `F` autofocus at the camera's own AF point · click on the image = autofocus there · `L` live view · `G` cycle grid · `F11` full screen |
| Simulator | fake Z50II whose picture reacts to ISO/shutter/aperture/EV (histogram and clipping behave), drops the link on demand in tests |

## Installation (Ubuntu)

```bash
./install.sh            # venv in ~/.local/share/cameradeck (reuses the apt python3-gphoto2), "cameradeck" launcher, menu entry
cameradeck --sim        # try everything without a camera
cameradeck --no-splash  # skip the 3 second splash screen (or CAMERADECK_NO_SPLASH=1)
cameradeck              # real camera: choose "USB cable" (or "Raspberry Pi bridge"), Connect
```

Without installing: `sudo apt install python3-gphoto2 && pip install -r requirements.txt && python3 -m cameradeck`
(use `pip install PySide6-Essentials numpy` only if you don't need a real camera).

### USB (works today)

Plug the camera in, switch it on and choose **USB cable**. If it says *Could not claim the USB device* the desktop has mounted the camera:

```bash
pkill -f gvfs-gphoto2-volume-monitor; pkill -f gvfsd-gphoto2
# permanently:
systemctl --user mask gvfs-gphoto2-volume-monitor.service
```

### Wireless: Raspberry Pi bridge

```
Z50II ──USB──▶ Raspberry Pi (cameradeck-server) ──Wi-Fi──▶ PC (Camera Deck, "Raspberry Pi bridge")
```

The Pi only forwards JPEG frames and commands (no image processing, no Qt): a Raspberry Pi 3A+ is plenty, Zero 2 W also works (2.4 GHz only).

**On the Pi** (Raspberry Pi OS Lite is enough), from a checkout of this repo:

```bash
git clone https://github.com/stefanolmo/cameraDeck && cd cameraDeck
./packaging/install-pi.sh        # installs python3-gphoto2, copies the bridge, creates a token, enables the systemd service
```

It prints the **token** at the end. Plug the camera into the Pi's USB port and switch it on. Logs: `journalctl -u cameradeck-bridge -f`.
Manual run (no service): `python3 -m cameradeck.server --token SECRET` (`--camera ptpip:IP` serves a network camera instead).

**On the PC:** choose **Raspberry Pi bridge**, address `raspberrypi.local:8080` (or the Pi's IP), paste the token, Connect.

If the log says *Could not claim the USB device* on the Pi, its desktop (gvfs) has mounted the camera: the installer already masks that service for the service user; manually: `pkill -f gvfsd-gphoto2; systemctl --user mask gvfs-gphoto2-volume-monitor.service`.

**Network options**
- *Pi on your home Wi-Fi/LAN*: nothing special, use the Pi's address.
- *Pi creates its own network* (field use, no router; Raspberry Pi OS Bookworm with NetworkManager), **untested**:

```bash
sudo nmcli device wifi hotspot ifname wlan0 con-name CameraDeckAP ssid CameraDeck password 'choose-a-password'
sudo nmcli connection modify CameraDeckAP connection.autoconnect yes
```

Join "CameraDeck" from the PC and use address `10.42.0.1:8080` (the NetworkManager default for a shared connection). The 3A+ can use 5 GHz: `nmcli connection modify CameraDeckAP 802-11-wireless.band a`.

**Security:** the bridge refuses requests without the token (`Authorization: Bearer …`) but speaks plain HTTP, so use it on a network you trust
(WPA2 hotspot or home LAN) and never expose port 8080 to the internet. Starting the server without a token prints a warning.

**Not yet verified on real hardware:** the Pi installer and the systemd unit (written without a Pi at hand; syntax-checked only), USB permissions of the service user
(it is added to `plugdev`), and the achievable frame rate over Wi-Fi (the bridge fetches one JPEG per request; if it is too slow, streaming MJPEG is the next step).

**Camera switched off or unplugged:** the bridge notices (libgphoto2 `-52 Could not find the requested device`), drops the dead connection and builds a new one the next time
the app connects; the app keeps retrying for ~40 s on its own. Just switch the camera back on. The service log (`journalctl -u cameradeck-bridge`) shows `camera lost` / `camera connected`.

**Touch AF tips:** set the camera's AF-area mode to **single-point** (not auto-area / subject detection, where the camera chooses the target itself and ignores the point).
The app console prints what was sent (`changeafarea 3000x2000 (grid 6000x4000, preview 1024x683)`). If the focus lands in the wrong place the coordinate space of your body may differ from the Z50II grid (6000x4000, measured):
try `CAMERADECK_AF_FRAME=WxH` (for the bridge: `sudo systemctl edit cameradeck-bridge`, add `[Service]` / `Environment=CAMERADECK_AF_FRAME=6000x4000`, then restart it).

Other tips: use **JPEG Basic/Normal** or untick *Download pictures* for timelapses, keep the interval ≥ 5 s with downloads, disable the camera's auto power-off,
and set quality to JPEG if you shoot RAW+JPEG (a single shot downloads one file).

## Other options (not implemented)

| Option | Notes |
|---|---|
| HDMI clean output → capture dongle (UVC) or HDMI-Wi-Fi transmitter | 1080p, low latency, no JPEG recompression, but no control: combine with the bridge |
| Z50II as USB webcam (UVC) | zero setup on Linux, wired only |
| Web UI served by the bridge (browser/phone as remote) | natural next step: the bridge already has the HTTP API |

## Development

```bash
pip install -e .[dev]
python -m pytest        # backend helpers, simulator, controller threads (incl. link loss), fake-gphoto2, timelapse, offscreen UI
QT_QPA_PLATFORM=offscreen python3 -m cameradeck --screenshot docs/main.png   # regenerate the screenshot
QT_QPA_PLATFORM=offscreen python3 docs/make_screenshots.py                     # regenerate docs/splash.png
```

Architecture: `backend.py` (interface + exposure helpers) → `simulator.py` / `gphoto.py` / `remote.py` (implementations; `server.py` is the bridge `remote.py` talks to) → `controller.py`
(one worker thread owns the backend; Qt signals out, command queue in) → `mainwindow.py` + `liveview.py` + `timelapse.py` (GUI).
To support another transport or camera, implement `CameraBackend` (7 methods) and add it to `_make_factory` in `mainwindow.py`.

## Not implemented

Video recording, bulb/long exposures, manual focus drive (`manualfocusdrive`), motion-triggered shooting, burst, RAW preview, camera menu settings beyond those listed, Windows/macOS packaging (the code is portable, but libgphoto2 is not
convenient there).


## Changing the Raspberry Pi's Wi-Fi (setup hotspot)

`install-pi.sh` also installs `cameradeck-wifi-setup`. It watches the Pi's network; if the Pi has been offline for 45 s
(new place, router off), it opens a hotspot **`CameraDeck-Setup`** (password in `/etc/cameradeck/setup-password`, printed by the installer).

1. Join `CameraDeck-Setup` with your phone. The setup page usually opens by itself; otherwise browse to `http://10.42.0.1/`.
2. Pick the Wi-Fi (or type a hidden one), enter its password, **Connect**.
3. The hotspot switches off while the Pi tries the network. On success reconnect the phone and the PC to that network.
   On failure (wrong password, out of range) the hotspot comes back after about a minute and the page shows the error.
4. **The hotspot stays open for the whole working session**: it is only closed when you choose a network (page or the app's Wi-Fi window) or the Pi is restarted. (Start the service with `--retry N` if an unattended Pi should try its known networks again after N seconds without any connected device.) The camera web interface works on it too: `http://10.42.0.1:8080/`.

Notes: needs NetworkManager (Raspberry Pi OS Bookworm/Trixie). The Pi has one radio: it cannot scan while it is a hotspot, so the list of
networks is taken just before the hotspot starts ("Scan again" restarts it). Networks that need a login page (hotels) are not supported.
**Written and tested against a simulated `nmcli` only; not yet tried on a real Pi.**  Logs: `journalctl -u cameradeck-wifi-setup -f`.


## RAW + JPEG

With the camera set to RAW + JPEG and *Download pictures to this computer* on, both files are written to the **memory card** and only the **JPEG** is
copied to the computer; the RAW stays on the card (the JPEG stays there too, nothing is ever deleted). With RAW only, the RAW is downloaded and,
as before, **not** written to the card. Needs a card in the camera. If the JPEG cannot be found on the card within 8 s the file the camera
reported (the RAW) is downloaded instead. Not yet tried on a real Z50II.


## Switching the Pi's Wi-Fi from the app

With the *Raspberry Pi bridge* source a **Wi-Fi** button appears in the toolbar. It opens a separate window listing the networks the Pi sees, with a
signal bar and percentage (green ≥ 60, amber ≥ 35, red below), which one it is on, and which are saved (saved networks out of range are listed
as "out of range"). Select one and **Switch to this network**; a new secured network asks for its password. The list refreshes by itself every
10 s from NetworkManager's cache; **Scan** asks for a fresh radio scan.

**Add network…** adds a network that is not in the list (a hidden one, or one out of range right now): network name, WPA/WPA2 password or open, "hidden" tick.
**Save** only remembers it (the Pi joins it by itself when it is in range, nothing changes now); **Save and switch now** also makes the Pi join it (same warning as below).
**Saving does not move the Pi**: NetworkManager never leaves a working network for another saved one, it uses the new one only when the current one is lost. To move now use *Save and switch now*, or select it in the list and press *Switch to this network*. After a switch request the window asks the Pi how it went for up to two minutes: if the Pi could not join (wrong password, out of range, WPA3-only) it says so with the reason and tells you the Pi is back on its previous network; after a success the Pi is simply unreachable until the PC joins the same network.
Typing the name of a network that is already saved updates its password instead of duplicating it. Only open and WPA/WPA2-password networks (not WPA-Enterprise, not login pages).

Switching drops the connection to the bridge: put the PC on the same network and press Connect again. If the Pi cannot join (wrong password, out of
range) it removes the half-made profile and returns to the previous network. If it ends up with no network at all, `CameraDeck-Setup` opens.
The password you type travels over the bridge's plain HTTP (protected only by the token): use it on a network you trust.
Needs NetworkManager on the Pi; when NetworkManager refuses a change to the service user, the bridge uses a small root helper
(`/usr/local/lib/cameradeck/nm-helper`, installed by `install-pi.sh`) through a sudoers rule that allows that one program and nothing else.
The helper receives the request, **password included, on its standard input**: `sudo` logs command lines, so a password must never be on one
(an earlier version used `sudo nmcli … password …` and wrote the Wi-Fi password into the journal: after updating, change that password and clear the journal).
The helper accepts only four operations (join, add/modify, up, forget a saved Wi-Fi network) with checked inputs. **Not yet tried on a real Pi.**


## Web interface (control from a phone or any browser)

The bridge on the Raspberry Pi also serves a web page: open `http://<pi-address>:8080/` (for example `http://cameraserver.local:8080/`), enter the token once
(it is remembered by that browser) and you get the live view, shutter, autofocus (tap the image to focus there), all exposure settings, grid,
histogram and clipping, focus peaking, zoom/pan (wheel, pinch, drag), **timelapse** and **bracketing**.
The same page works on your home network and on the Pi's `CameraDeck-Setup` hotspot (`http://10.42.0.1:8080/`), because the bridge listens on every interface.

* **Pictures stay on the camera's memory card.** The web page never downloads anything; it needs a card in the camera. (The desktop app keeps its own
  *Download pictures* choice.)
* Timelapse and bracketing run **on the Pi**: closing the page or locking the phone does not stop them; the page shows the progress when you come back.
  A shot that takes longer than the interval makes the next slots skip, never queue.
* One camera reader serves every open browser (25 frames/s at most); a shutter or autofocus request is let in between two frames. The desktop app and the web
  page can be used at the same time but they then share the camera's frames.
* The page is a single self-contained file (no internet needed, nothing loaded from a CDN). Traffic is plain HTTP, protected only by the token: use it on networks you trust.
* Try it without a camera: `cameradeck-server --sim --token test` and open `http://localhost:8080/`.
* **On a phone (narrow screen) the page switches to a thumb layout:** the image on top, a bottom bar with the four exposure values (tap one to pick another from a list),
  a big shutter, autofocus and live view on/off; the gear opens a sheet with tabs **Exposure** (− / + steppers), **Timelapse**, **Bracket**, **View** (grid, histogram, peaking,
  tap to focus) and **Wi-Fi** (the Pi's networks with signal strength; switch network). A banner shows a running timelapse. (Bird watch is desktop-only.) The image is shown whole
  (not cropped), so a portrait phone leaves bars above and below: turn the phone, or pinch to zoom.
* **Not yet tried with a real camera and a phone.** Verified with the simulator in desktop-sized and phone-sized Chromium.


## Bird watch (desktop app only)

The **Bird watch** card looks for birds in the live view and, when one is confirmed, can sound an alarm, focus, and take a picture.
It exists only in the desktop app (not in the web interface, not on the Pi).

1. Connect the camera and switch on **Watch for birds** (it starts the live view). The first time, press **Download detection model** (3.6 MB, YOLOX-nano, Apache-2.0,
   saved in `~/.cameradeck/models/`); the detector needs `onnxruntime` (`pip install onnxruntime`; `install.sh` tries it).
2. The detector runs on this computer about 6 times a second (≈ 10-20 ms each) and draws a green box around every bird it sees.
3. A bird counts when it is seen in *Confirm after* consecutive frames, with at least *Minimum certainty* (default 70 %) and *Minimum size*; then nothing fires again for *Pause after a bird*.
4. On a detection, in this order:
   * **always** a JPEG of the live view frame with **date and time** written on it (and the bird's box and certainty, optional) is saved in the *Detection pictures folder*
     (default `~/Pictures/CameraDeck/Birds`, one file per detection, never overwritten), **whatever the settings for the camera's pictures are**;
   * **Sound alarm** (built-in two-tone chirp, or your own WAV); plays through `paplay` / `pw-play` / `aplay` / `afplay` / Windows, else the system beep;
   * **Autofocus on the bird** (a checkbox, on by default): the camera is told to focus before **every** picture, and in a series it refocuses before each one. Two ways:
     **Centre of the bird's box** aims the AF point at the middle of the box as it is *then* (the bird may have moved); **Camera decides** sends only the autofocus command, with no
     area, for a camera set to search and focus on the eye by itself (Z50II: AF-area mode **Auto-area**, subject detection **Animals**). The detector finds birds, not eyes, so the
     centre of the box is not the eye. With the checkbox **unchecked** the program sends no focus command at all: click on the live view to choose the focus point yourself
     while the pictures are taken ("Click to focus" must be on). The point you click stays marked with a dashed box and is kept by the camera for the next pictures;
     the marker goes away when you tick the option again or stop the watch;
   * **Take a picture** (1-10 shots), with the same destination rules as the Shoot button (download or card).
5. If the camera is busy (shooting, self-timer) the focus and picture are skipped but the detection picture is still saved.
6. **The computer is kept awake while the watch is on** (no idle suspend; the screen may still blank or lock): the app holds an inhibit lock
   (`gnome-session-inhibit` + `systemd-inhibit` on Linux, `caffeinate` on macOS, `SetThreadExecutionState` on Windows) and releases it when you switch the watch off,
   disconnect, close the app, or if the app dies. Closing the laptop lid still suspends it, and the camera's own standby timer still ends the live view:
   set the camera's power-off delay / live view time limit to "no limit".

**Limits, plainly.** The detector (COCO class "bird") finds a bird and a box; it does **not** find the eye, and it does not know which end of a perched bird is the head.
Focus at the centre of the box is an approximation; for the eye you would have to rely on the camera's own subject detection (not available through this program: see below). The detection picture is the
live view frame (about 1 MP), not the full-resolution photo. Small songbirds far from the lens may fall below the detector's reach: lower *Minimum size* and
*Minimum certainty* at the price of false alarms. Test photos for the automated tests go in `tests/data/` (see the README there).
**Not yet tried with the real camera.**


## Window layout and viewfinder mode (desktop)

The main window has a **sidebar** with one page of controls per function (Capture = where the pictures go, Exposure, Timelapse, Bracketing, Birds); pages that need a
camera are greyed out until it is connected. Under the live view: the live on/off button, grid and overlay toggles; then the **Shots / Console** tabs and a bar with the
exposure as big read-outs, self-timer, **Autofocus** and **SHOOT**. While no camera is connected the live view is replaced by a panel that says what to do, or what went wrong
(for instance *the bridge answers, but it has no camera*), with a **Retry** button; the error is also shown under the view and the Console tab comes to the front.

**Viewfinder mode** (toolbar button, key **V**; **Esc** or *Exit* leaves it): the live view full screen with the controls laid over it: state chips on top, round buttons on the left
(grid, histogram, peaking, reset zoom, bird watch), autofocus and a big shutter on the right, the exposure along the bottom (click a value to choose another), and the bird watch
status. Click the image to focus, wheel to zoom, Space to shoot as usual. Qt has no background blur, so the panels are plain translucent dark boxes.
Disconnecting leaves the mode by itself. (The Autofocus key stays **F**; the design sketch used F for the viewfinder, which would have clashed.)
