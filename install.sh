#!/usr/bin/env bash
# Installs Camera Deck for the current user on Ubuntu/Debian (venv in ~/.local/share/cameradeck).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PREFIX="$HOME/.local/share/cameradeck"

echo "==> System dependencies (needs sudo)"
# python3-gphoto2 = Python bindings of libgphoto2 (the driver that talks PTP/IP and USB to the camera); gphoto2 = CLI for debugging
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip python3-gphoto2 gphoto2 \
    libxcb-cursor0 libxkbcommon-x11-0 libegl1 libgl1 libdbus-1-3 libfontconfig1

echo "==> Virtual environment and package"
python3 -m venv --system-site-packages "$PREFIX/venv"      # system site packages: the apt python3-gphoto2 is reused
"$PREFIX/venv/bin/pip" install --upgrade pip
"$PREFIX/venv/bin/pip" install "$HERE"

echo "==> Launcher and icon"
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications" "$HOME/.local/share/icons/hicolor/scalable/apps"
ln -sf "$PREFIX/venv/bin/cameradeck" "$HOME/.local/bin/cameradeck"
cp "$HERE/packaging/cameradeck.svg" "$HOME/.local/share/icons/hicolor/scalable/apps/cameradeck.svg"
sed -e "s|@EXEC@|$PREFIX/venv/bin/cameradeck|" -e "s|@ICON@|cameradeck|" "$HERE/packaging/cameradeck.desktop" \
    > "$HOME/.local/share/applications/cameradeck.desktop"
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
gtk-update-icon-cache -q -t -f "$HOME/.local/share/icons/hicolor" 2>/dev/null || true

echo "==> USB access"
if ! id -nG "$USER" | tr ' ' '\n' | grep -qx plugdev; then
    sudo usermod -aG plugdev "$USER"
    echo "   Added '$USER' to plugdev: LOG OUT AND BACK IN to activate it."
fi
echo "Done. Try 'cameradeck --sim' first, then 'cameradeck --diagnose 192.168.1.1' with the camera's Wi-Fi on."
