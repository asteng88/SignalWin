# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for SignalWin Beta (standalone single-file Windows x64 .exe).

- Bundles all runtime assets (Artwork .ico/.svg, WelcomeBackgrounds, Backgrounds,
  Fonts, Manual/docs, Windows UnityCapture Virtual Camera driver).
- Embeds the multi-resolution hi-res SignalVue.ico (16..256 px) into the .exe.
- Excludes unused large frameworks (Qt/PyQt/PySide, matplotlib, scipy, pandas,
  pytest, pygments, OpenCV's duplicate 39MB FFmpeg DLL, non-Windows tkdnd/PortAudio).
"""

from pathlib import Path
from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

ROOT = Path(SPECPATH).resolve()
VERSION_PATH = ROOT / "VERSION"
assert VERSION_PATH.is_file(), f"Missing VERSION file: {VERSION_PATH}"
APP_VERSION = VERSION_PATH.read_text(encoding="utf-8").strip()


def _version_quad(ver: str) -> tuple[int, int, int, int]:
    nums: list[int] = []
    cur = ""
    for ch in ver.lstrip("vV"):
        if ch.isdigit():
            cur += ch
        elif cur:
            nums.append(int(cur))
            cur = ""
            if len(nums) == 4:
                break
    if cur and len(nums) < 4:
        nums.append(int(cur))
    while len(nums) < 4:
        nums.append(0)
    return (nums[0], nums[1], nums[2], nums[3])


VER_QUAD = _version_quad(APP_VERSION)
ICON_PATH = ROOT / "assets" / "Artwork" / "SignalVue.ico"
assert ICON_PATH.is_file(), f"Missing icon: {ICON_PATH}"

# --- Collect required runtime assets (skipping Linux driver subfolder) ---
datas = [(str(VERSION_PATH), ".")]
assets_dir = ROOT / "assets"
for f in assets_dir.rglob("*"):
    if not f.is_file():
        continue
    rel = f.relative_to(assets_dir)
    if rel.parts and rel.parts[0].lower() == "drivers" and any(p.lower() == "linux" for p in rel.parts):
        continue
    dest_dir = str(Path("assets") / rel.parent) if rel.parent != Path(".") else "assets"
    datas.append((str(f), dest_dir))

# Native Tk drag-and-drop (win-x64 only)
for src, dest in collect_data_files("tkinterdnd2"):
    low = src.replace("\\", "/").lower()
    if "/tkdnd/" in low and not any(k in low for k in ("win-x64", "win64")) and any(
        k in low for k in ("osx", "linux", "win-x86", "win32", "arm64")
    ):
        continue
    datas.append((src, dest))

# ModernTtk embedded 784-icon binary atlas (modernttk/_icon_atlas.bin)
datas += collect_data_files("modernttk")

binaries = []
for src, dest in collect_dynamic_libs("tkinterdnd2"):
    low = src.replace("\\", "/").lower()
    if any(k in low for k in ("osx", "linux", "win-x86", "win32", "arm64")):
        continue
    binaries.append((src, dest))

# PortAudio DLL for sounddevice (64-bit Windows only)
for src, dest in collect_data_files("_sounddevice_data") + collect_dynamic_libs("_sounddevice_data"):
    low = src.replace("\\", "/").lower()
    if "32bit" in low or ".dylib" in low or ".so" in low:
        continue
    if src.lower().endswith(".dll"):
        binaries.append((src, dest))
    else:
        datas.append((src, dest))

# PyAV (FFmpeg), pyvirtualcam, resvg_py
binaries += collect_dynamic_libs("av")
binaries += collect_dynamic_libs("pyvirtualcam")
binaries += collect_dynamic_libs("resvg_py")

hiddenimports = (
    collect_submodules("modernttk")
    + collect_submodules("av")
    + collect_submodules("pyvirtualcam")
    + [
        "resvg_py",
        "tkinterdnd2",
        "darkdetect",
        "mss",
        "screeninfo",
        "sounddevice",
        "PIL.ImageTk",
        "PIL._tkinter_finder",
        "win32api",
        "win32con",
        "win32gui",
        "win32ui",
        "win32process",
        "win32com",
        "win32com.client",
        "pythoncom",
        "pywintypes",
    ]
)

# Explicitly exclude unused large libraries & dev/test tooling
excludes = [
    # Qt & other unused GUI toolkits
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "qtpy",
    "shiboken2",
    "shiboken6",
    "wx",
    "kivy",
    "gi",
    "gtk",
    # Unused scientific / ML / notebook stacks
    "matplotlib",
    "scipy",
    "pandas",
    "sklearn",
    "torch",
    "torchvision",
    "tensorflow",
    "keras",
    "sympy",
    "numba",
    "IPython",
    "jupyter",
    "notebook",
    "ipykernel",
    "tornado",
    # Unused dev, test, docs, and legacy stdlib modules
    "pytest",
    "_pytest",
    "pluggy",
    "iniconfig",
    "pygments",
    "setuptools",
    "pkg_resources",
    "pip",
    "wheel",
    "distutils",
    "lib2to3",
    "unittest",
    "doctest",
    "pydoc",
    "pdb",
    "test",
    "tkinter.test",
    "turtledemo",
    "turtle",
    "idlelib",
    "curses",
    "xmlrpc",
    "ftplib",
    "imaplib",
    "poplib",
    "smtplib",
    "nntplib",
    "telnetlib",
    # Unused Pillow optional heavy AVIF codec (7.5 MB)
    "PIL._avif",
    "PIL.AvifImagePlugin",
]

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT), r"P:\ModernTtk"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)

# Strip unused/duplicate binaries & data files to keep the beta .exe lean
_SKIP_BINARY_SUBSTRS = (
    "opencv_videoio_ffmpeg",  # 39 MB duplicate FFmpeg inside OpenCV (SignalWin uses PyAV)
    "qt5",
    "qt6",
    "pyside",
    "pyqt",
    "libportaudio32bit",
    "_avif",
)
a.binaries = [
    b for b in a.binaries
    if not any(s in b[0].replace("\\", "/").lower() for s in _SKIP_BINARY_SUBSTRS)
]

_SKIP_DATA_SUBSTRS = (
    "pywin32.chm",
    "signalwin/assets/",  # Prevent duplicate copy of assets/
)
a.datas = [
    d for d in a.datas
    if not any(s in d[0].replace("\\", "/").lower() for s in _SKIP_DATA_SUBSTRS)
]

pyz = PYZ(a.pure, a.zipped_data)

version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=VER_QUAD,
        prodvers=VER_QUAD,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,
        fileType=0x1,
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "040904B0",
                    [
                        StringStruct("CompanyName", "SignalWin"),
                        StringStruct("FileDescription", "SignalWin Live Event Media Switcher"),
                        StringStruct("FileVersion", APP_VERSION),
                        StringStruct("InternalName", "SignalWin"),
                        StringStruct("OriginalFilename", "SignalWin.exe"),
                        StringStruct("ProductName", "SignalWin"),
                        StringStruct("ProductVersion", APP_VERSION),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SignalWin",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON_PATH),
    version=version_info,
)
