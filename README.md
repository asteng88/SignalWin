# SignalWin

Windows Python port of **SignalVue** (originally built in SwiftUI/AppKit for macOS), powered by **[ModernTtk](https://github.com/asteng88/ModernTtk)**, **PyAV** (bundled FFmpeg), **OpenCV**, **Pillow**, **sounddevice (WASAPI)**, **mss**, and **pyvirtualcam**, managed with **`uv`**.

## Installing & Running SignalWin

From the `SignalWin` folder, run the setup script to sync the `uv` environment **and** install the bundled **SignalVue Virtual Camera** (Windows 11 Media Foundation + DirectShow, powered by `BugglesStudio` / UnityCapture Modern):

```powershell
.\install_signalwin.ps1
uv run signalwin
```

Or step-by-step:

```powershell
uv sync
uv run signalwin-install-camera
uv run signalwin
```

You can also launch directly via:

```powershell
uv run python run.py
```

## Running Tests

```powershell
uv sync --extra dev
uv run pytest
```

## What Is Included

- **Cue List, Preview & Program A/B Switcher**: Stage videos, images, audio, cameras, and live Screen cues on Preview, then **Cut** (`Enter`) or **Fade** (`Shift+Enter`) to Program, or **To Black** (`Ctrl+.` / `Esc`). Full per-cue end actions (*Freeze/Stay*, *Go to black*, *Play next cue*, *Loop*, *Go to camera*), hold timers, Cut/Fade end transitions, Skip Opening Black, Cue Filter, `.signalvue` cue lists (v1 & v2 compatible with macOS SignalVue), and `.signalvuepack` export/import.
- **Multi-Monitor Outputs & Multiview**: Send Program, Preview, or 4-camera Multiview full-screen to secondary Windows displays with per-screen scaling (*Fit*, *Fill*, *Stretch*) and resolution/refresh-rate switching.
- **Cameras & Picture-in-Picture Camera Box**: Ref-counted DirectShow/OpenCV camera hub, collapsible 4-tile camera multiview, draggable/resizable/snapping 16:9 Camera Box (`Ctrl+B`), Program lock/unlock, and *"Show only me"* background cutout.
- **Live Screen Cues**: Capture any Windows window, app, or monitor (excluding SignalWin’s own windows) with crop sliders, browser toolbar preset, and live pointer highlight + click ripples (*Halo*, *Ring*, *Spotlight*).
- **Audio Routing, Lip Sync & Video Conferencing**: Separate Program & Preview Windows audio outputs (Preview is strictly blocked from sharing Program’s device), 0–1000 ms hall lip-sync delay, Sync Test Clip generator, and a Video Call mixer with microphone input, optional system sound, and feedback conflict guards.
  - **Built-in SignalVue Virtual Camera (BugglesStudio / Windows 11 Media Foundation + DirectShow & Linux V4L2)**: Bundled directly inside `assets/Drivers/UnityCapture` — installed via `install_signalwin.ps1`, `uv run signalwin-install-camera`, or one-click inside *Settings → Camera & Microphone* (and the *Video Call* tab) so **"SignalVue"** appears directly in Zoom, Microsoft Teams, Google Meet, Chrome/Edge, and Windows Camera.
  - **Virtual Microphone on Windows**: Works with free **VB-Cable** or **VoiceMeeter** (choose `CABLE Input` in *Settings → Audio* and `CABLE Output` as your microphone in Zoom/Teams/Meet).
- **Recording**: One-click **REC** pill recording fragmented H.264+AAC `.mp4` video or AAC `.m4a` audio (from SignalWin’s sound or the Video-Call mix) with QuitGuard safe finalization and *Show in Explorer*.
- **JW Mode** (optional, off by default in *Settings → General*): jw.org songs (`1–164`), latest & searchable videos, Study Bible (`nwtsty`), Bible audio recordings with synchronized 1920×1080 verse slides, Bible verse picture designer with bundled `NotoSerif-Bold.ttf` & backgrounds, `.jwpub` and `.jwlplaylist` importers, and Year Text idle screen.

## Keyboard Shortcuts (Windows)

| Shortcut | Action |
|---|---|
| `Enter` | Cut Preview to Program |
| `Shift+Enter` | Fade Preview to Program |
| `Ctrl+.` | Fade out to Idle Screen |
| `Esc` | Exit Large View, or go to Idle Screen immediately |
| `Space` / `Alt+Space` | Play/Pause Program / Play/Pause Preview |
| `Ctrl+Down` / `Ctrl+Up` | Stage next / previous cue on Preview |
| `Ctrl+Right` / `Ctrl+Left` | Go live with next / previous cue |
| `Ctrl+B` | Toggle Camera Box |
| `Up` / `Down` | Navigate cue list |
| `Ctrl+A` / `Delete` | Select all shown cues / Remove selected cues |
| `Ctrl+N` / `Ctrl+O` / `Ctrl+S` / `Ctrl+Shift+S` | New / Open / Save / Save As cue list |
| `Ctrl+,` / `F1` | Open Settings / Open Manual |
