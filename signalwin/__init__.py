"""SignalWin — Live event media switcher for Windows (Python port of SignalVue)."""

import os

# Silence verbose OpenCV C++ VIDEOIO/DSHOW probe warnings before any module imports cv2.
os.environ["OPENCV_LOG_LEVEL"] = "SILENT"

from .version import APP_VERSION

__version__ = APP_VERSION
