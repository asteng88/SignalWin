"""Convenience launcher (`uv run python run.py`)."""

import os

os.environ["OPENCV_LOG_LEVEL"] = "SILENT"

from signalwin.app import main

if __name__ == "__main__":
    main()
