"""Regenerates docs/splash.png (and docs/main.png): QT_QPA_PLATFORM=offscreen python3 docs/make_screenshots.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from cameradeck import __version__
from cameradeck.splash import H, W, SplashScreen

app = QApplication([])
s = SplashScreen(__version__)
s.set_time(2000)
img = QImage(W, H, QImage.Format_ARGB32)
img.fill(0)
s.render(img)
img.save(os.path.join(os.path.dirname(__file__), "splash.png"))
