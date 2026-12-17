"""网易云音乐内置能力路由。

覆盖 Xiaoai-Media-Box 网易云后端的全部主要能力：
扫码/Cookie 登录、账号与权益、播放设置（音质/客户端身份）、
多类型搜索、热搜、歌曲详情、歌单、专辑、歌手、推荐、榜单、新碟、
私人 FM、心动模式、我喜欢的音乐/收藏、歌词与点播。
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time

from fastapi import APIRouter, Depends, Query, Request

from xiaomusic import netease_service as ns
from xiaomusic.api.dependencies import (
    log,
    verification,
    xiaomusic,
)

router = APIRouter(dependencies=[Depends(verification)])


async def _run(func, *args, **kwargs):
    return await asyncio.to_thread(func, *args, **kwargs)


# ---------------------------------------------------------------------------
# 登录 / 账号 / 设置 / 权益
# ---------------------------------------------------------------------------


@router.get("/api/netease/status")
async def netease_status():
    try:
        return await _run(ns.get_status)
    except Exception as e:
        log.warning("netease status failed: %s", e)
        return {"logged_in": False, "account": None, "error": str(e)}


@router.get("/api/netease/account")
async def netease_account():
    try:
        account = await _run(ns.get_account)
        if not account:
            return {"success": False, "error": "未登录或登录已失效", "account": None}
        return {"success": True, **account}
    except Exception as e:
        log.warning("netease account failed: %s", e)
        return {"success": False, "error": str(e)}


@router.get("/api/netease/config")
async def netease_get_config():
    try:
        cfg = ns.get_config()
        return {"success": True, **cfg}
    except Exception as e:
        return {"success": False, "error": str(e)}


@router.post("/api/netease/config")
async def netease_set_config(request: Request):
    try:
        data = await request.json()
        if not isinstance(data, dict):
            return {"success": False, "error": "请求体必须是 JSON 对象"}
        cfg = await _run(ns.save_config, data)
        return {"success": True, **cfg}
    except Exception as e:
        log.warning("netease save config failed: %s", e)
        return {"success": False, "error": str(e)}


@router.get("/api/netease/qrcode/create")
async def netease_qrcode_create():
    try:
        data = await _run(ns.get_qr_key)
        return {"success": True, **data}
    except Exception as e:
        log.warning("netease qrcode create failed: %s", e)
        return {"success": False, "message": str(e)}


@router.get("/api/netease/qrcode/check")
async def netease_qrcode_check(unikey: str = Query(...)):
    try:
        return await _run(ns.check_qr_login, unikey)
    except Exception as e:
        log.warning("netease qrcode check failed: %s", e)
        return {"success": False, "message": str(e), "code": -1, "logged_in": False}


@router.post("/api/netease/login/cookie")
async def netease_login_cookie(request: Request):
    try:
        data = await request.json()
        cookie = (data or {}).get("cookie") or ""
        return await _run(ns.login_with_cookie, cookie)
    except Exception as e:
        log.warning("netease cookie login failed: %s", e)
        return {"success": False, "message": str(e)}


@router.post("/api/netease/logout")
async def netease_logout():
    try:
        await _run(ns.clear_cookies)
        return {"success": True, "logged_in": False}
    except Exception as e:
        return {"success": False, "error": str(e)}


@router.get("/api/netease/rights")
async def netease_rights():
    try:
        return await _run(ns.get_listening_rights)
    except Exception as e:
        log.warning("netease rights failed: %s", e)
        return {"success": False, "error": str(e)}


# ---------------------------------------------------------------------------
# 搜索 / 热搜 / 歌曲详情
# ---------------------------------------------------------------------------


@router.get("/api/netease/search")
async def netease_search(
    keyword: str = Query(None, description="搜索关键词"),
    q: str = Query(None, description="搜索关键词别名"),
    type: str = Query("song", description="song / playlist / artist / album"),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
):
    try:
        kw = keyword or q or ""
        if not kw.strip():
            return {"success": False, "error": "缺少 keyword", "data": []}
        limit = min(limit, 30)
        offset = (page - 1) * limit
        return await _run(ns.search_type, kw, type, limit, offset)
    except Exception as e:
        log.warning("netease search failed: %s", e)
        return {"success": False, "error": str(e), "data": [], "total": 0}


@router.get("/api/netease/search/hot")
async def netease_hot_searches():
    try:
        data = await _run(ns.get_hot_searches)
        return {"success": True, "data": data, "searches": data}
    except Exception as e:
        log.warning("netease hot search failed: %s", e)
        return {"success": False, "error": str(e), "data": [], "searches": []}


@router.get("/api/netease/song/detail")
async def netease_song_detail(ids: str = Query(..., description="逗号分隔歌曲 id")):
    try:
        id_list = [x.strip() for x in ids.replace("，", ",").split(",") if x.strip()]
        data = await _run(ns.get_song_detail, id_list)
        return {"success": True, "data": data, "tracks": data}
    except Exception as e:
        log.warning("netease song detail failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


# ---------------------------------------------------------------------------
# 推荐 / 榜单 / 新碟 / FM / 心动
# ---------------------------------------------------------------------------


@router.get("/api/netease/toplist")
async def netease_toplist():
    try:
        data = await _run(ns.get_toplist)
        return {"success": True, "data": data, "toplist": data}
    except Exception as e:
        log.warning("netease toplist failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/personalized")
async def netease_personalized(limit: int = Query(12, ge=1, le=30)):
    try:
        data = await _run(ns.get_personalized_playlists, limit)
        return {"success": True, "data": data}
    except Exception as e:
        log.warning("netease personalized failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/playlists")
async def netease_playlists_alias(limit: int = Query(12, ge=1, le=30)):
    return await netease_personalized(limit)


@router.get("/api/netease/recommend/playlists")
async def netease_recommend_playlists(limit: int = Query(12, ge=1, le=30)):
    try:
        return await _run(ns.get_recommend_playlists, limit)
    except Exception as e:
        log.warning("netease recommend playlists failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/newalbums")
async def netease_new_albums():
    try:
        data = await _run(ns.get_new_albums)
        return {"success": True, "data": data, "albums": data}
    except Exception as e:
        log.warning("netease new albums failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/fm")
async def netease_fm():
    try:
        data = await _run(ns.get_fm)
        return {"success": True, "data": data, "tracks": data}
    except Exception as e:
        log.warning("netease fm failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/hotmode")
async def netease_hotmode(
    seed: str = Query(..., description="种子歌曲 id"),
    playlist_id: str = Query("", description="上下文歌单 id"),
):
    try:
        return await _run(ns.get_hotmode, seed, playlist_id)
    except Exception as e:
        log.warning("netease hotmode failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


# ---------------------------------------------------------------------------
# 歌单 / 专辑 / 歌手 / 用户歌单 / 喜欢
# ---------------------------------------------------------------------------


@router.get("/api/netease/playlist/{playlist_id}")
async def netease_playlist_detail(playlist_id: str):
    try:
        return await _run(ns.get_playlist_detail, playlist_id)
    except Exception as e:
        log.warning("netease playlist detail failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/album/{album_id}")
async def netease_album_detail(album_id: str):
    try:
        return await _run(ns.get_album_detail, album_id)
    except Exception as e:
        log.warning("netease album detail failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/artist/{artist_id}")
async def netease_artist_page(artist_id: str):
    try:
        return await _run(ns.get_artist_page, artist_id)
    except Exception as e:
        log.warning("netease artist page failed: %s", e)
        return {"success": False, "error": str(e), "data": [], "albums": []}


@router.get("/api/netease/artist/{artist_id}/songs")
async def netease_artist_songs(
    artist_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=50),
    order: str = Query("hot"),
):
    try:
        return await _run(ns.get_artist_songs, artist_id, offset, limit, order)
    except Exception as e:
        log.warning("netease artist songs failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/daily")
async def netease_daily():
    try:
        return await _run(ns.get_daily_songs)
    except Exception as e:
        log.warning("netease daily failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/user/playlists")
async def netease_user_playlists():
    try:
        data = await _run(ns.get_user_playlists)
        return {"success": True, "data": data, "playlists": data}
    except Exception as e:
        log.warning("netease user playlists failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.get("/api/netease/liked")
async def netease_liked():
    try:
        ids = await _run(ns.get_liked_ids)
        return {"success": True, "data": ids, "ids": ids, "count": len(ids)}
    except Exception as e:
        log.warning("netease liked failed: %s", e)
        return {"success": False, "error": str(e), "data": []}


@router.post("/api/netease/like")
async def netease_like(request: Request):
    try:
        data = await request.json()
        song_id = str((data or {}).get("song_id") or (data or {}).get("id") or "").strip()
        if not song_id:
            return {"success": False, "error": "缺少 song_id"}
        like = bool((data or {}).get("like", True))
        return await _run(ns.like_song, song_id, like)
    except Exception as e:
        log.warning("netease like failed: %s", e)
        return {"success": False, "error": str(e)}


# ---------------------------------------------------------------------------
# 歌词 / 取流 / 点播
# ---------------------------------------------------------------------------


@router.get("/api/netease/lyric")
async def netease_lyric(song_id: str = Query(...)):
    try:
        return await _run(ns.get_lyric, song_id)
    except Exception as e:
        log.warning("netease lyric failed: %s", e)
        return {"success": False, "error": str(e), "rawLrc": "", "lines": []}


@router.get("/api/netease/song_url")
async def netease_song_url(song_id: str = Query(...), quality: str = Query(None)):
    try:
        url, msg = await _run(ns.get_song_url, song_id, quality)
        cfg = ns.get_config()
        if not url:
            return {
                "success": False,
                "error": msg,
                "url": "",
                "quality": quality or cfg.get("quality"),
                "identity": cfg.get("identity"),
            }
        return {
            "success": True,
            "url": url,
            "message": msg,
            "quality": quality or cfg.get("quality"),
            "identity": cfg.get("identity"),
        }
    except Exception as e:
        log.warning("netease song_url failed: %s", e)
        return {"success": False, "error": str(e), "url": ""}


@router.get("/api/netease/song_url/batch")
async def netease_song_url_batch(
    ids: str = Query(..., description="逗号分隔歌曲 id"),
    quality: str = Query(None),
):
    try:
        id_list = [x.strip() for x in ids.replace("，", ",").split(",") if x.strip()]
        data = await _run(ns.get_song_url_info, id_list, quality)
        return {"success": True, "data": data}
    except Exception as e:
        log.warning("netease song_url batch failed: %s", e)
        return {"success": False, "error": str(e), "data": {}}


async def _netease_mark_idle_later(did, label, start_ts, timeout):
    """网易云单曲推送到音箱后，到时长自动把服务端状态标为空闲。"""
    try:
        await asyncio.sleep(timeout)
        dev = xiaomusic.device_manager.devices.get(did)
        if dev is None:
            return
        if getattr(dev, "_start_time", 0) != start_ts:
            return
        if getattr(dev.device, "cur_music", "") == label:
            dev.is_playing = False
    except asyncio.CancelledError:
        pass
    except Exception:
        pass


@router.post("/api/netease/play")
async def netease_play(request: Request):
    """把网易云歌曲直链直接推给小爱音箱播放。"""
    try:
        data = await request.json()
        song_id = str(data.get("song_id") or data.get("id") or "").strip()
        did = str(data.get("did") or "").strip()
        if not song_id:
            return {"success": False, "error": "缺少 song_id"}
        if not did:
            did = xiaomusic.get_cur_did() or xiaomusic.config.get_one_device_id()
        if not did:
            return {"success": False, "error": "没有可用的小爱音箱设备"}
        url, msg = await _run(ns.get_song_url, song_id)
        if not url:
            return {"success": False, "error": msg}
        dev = xiaomusic.device_manager.devices.get(did)
        if dev is not None:
            try:
                dev.cancel_all_timer()
            except Exception:
                pass
        title = data.get("title") or song_id
        log.info("[netease] 播放 %s song_id=%s did=%s", title, song_id, did)
        ret = await xiaomusic.play_url(did=did, arg1=url)
        if isinstance(ret, dict) and ret.get("success") is False:
            return ret
        # 同步服务端播放状态，保证底部播放条显示当前歌名/播放中/进度
        try:
            dev = xiaomusic.device_manager.devices.get(did)
            if dev is not None:
                artist = str(data.get("artist") or "").strip()
                label = f"{str(title)}-{artist or '未知歌手'}"
                try:
                    dur_raw = float(data.get("duration") or 0)
                    dur_sec = dur_raw / 1000.0 if dur_raw > 10000 else dur_raw
                except Exception:
                    dur_sec = 0.0
                dev.is_playing = True
                try:
                    dev.device.cur_music = label
                except Exception:
                    pass
                now_ts = time.time()
                dev._start_time = now_ts
                dev._paused_time = 0
                dev._duration = dur_sec
                # 把设备当前播放列表切到同步的「网易云播放队列」，
                # 这样点下一首/上一首会按队列顺序走，而不是设备原来那个旧列表
                scheduled_next = False
                try:
                    queue_list = list(
                        xiaomusic.music_library.music_list.get(
                            QUEUE_PLAYLIST_NAME, []
                        )
                    )
                    if label in queue_list:
                        dev.device.cur_playlist = QUEUE_PLAYLIST_NAME
                        dev.device.playlist2music[QUEUE_PLAYLIST_NAME] = label
                        dev._play_list = list(queue_list)
                        try:
                            from xiaomusic.const import (
                                PLAY_TYPE_ALL,
                                PLAY_TYPE_ONE,
                                PLAY_TYPE_SIN,
                            )

                            if getattr(dev.device, "play_type", None) in (
                                PLAY_TYPE_ONE,
                                PLAY_TYPE_SIN,
                            ):
                                dev.device.play_type = PLAY_TYPE_ALL
                        except Exception:
                            pass
                        if dur_sec > 0 and len(queue_list) > 1:
                            delay_sec = getattr(xiaomusic.config, "delay_sec", 0) or 0
                            await dev.set_next_music_timeout(dur_sec + delay_sec)
                            scheduled_next = True
                except Exception as e:
                    log.debug("align netease queue playlist failed: %s", e)
                try:
                    old_task = getattr(dev, "_netease_idle_task", None)
                    if old_task and not old_task.done():
                        old_task.cancel()
                    if dur_sec > 0 and not scheduled_next:
                        dev._netease_idle_task = asyncio.create_task(
                            _netease_mark_idle_later(did, label, now_ts, dur_sec + 2)
                        )
                except Exception:
                    pass
        except Exception as e:
            log.debug("update device playing state failed: %s", e)
        try:
            from xiaomusic import play_history

            play_history.record(
                {
                    "song_id": str(song_id),
                    "title": title,
                    "artist": data.get("artist") or "",
                    "cover": data.get("cover") or "",
                    "duration": data.get("duration") or 0,
                    "source": "netease",
                    "did": did,
                }
            )
        except Exception as e:
            log.debug("record play history failed: %s", e)
        return {"success": True, "message": f"已推送到音箱：{title}", "ret": ret}
    except Exception as e:
        log.exception("netease play failed: %s", e)
        return {"success": False, "error": str(e)}


# ---------------------------------------------------------------------------
# 网易云临时播放队列 -> 服务端「选择播放列表」歌单同步
# ---------------------------------------------------------------------------

QUEUE_PLAYLIST_NAME = "网易云播放队列"
_queue_lock = threading.Lock()


def _queue_file_path() -> str:
    base = os.getcwd()
    conf_dir = os.path.join(base, "conf")
    if not os.path.isdir(conf_dir):
        conf_dir = base
    return os.path.join(conf_dir, "netease_queue.json")


def _clean_str(v) -> str:
    if isinstance(v, list):
        parts = []
        for x in v:
            if isinstance(x, dict):
                parts.append(str(x.get("name") or "").strip())
            else:
                parts.append(str(x).strip())
        return " / ".join([p for p in parts if p])
    return str(v or "").strip()


def _normalize_queue_track(item):
    if not isinstance(item, dict):
        return None
    sid = _clean_str(
        item.get("id") or item.get("song_id") or item.get("netease_id")
    )
    if not sid:
        return None
    try:
        duration = int(float(item.get("duration") or 0))
    except Exception:
        duration = 0
    return {
        "id": sid,
        "title": _clean_str(item.get("title") or item.get("name")) or sid,
        "artist": _clean_str(item.get("artist") or item.get("artists")),
        "album": _clean_str(item.get("album")),
        "artwork": _clean_str(item.get("artwork") or item.get("cover")),
        "duration": duration,
    }


def _load_queue_tracks():
    path = _queue_file_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return []
        return [t for t in (_normalize_queue_track(x) for x in data) if t]
    except Exception:
        return []


def _save_queue_tracks(songs):
    path = _queue_file_path()
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(songs, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception as e:
        log.warning("save netease queue failed: %s", e)


def _apply_queue_playlist(songs):
    """把队列写成服务端网络歌单（下拉框可选/可播）；空队列时移除该歌单。"""
    try:
        ml = xiaomusic.music_library
        if not songs:
            if ml.config.music_list_json:
                try:
                    arr = json.loads(ml.config.music_list_json)
                except Exception:
                    arr = []
                arr = [
                    x
                    for x in arr
                    if isinstance(x, dict) and x.get("name") != QUEUE_PLAYLIST_NAME
                ]
                ml.config.music_list_json = json.dumps(arr, ensure_ascii=False)
            ml.gen_all_music_list()
            return True

        song_list = []
        seen_names = set()
        for t in songs:
            title = t.get("title") or t.get("id")
            artist = t.get("artist") or "未知歌手"
            name = f"{title}-{artist}"
            if name in seen_names:
                continue
            seen_names.add(name)
            song_list.append(
                {
                    "title": title,
                    "artist": artist,
                    "platform": "netease",
                    "song_id": t.get("id"),
                    "netease_id": t.get("id"),
                    "id": t.get("id"),
                    "type": "music",
                }
            )
        converted = xiaomusic.online_music_service._convert_song_list_to_music_items(
            song_list
        )
        if not converted:
            return False
        ml.update_music_list_json(QUEUE_PLAYLIST_NAME, converted, append=False)
        ml.gen_all_music_list()
        return True
    except Exception as e:
        log.warning("sync netease queue playlist failed: %s", e)
        return False


@router.get("/api/netease/queue")
async def netease_queue_get():
    try:
        songs = await asyncio.to_thread(_load_queue_tracks)
        return {"success": True, "songs": songs, "list_name": QUEUE_PLAYLIST_NAME}
    except Exception as e:
        log.warning("netease queue get failed: %s", e)
        return {"success": False, "error": str(e), "songs": []}


@router.post("/api/netease/queue/sync")
async def netease_queue_sync(request: Request):
    try:
        data = await request.json()
        raw = data.get("songs") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            raw = []
        songs = [t for t in (_normalize_queue_track(x) for x in raw) if t]
        with _queue_lock:
            await asyncio.to_thread(_save_queue_tracks, songs)
            ok = await asyncio.to_thread(_apply_queue_playlist, songs)
        list_count = len(songs)
        try:
            list_count = len(
                xiaomusic.music_library.music_list.get(QUEUE_PLAYLIST_NAME, [])
            )
        except Exception:
            pass
        return {
            "success": bool(ok),
            "count": len(songs),
            "list_count": list_count,
            "list_name": QUEUE_PLAYLIST_NAME,
        }
    except Exception as e:
        log.warning("netease queue sync failed: %s", e)
        return {"success": False, "error": str(e), "list_name": QUEUE_PLAYLIST_NAME}