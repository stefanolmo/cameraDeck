import argparse
import os
import signal
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication

from . import __version__, theme
from .mainwindow import APP_NAME, MainWindow
from .splash import SplashScreen


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cameradeck", description="Remote control and live view for Nikon cameras over Wi-Fi")
    ap.add_argument("--sim", action="store_true", help="connect to the built-in camera simulator")
    ap.add_argument("--diagnose", metavar="ADDRESS", nargs="?", const="",
                    help="print what the camera exposes through gphoto2 and exit (ADDRESS: IP, 'ptpip:IP', or empty for USB)")
    ap.add_argument("--screenshot", metavar="PNG", help="(development) save a screenshot of the simulator session and exit")
    ap.add_argument("--no-splash", action="store_true", help="do not show the splash screen (or CAMERADECK_NO_SPLASH=1)")
    ap.add_argument("--version", action="version", version=f"cameradeck {__version__}")
    args = ap.parse_args(argv)

    if args.diagnose is not None:
        from .backend import CameraError
        from .gphoto import diagnose
        try:
            print(diagnose(args.diagnose))
            return 0
        except CameraError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("cameradeck")
    icon_path = os.path.join(os.path.dirname(__file__), "cameradeck.svg")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    app.setStyleSheet(theme.STYLESHEET)
    f = QFont(app.font())
    f.setPointSize(10)
    app.setFont(f)
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    use_splash = not (args.no_splash or args.screenshot or os.environ.get("CAMERADECK_NO_SPLASH"))
    splash = None
    if use_splash:
        splash = SplashScreen(__version__)     # 3 s; shown first, the main window is prepared behind it
        splash.start()
        app.processEvents()
    w = MainWindow()
    if splash is None:
        w.show()
    else:
        splash.finished.connect(w.show)
        splash.finished.connect(w.raise_)
    if args.sim or args.screenshot:
        w.source_combo.setCurrentIndex(w.source_combo.findData("sim"))
        w.toggle_connection()
        w.live_btn.setChecked(True) if args.screenshot else None
        if args.screenshot:
            w.peak_chk.setChecked(True)
            QTimer.singleShot(int(os.environ.get("CAMERADECK_SHOT_DELAY", "2500")),
                              lambda: (w.grab().save(args.screenshot), w.close(), app.quit()))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
