"""Android Chaquopy bridge around embed_lyrics.py with JSON-in / JSON-out functions."""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, List, Optional

import embed_lyrics as el

_LOCK = threading.Lock()
_PROGRESS: Dict[str, Any] = {}
_CLIENT = el.RateLimitedLRCLib(min_interval=0.14)


def _allowed_exts(include_m4a: bool) -> tuple[str, ...]:
    if include_m4a:
        return (".mp3", ".flac", ".ogg", ".m4a")
    return (".mp3", ".flac", ".ogg")


def _load_progress_unlocked(progress_path: str) -> None:
    global _PROGRESS
    if progress_path and os.path.isfile(progress_path):
        try:
            with open(progress_path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
            _PROGRESS = data if isinstance(data, dict) else {}
            return
        except Exception:
            pass
    _PROGRESS = {}


def discover_and_filter(
    music_dir: str,
    recursive: bool,
    progress_path: str,
    include_m4a: bool = False,
) -> str:
    """Discover supported audio files and filter out entries already cached by rel_path|size."""
    allowed = _allowed_exts(include_m4a)
    all_rel = el.discover_files(music_dir, recursive=recursive, specific_files=None)
    audio_rel = [rel for rel in all_rel if os.path.splitext(rel)[1].lower() in allowed]

    with _LOCK:
        _load_progress_unlocked(progress_path)
        pending: List[str] = []
        cached_count = 0
        for rel in audio_rel:
            fp = os.path.join(music_dir, rel)
            try:
                size = os.path.getsize(fp)
            except OSError:
                size = -1
            cache_key = f"{rel}|{size}"
            if cache_key in _PROGRESS:
                cached_count += 1
            else:
                pending.append(rel)

    return json.dumps(
        {
            "total_files": len(audio_rel),
            "cached_count": cached_count,
            "pending": pending,
        },
        ensure_ascii=False,
    )


def process_one_file(
    music_dir: str,
    rel_path: str,
    prefer_synced: bool = False,
    overwrite: bool = False,
    dry_run: bool = False,
    min_duration: float = 25.0,
    include_m4a: bool = False,
    client: Optional[Any] = None,
) -> str:
    """Process a single relative file inside music_dir and update in-memory progress cache."""
    allowed = _allowed_exts(include_m4a)
    fp = os.path.join(music_dir, rel_path)
    active_client = client or _CLIENT

    meta = el.inspect_audio(fp, allowed_exts=allowed)
    res = el.find_lyrics_for_track(
        meta,
        active_client,
        min_duration=min_duration,
        overwrite=overwrite,
        prefer_synced=prefer_synced,
    )
    res["ext"] = meta["ext"]
    res["duration"] = meta["duration"]

    if res["status"] == "found" and not dry_run:
        try:
            el.write_lyrics_tag(fp, meta["ext"], res["lyrics"])
            res["status"] = "embedded_synced" if res.get("synced") else "embedded"
        except Exception as exc:
            res["status"] = "write_error"
            res["error"] = str(exc)

    if "lyrics" in res:
        lyr = res.pop("lyrics")
        res["lyrics_chars"] = len(lyr)
        res["lyrics_preview"] = lyr[:140].replace("\n", " / ")

    reason_str = str(res.get("reason") or res.get("error") or "")
    is_io_disconnect = (
        "No such file or directory" in reason_str
        or "[Errno 22]" in reason_str
        or not os.path.isdir(music_dir)
    )

    if not dry_run and not is_io_disconnect and res.get("status") != "write_error":
        try:
            post_size = os.path.getsize(fp)
        except OSError:
            post_size = -1
        cache_key = f"{rel_path}|{post_size}"
        with _LOCK:
            _PROGRESS[cache_key] = res

    out = {
        "filename": rel_path,
        "full_path": fp,
        "status": res.get("status"),
        "synced": bool(res.get("synced", False)),
        "matched_artist": res.get("matched_artist"),
        "matched_title": res.get("matched_title"),
        "reason": res.get("reason"),
        "error": res.get("error"),
    }
    return json.dumps(out, ensure_ascii=False)


def process_single_path(
    file_path: str,
    display_name: str,
    prefer_synced: bool = False,
    overwrite: bool = False,
    dry_run: bool = False,
    client: Optional[Any] = None,
) -> str:
    """Process a single file (e.g. from Android Document Picker) using display_name for heuristics."""
    active_client = client or _CLIENT
    meta = el.inspect_audio(file_path, allowed_exts=(".mp3", ".flac", ".ogg", ".m4a"))
    if display_name:
        meta["filename"] = display_name

    res = el.find_lyrics_for_track(
        meta,
        active_client,
        min_duration=5.0,
        overwrite=overwrite,
        prefer_synced=prefer_synced,
    )

    if res["status"] == "found" and not dry_run:
        try:
            el.write_lyrics_tag(file_path, meta["ext"], res["lyrics"])
            res["status"] = "embedded_synced" if res.get("synced") else "embedded"
        except Exception as exc:
            res["status"] = "write_error"
            res["error"] = str(exc)

    out = {
        "filename": display_name or os.path.basename(file_path),
        "full_path": file_path,
        "status": res.get("status"),
        "synced": bool(res.get("synced", False)),
        "matched_artist": res.get("matched_artist"),
        "matched_title": res.get("matched_title"),
        "reason": res.get("reason"),
        "error": res.get("error"),
    }
    return json.dumps(out, ensure_ascii=False)


def save_progress(progress_path: str) -> int:
    """Atomically persist _PROGRESS to progress_path."""
    if not progress_path:
        return 0
    with _LOCK:
        parent = os.path.dirname(progress_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{progress_path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fp:
            json.dump(_PROGRESS, fp, ensure_ascii=False, indent=2)
        os.replace(tmp_path, progress_path)
        return len(_PROGRESS)


def clear_progress(progress_path: str) -> bool:
    """Clear in-memory progress and delete progress_path if it exists."""
    with _LOCK:
        _PROGRESS.clear()
        if progress_path and os.path.exists(progress_path):
            try:
                os.remove(progress_path)
            except OSError:
                return False
    return True
