import time

from PySide6.QtWidgets import QApplication


def pump(cond, timeout=10.0):
    app = QApplication.instance()
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False
