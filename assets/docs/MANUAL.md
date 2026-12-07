# SignalWin User Manual

**SignalWin** is a live event media switcher for Windows. Arrange pictures, videos, songs, live cameras, shared screens, welcome tiles, and broadcast countdown timers into a visual **cue list**, check what comes next privately on **Preview**, and transition smoothly to **Program** for your audience, external projectors, recordings, and video calls.

> **New to SignalWin?** Leave **Preview first** turned on. Click any cue to line it up on Preview, verify it looks right, then press **CUT** (`Enter`) or **FADE** (`Shift+Enter`) to send it live to Program.

---

## Contents

1. [The Idea in One Minute](#1-the-idea-in-one-minute)
2. [Tour of the Studio Window](#2-tour-of-the-studio-window)
3. [Building a Cue List & Playlist Sequences](#3-building-a-cue-list-playlist-sequences)
4. [Welcome Tile & Congregation Branding](#4-welcome-tile-congregation-branding)
5. [Broadcast Countdown Timers](#5-broadcast-countdown-timers)
6. [Running the Program Live](#6-running-the-program-live)
7. [Cameras, Camera Box & Screen Cues](#7-cameras-camera-box-screen-cues)
8. [External Displays & Audio Routing](#8-external-displays-audio-routing)
9. [Video Calls & Recording](#9-video-calls-recording)
10. [JW Mode](#10-jw-mode)
11. [Saving, Cue Packs & Storage](#11-saving-cue-packs-storage)
12. [Keyboard Shortcuts](#12-keyboard-shortcuts)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. The Idea in One Minute

- **Cues (left panel):** Everything you plan to show, in sequence, with visual transition boxes between cues showing exactly what happens next.
- **Preview (top-left monitor):** Your private staging monitor. The audience and video call never see or hear Preview.
- **Program (top-right monitor):** What is live right now on your hall screen, external outputs, virtual camera, and recording.
- **Send to Program:** **CUT** switches instantly; **FADE** dissolves smoothly over your chosen fade time (`0.5s`, `1s`, `2s`, or `3s`).

---

## 2. Tour of the Studio Window

### Left Panel — Cues
- **Header tools:** Click **`+`** to add any cue type, the **clock** icon to design a Countdown Timer, or the **filter** icon to view only Videos, Pictures, Scriptures, Audio, Cameras, or Screens. Use **Select**, **All**, and **Delete** to manage multiple cues at once.
- **4 Quick-Add Tabs:** **Media**, **Camera**, **Screen**, and (when JW Mode is on) **JW** sit right across the top of the list for one-click cue additions.
- **Hover Reorder:** Hover over any cue card to reveal subtle **↑** and **↓** buttons on the right edge so you can arrange your playlist order quickly.

### Top-Right Stage — Monitors & Cameras
- **Preview & Program:** Exact 16:9 monitors with seek bars, mute toggles, volume sliders, and live stereo level meters underneath.
- **Enlarge Any Monitor:** Hover over Preview, Program, or a camera tile and click the expand button in the top-left corner (press `Esc` to return).
- **Foldable Cameras Strip:** Click **`▾ CAMERAS`** to collapse the 4-tile camera multiview when you want more room for the lower tabs — the control bar and tabs smoothly slide up to claim the freed space.

### Center — 3-Zone Control Bar

| Zone | Controls | What They Do |
|---|---|---|
| **PREVIEW** | `<` · Cue Picker · `>` · `CHECK` | Step Preview through your cues, pick any cue or camera from the dropdown, or privately play/pause Preview (`Alt+Space`). |
| **SEND TO PROGRAM** | `CUT` · `FADE` · `1s` | Cut (`Enter`) or dissolve (`Shift+Enter`) Preview live to Program, and pick the fade length (`0.5s`–`3s`). |
| **PROGRAM** | `PLAY` · `STOP` · `TO BLACK` | Play/pause live Program (`Space`), stop playback, or fade smoothly to your Idle Screen / Black (`Ctrl+.`). |

Below the switcher buttons:
- **Preview first:** Clicking a cue stages it on Preview before going live. Turn off to go straight live on single-click.
- **Camera box & Options:** Toggle the picture-in-picture camera overlay (`Ctrl+B`) and configure camera source, corner, size, background removal, and audience visibility.
- **REC:** Starts and stops recording with a live elapsed timer and audio level meter.

### Bottom-Right — Live Tabs
- **Playback:** Fine-tune end actions, wait/hold duration, loop counts, and screen crop/pointer controls for the selected cue.
- **Output:** Assign external displays (Program, Preview, Multiview), select Program and Preview audio outputs, and adjust video scaling.
- **Video Call:** Configure the virtual camera feed, microphone, system sound, and live call mix meters.

---

## 3. Building a Cue List & Playlist Sequences

### Adding Cues
Click **`+`** or use the tabs at the top of the Cues panel:
- **Media:** Videos (`.mp4`, `.mov`, `.mkv`, `.webm`), audio (`.mp3`, `.m4a`, `.wav`), and pictures (`.png`, `.jpg`, `.webp`). You can also drag files from Windows Explorer directly into the list.
- **Countdown Timer:** Opens the live 6-style broadcast countdown designer.
- **Welcome Tile:** Adds your congregation-branded Welcome cue at the top of the list.
- **Camera:** Adds any connected webcam or capture card as a cue.
- **Screen:** Captures a specific Windows app window or entire monitor.

### Visual Transition Boxes Between Cues
Every non-live cue displays an interactive **transition connector box** directly beneath it so you can read and edit your playlist sequence at a glance:

| Transition | Visual Indicator | Behavior |
|---|---|---|
| **Fade / Cut to Next Cue** | Green box with downward arrow into the next cue | Automatically advances to the following cue when finished. |
| **Fade / Cut to Black** | Red box with stop dot | Fades or cuts Program to Black / Idle Screen. |
| **Fade / Cut to Main Camera** | Blue box with camera icon | Routes Program to your designated Main Camera. |
| **Loop Continuously** | Blue loop box | Repeats a video seamlessly until you move on. |
| **Loop N times → Then…** | Blue `Loop N times` box chained to a `Then:` box | Plays exactly `N` times, then automatically runs your chosen follow-up transition (e.g. **Then: Fade to Next Cue**). |
| **Stay on Screen / Freeze** | Subtle dashed manual box | Holds the picture or final frame until you switch manually. |

- **Click any transition box** to choose what happens next or set a wait/hold time.
- **Click the inline `Fade` / `Cut` pill** on the right side of the box to flip between Fade and Cut in a single click.
- **Tip for static pictures:** When you pick an automatic transition (like *Fade to Next Cue*) on a still image, SignalWin automatically sets a `5s` wait time so it advances right away — click the box or open the **Playback** tab to customize the timing.

---

## 4. Welcome Tile & Congregation Branding

Open **Settings → General** (`Ctrl+,`) to configure your **Congregation & Welcome Tile**:

1. Type your congregation name in the **Congregation** field — it saves automatically and displays cleanly on the Welcome tile.
2. Pick from **5 dreamlike backgrounds**:
   - **Golden Meadow** — Sunlit tall grass swaying gently in a warm breeze
   - **Misty Valley** — Velvety dawn mist drifting across quiet hills
   - **Sunlit Brook** — Forest stream shimmering with dappled light
   - **Twilight Aurora** — Flowing luminous twilight ribbons over still water
   - **Blossom Breeze** — Soft spring petals drifting across misty hills
3. Toggle **Animated background** to switch between a seamless HD looping video and a crisp static 1080p image. The preview card inside Settings animates live so you can compare scenes immediately.
4. Click **Add Welcome Cue** (or **Update Welcome Cue**) to place or refresh the tile at the top of your cue list.

---

## 5. Broadcast Countdown Timers

Click the **clock** button next to **`+`** in the Cues header (or press `Ctrl+K` and choose *Add Countdown Timer…*) to open the Countdown Timer designer:

- **Set the Duration:** Type `Hours : Minutes : Seconds`, tap a quick preset (`30s`–`30m`), or type a target clock time (such as `10:00` or `19:30`) and click **Set** to calculate the remaining time automatically.
- **Choose from 6 Live Broadcast Styles:**
  1. **Modern Ring** — Glowing progress arc with crisp tabular digits
  2. **Traditional Dial** — Classic horological watch face with Roman numerals and sweeping hands
  3. **Text Only** — Pure minimalist full-screen typography
  4. **Chronograph** — Precision mechanical dial with minute & 1/10-second sub-dials
  5. **Split-Flap** — Retro mechanical flip-clock board with animated fold transitions
  6. **Cinema Bar** — Widescreen bold numerals anchored over a luminous progress bar
- **Customize Look & Ending:** Pick from 5 color themes (*Studio Blue*, *Warm Gold*, *Emerald*, *Pure White*, *Crimson*), choose *Studio Gradient*, *Pure Black*, or any of the 5 Welcome backgrounds, and keep **Fade to black when countdown reaches 00:00** checked with your preferred fade length (`0.5s`–`3.0s`).
- **Edit Anytime:** Right-click any countdown cue in your cue list and select **Edit Countdown…**.

---

## 6. Running the Program Live

1. **Line up Preview:** Click a cue in the list, press `<` / `>` in the **PREVIEW** section of the control bar, or click the **Preview Cue Picker** dropdown to select any cue or camera.
2. **Check privately:** Press `CHECK` (`Alt+Space`) to play or pause Preview without affecting your audience.
3. **Go Live:** Press **CUT** (`Enter`) for an instant switch or **FADE** (`Shift+Enter`) for a smooth dissolve.
4. **Control Program:** Use **PLAY / PAUSE** (`Space`), **STOP**, or **TO BLACK** (`Ctrl+.`) to fade cleanly to your Idle Screen. Press `Esc` to jump immediately to Black / Idle.

> **After-Cut Staging:** In **Settings → Playback**, choose what loads into Preview automatically after every Cut or Fade: *Smart* (keeps a camera ready or stages the next cue), *Next cue*, *Previous source*, or *Nothing*.

---

## 7. Cameras, Camera Box & Screen Cues

- **Multiview Camera Tiles:** Click a camera tile to stage it on Preview (or go live when *Preview first* is off). Right-click a slot to assign a camera, set your **Main Camera**, or open camera settings.
- **Camera Box (Picture-in-Picture):** Turn on **Camera box** (`Ctrl+B`) to place a live speaker inset in any corner of your media. Use **Options** to change corner, size, background removal, or audience-screen visibility.
- **Screen Cues:** Click the **Screen** tab to share an application window or display. In the **Playback** tab you can crop off browser toolbars, highlight the mouse pointer and clicks, and optionally route app audio into your video call.

---

## 8. External Displays & Audio Routing

### External Displays
Connect a secondary monitor, TV, or projector, then open the **Output** tab (or **Settings → Screens**):
- Assign each screen to **Program** (audience), **Preview**, or **Multiview** fullscreen.
- Configure your **Idle Screen** in **Settings → Screens** (Black, Solid Color, Picture, Video, Camera, or Year Text).

### Audio Routing & Lip-Sync Delay
- Choose separate Windows audio devices for **Program (Hall)** and **Preview (Headphones)** in the **Output** tab or **Settings → Audio**. SignalWin automatically keeps Preview silent if it matches the Program output so you never leak Preview audio to the hall.
- If hall speakers lead or lag behind a projector, open **Settings → Audio** to adjust **Program audio delay (ms)** and run the built-in **Sync Test Clip** to verify exact lip-sync.

---

## 9. Video Calls & Recording

### Sending SignalWin into Zoom, Microsoft Teams, or Google Meet
1. Open **Settings → Camera & Microphone**.
2. Install the bundled **Unity Capture** virtual camera driver (and optionally **VB-Cable** / **VoiceMeeter** for virtual microphone audio).
3. Open the **Video Call** tab to choose whether the virtual camera sends **Program** or **Camera + Media**, and choose your microphone and call mix.
4. In Zoom, Teams, or Meet, select **Unity Video Capture** as your camera and your virtual cable as your microphone.

### Recording
- Click **REC** in the control bar to record an MP4 video. Configure the recording source (*Program*, *Multiview*, or *Call Mix*), audio mix, and output folder in **Settings → Recording**.

---

## 10. JW Mode

Turn on **JW Mode** in **Settings → General** to unlock the **JW** tab in the Cues panel:
- **Songs & Videos:** Search and queue official `jw.org` Kingdom songs and videos with automatic background download.
- **Study Bible & Bible Audio:** Queue Bible chapter audio readings (playing at natural `1.0×` speed with synchronized verse slides).
- **Bible Verse Pictures:** Render crisp 1080p scripture slides using the **JW Library** font across curated themes or custom backgrounds.
- **Year Text Idle Screen:** Fetch and display the current Year Text automatically in **Settings → Screens → Idle Screen**.
- **JWPUB & JW Library Playlists:** Import `.jwpub` publications and `.jwlplaylist` files directly into your cue list via **File** or the **JW** tab.

---

## 11. Saving, Cue Packs & Storage

- **Save Cue List (`Ctrl+S`):** Saves a lightweight `.signalvue` playlist file preserving all cues, transitions, countdowns, and loop settings. SignalWin also autosaves continuously.
- **Export Cue Pack:** Use **File → Export Cue Pack (with media)…** to bundle your cue list and all referenced media files into a single portable `.signalvuepack` archive for another Windows PC.
- **Storage (`Settings → Storage`):** Keep local copies of imported files so cues never break if original files move, and clear unused cached media anytime.

---

## 12. Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Enter` | Cut Preview to Program immediately |
| `Shift+Enter` | Fade (dissolve) Preview to Program |
| `Space` | Play / Pause Program |
| `Alt+Space` | Play / Pause Preview (Check) |
| `Ctrl+.` | Fade Program out to Idle Screen / Black |
| `Esc` | Close enlarged view, or jump immediately to Idle Screen |
| `Ctrl+Up` / `Ctrl+Down` | Line up Previous / Next cue on Preview |
| `Ctrl+Left` / `Ctrl+Right` | Go Live immediately with Previous / Next cue |
| `Ctrl+B` | Toggle Camera Box (Picture-in-Picture) |
| `Ctrl+K` | Open Command Palette (search any action) |
| `Ctrl+,` | Open Settings |
| `Ctrl+N` / `Ctrl+O` / `Ctrl+S` | New / Open / Save Cue List |
| `Ctrl+A` / `Del` | Select All Cues / Remove Selected Cues |
| `F1` | Open SignalWin Manual |

---

## 13. Troubleshooting

- **Animated Welcome tile or video looks paused:** Make sure the cue is live on **Program** (or press `CHECK` on Preview). Animated Welcome cues start animating as soon as you stage them.
- **No sound in Preview headphones:** Choose a separate headphone device under **Output → Sound Outputs → Preview** — Preview stays muted if it shares the Program hall speaker device.
- **Camera does not appear:** Check Windows **Settings → Privacy & security → Camera** to ensure desktop apps have camera permission, then click **Camera → Rescan cameras**.
- **Virtual camera not listed in Zoom/Teams:** Open **Settings → Camera & Microphone**, install **Unity Capture**, and restart Zoom/Teams so it detects the new virtual camera.
- **Need to reset or find saved files:** Open **Settings → Storage** to inspect or clear cached copies, or **Settings → Recording → Show in Explorer** to open your recordings folder.
