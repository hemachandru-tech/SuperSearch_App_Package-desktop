"""Model Testing: run the EXISTING player-name identification on one chosen model.

Nothing here identifies players itself. It only
  * lists the recognition models available in the backend,
  * temporarily points the existing code at the selected model file (and puts the ACTIVE
    model back afterwards, so the normal app is never affected),
  * calls the existing functions:
        images : modules.image_processing.process_image
        videos : VideoProcessor.extract_frames_ffmpeg / detect_faces_in_frame / select_players
  * returns ONLY player names + their boxes.
"""
import glob
import os
import shutil
import threading
import time
from contextlib import contextmanager

import cv2
import numpy as np

from modules import config, image_processing, paths

_LOCK = threading.RLock()          # one model test at a time; also blocks other face work
_BUSY = threading.Event()

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff", ".heic"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".mts"}


def busy():
    return _BUSY.is_set()


# ------------------------------------------------------------------ models
def list_models(db):
    """Every recognition model the backend has: registered ones + any .joblib in models/."""
    out, seen = [], set()
    for m in db.get_models():
        path = m.get("model_path") or ""
        if path and os.path.exists(path):
            seen.add(os.path.abspath(path))
            out.append({"id": f"db:{m['id']}", "name": m["version_name"], "path": path,
                        "status": m.get("status"), "players": m.get("players_count"),
                        "samples": m.get("samples_count"), "registered": True})
    for f in sorted(glob.glob(os.path.join(uploaded_dir(), "*.joblib"))):
        out.append({"id": "up:" + os.path.basename(f), "name": os.path.splitext(os.path.basename(f))[0],
                    "path": f, "status": "UPLOADED", "players": None, "samples": None, "registered": False})
    mdir = os.path.join(os.path.dirname(config.FACE_MODEL_PATH))
    for f in sorted(glob.glob(os.path.join(mdir, "*.joblib"))):
        if os.path.abspath(f) in seen:
            continue
        out.append({"id": "file:" + os.path.basename(f), "name": os.path.splitext(os.path.basename(f))[0],
                    "path": f, "status": "FILE", "players": None, "samples": None, "registered": False})
    return out


def uploaded_dir():
    d = paths.data_path("test_models")
    os.makedirs(d, exist_ok=True)
    return d


def safe_model_name(name):
    base = os.path.basename((name or "").replace("\\", "/"))
    if not base.lower().endswith(".joblib") or base.startswith("."):
        raise ValueError("A model file must be a .joblib file.")
    return base


def validate_model_file(path):
    """A usable model is a joblib dict with 'model' (classifier) and 'label_encoder'."""
    import joblib
    try:
        d = joblib.load(path)
    except Exception:
        raise ValueError("This file is not a valid saved model.")
    if not isinstance(d, dict) or "model" not in d or "label_encoder" not in d:
        raise ValueError("Not a player-recognition model (needs 'model' and 'label_encoder').")
    return len(d["label_encoder"].classes_)


def resolve(db, model_id):
    return next((m for m in list_models(db) if m["id"] == model_id), None)


@contextmanager
def use_model(path):
    """Point the existing recognition code at `path`, then restore the active model."""
    import joblib
    with _LOCK:
        _BUSY.set()
        saved = (config._clf, config._label_encoder)
        try:
            data = joblib.load(path)
            config._clf, config._label_encoder = data["model"], data["label_encoder"]
            image_processing._MODEL_PATH_OVERRIDE = path
            image_processing.clear_embedding_caches()
            yield data["label_encoder"]
        finally:
            config._clf, config._label_encoder = saved
            image_processing._MODEL_PATH_OVERRIDE = None
            image_processing.clear_embedding_caches()
            _BUSY.clear()


# ------------------------------------------------------------------ sessions (uploads)
def sessions_root():
    d = os.path.join(paths.cache_dir(), "model_test")
    os.makedirs(d, exist_ok=True)
    return d


def session_dir(sid):
    sid = "".join(c for c in sid if c.isalnum() or c in "-_")
    return os.path.join(sessions_root(), sid)


def cleanup_old(max_age_s=86400):
    for d in glob.glob(os.path.join(sessions_root(), "*")):
        if time.time() - os.path.getmtime(d) > max_age_s:
            shutil.rmtree(d, ignore_errors=True)


def list_uploads(sid):
    base = os.path.join(session_dir(sid), "files")
    out = []
    for root, _, names in os.walk(base):
        for n in names:
            ext = os.path.splitext(n)[1].lower()
            if ext in IMAGE_EXT or ext in VIDEO_EXT:
                out.append(os.path.join(root, n))
    return sorted(out)


# ------------------------------------------------------------------ inference
def _faces_payload(results):
    """process_image rows -> only identified players (Unknown faces are not shown)."""
    return [{"name": n, "conf": round(float(c), 1), "bbox": [int(x1), int(y1), int(x2), int(y2)]}
            for (x1, y1, x2, y2, n, c) in results if n and n != "Unknown"]


def run_image(path):
    img = image_processing.safe_load_image(path)
    arr = np.array(img)
    results, n_faces, skip, _, _ = image_processing.process_image(arr)
    faces = _faces_payload(results)
    return {"kind": "image", "width": int(arr.shape[1]), "height": int(arr.shape[0]),
            "faces_found": int(n_faces), "skip_reason": skip,
            "faces": faces, "names": sorted({f["name"] for f in faces})}


_VP = None


def _video_processor():
    """The existing VideoProcessor, used ONLY for frame extraction + face/name detection.
    No API keys are given, so no Gemini/LLM call can ever be made from here."""
    global _VP
    if _VP is None:
        from modules.video_processor import VideoProcessor

        class _NoDB:
            def __getattr__(self, _):
                return lambda *a, **k: None
        _VP = VideoProcessor(api_keys=[], db_manager=_NoDB(), max_workers=1)
        _VP.log_callback = None
    return _VP


def run_video(path, frames_dir, progress=None):
    vp = _video_processor()
    os.makedirs(frames_dir, exist_ok=True)
    vp.frames_dir = frames_dir                       # private folder: never touches tagging frames
    vp.annotated_dir = os.path.join(frames_dir, "_annotated")
    os.makedirs(vp.annotated_dir, exist_ok=True)

    frames = vp.extract_frames_ffmpeg(path)          # existing frame extraction
    if not frames:
        return {"kind": "video", "frames": [], "names": [], "width": 0, "height": 0}
    h, w = cv2.imread(frames[0]["path"]).shape[:2]
    # time of each sampled frame = n * (frames skipped between samples / video fps)
    cap = cv2.VideoCapture(path); vfps = cap.get(cv2.CAP_PROP_FPS) or 25.0; cap.release()
    step = max(1, int(round(vfps / (vp._determine_effective_fps(path)[0]))))
    all_results, out_frames = [], []
    for i, fr in enumerate(frames):
        dets, _ann, skip, _o, _r = vp.detect_faces_in_frame(fr["path"])   # existing detection + names
        all_results.append({"frame_info": fr, "detections": dets})
        out_frames.append({"n": i, "second": fr["second"], "t": round(i * step / vfps, 3), "file": os.path.basename(fr["path"]),
                           "faces": [{"name": d["name"], "conf": round(d["confidence"], 1), "bbox": d["bbox"]} for d in dets],
                           "skip_reason": skip})
        if progress:
            progress(i + 1, len(frames))
    names = sorted(vp.select_players(all_results))   # existing final-name rule
    picks, rule = _explain_picks(all_results, set(names))
    return {"kind": "video", "width": w, "height": h, "frames": out_frames, "names": names,
            "sampled": len(frames), "picks": picks, "rule": rule, "total_frames": len(all_results)}


def _explain_picks(all_results, picked):
    """Show HOW the final names were chosen. The decision itself (`picked`) comes from the app's
    own select_players(); this only counts frames per player and words the reason, e.g.
    Dhoni 6 frames -> picked, Virat 1 frame -> skipped because a stronger player was present."""
    from collections import Counter
    from modules import frozen_config as FROZEN
    weak_max = getattr(FROZEN, "VIDEO_PLAYER_WEAK_MAX_FRAMES", 2)
    total = len(all_results)
    counts = Counter()
    for fr in all_results:
        for n in {d["name"] for d in fr["detections"]}:      # a player counts once per frame
            counts[n] += 1
    rows = []
    for n, c in counts.most_common():
        if n in picked:
            if total > 3 and c > weak_max:
                why = f"seen in {c} of {total} frames: strong enough to keep"
            elif total > 3:
                why = f"seen in {c} of {total} frames: kept, because no player was seen in more than {weak_max} frames"
            else:
                why = f"seen in {c} of {total} frames: short video, everyone seen is kept"
        else:
            why = (f"seen in only {c} frame{'s' if c != 1 else ''}: skipped, because a stronger player "
                   f"(seen in more than {weak_max} frames) was found")
        rows.append({"name": n, "frames": c, "picked": n in picked, "reason": why})
    rule = (f"A player counts once per frame. With more than 3 frames, anyone seen in only {weak_max} frame"
            f"{'s' if weak_max != 1 else ''} or fewer is skipped when a stronger player (seen in more than "
            f"{weak_max} frames) is present. Otherwise everyone seen is kept.")
    return rows, rule
