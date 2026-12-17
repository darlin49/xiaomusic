#coding: utf-8
"""XiaoMusic 插件：独立的网易云搜索 + weapi 取直链播放，不依赖 xiaoai-mb。

工作流程：
  1. 用网易云公开搜索接口按歌名找歌曲 ID；
  2. 读取本机私有文件 D:\\XiaoMusic\\conf\\netease_cookie.json 里的网易云 Cookie；
  3. 按安卓客户端身份走网易云 weapi 接口 /weapi/song/enhance/player/url/v1 取直链；
  4. 过滤只有试听片段的 VIP 曲，把完整可播直链交给 XiaoMusic 播放。

Cookie 只保存在本机 conf 目录，不会写进代码，也不会随插件上传。
口令示例：
    网易云 Die For You
    播放网易云 Die For You
"""

import asyncio
import base64
import json
import logging
import os
import random
import re
import string

import requests
from Crypto.Cipher import AES
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad

COOKIE_FILE = r"D:\XiaoMusic\conf\netease_cookie.json"
QUALITY = "exhigh"
ENCODE_TYPE = "mp3"

SEARCH_API = "https://music.163.com/api/search/get/web"
SONG_URL_API = "https://music.163.com/weapi/song/enhance/player/url/v1"

AES_IV = b"0102030405060708"
PRESET_KEY = b"0CoJUm6Qyw8W8jud"
RSA_PUBLIC_PEM = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDgtQn2JZ34ZC28NWYpAUd98iZ37"
    "BUrX/aKzmFbt7clFSs6sXqHauqKWqdtLkF2KexO40H1YTX8z2lSgBBOAxLsvaklV"
    "8k4cBFK9snQXE9/DDaFt6Rr7iVZMldczhC0JNgTz+SHXT6CBHuX3e9SdB1Ua44on"
    "caTWz7OBGLbCiK45wIDAQAB\n"
    "-----END PUBLIC KEY-----"
)
_RSA_KEY = RSA.import_key(RSA_PUBLIC_PEM)

ANDROID_UA = (
    "NeteaseMusic/9.5.61.260802021928(9005061);"
    "Dalvik/2.1.0 (Linux; U; Android 12; HBN-AL00 Build/cd737a2.0)"
)
IDENTITY_HEADERS = {
    "User-Agent": ANDROID_UA,
    "os": "android",
    "appver": "9.5.61",
    "channel": "default",
    "versioncode": "1004021",
    "osver": "12",
}
IDENTITY_COOKIES = {
    "os": "android",
    "appver": "9.5.61",
    "channel": "default",
    "versioncode": "1004021",
    "osver": "12",
}


def _get_log():
    try:
        return log  # noqa: F821  (PluginManager 注入的全局变量)
    except NameError:
        return logging.getLogger("netease_xiaoai")


def _extract_keyword(text):
    q = (text or "").strip()
    q = q.replace("网易云音乐", " ").replace("网易云", " ")
    q = q.strip()
    q = re.sub(
        r"^(请|帮我|麻烦|我想听|我要听|想听|要听|播放|放一下|放一首|放首|放|听一下|听一首|听|来一首|来首)+",
        "",
        q,
    )
    q = re.sub(r"^(请|帮我|麻烦)+", "", q)
    return q.strip(" \t，,。.！!？?、")


def _load_cookies():
    if not os.path.exists(COOKIE_FILE):
        return {}
    with open(COOKIE_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and isinstance(data.get("cookies"), dict):
        data = data["cookies"]
    if isinstance(data, dict):
        return {str(k): str(v) for k, v in data.items() if v is not None}
    return {}


def _aes_cbc_encrypt(data, key):
    cipher = AES.new(key, AES.MODE_CBC, AES_IV)
    return cipher.encrypt(pad(data, AES.block_size))


def _weapi_params(payload):
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    first = base64.b64encode(_aes_cbc_encrypt(text, PRESET_KEY))
    secret_key = "".join(random.choice(string.ascii_letters + string.digits) for _ in range(16))
    params = base64.b64encode(_aes_cbc_encrypt(first, secret_key.encode("utf-8"))).decode("ascii")

    reversed_key = secret_key[::-1].encode("utf-8")
    block = b"\x00" * (128 - len(reversed_key)) + reversed_key
    enc = pow(int.from_bytes(block, "big"), _RSA_KEY.e, _RSA_KEY.n)
    enc_sec_key = format(enc, "x").zfill(256)
    return {"params": params, "encSecKey": enc_sec_key}


def _search_songs(keyword, limit=5):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://music.163.com/",
    }
    resp = requests.get(
        SEARCH_API,
        params={"s": keyword, "type": 1, "limit": limit, "offset": 0},
        headers=headers,
        timeout=8,
    )
    resp.raise_for_status()
    data = resp.json()
    songs = (data.get("result") or {}).get("songs") or []
    out = []
    for s in songs:
        sid = s.get("id")
        if not sid:
            continue
        artists = s.get("artists") or s.get("ar") or []
        artist = "/".join(str(a.get("name", "")) for a in artists if a.get("name"))
        out.append((str(sid), str(s.get("name", "")), artist))
    return out


def _fetch_song_url(song_id):
    """返回 (url, 说明)；没有完整可播链接时 url 为空。"""
    cookies = _load_cookies()
    if not cookies.get("MUSIC_U"):
        return "", "缺少网易云 Cookie"
    merged = dict(cookies)
    merged.update(IDENTITY_COOKIES)
    cookie_header = "; ".join(f"{k}={merged[k]}" for k in sorted(merged))
    csrf = cookies.get("__csrf", "")
    payload = {
        "ids": f"[{int(song_id)}]",
        "level": QUALITY,
        "encodeType": ENCODE_TYPE,
        "csrf_token": csrf,
    }
    headers = dict(IDENTITY_HEADERS)
    headers.update(
        {
            "Referer": "https://music.163.com/",
            "Content-Type": "application/x-www-form-urlencoded",
            "Cookie": cookie_header,
        }
    )
    resp = requests.post(SONG_URL_API, data=_weapi_params(payload), headers=headers, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    items = data.get("data") or []
    if not items:
        return "", "接口没有返回数据"
    item = items[0]
    url = item.get("url") or ""
    code = item.get("code")
    trial = item.get("freeTrialInfo")
    if not url:
        return "", f"无可用直链(code={code})"
    if trial and trial.get("end"):
        return "", "仅试听片段"
    return url, f"ok(code={code}, br={item.get('br')})"


async def netease_xiaoai(arg1=None):
    log = _get_log()
    xm = xiaomusic  # noqa: F821  (PluginManager 注入的全局变量)
    did = xm.get_cur_did() or xm.config.get_one_device_id()
    raw_cmd = (xm.command_handler.last_cmd or "").strip()
    keyword = _extract_keyword(raw_cmd)
    log.info(f"[netease_xiaoai] raw={raw_cmd!r} keyword={keyword!r} did={did}")

    if not keyword:
        await xm.do_tts(did, "请说网易云加歌名")
        return

    try:
        songs = await asyncio.to_thread(_search_songs, keyword)
    except Exception as e:
        log.exception(f"[netease_xiaoai] 搜索失败: {e}")
        await xm.do_tts(did, "网易云搜索失败，请稍后再试")
        return

    if not songs:
        log.info(f"[netease_xiaoai] 没搜到歌曲: {keyword!r}")
        await xm.do_tts(did, "网易云没有搜到这首歌")
        return

    chosen = None
    for sid, name, artist in songs[:3]:
        try:
            url, why = await asyncio.to_thread(_fetch_song_url, sid)
        except Exception as e:
            log.exception(f"[netease_xiaoai] 取直链异常 id={sid}: {e}")
            url, why = "", "请求异常"
        log.info(f"[netease_xiaoai] 候选 {sid} {name} - {artist} => {why}")
        if url:
            chosen = (sid, name, artist, url)
            break

    if not chosen:
        log.info(f"[netease_xiaoai] 候选均无完整可播链接: {keyword!r}")
        await xm.do_tts(did, "网易云没有这首歌的可播放链接")
        return

    sid, name, artist, url = chosen
    dev = xm.device_manager.devices.get(did)
    if dev is not None:
        try:
            dev.cancel_all_timer()
        except Exception as e:
            log.warning(f"[netease_xiaoai] cancel_all_timer 失败: {e}")

    log.info(f"[netease_xiaoai] 播放 {name} - {artist} id={sid}")
    await xm.play_url(did=did, arg1=url)