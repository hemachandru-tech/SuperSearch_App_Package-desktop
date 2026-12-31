"""
server.py
=========
The local web backend (FastAPI) for Super Search Desktop.

It runs ONLY on your own computer (http://127.0.0.1:8765) and powers:
    - Start Tagging   (POST /api/start)      -> runs the local tagging pipeline
    - Live progress   (GET  /api/progress)
    - Search          (GET  /api/search)     -> queries the local SQLite index
    - Filters/stats   (GET  /api/filters, /api/stats)
    - Thumbnails      (GET  /api/thumb)
    - Open full image (GET  /api/file)
    - Verify metadata (GET  /api/metadata)   -> shows what's embedded in the file
    - Edit tags       (POST /api/edit/{id})  -> updates DB + re-embeds metadata

Nothing here talks to the internet except the Gemini tagging calls.
"""

import ssl  # noqa: F401  - load OpenSSL first (see note in local_pipeline.py)
import os
import io
import sys
import subprocess
import threading
import shutil

from fastapi import FastAPI, Query, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, FileResponse
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from PIL import Image, ImageOps

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:
    pass

import local_db
import metadata_writer
from local_pipeline import LocalTaggingPipeline
from modules import frozen_config as FROZEN
from modules import paths

HERE = os.path.dirname(os.path.abspath(__file__))
# Load .env read-only from the app resources (bundled key in a packaged .app;
# project-root .env in dev). The app never writes .env, so no App Support copy is needed.
load_dotenv(paths.env_path())

app = FastAPI(title="Super Search Desktop")


@app.middleware("http")
async def _revalidate_ui_assets(request, call_next):
    """Force the web UI (HTML/JS/JSX/CSS) to revalidate on every load.

    Static assets were previously served with only ETag/Last-Modified and no
    Cache-Control. In a long-lived chromeless app window, Chrome applies
    *heuristic* caching and can serve a stale .jsx/.css without revalidating —
    which made edited UI (e.g. the Detail-panel dropdowns) keep rendering the
    old version. 'no-cache' still allows caching but requires revalidation, so
    unchanged files return a fast 304 and changed files are re-fetched.
    API responses are dynamic and left untouched.
    """
    response = await call_next(request)
    if not request.url.path.startswith("/api"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


import time
LAST_HEARTBEAT = time.time()
START_TIME = time.time()

def monitor_heartbeat():
    global LAST_HEARTBEAT
    while True:
        time.sleep(5)
        # If tagging is currently running, keep server alive by updating heartbeat
        try:
            if STATE.pipeline and STATE.pipeline.get_progress().get("running"):
                LAST_HEARTBEAT = time.time()
        except Exception:
            pass
            
        # Give the server at least 45 seconds of grace period on startup
        if time.time() - START_TIME > 45.0:
            inactive_duration = time.time() - LAST_HEARTBEAT
            if inactive_duration > 90.0:
                # (auto-shutdown is disabled below; log once a minute instead of every 5 s)
                if int(inactive_duration) % 60 < 5:
                    print(f"[SERVER] No heartbeat received for {int(inactive_duration)} seconds (server kept running).")
                # os._exit(0) # Disabled to prevent unexpected shutdown

threading.Thread(target=monitor_heartbeat, daemon=True).start()


# -------------------------------------------------------------------------
# shared application state
# -------------------------------------------------------------------------
class AppState:
    def __init__(self):
        self.db = local_db.LocalDB(paths.data_path("tags.db"))
        self.pipeline = None          # built lazily (loads ML models on first tag run)
        self.job_error = ""           # why the last tagging job failed (shown in the UI)
        self.loading_models = False
        self._state_file = paths.data_path("app_state.json")
        self.last_folder = self._load_last_folder()   # remembered across restarts

    def _load_last_folder(self):
        try:
            import json
            with open(self._state_file, encoding="utf-8") as f:
                return (json.load(f) or {}).get("last_folder", "") or ""
        except Exception:
            return ""

    def set_last_folder(self, folder):
        """Remember the most recently tagged folder so it becomes the default next time."""
        self.last_folder = folder or ""
        try:
            import json
            # Merge into the existing settings. (This used to overwrite the whole file, which
            # silently deleted the saved Gemini API key every time tagging was started.)
            state = {}
            if os.path.exists(self._state_file):
                try:
                    with open(self._state_file, encoding="utf-8") as f:
                        state = json.load(f) or {}
                except Exception:
                    state = {}
            state["last_folder"] = self.last_folder
            with open(self._state_file, "w", encoding="utf-8") as f:
                json.dump(state, f)
        except Exception:
            pass

    def api_keys(self):
        try:
            import json
            with open(self._state_file, encoding="utf-8") as f:
                state_keys = (json.load(f) or {}).get("api_keys")
                if state_keys:
                    return [k.strip() for k in state_keys.split(",") if k.strip()]
        except Exception:
            pass
        raw = os.getenv("GEMINI_API_KEYS", "")
        return [k.strip() for k in raw.split(",") if k.strip()]

    def set_api_keys(self, keys_str):
        try:
            import json
            state = {}
            if os.path.exists(self._state_file):
                with open(self._state_file, encoding="utf-8") as f:
                    state = json.load(f) or {}
            state["api_keys"] = keys_str
            with open(self._state_file, "w", encoding="utf-8") as f:
                json.dump(state, f)
        except Exception as e:
            print("[SERVER] Failed to save api_keys:", e)

    def ensure_pipeline(self, ignore_api_key=False):
        """Build the pipeline (loads models) once, on first use."""
        if self.pipeline is not None:
            return self.pipeline
        keys = self.api_keys()
        if not keys and not ignore_api_key:
            raise RuntimeError("No Gemini API key found. Add your key first.")
        self.loading_models = True
        try:
            from modules import frozen_config as FROZEN
            self.pipeline = LocalTaggingPipeline(
                api_keys=keys,
                db=self.db,
                tournament_name=os.getenv("TOURNAMENT_NAME", ""),  # deployment label (kept in env)
                max_workers=FROZEN.MAX_WORKERS,                    # FROZEN
                jersey_model_path=os.getenv("JERSEY_MODEL_PATH", os.path.join(HERE, "models", "jersey.pth")),
                write_metadata_enabled=FROZEN.WRITE_METADATA,      # FROZEN (kept ON)
            )
        finally:
            self.loading_models = False
        return self.pipeline


STATE = AppState()

# First launch of a fresh install: register the shipped V6 model as the ACTIVE model.
try:
    _v6 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "Player Recognition Model V6.joblib")
    if os.path.exists(_v6) and not STATE.db.get_models():
        import joblib as _jl
        _d = _jl.load(_v6)
        _mid = STATE.db.add_model("Player Recognition Model V6", len(_d["label_encoder"].classes_),
                                  len(_d.get("labels", [])), _v6, "{}", "PREVIOUS")
        STATE.db.activate_model(_mid)
        print("[SERVER] Registered shipped model V6 as active.")
except Exception as _e:
    print(f"[SERVER] default model registration skipped: {_e}")

# Initial export so the live master Excel file exists from the first launch.
try:
    from modules import excel_sync as _excel_sync
    _excel_sync.request_sync(STATE.db.db_path)
except Exception as _e:
    print(f"[EXCEL SYNC] startup sync skipped: {_e}")

# Activity log: queue locally, auto-sync to the central API when the network is back.
import activity_log as _activity_log
_activity_log.start_background_sync()

# Work out in the background whether to use a GPU or the CPU (shown on the Tag Photos screen).
from modules import hardware as _hardware
_hardware.start_background_detect()


# -------------------------------------------------------------------------
# pages + static files
# -------------------------------------------------------------------------
WEBUI = os.path.join(HERE, "webui")
app.mount("/static", StaticFiles(directory=WEBUI), name="static")


@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(WEBUI, "index.html"), encoding="utf-8") as f:
        return f.read()


# -------------------------------------------------------------------------
# status
# -------------------------------------------------------------------------
@app.get("/api/status")
def status():
    model = FROZEN.GEMINI_MODEL   # the model chosen in .env (GEMINI_MODEL)
    try:
        import json
        with open(STATE._state_file, encoding="utf-8") as f:
            state = json.load(f) or {}
            if "gemini_model" in state:
                model = state["gemini_model"]
    except Exception:
        pass
    return {
        "api_keys": len(STATE.api_keys()),
        # Only the first 4 characters are ever sent to the UI; the rest is masked.
        "api_key_hint": (STATE.api_keys()[0][:4] + "••••••••••••") if STATE.api_keys() else "",
        "gemini_model": model,
        "hardware": _hardware.cached_label() or "Detecting hardware…",
        "metadata_backend": metadata_writer.backend_name(),
        "windows_visible_note": "Tags show in Windows Properties for JPEG/TIFF. "
                                "PNG/HEIC/RAW are searchable but Windows won't display their tags.",
        "loading_models": STATE.loading_models,
        "tournament": os.getenv("TOURNAMENT_NAME", ""),
        "stats": STATE.db.stats(),
        "last_folder": STATE.last_folder,
    }


@app.post("/api/settings")
def save_settings(payload: dict = Body(...)):
    keys = payload.get("api_keys", "")
    if keys:
        STATE.set_api_keys(keys)
    model = payload.get("gemini_model")
    if model:
        # Save model to state
        try:
            import json
            state = {}
            if os.path.exists(STATE._state_file):
                with open(STATE._state_file, encoding="utf-8") as f:
                    state = json.load(f) or {}
            state["gemini_model"] = model
            with open(STATE._state_file, "w", encoding="utf-8") as f:
                json.dump(state, f)
        except Exception:
            pass
    
    # Force the pipeline to rebuild next time it's used so it picks up the new key/model
    STATE.pipeline = None
    
    return {"ok": True}

# -------------------------------------------------------------------------
# start tagging (runs in the background)
# -------------------------------------------------------------------------

# -------------------------------------------------------------------------
# Model Testing (restricted to the users "Chandru" and "Siddharth")
# Runs the EXISTING player-name identification on ONE chosen model. See modules/model_test.py.
# -------------------------------------------------------------------------
_MT_JOBS = {}


def _session_user():
    import json
    try:
        with open(_session_file(), encoding="utf-8") as f:
            return (json.load(f) or {}).get("user", "") or ""
    except Exception:
        return ""


def _mt_allowed():
    user = _session_user().lower()
    return "siddharth" in user or "chandru" in user


def _mt_guard():
    if not _mt_allowed():
        return JSONResponse({"error": "Model Testing is only available to Chandru and Siddharth."}, status_code=403)
    return None


@app.get("/api/model-test/access")
def mt_access():
    return {"allowed": _mt_allowed(), "user": _session_user()}


@app.get("/api/model-test/models")
def mt_models():
    g = _mt_guard()
    if g: return g
    from modules import model_test
    return {"models": model_test.list_models(STATE.db)}


@app.post("/api/model-test/upload-model")
async def mt_upload_model(request: Request, name: str = Query(...)):
    """Add a NEW model file (.joblib) to the test list. It is only for testing: it is never
    activated in the app or used for tagging."""
    g = _mt_guard()
    if g: return g
    from modules import model_test
    try:
        fname = model_test.safe_model_name(name)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    dest = os.path.join(model_test.uploaded_dir(), fname)
    tmp = dest + ".part"
    with open(tmp, "wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
    try:
        players = model_test.validate_model_file(tmp)
    except Exception as e:
        os.remove(tmp)
        return JSONResponse({"error": f"Could not use this model: {e}"}, status_code=400)
    os.replace(tmp, dest)
    return {"ok": True, "id": "up:" + fname, "name": fname[:-7], "players": players}


@app.delete("/api/model-test/model")
def mt_delete_model(id: str = Query(...)):
    g = _mt_guard()
    if g: return g
    from modules import model_test
    if not id.startswith("up:"):
        return JSONResponse({"error": "Only uploaded test models can be removed."}, status_code=400)
    p = os.path.join(model_test.uploaded_dir(), os.path.basename(id[3:]))
    if os.path.isfile(p):
        os.remove(p)
    return {"ok": True}


@app.post("/api/model-test/upload")
async def mt_upload(request: Request, sid: str = Query(...), name: str = Query(...)):
    """Receive ONE file (raw body). `name` may be a relative path so whole folders keep their layout."""
    g = _mt_guard()
    if g: return g
    from modules import model_test
    model_test.cleanup_old()
    rel = os.path.normpath(name.replace("\\", "/")).lstrip("/")
    if rel.startswith("..") or os.path.splitext(rel)[1].lower() not in (model_test.IMAGE_EXT | model_test.VIDEO_EXT):
        return JSONResponse({"error": f"Unsupported file: {name}"}, status_code=400)
    dest = os.path.join(model_test.session_dir(sid), "files", rel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
    return {"ok": True, "file": rel, "size": os.path.getsize(dest)}


@app.post("/api/model-test/run")
def mt_run(payload: dict = Body(...)):
    g = _mt_guard()
    if g: return g
    from modules import model_test
    sid, model_id = payload.get("sid", ""), payload.get("model_id", "")
    model = model_test.resolve(STATE.db, model_id)
    if not model:
        return JSONResponse({"error": "Model not found."}, status_code=404)
    files = model_test.list_uploads(sid)
    if not files:
        return JSONResponse({"error": "Upload at least one image or video first."}, status_code=400)
    if (STATE.pipeline and STATE.pipeline.get_progress().get("running")) or model_test.busy():
        return JSONResponse({"error": "Tagging or another model test is running. Try again when it finishes."}, status_code=409)
    base = os.path.join(model_test.session_dir(sid), "files")
    job = {"state": "running", "model": {k: model[k] for k in ("id", "name", "status", "players")},
           "total": len(files), "done": 0, "current": "", "results": [], "error": "", "started": time.time()}
    _MT_JOBS[sid] = job

    def work():
        try:
            with model_test.use_model(model["path"]) as le:
                job["model"]["players"] = len(le.classes_)
                for i, path in enumerate(files):
                    rel = os.path.relpath(path, base)
                    job["current"] = rel
                    ext = os.path.splitext(path)[1].lower()
                    t0 = time.time()
                    try:
                        if ext in model_test.VIDEO_EXT:
                            r = model_test.run_video(path, os.path.join(model_test.session_dir(sid), "frames", str(i)))
                        else:
                            r = model_test.run_image(path)
                        r["index"] = i
                    except Exception as e:
                        r = {"kind": "error", "index": i, "error": str(e)[:200], "names": []}
                    r.update({"file": rel, "seconds": round(time.time() - t0, 2)})
                    job["results"].append(r)
                    job["done"] = i + 1
            job["state"] = "done"
        except Exception as e:
            job["state"] = "error"; job["error"] = str(e) or e.__class__.__name__
    threading.Thread(target=work, daemon=True).start()
    return {"ok": True, "total": len(files)}


@app.get("/api/model-test/status")
def mt_status(sid: str = Query(...)):
    g = _mt_guard()
    if g: return g
    return _MT_JOBS.get(sid) or {"state": "idle", "results": [], "total": 0, "done": 0}


@app.get("/api/model-test/media")
def mt_media(sid: str = Query(...), file: str = Query(...)):
    g = _mt_guard()
    if g: return g
    from modules import model_test
    base = os.path.realpath(os.path.join(model_test.session_dir(sid), "files"))
    p = os.path.realpath(os.path.join(base, file))
    if not p.startswith(base + os.sep) or not os.path.isfile(p):
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(p)


@app.get("/api/model-test/frame")
def mt_frame(sid: str = Query(...), idx: int = Query(...), file: str = Query(...), w: int = Query(360)):
    g = _mt_guard()
    if g: return g
    from modules import model_test
    base = os.path.realpath(os.path.join(model_test.session_dir(sid), "frames", str(int(idx))))
    p = os.path.realpath(os.path.join(base, os.path.basename(file)))
    if not p.startswith(base + os.sep) or not os.path.isfile(p):
        return JSONResponse({"error": "not found"}, status_code=404)
    im = Image.open(p).convert("RGB")
    im.thumbnail((max(80, min(w, 1600)), 10000))
    buf = io.BytesIO(); im.save(buf, "JPEG", quality=82)
    return Response(buf.getvalue(), media_type="image/jpeg")


@app.delete("/api/model-test/session")
def mt_clear(sid: str = Query(...)):
    g = _mt_guard()
    if g: return g
    from modules import model_test
    _MT_JOBS.pop(sid, None)
    shutil.rmtree(model_test.session_dir(sid), ignore_errors=True)
    return {"ok": True}


# ---- folder / file history + "what is already tagged?" ------------------------------
def _state_read():
    import json
    try:
        with open(STATE._state_file, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _state_write(**kv):
    import json
    st = _state_read()
    st.update(kv)
    try:
        with open(STATE._state_file, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except Exception as e:
        print("[SERVER] could not save app state:", e)


def _history_id(folder, files):
    if not files:
        return folder
    import hashlib
    return "files:" + hashlib.md5("\n".join(sorted(files)).encode()).hexdigest()[:12]


def _remember(folder, files, recursive, mode, total):
    """Add/refresh this run in the history (most recent first, max 30)."""
    hid = _history_id(folder, files)
    hist = [h for h in _state_read().get("folder_history", []) if h.get("id") != hid]
    prev = next((h for h in _state_read().get("folder_history", []) if h.get("id") == hid), {})
    hist.insert(0, {"id": hid, "kind": "files" if files else "folder", "path": folder,
                    "files": files or [], "recursive": recursive, "mode": mode, "total": total,
                    "runs": int(prev.get("runs", 0)) + 1,
                    "last_run": time.strftime("%Y-%m-%d %H:%M:%S")})
    _state_write(folder_history=hist[:30])


def _supported_files(folder, recursive):
    from local_pipeline import ALL_SUPPORTED
    out = []
    if recursive:
        for root, _, names in os.walk(folder):
            out += [os.path.join(root, n) for n in names
                    if os.path.splitext(n)[1].lower() in ALL_SUPPORTED and not n.startswith(".")]
    else:
        out = [os.path.join(folder, n) for n in os.listdir(folder)
               if os.path.isfile(os.path.join(folder, n)) and os.path.splitext(n)[1].lower() in ALL_SUPPORTED
               and not n.startswith(".")]
    return sorted(os.path.abspath(p) for p in out)


def _classify(files):
    """Split files into new / updated / incomplete / tagged using the library database."""
    import calendar
    rows = STATE.db.get_existing_many(files)
    res = {"new": [], "updated": [], "incomplete": [], "tagged": []}
    for p in files:
        r = rows.get(p)
        if not r:
            res["new"].append(p); continue
        if r.get("status") != "completed":
            res["incomplete"].append(p); continue
        try:   # file changed on disk after it was last tagged?
            t = calendar.timegm(time.strptime((r.get("updated_at") or "")[:19], "%Y-%m-%d %H:%M:%S"))
            if os.path.getmtime(p) > t + 5:
                res["updated"].append(p); continue
        except Exception:
            pass
        res["tagged"].append(p)
    return res


def _resolve_sources(payload):
    """-> (folder, explicit_files_or_None, recursive, error)"""
    recursive = bool(payload.get("recursive", True))
    picked = [os.path.abspath(f) for f in (payload.get("files") or []) if f]
    if picked:
        bad = [f for f in picked if not os.path.isfile(f)]
        if bad:
            return None, None, recursive, f"File not found: {bad[0]}"
        return os.path.commonpath([os.path.dirname(f) for f in picked]), picked, recursive, ""
    folder = (payload.get("folder") or "").strip()
    if not folder or not os.path.isdir(folder):
        return None, None, recursive, f"Folder not found: {folder}"
    return folder, None, recursive, ""


@app.post("/api/scan")
def scan_source(payload: dict = Body(...)):
    """Dry run: how much of this folder / these files is already tagged, new, or changed?"""
    folder, picked, recursive, err = _resolve_sources(payload)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    files = [f for f in picked if os.path.splitext(f)[1].lower() in __import__("local_pipeline").ALL_SUPPORTED] \
        if picked else _supported_files(folder, recursive)
    c = _classify(files)
    hid = _history_id(folder, picked)
    seen = next((h for h in _state_read().get("folder_history", []) if h.get("id") == hid), None)
    return {"ok": True, "folder": folder, "total": len(files),
            "new": len(c["new"]), "updated": len(c["updated"]),
            "incomplete": len(c["incomplete"]), "tagged": len(c["tagged"]),
            "previously_run": bool(seen) or len(c["tagged"]) + len(c["updated"]) + len(c["incomplete"]) > 0,
            "last_run": (seen or {}).get("last_run", ""),
            "sample_new": [os.path.basename(p) for p in (c["new"] + c["updated"])[:5]]}


@app.get("/api/folder-history")
def folder_history():
    out = []
    for h in _state_read().get("folder_history", []):
        h = dict(h)
        h["exists"] = os.path.isdir(h["path"]) if h.get("kind") == "folder" else all(os.path.isfile(f) for f in h.get("files", []))
        out.append(h)
    return {"history": out}


@app.delete("/api/folder-history")
def folder_history_delete(id: str = Query("")):
    hist = [h for h in _state_read().get("folder_history", []) if h.get("id") != id]
    _state_write(folder_history=hist)
    return {"ok": True}


# -------------------------------------------------------------------------
# start tagging (runs in the background)
# -------------------------------------------------------------------------
@app.post("/api/start")
def start(payload: dict = Body(...)):
    # mode: "all"  = tag everything again,  "new" = only new / changed / unfinished files,
    #       omitted = old behaviour (the `force` flag).
    mode = (payload.get("mode") or "").strip()
    force = bool(payload.get("force", False)) or mode == "all"
    disable_ai_tags = bool(payload.get("disable_ai_tags", False))
    folder, picked, recursive, err = _resolve_sources(payload)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)

    if STATE.pipeline and STATE.pipeline.get_progress().get("running"):
        return JSONResponse({"ok": False, "error": "Tagging already running."}, status_code=409)
    from modules import model_test as _mt
    if _mt.busy():
        return JSONResponse({"ok": False, "error": "A model test is running. Try again in a moment."}, status_code=409)

    if not STATE.api_keys() and not disable_ai_tags:
        return JSONResponse(
            {"ok": False, "error": "No Gemini API Key provided. Please add it first."},
            status_code=400,
        )

    run_files = picked
    all_files = picked or _supported_files(folder, recursive)
    if mode == "new":
        c = _classify(all_files)
        run_files = c["new"] + c["updated"] + c["incomplete"]
        force = True            # these were chosen on purpose, so don't skip them again
        if not run_files:
            return {"ok": True, "folder": folder, "nothing_to_do": True, "total": len(all_files)}
    elif mode == "all":
        run_files = all_files if picked else None

    STATE.set_last_folder(folder)
    _remember(folder, picked, recursive, mode or ("all" if force else "auto"), len(all_files))

    tournament = (payload.get("tournament") or "").strip()
    team = (payload.get("team") or "").strip()

    STATE.job_error = ""

    def job():
        try:
            pipe = STATE.ensure_pipeline(ignore_api_key=disable_ai_tags)
            pipe.tag_folder(folder, recursive=recursive, force=force, disable_ai_tags=disable_ai_tags,
                            tournament_context=tournament, team_context=team, files=run_files)
        except Exception as e:
            print(f"[SERVER] Tagging job failed: {e}")
            STATE.job_error = str(e) or e.__class__.__name__   # surfaced by /api/progress

    threading.Thread(target=job, daemon=True).start()
    return {"ok": True, "folder": folder, "queued": len(run_files) if run_files is not None else len(all_files)}


# ---------------------------------------------------------------------------
# In-app folder browser (replaces the OS dialog that opened in a separate window / Space)
# ---------------------------------------------------------------------------
_MEDIA_IMG = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff", ".heic", ".arw", ".dng", ".cr2", ".cr3", ".nef", ".raf", ".orf", ".rw2"}
_MEDIA_VID = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".mts"}


@app.get("/api/fs/list")
def api_fs_list(path: str = Query(""), files: int = Query(0)):
    home = os.path.expanduser("~")
    shortcuts = [{"name": n, "path": p} for n, p in (
        ("Home", home),
        ("Desktop", os.path.join(home, "Desktop")),
        ("Documents", os.path.join(home, "Documents")),
        ("Downloads", os.path.join(home, "Downloads")),
        ("Pictures", os.path.join(home, "Pictures")),
        ("Movies", os.path.join(home, "Movies")),
    ) if os.path.isdir(p)]
    if sys.platform == "win32":
        import string
        shortcuts += [{"name": f"Drive {d}:", "path": f"{d}:\\"} for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    elif os.path.isdir("/Volumes"):
        shortcuts += [{"name": v, "path": os.path.join("/Volumes", v)} for v in sorted(os.listdir("/Volumes"))
                      if os.path.isdir(os.path.join("/Volumes", v))]
    path = (path or "").strip() or home
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isdir(path):
        return JSONResponse({"error": f"Folder not found: {path}", "shortcuts": shortcuts}, status_code=400)
    dirs, photos, videos, media = [], 0, 0, []
    try:
        with os.scandir(path) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                try:
                    if e.is_dir(follow_symlinks=False) or (e.is_symlink() and os.path.isdir(e.path)):
                        dirs.append({"name": e.name, "path": e.path})
                    else:
                        ext = os.path.splitext(e.name)[1].lower()
                        if ext in _MEDIA_IMG:
                            photos += 1
                            media.append({"name": e.name, "path": e.path, "kind": "photo"})
                        elif ext in _MEDIA_VID:
                            videos += 1
                            media.append({"name": e.name, "path": e.path, "kind": "video"})
                except OSError:
                    pass
    except PermissionError:
        return JSONResponse({"error": "macOS/Windows is blocking access to this folder.", "shortcuts": shortcuts}, status_code=403)
    dirs.sort(key=lambda d: d["name"].lower())
    parent = os.path.dirname(path)
    return {"path": path, "parent": parent if parent != path else None, "dirs": dirs,
            "photos": photos, "videos": videos, "shortcuts": shortcuts,
            "files": sorted(media, key=lambda m: m["name"].lower())[:2000] if files else []}


@app.post("/api/pick-folder")
def pick_folder():
    """
    Open a native 'choose folder' dialog. We run it in a SEPARATE process so it
    can never freeze the desktop window or the web server (that was the old bug).
    """
    code = (
        "import tkinter as tk;"
        "from tkinter import filedialog;"
        "r=tk.Tk();r.withdraw();r.attributes('-topmost',True);"
        "p=filedialog.askdirectory(title='Choose a folder of images');"
        "print(p or '')"
    )
    try:
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=300,
        )
        folder = (out.stdout or "").strip().splitlines()[-1] if out.stdout.strip() else ""
        return {"folder": folder}
    except Exception as e:
        return {"folder": "", "error": str(e)}


@app.post("/api/stop")
def stop_tagging():
    if STATE.pipeline:
        STATE.pipeline.stop()
        return {"ok": True, "message": "Tagging stop requested."}
    return {"ok": True, "message": "Pipeline not running."}


@app.get("/api/heartbeat")
def heartbeat():
    global LAST_HEARTBEAT
    LAST_HEARTBEAT = time.time()
    return {"ok": True}


@app.post("/api/activity")
def activity(body: dict = Body(...)):
    """Record one user action. Saved locally first; sent to the central API by the worker."""
    try:
        row_id = _activity_log.enqueue(body.get("username"), body.get("actionType"), body.get("details"))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return {"ok": True, "id": row_id}


@app.get("/api/activity/status")
def activity_status():
    return {"pending": _activity_log.pending_count()}


@app.get("/api/dashboard")
def dashboard_data():
    """KPIs, per-player numbers and breakdowns for the Dashboard screen (read-only)."""
    import dashboard
    return dashboard.build(STATE.db.db_path)


# Signed-in user. Kept in the app's data folder (not the browser) so closing and reopening
# the app does not ask for the login again. Only Logout clears it.
def _session_file():
    return paths.data_path("session.json")


@app.get("/api/session")
def get_session():
    import json
    try:
        with open(_session_file(), encoding="utf-8") as f:
            return {"user": (json.load(f) or {}).get("user", "")}
    except Exception:
        return {"user": ""}


@app.post("/api/session")
def set_session(body: dict = Body(...)):
    import json
    user = (body.get("user") or "").strip()
    if not user:
        return JSONResponse({"ok": False, "error": "user is required"}, status_code=400)
    with open(_session_file(), "w", encoding="utf-8") as f:
        json.dump({"user": user}, f)
    return {"ok": True}


@app.delete("/api/session")
def clear_session():
    try:
        os.remove(_session_file())
    except FileNotFoundError:
        pass
    return {"ok": True}


@app.get("/api/progress")
def progress():
    out = _progress_core()
    out["error"] = STATE.job_error      # non-empty => the last tagging job failed
    # The rupee price in the activity log ("... tokens = Rs 0.0772") is for "chandru" only.
    if "chandru" not in _session_user().lower() and out.get("log"):
        import re
        out["log"] = [re.sub(r"\s*=\s*Rs\s*[0-9.,]+|\s*\(price unknown for this model\)", "", l) if isinstance(l, str) else l
                      for l in out["log"]]
    return out


def _progress_core():
    if STATE.loading_models:
        return {"running": True, "loading_models": True, "log": ["Loading AI models (first run can take a minute)..."],
                "total": 0, "done": 0, "ok": 0, "errors": 0, "skipped": 0, "current": "", "finished": False}
    if STATE.pipeline is None:
        return {"running": False, "loading_models": False, "log": [], "total": 0, "done": 0,
                "ok": 0, "errors": 0, "skipped": 0, "current": "", "finished": False}
    p = STATE.pipeline.get_progress()
    p["loading_models"] = False
    return p


# -------------------------------------------------------------------------
# search + filters + stats
# -------------------------------------------------------------------------
@app.get("/api/search")
def search(
    q: str = Query("", description="free text"),
    player: str = "", event: str = "", action: str = "",
    jersey_color: str = "", crowd_present: str = "",
    limit: int = 200, offset: int = 0,
):
    filters = {
        "player_names": player, "event_type": event, "action": action,
        "jersey_color": jersey_color, "crowd_present": crowd_present,
    }
    rows = STATE.db.search(query=q, filters=filters, limit=limit, offset=offset)
    return {"count": len(rows), "results": rows}


@app.get("/api/filters")
def filters():
    """LIBRARY filter options.

    Top-level lists are DISTINCT values that actually exist in currently-tagged content
    (so the Library dropdowns only show what's really there, and refresh as content
    changes). The `master` block carries the COMPLETE controlled vocabulary for the
    Edit-Tags scene dropdowns. NOTE: this endpoint loads NO ML models — it must stay
    fast so the UI is usable immediately at startup. The master PLAYER roster is served
    separately and lazily by /api/roster.
    """
    from modules import taxonomy as TAX
    return {
        # Library filters — only values present in tagged content (auto-refreshing).
        "players": STATE.db.distinct_values("player_names"),
        "events": STATE.db.distinct_values("event_type"),
        "actions": STATE.db.distinct_values("action"),
        "jersey_types": STATE.db.distinct_values("apparel"),   # images.apparel (jersey TYPE)
        "locations": STATE.db.distinct_values("location"),
        # Edit-Tags master taxonomy — complete lists (no model needed).
        "master": {
            "events": TAX.EVENT_TYPES,
            "actions": TAX.ACTIONS,
            "locations": TAX.LOCATIONS,
            "jersey_types": TAX.APPAREL_TYPES,
        },
    }


@app.get("/api/roster")
def roster():
    """Master player roster for the Edit-Tags player picker (the trained model's known
    players). Lazy-loads ONLY the light sklearn classifier (NOT InsightFace/Torch/ONNX),
    so it never blocks startup and never spins up the heavy face pipeline."""
    players = []
    try:
        from modules.config import get_label_encoder
        le = get_label_encoder()
        if le is not None and hasattr(le, "classes_"):
            players = list(le.classes_)
    except Exception as e:
        print(f"[SERVER] roster load failed: {e}")
    if not players:
        players = STATE.db.distinct_values("player_names")  # fallback to what's tagged
    return {"players": players}


@app.get("/api/stats")
def stats():
    return STATE.db.stats()


# -------------------------------------------------------------------------
# images: thumbnails + full file + embedded-metadata read-back
# -------------------------------------------------------------------------
_THUMB_CACHE = {}


def _get_raw_preview(path):
    if not metadata_writer.EXIFTOOL_PATH:
        return None
    for tag in ["-PreviewImage", "-JpgFromRaw", "-ThumbnailImage"]:
        try:
            proc = subprocess.run(
                [metadata_writer.EXIFTOOL_PATH, "-b", tag, path],
                capture_output=True, timeout=5
            )
            if proc.returncode == 0 and proc.stdout and proc.stdout.startswith(b'\xff\xd8'):
                return proc.stdout
        except Exception as e:
            print(f"[SERVER] Failed to extract {tag} from {path}: {e}")
    return None


# ---------------------------------------------------------------------------
# Live Excel master file (see modules/excel_sync.py)
# ---------------------------------------------------------------------------
@app.get("/api/excel/info")
def api_excel_info():
    from modules import excel_sync
    return JSONResponse(excel_sync.status())


@app.post("/api/excel/sync")
def api_excel_sync():
    from modules import excel_sync
    excel_sync.sync_now(STATE.db.db_path)
    return JSONResponse(excel_sync.status())


def _excel_ready():
    from modules import excel_sync
    if not os.path.exists(paths.excel_sync_path()):
        excel_sync.sync_now(STATE.db.db_path)
    return paths.excel_sync_path()


@app.post("/api/excel/open")
def api_excel_open():
    path = _excel_ready()
    if not os.path.exists(path):
        return JSONResponse({"error": "Excel file could not be created yet."}, status_code=400)
    try:
        if sys.platform == "win32":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as e:
        return JSONResponse({"error": f"Could not open the file: {e}"}, status_code=500)
    return JSONResponse({"status": "ok", "path": path})


@app.post("/api/excel/reveal")
def api_excel_reveal():
    path = _excel_ready()
    if not os.path.exists(path):
        return JSONResponse({"error": "Excel file could not be created yet."}, status_code=400)
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path)])
    except Exception as e:
        return JSONResponse({"error": f"Could not open the folder: {e}"}, status_code=500)
    return JSONResponse({"status": "ok", "path": path})


@app.get("/api/thumb")
def thumb(id: int = Query(...), size: int = 320):
    row = STATE.db.get_image(id)
    if not row:
        return Response(status_code=404)
    path = row["file_path"]
    key = (path, size)
    if key in _THUMB_CACHE:
        return Response(content=_THUMB_CACHE[key], media_type="image/jpeg")
    
    ext = os.path.splitext(path)[1].lower()
    im = None
    
    # 1. If it's a video format, extract the first frame
    if ext in {".mp4", ".mov", ".avi", ".mkv", ".webm"}:
        try:
            import cv2
            cap = cv2.VideoCapture(path)
            success, frame = cap.read()
            if success:
                # Phone/camera clips store rotation as metadata; OpenCV doesn't apply it.
                rot = int(cap.get(cv2.CAP_PROP_ORIENTATION_META) or 0) % 360
                rot_code = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                            270: cv2.ROTATE_90_COUNTERCLOCKWISE}.get(rot)
                if rot_code is not None:
                    frame = cv2.rotate(frame, rot_code)
                frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                im = Image.fromarray(frame_rgb)
            cap.release()
        except Exception as e:
            print(f"[SERVER] Failed to extract video frame for {path}: {e}")
            
    # 2. If it's a RAW image format, extract the preview using ExifTool
    elif ext in {".arw", ".dng", ".cr2", ".cr3", ".nef", ".raf", ".orf", ".rw2"}:
        raw_bytes = _get_raw_preview(path)
        if raw_bytes:
            try:
                im = Image.open(io.BytesIO(raw_bytes))
                # Rotate based on original RAW orientation
                orientation = metadata_writer.get_original_orientation(path)
                im = metadata_writer.rotate_image_by_orientation(im, orientation)
            except Exception as e:
                print(f"[SERVER] Failed to load RAW preview bytes: {e}")
                
    # 3. Fallback: try opening with PIL directly (handles JPEG/PNG/WebP/HEIC)
    if im is None:
        try:
            im = Image.open(path)
        except Exception as e:
            print(f"[SERVER] Failed to open image directly: {e}")
            
    if im is not None:
        try:
            # Auto-rotate based on EXIF orientation
            im = ImageOps.exif_transpose(im)
            
            im = im.convert("RGB")
            im.thumbnail((size, size))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=82)
            data = buf.getvalue()
            if len(_THUMB_CACHE) < 2000:
                _THUMB_CACHE[key] = data
            return Response(content=data, media_type="image/jpeg")
        except Exception as e:
            print(f"[SERVER] Error processing thumbnail for {path}: {e}")
            
    # Fallback to transparent placeholder
    return Response(
        content=bytes.fromhex(
            "ffd8ffe000104a46494600010100000100010000ffdb0043000302020202020302"
            "0202030303030406040404040408060605060a080a0a0a0a0a0a0a0a0a0a0a0a0a"
        ),
        media_type="image/jpeg",
    )


@app.get("/api/file")
def file(id: int = Query(...)):
    row = STATE.db.get_image(id)
    if not row or not os.path.exists(row["file_path"]):
        return Response(status_code=404)
        
    path = row["file_path"]
    ext = os.path.splitext(path)[1].lower()
    if ext in {".arw", ".dng", ".cr2", ".cr3", ".nef", ".raf", ".orf", ".rw2"}:
        raw_bytes = _get_raw_preview(path)
        if raw_bytes:
            try:
                im = Image.open(io.BytesIO(raw_bytes))
                orientation = metadata_writer.get_original_orientation(path)
                im = metadata_writer.rotate_image_by_orientation(im, orientation)
                
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=90)
                return Response(content=buf.getvalue(), media_type="image/jpeg")
            except Exception as e:
                print(f"[SERVER] Failed to generate preview for raw file {path}: {e}")

    return FileResponse(path)


@app.get("/api/metadata")
def metadata(id: int = Query(...)):
    """Read back what is actually embedded in the image file (for verification)."""
    row = STATE.db.get_image(id)
    if not row:
        return Response(status_code=404)
    return {"file": row["file_path"], "embedded": metadata_writer.read_metadata(row["file_path"])}


# -------------------------------------------------------------------------
# edit tags (Quality Control): update DB + re-embed into the file
# -------------------------------------------------------------------------
EDITABLE = ["player_names", "event_type", "action", "location",
            "jersey_color", "apparel", "crowd_present", "caption", "tournament"]


@app.post("/api/edit/{image_id}")
def edit(image_id: int, payload: dict = Body(...)):
    fields = {k: v for k, v in payload.items() if k in EDITABLE}
    if not fields:
        return JSONResponse({"ok": False, "error": "No editable fields provided."}, status_code=400)

    # Sync faces_json with final player_names edit
    if "player_names" in fields:
        new_names = [p.strip() for p in fields["player_names"].split(",") if p.strip() and p.strip().lower() != "unknown"]
        cur = STATE.db.get_image(image_id)
        if cur:
            faces_list = []
            if cur.get("faces_json"):
                try:
                    import json
                    faces_list = json.loads(cur["faces_json"])
                except Exception:
                    pass
            
            # Update face status matching new player names
            for face in faces_list:
                if face["name"] in new_names:
                    face["status"] = "confirmed"
                elif face["status"] == "confirmed":
                    face["name"] = "Unknown"
                    face["status"] = "review"
            
            # Add missing names
            face_names = {f["name"] for f in faces_list if f["name"] != "Unknown"}
            for p in new_names:
                if p not in face_names:
                    faces_list.append({
                        "name": p,
                        "conf": 1.0,
                        "status": "confirmed",
                        "bbox": [0, 0, 0, 0]
                    })
            import json
            fields["faces_json"] = json.dumps(faces_list)

    updated = STATE.db.update_tags(image_id, fields)
    if not updated:
        return JSONResponse({"ok": False, "error": "Image not found."}, status_code=404)

    # Re-embed the new tags into the image file.
    note = ""
    if FROZEN.WRITE_METADATA:
        res = metadata_writer.write_metadata(updated["file_path"], updated)
        STATE.db.update_tags(image_id, {"metadata_written": 1 if res["ok"] else 0})
        note = res["note"]

    # Read-only inference (Phase 1 freeze): editing a name updates THIS image's tags
    # only. It never teaches/updates the recognition model.
    return {"ok": True, "image": updated, "metadata_note": note, "learn_note": ""}


# -------------------------------------------------------------------------
# New Endpoints added for live UI integration
# -------------------------------------------------------------------------
@app.get("/api/verify")
def verify(id: int = Query(...)):
    row = STATE.db.get_image(id)
    if not row or not os.path.exists(row["file_path"]):
        return JSONResponse({"ok": False, "error": "Image not found or file missing."}, status_code=404)
    embedded = metadata_writer.read_metadata(row["file_path"])
    return {"ok": True, "embedded": embedded}


@app.post("/api/face/resolve")
def resolve_face(payload: dict = Body(...)):
    image_id = payload.get("image_id")
    face_index = payload.get("face_index")
    action = payload.get("action")
    name = (payload.get("name") or "").strip()

    row = STATE.db.get_image(image_id)
    if not row:
        return JSONResponse({"ok": False, "error": "Image not found."}, status_code=404)

    file_path = row["file_path"]
    
    faces_list = []
    if row.get("faces_json"):
        try:
            import json
            faces_list = json.loads(row["faces_json"])
        except Exception:
            pass

    if face_index is not None and 0 <= face_index < len(faces_list):
        face = faces_list[face_index]
        if action == "reject":
            face["name"] = "Unknown"
            face["status"] = "rejected"
        else:
            face["name"] = name
            face["status"] = "confirmed"
            face["conf"] = 1.0
    
    confirmed_players = []
    for f in faces_list:
        if f["status"] == "confirmed" and f["name"] != "Unknown":
            confirmed_players.append(f["name"])
    
    new_players_str = ", ".join(dict.fromkeys(confirmed_players)) if confirmed_players else "Unknown"
    
    import json
    updated_fields = {
        "player_names": new_players_str,
        "faces_json": json.dumps(faces_list)
    }
    
    updated = STATE.db.update_tags(image_id, updated_fields)

    # Read-only inference (Phase 1 freeze): resolving a face updates THIS image's tags
    # only. It never teaches/updates the recognition model.
    learn_note = ""

    metadata_note = ""
    if updated and FROZEN.WRITE_METADATA:
        res = metadata_writer.write_metadata(file_path, updated)
        STATE.db.update_tags(image_id, {"metadata_written": 1 if res["ok"] else 0})
        metadata_note = res["note"]

    return {
        "ok": True,
        "image": updated,
        "learn_note": learn_note,
        "metadata_note": metadata_note
    }


# -------------------------------------------------------------------------
# Refresh Library: reconcile the search index (tags.db) with what's on disk.
# -------------------------------------------------------------------------
def _index_existing_file(path, md):
    """Add an already-tagged file to the search index from its OWN embedded metadata.
    No AI, no models, no cost — this is how Refresh re-discovers files that were tagged
    before (e.g. on another machine, or after the database was reset). Insert-only:
    callers must have already confirmed the file is not in the database."""
    import local_pipeline
    rec = {
        "file_path": path,
        "file_name": os.path.basename(path),
        "folder": os.path.dirname(path),
        "tournament": os.getenv("TOURNAMENT_NAME", ""),
        "status": "completed",
        "metadata_written": 1,
        "embedded_tags": str(md.get("Tags") or ""),
        "caption": str(md.get("Title") or md.get("Subject") or ""),
        "photographer": str(md.get("Authors") or ""),
    }
    try:
        rec["file_hash"] = local_pipeline.file_md5(path)
    except Exception:
        rec["file_hash"] = None
    try:
        from PIL import Image as _Image
        with _Image.open(path) as im:
            rec["width"], rec["height"] = im.size
    except Exception:
        pass
    STATE.db.upsert_image(rec)


@app.post("/api/refresh")
def refresh_library():
    """Synchronise the library with the source folders on disk:
      1. PRUNE  — remove index rows whose image file no longer exists (deleted photos
                  stop appearing in search).
      2. RE-INDEX — for new files found in already-known folders that ALREADY carry
                  embedded tags, add them to the index for free (no AI / no models).
      3. REPORT — count brand-new, UNTAGGED files; these need the Tag Photos workflow
                  (Refresh never runs Gemini and never touches any model).
    """
    import local_pipeline
    rows = STATE.db.all_image_paths()
    known = {os.path.abspath(p) for _, p in rows}

    # 1) prune deleted files
    missing_ids = [rid for rid, p in rows if not os.path.exists(p)]
    removed = STATE.db.delete_images(missing_ids)

    # 2) rescan known folders for newly added files
    added, new_untagged = 0, 0
    for folder in STATE.db.distinct_folders():
        if not folder or not os.path.isdir(folder):
            continue
        try:
            names = os.listdir(folder)
        except Exception:
            continue
        for name in names:
            if os.path.splitext(name)[1].lower() not in local_pipeline.ALL_SUPPORTED:
                continue
            ap = os.path.abspath(os.path.join(folder, name))
            if not os.path.isfile(ap) or ap in known:
                continue
            try:
                complete, md = metadata_writer.tag_completeness(ap)
            except Exception:
                complete, md = False, {}
            if complete:
                _index_existing_file(ap, md)
                known.add(ap)
                added += 1
            else:
                new_untagged += 1

    return {
        "ok": True,
        "removed": removed,
        "added": added,
        "new_untagged": new_untagged,
        "total": STATE.db.stats().get("total", 0),
    }


# NOTE (Phase 1 freeze): the developer Settings page and its admin gate were removed for
# the client-facing prototype. The endpoints /api/settings (read/write .env) and
# /api/admin/login, plus the read_env/write_env helpers and the hard-coded admin
# password, are intentionally gone. All configuration is now backend-only: secrets and
# deployment values live in .env (see ENVIRONMENT.md); recognition/pipeline parameters
# are frozen in modules/frozen_config.py. The app never rewrites .env at runtime.


# Mount the root static files route last, so API paths take precedence but relative assets (ss/*) are served


# ==============================================================================
# PLAYER MANAGEMENT APIS
# ==============================================================================


@app.get("/api/face_crop")
def face_crop(file: str = Query(...), bbox: str = Query(...)):
    import json
    from PIL import Image
    import io
    
    # Security: Validate path is within allowed roots
    # For this prototype, we'll allow the user's home directory (which covers Desktop/Dataset)
    allowed_roots = [os.path.abspath(os.path.expanduser("~"))]
    abs_file = os.path.abspath(file)
    is_allowed = any(abs_file.startswith(root) for root in allowed_roots)
    
    if not is_allowed or not os.path.exists(abs_file):
        return Response(status_code=404)
        
    try:
        box = json.loads(bbox) # [x1, y1, x2, y2]
        
        from modules.image_processing import safe_load_image
        im = safe_load_image(abs_file)
        
        # Add 15% padding
        width = box[2] - box[0]
        height = box[3] - box[1]
        pad_x = width * 0.15
        pad_y = height * 0.15
        
        crop_box = (
            max(0, box[0] - pad_x),
            max(0, box[1] - pad_y),
            min(im.width, box[2] + pad_x),
            min(im.height, box[3] + pad_y)
        )
        
        cropped = im.crop(crop_box)
        buf = io.BytesIO()
        cropped.save(buf, "JPEG", quality=90)
        return Response(content=buf.getvalue(), media_type="image/jpeg")
    except Exception as e:
        print(f"[SERVER] Failed to generate face crop for {file}: {e}")
        return Response(status_code=500)

@app.get("/api/players")
def api_get_players():
    return JSONResponse(STATE.db.get_players())

@app.post("/api/players")
def api_add_player(payload: dict = Body(...)):
    name = payload.get("name", "").strip()
    team = payload.get("team", "").strip()
    aliases = payload.get("aliases", "").strip()
    if not name:
        return JSONResponse({"error": "Name required"}, status_code=400)
    try:
        pid = STATE.db.add_player(name, team, aliases)
        return JSONResponse({"id": pid, "status": "ok"})
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)

@app.put("/api/players/{player_id}")
def api_update_player(player_id: int, payload: dict = Body(...)):
    name = payload.get("name", "").strip()
    team = payload.get("team", "").strip()
    status = payload.get("status", "Active").strip()
    aliases = payload.get("aliases", "").strip()
    STATE.db.update_player(player_id, name, team, status, aliases)
    return JSONResponse({"status": "ok"})

@app.get("/api/samples/{player_id}")
def api_get_samples(player_id: int):
    return JSONResponse(STATE.db.get_training_samples(player_id))

@app.delete("/api/samples/{sample_id}")
def api_delete_sample(sample_id: int):
    STATE.db.delete_training_sample(sample_id)
    return JSONResponse({"status": "ok"})

def _ensure_default_model():
    """Register the shipped player-recognition model as the ACTIVE default when none is registered
    (first launch, or an earlier start-up registration that was skipped)."""
    try:
        v6 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "Player Recognition Model V6.joblib")
        if os.path.exists(v6) and not STATE.db.get_models():
            import joblib as _jl
            d = _jl.load(v6)
            mid = STATE.db.add_model("Player Recognition Model V6", len(d["label_encoder"].classes_),
                                     len(d.get("labels", [])), v6, "{}", "PREVIOUS")
            STATE.db.activate_model(mid)
            print("[SERVER] Registered shipped model V6 as active.")
    except Exception as e:
        print(f"[SERVER] default model registration failed: {e}")


@app.get("/api/models")
def api_get_models():
    models = STATE.db.get_models()
    if not models:
        _ensure_default_model()
        models = STATE.db.get_models()
    return JSONResponse(models)

_MODEL_PLAYERS_CACHE = {}


@app.get("/api/models/active/players")
def api_active_model_players():
    """Players the ACTIVE recognition model was trained on, with training-sample counts.
    (A model stores face embeddings, not the original photos, so images can't be shown.)"""
    import joblib
    import numpy as np
    from modules.config import FACE_MODEL_PATH
    path = STATE.db.get_active_model_path()
    if not path or not os.path.exists(path):
        path = FACE_MODEL_PATH
    if not os.path.exists(path):
        return JSONResponse({"model_path": None, "players": []})
    key = (path, os.path.getmtime(path))
    if key not in _MODEL_PLAYERS_CACHE:
        data = joblib.load(path)
        le = data.get("label_encoder")
        labels = data.get("labels")
        names = [str(n) for n in le.classes_] if le is not None else []
        counts = {}
        if labels is not None:
            uniq, cnt = np.unique(np.asarray(labels).astype(str), return_counts=True)
            counts = {str(u): int(c) for u, c in zip(uniq, cnt)}
        else:
            clf = data.get("model")
            if hasattr(clf, "n_support_") and len(clf.n_support_) == len(names):
                counts = {n: int(c) for n, c in zip(names, clf.n_support_)}
        _MODEL_PLAYERS_CACHE.clear()
        _MODEL_PLAYERS_CACHE[key] = [{"name": n, "sample_count": counts.get(n, 0)} for n in sorted(names, key=str.lower)]
    return JSONResponse({"model_path": path, "players": _MODEL_PLAYERS_CACHE[key]})


@app.get("/api/models/active")
def api_get_active_model():
    db_models = STATE.db.get_models()
    active_db = next((m for m in db_models if m["status"] == "ACTIVE"), None)
    if active_db:
        return JSONResponse(active_db)
        
    # Legacy Model
    from modules.config import FACE_MODEL_PATH
    import os, joblib, datetime
    if os.path.exists(FACE_MODEL_PATH):
        try:
            data = joblib.load(FACE_MODEL_PATH)
            clf = data.get("model")
            label_encoder = data.get("label_encoder")
            players = len(label_encoder.classes_) if label_encoder else 0
            
            # Legacy uses support vectors as reference templates
            samples = sum(clf.n_support_) if hasattr(clf, "n_support_") else 0
            
            mtime = os.path.getmtime(FACE_MODEL_PATH)
            return JSONResponse({
                "id": "legacy",
                "version_name": os.path.splitext(os.path.basename(FACE_MODEL_PATH))[0],
                "model_path": FACE_MODEL_PATH,
                "players_count": players,
                "samples_count": samples,
                "created_at": datetime.datetime.fromtimestamp(mtime).isoformat(),
                "status": "LEGACY"
            })
        except Exception as e:
            print(e)
            
    return JSONResponse(None)


@app.post("/api/models/activate/{model_id}")
def api_activate_model(model_id: int):
    # 1. Candidate Validation
    with STATE.db._lock, STATE.db._connect() as conn:
        row = conn.execute("SELECT * FROM models WHERE id = ?", (model_id,)).fetchone()
    
    if not row:
        return JSONResponse({"error": "Model not found in DB"}, status_code=404)
        
    status = row["status"]
    model_path = row["model_path"]
    
    if not os.path.exists(model_path):
        return JSONResponse({"error": "Model file missing on disk"}, status_code=400)
        
    try:
        import joblib
        import numpy as np
        data = joblib.load(model_path)
        
        # Verify keys
        required_keys = {"model", "label_encoder", "embeddings", "labels"}
        if not required_keys.issubset(data.keys()):
            return JSONResponse({"error": "Model joblib missing required keys"}, status_code=400)
            
        clf = data["model"]
        le = data["label_encoder"]
        embs = data["embeddings"]
        lbls = data["labels"]
        
        # Verify shapes
        if len(embs.shape) != 2 or embs.shape[1] != 512:
            return JSONResponse({"error": "Embeddings must be shape (N, 512)"}, status_code=400)
            
        if len(embs) != len(lbls):
            return JSONResponse({"error": "Embeddings and labels length mismatch"}, status_code=400)
            
        # Verify prediction capability
        if len(embs) > 0:
            pred = clf.predict([embs[0]])
            if len(pred) == 0:
                return JSONResponse({"error": "Classifier failed prediction test"}, status_code=400)
                
    except Exception as e:
        return JSONResponse({"error": f"Model validation failed: {str(e)}"}, status_code=400)
        
    # 2. Safe Activation (DB)
    if STATE.db.activate_model(model_id):
        # 3. Cache Reload
        from modules import config
        try:
            config.reload_classifier()
            return JSONResponse({"status": "ok"})
        except Exception as e:
            # If cache reload fails, we should ideally rollback, but DB is updated.
            # At minimum, report error.
            return JSONResponse({"error": f"Activated in DB but cache reload failed: {e}"}, status_code=500)
            
    return JSONResponse({"error": "Failed to update DB"}, status_code=500)



# -------------------------------------------------------------------------
# Verify the Gemini API key (valid / invalid) without saving anything
# -------------------------------------------------------------------------
@app.post("/api/verify-key")
def verify_key(payload: dict = Body(default={})):
    """LLM key test: one tiny REAL call to Gemini, so it tells whether the key is valid AND
    whether the account still has balance / quota. Uses the typed key, or the saved key if none
    was typed. The key itself is never sent back."""
    from modules import gemini_check
    key = (payload.get("api_key") or "").strip()
    if not key and STATE.api_keys():
        key = STATE.api_keys()[0]
    model = (payload.get("model") or FROZEN.GEMINI_MODEL).strip()
    if not key:
        return {"valid": False, "code": "invalid", "message": "No key to check. Paste your Gemini API key first."}
    return gemini_check.test_key(key, model)


# -------------------------------------------------------------------------
# Add a new player-recognition model file, so it can be used for tagging
# -------------------------------------------------------------------------
def _check_recognition_model(path):
    """Same checks the app makes before activating a model. Returns (players, samples)."""
    import joblib
    try:
        d = joblib.load(path)
    except Exception:
        raise ValueError("This file is not a valid saved model.")
    need = {"model", "label_encoder", "embeddings", "labels"}
    if not isinstance(d, dict) or not need.issubset(d.keys()):
        raise ValueError("Not a player-recognition model (it needs model, label_encoder, embeddings and labels).")
    embs = d["embeddings"]
    if len(getattr(embs, "shape", ())) != 2 or embs.shape[1] != 512:
        raise ValueError("The face data must have shape (N, 512).")
    if len(embs) != len(d["labels"]):
        raise ValueError("The face data and labels do not match in length.")
    try:
        if len(embs):
            d["model"].predict([embs[0]])
    except Exception:
        raise ValueError("The classifier failed a test prediction.")
    return len(d["label_encoder"].classes_), len(embs)


@app.post("/api/models/upload")
async def api_upload_model(request: Request, name: str = Query(...)):
    """Receive a .joblib model file, check it, and register it (NOT activated yet)."""
    base = os.path.basename((name or "").replace("\\", "/"))
    if not base.lower().endswith(".joblib") or base.startswith("."):
        return JSONResponse({"error": "Choose a .joblib model file."}, status_code=400)
    folder = paths.data_path("models_added")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, base)
    if os.path.exists(dest):                      # never overwrite an earlier upload
        stem, ext = os.path.splitext(base)
        dest = os.path.join(folder, f"{stem}_{int(time.time())}{ext}")
    tmp = dest + ".part"
    with open(tmp, "wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
    try:
        players, samples = _check_recognition_model(tmp)
    except ValueError as e:
        os.remove(tmp)
        return JSONResponse({"error": str(e)}, status_code=400)
    os.replace(tmp, dest)
    label = os.path.splitext(os.path.basename(dest))[0]
    mid = STATE.db.add_model(label, players, samples, dest, "{}", "PREVIOUS")
    return {"ok": True, "id": mid, "name": label, "players": players, "samples": samples}


# -------------------------------------------------------------------------
# Model folder: pick a folder, see which model files in it are valid, use one
# -------------------------------------------------------------------------
def _model_folder_default():
    """The folder shown on the model card: the one the user chose, else the active model's folder."""
    import json
    try:
        with open(STATE._state_file, encoding="utf-8") as f:
            saved = (json.load(f) or {}).get("model_folder", "")
        if saved and os.path.isdir(saved):
            return saved
    except Exception:
        pass
    for m in STATE.db.get_models():
        if m.get("status") == "ACTIVE" and m.get("model_path") and os.path.isdir(os.path.dirname(m["model_path"])):
            return os.path.dirname(m["model_path"])
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")


def _model_folder_save(folder):
    import json
    state = {}
    try:
        if os.path.exists(STATE._state_file):
            with open(STATE._state_file, encoding="utf-8") as f:
                state = json.load(f) or {}
    except Exception:
        state = {}
    state["model_folder"] = folder
    with open(STATE._state_file, "w", encoding="utf-8") as f:
        json.dump(state, f)


def _model_folder_listing(folder):
    """Every .joblib in the folder, each checked: valid player-recognition model or not."""
    import glob
    active = next((m for m in STATE.db.get_models() if m.get("status") == "ACTIVE"), None)
    active_real = os.path.realpath(active["model_path"]) if active and active.get("model_path") else ""
    files = []
    for f in sorted(glob.glob(os.path.join(folder, "*.joblib")))[:30]:
        item = {"name": os.path.splitext(os.path.basename(f))[0], "path": f,
                "size_mb": round(os.path.getsize(f) / 1e6, 1),
                # in use if it is the active file itself, or the app's own copy of it (same name)
                "active": os.path.realpath(f) == active_real
                          or bool(active and active.get("version_name") == os.path.splitext(os.path.basename(f))[0])}
        try:
            item["players"], item["samples"] = _check_recognition_model(f)
            item["valid"] = True
        except ValueError as e:
            item["valid"], item["error"] = False, str(e)
        files.append(item)
    return {"folder": folder, "files": files}


@app.get("/api/models/folder")
def api_model_folder():
    return _model_folder_listing(_model_folder_default())


@app.post("/api/models/folder")
def api_model_folder_set(payload: dict = Body(...)):
    folder = (payload.get("folder") or "").strip()
    if not folder or not os.path.isdir(folder):
        return JSONResponse({"error": "That folder was not found."}, status_code=400)
    _model_folder_save(folder)
    return _model_folder_listing(folder)


@app.post("/api/models/use")
def api_model_use(payload: dict = Body(...)):
    """Use a model file found in the chosen folder for tagging (it becomes the new default)."""
    import shutil
    path = (payload.get("path") or "").strip()
    if not path.lower().endswith(".joblib") or not os.path.isfile(path):
        return JSONResponse({"error": "Model file not found."}, status_code=400)
    try:
        players, samples = _check_recognition_model(path)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    try:
        real = os.path.realpath(path)
        models_now = STATE.db.get_models()
        mid = next((m["id"] for m in models_now if m.get("model_path") and os.path.realpath(m["model_path"]) == real), None)
        label = os.path.splitext(os.path.basename(path))[0]
        if mid is None:                           # same name + same size already registered: reuse it
            same = next((m for m in models_now if m["version_name"] == label and m.get("model_path")
                         and os.path.exists(m["model_path"]) and os.path.getsize(m["model_path"]) == os.path.getsize(path)), None)
            if same:
                mid = same["id"]
        if mid is None:                           # new model: copy into the app's own folder so it keeps working
            taken = {m["version_name"] for m in models_now}
            base_label, n = label, 2
            while label in taken:                 # model names must be unique
                label = f"{base_label} ({n})"
                n += 1
            dest_dir = paths.data_path("models_added")
            os.makedirs(dest_dir, exist_ok=True)
            dest = os.path.join(dest_dir, os.path.basename(path))
            if os.path.exists(dest):
                stem, ext = os.path.splitext(os.path.basename(path))
                dest = os.path.join(dest_dir, f"{stem}_{int(time.time())}{ext}")
            shutil.copy2(path, dest)
            mid = STATE.db.add_model(label, players, samples, dest, "{}", "PREVIOUS")
        res = api_activate_model(mid)             # the app's own checks + switch of the default
        if getattr(res, "status_code", 200) != 200:
            return res
        return {"ok": True, "id": mid, "name": label, "players": players}
    except Exception as e:
        return JSONResponse({"error": f"Could not use this model: {e}"}, status_code=500)


@app.post("/api/samples/extract")
def api_extract_samples(payload: dict = Body(...)):
    files = payload.get("files", [])
    if not files:
        return JSONResponse({"error": "No files provided"}, status_code=400)
        
    import cv2
    import numpy as np
    from modules.image_processing import safe_load_image, detect_orientation, detect_faces_with_rotation
    from modules.config import get_face_app
    
    app = get_face_app()
    results = []
    
    for f in files:
        try:
            pil_img = safe_load_image(f)
            if pil_img is None:
                results.append({"file": f, "status": "ERROR", "error": "Could not load image"})
                continue
                
            image_np = np.array(pil_img)
            image_rgb = image_np.copy()
            orientation = detect_orientation(image_rgb.shape)
            faces, rotation_angle = detect_faces_with_rotation(app, image_rgb, orientation)
            
            if not faces:
                results.append({"file": f, "status": "NO_FACE", "faces": []})
                continue
                
            face_data = []
            for face in faces:
                bbox = [float(x) for x in face.bbox]
                # Send back a lightweight representation (base64 or just indices)
                # We can store embeddings temporarily in server state or send back as list
                emb_list = [float(x) for x in face.embedding]
                face_data.append({
                    "bbox": bbox,
                    "embedding": emb_list, # Will be sent back in confirm
                })
                
            status = "SINGLE_FACE" if len(faces) == 1 else "MULTIPLE_FACES"
            results.append({"file": f, "status": status, "faces": face_data, "rotation": rotation_angle})
            
        except Exception as e:
            results.append({"file": f, "status": "ERROR", "error": str(e)})
            
    return JSONResponse({"results": results})

@app.post("/api/samples/confirm")
def api_confirm_samples(payload: dict = Body(...)):
    player_id = payload.get("player_id")
    league = payload.get("league", "")
    season = payload.get("season", "")
    team = payload.get("team", "")
    source_type = payload.get("source_type", "")
    samples = payload.get("samples", [])
    
    import numpy as np
    import json
    
    inserted = 0
    skipped = 0
    
    for s in samples:
        source_file = s.get("file")
        bbox = s.get("bbox")
        emb_list = s.get("embedding")
        
        if not source_file or not bbox or not emb_list:
            continue
            
        bbox_json = json.dumps(bbox)
        embedding_bytes = np.array(emb_list, dtype=np.float32).tobytes()
        
        # Check duplicate
        with STATE.db._lock, STATE.db._connect() as conn:
            existing = conn.execute("SELECT id FROM training_samples WHERE player_id=? AND source_file=? AND face_bbox=?", (player_id, source_file, bbox_json)).fetchone()
            if existing:
                skipped += 1
                continue
        
        STATE.db.add_training_sample(
            player_id=player_id,
            source_file=source_file,
            face_bbox=bbox_json,
            embedding=embedding_bytes,
            league=league,
            season=season,
            team=team,
            source_type=source_type if source_type else "MANUAL",
            embedding_model="buffalo_l" # InsightFace default in this app
        )
        inserted += 1
        
    return JSONResponse({"status": "ok", "inserted": inserted, "skipped": skipped})



@app.post("/api/list-files")
def api_list_files(payload: dict = Body(...)):
    folder = payload.get("folder", "")
    if not os.path.isdir(folder):
        return JSONResponse({"files": []})
    
    files = []
    valid_ext = {".jpg", ".jpeg", ".png", ".webp"}
    for f in os.listdir(folder):
        if os.path.splitext(f)[1].lower() in valid_ext:
            files.append(os.path.join(folder, f))
    return JSONResponse({"files": sorted(files)})



@app.post("/api/models/train")
def api_train_model():
    samples = STATE.db.get_all_training_samples()
    if not samples:
        return JSONResponse({"error": "No training samples found"}, status_code=400)
    
    import numpy as np
    from sklearn.svm import SVC
    from sklearn.preprocessing import LabelEncoder
    from sklearn.metrics import accuracy_score
    import joblib
    import os
    import datetime
    import json

    # Prepare data
    embeddings = []
    labels = []
    for s in samples:
        # L2 Normalization (CRITICAL STEP)
        emb = np.frombuffer(s["embedding"], dtype=np.float32)
        emb_norm = emb / (np.linalg.norm(emb) + 1e-8)
        embeddings.append(emb_norm)
        labels.append(s["player_name"])

    X = np.array(embeddings)
    y = np.array(labels)
    
    le = LabelEncoder()
    y_enc = le.fit_transform(y)
    
    player_count = int(len(le.classes_))
    sample_count = int(len(y_enc))
    
    if player_count < 1:
        return JSONResponse({"error": "Need at least 1 player with samples"}, status_code=400)
        
    # Evaluation (Stratified Split where possible)
    classes, counts = np.unique(y_enc, return_counts=True)
    mask = np.isin(y_enc, classes[counts >= 2])
    metrics = {}
    
    if sum(mask) > 1 and len(np.unique(y_enc[mask])) >= 2:
        from sklearn.model_selection import train_test_split
        X_eval = X[mask]
        y_eval = y_enc[mask]
        try:
            X_train, X_test, y_train, y_test = train_test_split(X_eval, y_eval, test_size=0.2, stratify=y_eval, random_state=42)
            eval_clf = SVC(kernel='linear', C=1, probability=True, class_weight=None)
            eval_clf.fit(X_train, y_train)
            preds = eval_clf.predict(X_test)
            acc = float(accuracy_score(y_test, preds))
            metrics = {"accuracy": float(acc), "test_samples": int(len(y_test))}
        except Exception as e:
            metrics = {"error_eval": str(e)}
    else:
        metrics = {"note": "Insufficient samples for stratified split per player"}
            
    # Final Training on ALL data
    clf = SVC(kernel='linear', C=1, probability=True, class_weight=None)
    clf.fit(X, y_enc)
    
    # Save Model
    version_name = f"Player Recognition Model V{len(STATE.db.get_models()) + 1}"
    models_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
    os.makedirs(models_dir, exist_ok=True)
    model_path = os.path.join(models_dir, f"{version_name}.joblib")
    
    model_data = {
        "model": clf,
        "label_encoder": le,
        "embeddings": X,
        "labels": y
    }
    
    joblib.dump(model_data, model_path)
    
    # Save to DB as CANDIDATE
    model_id = STATE.db.add_model(
        version_name=version_name,
        players_count=player_count,
        samples_count=sample_count,
        model_path=model_path,
        metrics=json.dumps(metrics),
        status="CANDIDATE"
    )
    
    return JSONResponse({
        "status": "ok",
        "model_id": int(model_id),
        "version_name": str(version_name),
        "metrics": metrics
    })


app.mount("/", StaticFiles(directory=WEBUI, html=True), name="webui")

