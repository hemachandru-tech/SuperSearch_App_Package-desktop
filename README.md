# SuperSearch Desktop Tagger

A local, offline-first desktop app for face recognition and AI-tagging of cricket photos and videos. Uses InsightFace for player recognition and Google Gemini for scene/action/mood tags. Embeds all metadata into the files via EXIF/XMP and builds a SQLite index for fast search.

---

## Windows Build

**Requirements (one-time):**
- Python 3.11+ — [python.org](https://www.python.org/downloads/) → tick **Add to PATH**
- Run the app once so the face model downloads to `%USERPROFILE%\.insightface\models\buffalo_l`

**Build (produces a ready-to-run folder):**
```bat
build_windows_stage_only.bat
```
Output: `Installers\_stage\` — run directly with:
```bat
wscript "Installers\_stage\launcher.vbs"
```

**Build a full installer (optional — needs Inno Setup 7):**

Download and install [Inno Setup 7](https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe), then run:
```bat
build_windows.bat
```
Output: `Installers\SuperSearch-<version>-Windows-Setup.exe` — double-click to install.

---

## macOS Build

**Requirements (one-time):**
- macOS with Python 3.11+
- Double-click **Install SuperSearch.command** to create the `.venv` the build uses

**Build:**
```bash
./build_mac.sh
```
Takes about 2–3 minutes. Output: `Installers/SuperSearch-<version>-macOS-<arch>.dmg` (~0.9 GB).

Share the `.dmg`. The user opens it and **drags "Super Search Desktop" into Applications**.
First open only: right-click the app → **Open** → **Open** (the app is not Apple-notarized).

> The build matches the Mac it runs on: Apple Silicon → `arm64`, Intel → `x86_64`. Build on each type if you need both.

---

## After changing the app
1. Edit the code.
2. Bump the version in `VERSION` if needed.
3. Re-run the build command — the output is replaced.

### For people who receive the app
- The app starts empty. Open **Tag photos** and paste your own **Gemini API key** (needed for event / mood / action / caption tags; player names work without it).
- The app stores its data in `~/Library/Application Support/SuperSearch/` (macOS) or `%LOCALAPPDATA%\SuperSearch` (Windows).
- A live Excel copy of the tag table is kept at `Documents/SuperSearch/SuperSearch_Master_Data.xlsx`.

---

## Running from Source (Developers)

**Requirements:** Python 3.11+, plus ExifTool and FFmpeg recommended.

```bash
# macOS
brew install exiftool ffmpeg

# Windows
# exiftool.org → rename to exiftool.exe → place in C:\Windows\
# ffmpeg.org → place ffmpeg.exe in PATH
```

**Setup:**
```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

# macOS
source .venv/bin/activate

pip install -r requirements_desktop.txt
```

**Run:**
```bash
python run_desktop.py
```

The FastAPI backend starts on port `8765`. A chromeless Edge/Chrome app window opens on Windows; PyWebView on macOS.

**Models required** in `models/`:
- `faces_custom.joblib` — face classifier (train from your player images)
- `jersey.pth` — jersey classifier (PyTorch ResNet50)

**First run:** Click the settings icon and enter your Gemini API key. Without it, only local face recognition runs (no AI scene tags).

## Troubleshooting

- **Server shuts down:** Closing the UI window stops the backend after 90 s. Re-run `python run_desktop.py`.
- **Video tagging fails on Windows:** Install `imageio-ffmpeg` via pip, or add FFmpeg to PATH.
- **Missing models error:** `faces_custom.joblib` must be in `models/`. Train it from your player image set.
