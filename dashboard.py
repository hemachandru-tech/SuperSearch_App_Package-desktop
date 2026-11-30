"""
Dashboard numbers for the desktop app, computed from tags.db (read-only).

Everything is aggregated here so the UI only has to draw it:
  - KPIs: files, photos, videos, players recognised, unknown faces, needs review, tagged %
  - Player table: per player, how many files / photos / videos, kit type and shot type
  - Breakdowns: kit (apparel), shot type, event, mood, action, solo vs group
  - Timeline: files per month of capture date
"""
import json
import sqlite3
from collections import Counter, defaultdict

VIDEO_EXTS = {"mp4", "mov", "m4v", "avi", "mkv", "webm"}
_BLANK = {"", "none", "null", "unknown", "n/a", "not visible"}


def _clean(v):
    v = (v or "").strip()
    return "" if v.lower() in _BLANK else v


def _players(row):
    return [p.strip() for p in (row["player_names"] or "").split(",") if p.strip()]


def _month(row):
    raw = (row["date_time_original"] or row["date"] or "").strip()
    # Accept "2026:03:14 ...", "2026-03-14", "2026/03/14"
    digits = raw.replace(":", "-").replace("/", "-")
    if len(digits) >= 7 and digits[:4].isdigit() and digits[5:7].isdigit():
        return digits[:7]
    return ""


def _kit(apparel):
    a = (apparel or "").lower()
    if "match" in a:
        return "Match kit"
    if "practice" in a:
        return "Practice kit"
    if "casual" in a or "off" in a:
        return "Off-field / casual"
    return ""


def _needs_review(row):
    try:
        return any(f.get("status") == "review" for f in json.loads(row["faces_json"] or "[]"))
    except Exception:
        return False


def _top(counter, n=8):
    return [{"label": k, "count": v} for k, v in counter.most_common(n) if k]


def build(db_path):
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM images").fetchall()
    finally:
        conn.close()

    total = len(rows)
    videos = sum(1 for r in rows if (r["file_name"] or "").rsplit(".", 1)[-1].lower() in VIDEO_EXTS)
    tagged = sum(1 for r in rows if r["metadata_written"] == 1 and r["status"] != "error")
    review = sum(1 for r in rows if _needs_review(r))
    errors = sum(1 for r in rows if r["status"] == "error")

    unknown_files = 0
    kit_c, shot_c, event_c, mood_c, action_c, focus_c, month_c = (Counter() for _ in range(7))
    per_player = defaultdict(lambda: {"files": 0, "photos": 0, "videos": 0,
                                      "kit": Counter(), "shot": Counter(), "last": ""})

    for r in rows:
        is_video = (r["file_name"] or "").rsplit(".", 1)[-1].lower() in VIDEO_EXTS
        kit = _kit(r["apparel"])
        shot = _clean(r["shot_type"])
        month = _month(r)
        names = _players(r)
        known = [p for p in names if p.lower() not in _BLANK]
        if not known:
            unknown_files += 1

        kit_c[kit] += 1 if kit else 0
        shot_c[shot] += 1 if shot else 0
        event_c[_clean(r["event_type"])] += 1
        mood_c[_clean(r["mood"])] += 1
        action_c[_clean(r["action"])] += 1
        focus = _clean(r["focus"]).lower()
        focus_c["Solo" if focus == "solo" else "Group" if focus == "group" else ""] += 1
        if month:
            month_c[month] += 1

        for p in known:
            s = per_player[p]
            s["files"] += 1
            s["videos" if is_video else "photos"] += 1
            if kit:
                s["kit"][kit] += 1
            if shot:
                s["shot"][shot] += 1
            if month and month > s["last"]:
                s["last"] = month

    players = sorted(
        ({"name": n, "files": s["files"], "photos": s["photos"], "videos": s["videos"],
          "match": s["kit"]["Match kit"], "practice": s["kit"]["Practice kit"],
          "casual": s["kit"]["Off-field / casual"],
          "top_shot": (s["shot"].most_common(1)[0][0] if s["shot"] else ""),
          "last": s["last"]}
         for n, s in per_player.items()),
        key=lambda x: (-x["files"], x["name"]),
    )

    def described(counter):
        # how many files actually carry a value for this field (event/mood/action are often blank)
        return sum(v for k, v in counter.items() if k)

    # Gemini usage (only files tagged since token tracking was added have numbers)
    costed = [r for r in rows if (r["total_tokens"] or 0) > 0]
    usage_files = []
    for r in sorted(costed, key=lambda r: -(r["cost_inr"] or 0))[:15]:
        usage_files.append({
            "file": r["file_name"],
            "kind": "Video" if (r["file_name"] or "").rsplit(".", 1)[-1].lower() in VIDEO_EXTS else "Photo",
            "input": r["input_tokens"] or 0, "output": r["output_tokens"] or 0,
            "total": r["total_tokens"] or 0, "inr": r["cost_inr"],
        })
    usage = {
        "files": len(costed),
        "input": sum((r["input_tokens"] or 0) for r in costed),
        "output": sum((r["output_tokens"] or 0) for r in costed),
        "inr": round(sum((r["cost_inr"] or 0) for r in costed), 2),
        "avg_inr": round(sum((r["cost_inr"] or 0) for r in costed) / len(costed), 4) if costed else 0,
        "top": usage_files,
    }

    return {
        "usage": usage,
        "kpis": {
            "total": total,
            "photos": total - videos,
            "videos": videos,
            "tagged": tagged,
            "tagged_pct": round(tagged * 100 / total) if total else 0,
            "players": len(per_player),
            "unknown_files": unknown_files,
            "needs_review": review,
            "errors": errors,
        },
        "players": players,
        "kit": _top(kit_c),
        "shot": _top(shot_c),
        "focus": _top(focus_c),
        "event": _top(event_c), "event_described": described(event_c),
        "mood": _top(mood_c), "mood_described": described(mood_c),
        "action": _top(action_c), "action_described": described(action_c),
        "months": [{"label": m, "count": month_c[m]} for m in sorted(month_c)],
    }
