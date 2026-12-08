#!/usr/bin/env bash
# Installs Camera Deck for the current user on Ubuntu/Debian (venv in ~/.local/share/cameradeck).
# Prefers the distribution's own Python libraries (PySide6, numpy, gphoto2) and only uses PyPI for what apt lacks.
set -euo pipefail
trap 'echo; echo "!! install.sh failed at line $LINENO (command: $BASH_COMMAND). See the messages above." >&2' ERR
HERE="$(cd "$(dirname "$0")" && pwd)"
PREFIX="$HOME/.local/share/cameradeck"

echo "==> System dependencies (needs sudo)"
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip python3-gphoto2 gphoto2 python3-numpy \
    libxcb-cursor0 libxkbcommon-x11-0 libegl1 libgl1 libdbus-1-3 libfontconfig1

# Qt bindings from apt when the release has them (no 150 MB download, matches the system Python)
HAVE_QT=0
if apt-cache show python3-pyside6.qtwidgets >/dev/null 2>&1; then
    sudo apt-get install -y python3-pyside6.qtcore python3-pyside6.qtgui python3-pyside6.qtwidgets
    HAVE_QT=1
fi

echo "==> Virtual environment and package"
python3 -m venv --system-site-packages "$PREFIX/venv"      # system site packages: apt python3-gphoto2/pyside6/numpy are reused
PIP="$PREFIX/venv/bin/pip"
if "$PREFIX/venv/bin/python" -c "import PySide6.QtWidgets, numpy" 2>/dev/null; then
    echo "   PySide6 and numpy found on the system: installing Camera Deck only"
    "$PIP" install --no-deps --no-build-isolation "$HERE" || "$PIP" install --no-deps "$HERE"
else
    echo "   PySide6 not in the system: downloading it from PyPI (about 150 MB, can take a few minutes)…"
    "$PIP" install --progress-bar on "$HERE"
fi
"$PREFIX/venv/bin/python" -c "import cameradeck, PySide6.QtWidgets; print('   import check OK')"
echo "   Bird detection (optional, about 15 MB): onnxruntime"
"$PIP" install onnxruntime || echo "   onnxruntime could not be installed: everything else works, only the Bird watch card needs it (pip install onnxruntime)"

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
