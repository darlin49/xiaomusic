"""播放历史记录（轻量 JSON 持久化，最多保留 200 条）

记录 XiaoMusic 项目里的播放行为：语音/本地点歌、网易云推送、网页试听。
文件位置：conf/play_history.json（相对项目工作目录）
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

_lock = threading.Lock()
_MAX_ITEMS = 200
_DEDUP_WINDOW_SEC = 300
_history_file: str | None = None


def _resolve_file() -> str:
    global _history_file
    if _history_file:
        return _history_file
    base = os.getcwd()
    conf_dir = os.path.join(base, "conf")
    if not os.path.isdir(conf_dir):
        conf_dir = base
    _history_file = os.path.join(conf_dir, "play_history.json")
    return _history_file


def _load() -> list[dict[str, Any]]:
    path = _resolve_file()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(items: list[dict[str, Any]]) -> None:
    path = _resolve_file()
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception:
        pass


def _clean_str(v: Any) -> str:
    return str(v or "").strip()


def record(entry: dict[str, Any]) -> dict[str, Any]:
    """新增一条播放记录（同一首歌短时间内重复播放只更新时间）。"""
    now = int(time.time())
    song_id = _clean_str(entry.get("song_id") or entry.get("id"))
    title = _clean_str(entry.get("title") or entry.get("name"))
    artist = _clean_str(entry.get("artist") or entry.get("artists"))
    cover = _clean_str(entry.get("cover") or entry.get("artwork") or entry.get("pic_url"))
    duration = entry.get("duration") or entry.get("duration_ms") or 0
    try:
        duration = int(float(duration))
    except Exception:
        duration = 0
    item = {
        "song_id": song_id,
        "title": title or song_id or "未知歌曲",
        "artist": artist,
        "cover": cover,
        "duration": duration,
        "source": _clean_str(entry.get("source")) or "xiaomusic",
        "did": _clean_str(entry.get("did")),
        "ts": now,
        "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
    }
    with _lock:
        items = _load()
        if items:
            top = items[0]
            same = (
                (song_id and _clean_str(top.get("song_id")) == song_id)
                or (not song_id and _clean_str(top.get("title")) == item["title"])
            )
            if same and now - int(top.get("ts") or 0) <= _DEDUP_WINDOW_SEC:
                items[0] = item
                _save(items)
                return item
        items.insert(0, item)
        if len(items) > _MAX_ITEMS:
            items = items[:_MAX_ITEMS]
        _save(items)
        return item


def get_history(limit: int = 50) -> list[dict[str, Any]]:
    try:
        limit = max(1, min(int(limit), _MAX_ITEMS))
    except Exception:
        limit = 50
    return _load()[:limit]


def clear() -> None:
    with _lock:
        _save([])