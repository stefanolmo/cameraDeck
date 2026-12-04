#!/usr/bin/env bash
# Installs the Camera Deck bridge on a Raspberry Pi (Raspberry Pi OS / Debian / Ubuntu): run it ON THE PI, from a checkout of this repo.
# The Pi needs no Qt: only python3, python3-gphoto2 and the `cameradeck` package (copied to /opt/cameradeck).
set -euo pipefail
trap 'echo; echo "!! install-pi.sh failed at line $LINENO (command: $BASH_COMMAND)." >&2' ERR
HERE="$(cd "$(dirname "$0")/.." && pwd)"
RUN_USER="${SUDO_USER:-$USER}"
PORT="${PORT:-8080}"

echo "==> Packages (needs sudo)"
sudo apt-get update
sudo apt-get install -y python3 python3-gphoto2 gphoto2 openssl

echo "==> Bridge code in /opt/cameradeck"
sudo install -d /opt/cameradeck /etc/cameradeck
sudo rm -rf /opt/cameradeck/cameradeck
sudo cp -r "$HERE/cameradeck" /opt/cameradeck/cameradeck
sudo find /opt/cameradeck -name __pycache__ -type d -prune -exec rm -rf {} +

echo "==> Shared secret (/etc/cameradeck/token)"
if [ ! -s /etc/cameradeck/token ]; then
    openssl rand -hex 16 | sudo tee /etc/cameradeck/token >/dev/null
fi
sudo chown "root:$RUN_USER" /etc/cameradeck/token
sudo chmod 640 /etc/cameradeck/token

echo "==> USB access for user '$RUN_USER'"
sudo usermod -aG plugdev "$RUN_USER" || true

echo "==> Keep the desktop from grabbing the camera (gvfs automounts it and then libgphoto2 gets 'Could not claim the USB device')"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
sudo -u "$RUN_USER" mkdir -p "$RUN_HOME/.config/systemd/user"
sudo -u "$RUN_USER" ln -sf /dev/null "$RUN_HOME/.config/systemd/user/gvfs-gphoto2-volume-monitor.service"   # = systemctl --user mask
sudo pkill -u "$RUN_USER" -f gvfs-gphoto2-volume-monitor || true
sudo pkill -u "$RUN_USER" -f gvfsd-gphoto2 || true

echo "==> systemd service"
sudo tee /etc/systemd/system/cameradeck-bridge.service >/dev/null <<UNIT
[Unit]
Description=Camera Deck bridge (camera on USB -> HTTP)
After=network-online.target
Wants=network-online.target

[Service]
User=$RUN_USER
SupplementaryGroups=plugdev
Environment=PYTHONPATH=/opt/cameradeck
ExecStartPre=-/usr/bin/pkill -u $RUN_USER -f gvfsd-gphoto2
ExecStart=/usr/bin/python3 -m cameradeck.server --port $PORT --token-file /etc/cameradeck/token
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable cameradeck-bridge.service
sudo systemctl restart cameradeck-bridge.service      # restart, not --now: an already running old copy must load the new code
sleep 2
systemctl --no-pager --lines=6 status cameradeck-bridge.service || true

echo
echo "Done. In Camera Deck choose 'Raspberry Pi bridge', address  $(hostname).local:$PORT  (or the Pi's IP), token:"
echo "    $(sudo cat /etc/cameradeck/token)"
echo "Logs:  journalctl -u cameradeck-bridge -f"
