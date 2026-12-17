# coding: utf-8
"""XiaoMusic 内置网易云音乐服务。

从 Xiaoai-Media-Box 的 internal/netease 移植并补齐：
- 扫码登录 / Cookie 登录 / 退出 / 账号信息 / 免费听权益
- 客户端身份（pc-client / android / ios / web）与音质级别配置（热生效）
- 多类型搜索（歌曲 / 歌单 / 歌手 / 专辑）、热搜、歌曲详情
- 歌单（含大歌单 trackIds 补齐）、专辑、歌手（详情 / 分页 / 专辑）
- 推荐歌单、个性化歌单、榜单、新碟上架、私人 FM、心动模式
- 我喜欢的音乐 / 收藏与取消收藏
- 歌词解析与翻译合并、单首/批量取流（含试听区间识别）

Cookie 与配置均保存在 <conf_path> 下，只保存在本机，不会随仓库或前端下发。
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import random
import re
import string
import time
import urllib.parse
from typing import Any

import requests
from Crypto.Cipher import AES
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad

log = logging.getLogger("netease")

BASE_URL = "https://music.163.com"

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

VALID_QUALITIES = (
    "standard",
    "higher",
    "exhigh",
    "lossless",
    "hires",
    "sky",
    "jyeffect",
    "jymaster",
)
FLAC_QUALITIES = ("lossless", "hires", "sky", "jyeffect", "jymaster")
VALID_IDENTITIES = ("pc-client", "android", "ios", "web")
DEFAULT_CONFIG = {
    "quality": "exhigh",
    "identity": "pc-client",
    "scrobble": True,
    "scrobble_min_seconds": 30,
}

# 与 Xiaoai-Media-Box internal/netease/wire.go 保持一致的身份表。
IDENTITIES: dict[str, dict[str, Any]] = {
    "web": {
        "headers": {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 "
                "Safari/537.36 Edg/124.0.0.0"
            ),
        },
        "cookies": {},
        "drop": ["os", "appver", "channel", "versioncode", "osver"],
    },
    "android": {
        "headers": {
            "User-Agent": (
                "NeteaseMusic/9.5.61.260802021928(9005061);"
                "Dalvik/2.1.0 (Linux; U; Android 12; HBN-AL00 Build/cd737a2.0)"
            ),
            "os": "android",
            "appver": "9.5.61",
            "channel": "default",
            "versioncode": "1004021",
            "osver": "12",
        },
        "cookies": {
            "os": "android",
            "appver": "9.5.61",
            "channel": "default",
            "versioncode": "1004021",
            "osver": "12",
        },
        "drop": [],
    },
    "ios": {
        "headers": {
            "User-Agent": "NeteaseMusic/9.0.65 (iPhone; iOS 17.4.1; Scale/3.00)",
            "os": "ios",
            "appver": "9.0.65",
            "osver": "17.4.1",
        },
        "cookies": {
            "os": "ios",
            "appver": "9.0.65",
            "osver": "17.4.1",
        },
        "drop": [],
    },
    "pc-client": {
        "headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 "
                "(KHTML, like Gecko)  NetEaseMusic/3.1.35.205293 "
                "Chrome/108.0.5359.215 Electron/22.3.27 Safari/537.36"
            ),
            "os": "pc",
            "appver": "3.1.35.205293",
            "channel": "netease",
        },
        "cookies": {
            "os": "pc",
            "appver": "3.1.35.205293",
            "channel": "netease",
        },
        "drop": [],
    },
}


# ---------------------------------------------------------------------------
# 配置与 Cookie 存取
# ---------------------------------------------------------------------------


def get_conf_dir() -> str:
    """返回 XiaoMusic 配置目录（绝对路径）。"""
    try:
        from xiaomusic.api.dependencies import config

        conf_path = getattr(config, "conf_path", None) or "conf"
    except Exception:
        conf_path = "conf"
    if not os.path.isabs(conf_path):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        conf_path = os.path.join(project_root, conf_path)
    return conf_path


def get_cookie_file() -> str:
    return os.path.join(get_conf_dir(), "netease_cookie.json")


def get_config_file() -> str:
    return os.path.join(get_conf_dir(), "netease_config.json")


def get_config() -> dict[str, Any]:
    """读取网易云播放设置，每次热读取，修改后无需重启。"""
    cfg = dict(DEFAULT_CONFIG)
    path = get_config_file()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                if data.get("quality") in VALID_QUALITIES:
                    cfg["quality"] = data["quality"]
                if data.get("identity") in VALID_IDENTITIES:
                    cfg["identity"] = data["identity"]
                if isinstance(data.get("scrobble"), bool):
                    cfg["scrobble"] = data["scrobble"]
                try:
                    sec = int(data.get("scrobble_min_seconds", cfg["scrobble_min_seconds"]))
                    if 1 <= sec <= 3600:
                        cfg["scrobble_min_seconds"] = sec
                except Exception:
                    pass
        except Exception as e:
            log.warning("读取网易云配置失败: %s", e)
    return cfg


def save_config(updates: dict[str, Any]) -> dict[str, Any]:
    """更新网易云播放设置并写入 netease_config.json。"""
    cfg = get_config()
    if "quality" in updates and updates["quality"] in VALID_QUALITIES:
        cfg["quality"] = updates["quality"]
    if "identity" in updates and updates["identity"] in VALID_IDENTITIES:
        cfg["identity"] = updates["identity"]
    if "scrobble" in updates:
        cfg["scrobble"] = bool(updates["scrobble"])
    if "scrobble_min_seconds" in updates:
        try:
            sec = int(updates["scrobble_min_seconds"])
            if 1 <= sec <= 3600:
                cfg["scrobble_min_seconds"] = sec
        except Exception:
            pass
    path = get_config_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    log.info(
        "网易云配置已保存: quality=%s identity=%s",
        cfg["quality"],
        cfg["identity"],
    )
    return cfg


def load_cookies() -> dict:
    path = get_cookie_file()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("cookies"), dict):
            data = data["cookies"]
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if v is not None}
    except Exception as e:
        log.warning("读取网易云 Cookie 失败: %s", e)
    return {}


def save_cookies(cookies: dict):
    path = get_cookie_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cookies, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.replace(tmp, path)
    log.info("网易云 Cookie 已保存，共 %d 项", len(cookies))


def clear_cookies():
    path = get_cookie_file()
    if os.path.exists(path):
        os.remove(path)
        log.info("网易云 Cookie 已清除")


# ---------------------------------------------------------------------------
# weapi / 身份层
# ---------------------------------------------------------------------------


def _aes_cbc_encrypt(data: bytes, key: bytes) -> bytes:
    cipher = AES.new(key, AES.MODE_CBC, AES_IV)
    return cipher.encrypt(pad(data, AES.block_size))


def weapi_params(payload: dict) -> dict:
    text = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    first = base64.b64encode(_aes_cbc_encrypt(text, PRESET_KEY))
    secret_key = "".join(
        random.choice(string.ascii_letters + string.digits) for _ in range(16)
    )
    params = base64.b64encode(
        _aes_cbc_encrypt(first, secret_key.encode("utf-8"))
    ).decode("ascii")
    reversed_key = secret_key[::-1].encode("utf-8")
    block = b"\x00" * (128 - len(reversed_key)) + reversed_key
    enc = pow(int.from_bytes(block, "big"), _RSA_KEY.e, _RSA_KEY.n)
    enc_sec_key = format(enc, "x").zfill(256)
    return {"params": params, "encSecKey": enc_sec_key}


def _identity_info(name: str | None) -> dict[str, Any]:
    if name not in IDENTITIES:
        name = "pc-client"
    return IDENTITIES[name]


def _build_cookie_header(cookies: dict, identity: str | None) -> str:
    """按身份表拼 Cookie：drop 删除，身份 Cookie 覆盖，同名只出现一次。"""
    ident = _identity_info(identity)
    merged = {str(k): str(v) for k, v in (cookies or {}).items()}
    for name in ident.get("drop", []):
        merged.pop(name, None)
    ordered: dict[str, str] = {}
    for k, v in (ident.get("cookies") or {}).items():
        ordered[str(k)] = str(v)
    for k in sorted(merged):
        if k not in ordered:
            ordered[k] = merged[k]
    return "; ".join(f"{k}={ordered[k]}" for k in ordered)


def _request_headers(identity: str | None, cookies: dict) -> dict:
    ident = _identity_info(identity)
    headers = {"Referer": f"{BASE_URL}/"}
    headers.update(ident.get("headers") or {})
    if not headers.get("User-Agent"):
        headers["User-Agent"] = "Mozilla/5.0"
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    cookie_header = _build_cookie_header(cookies, identity)
    if cookie_header:
        headers["Cookie"] = cookie_header
    return headers


def weapi_post(
    path: str,
    payload: dict,
    *,
    cookies: dict | None = None,
    use_cookies: bool = True,
    identity: str | None = None,
    timeout: int = 12,
) -> dict:
    """发送一个 weapi POST，返回 JSON。identity 未指定时使用当前配置身份。"""
    if identity is None:
        identity = get_config().get("identity") or "pc-client"
    if cookies is None and use_cookies:
        cookies = load_cookies()
    if cookies is None:
        cookies = {}
    data = dict(payload)
    if "csrf_token" not in data:
        data["csrf_token"] = cookies.get("__csrf", "")
    headers = _request_headers(identity, cookies)
    url = BASE_URL + path if path.startswith("/") else path
    resp = requests.post(
        url, data=weapi_params(data), headers=headers, timeout=timeout
    )
    resp.raise_for_status()
    try:
        return resp.json()
    except Exception:
        log.warning("网易云接口返回非 JSON: %s %s", path, resp.text[:200])
        raise


def post_plain(
    url: str,
    data: dict,
    *,
    cookies: dict | None = None,
    identity: str | None = None,
    timeout: int = 12,
) -> requests.Response:
    """发送明文表单 POST（例如免费听权益查询）。"""
    if identity is None:
        identity = get_config().get("identity") or "pc-client"
    if cookies is None:
        cookies = load_cookies()
    headers = _request_headers(identity, cookies)
    return requests.post(url, data=data, headers=headers, timeout=timeout)


# ---------------------------------------------------------------------------
# 数据归一化
# ---------------------------------------------------------------------------


def _format_track(song: dict) -> dict:
    sid = song.get("id") or song.get("songId") or song.get("song_id") or ""
    artists = song.get("artists") or song.get("ar") or []
    if not artists and song.get("artist"):
        artist = str(song.get("artist"))
    else:
        artist = " / ".join(
            str(a.get("name", "")) for a in artists if isinstance(a, dict) and a.get("name")
        )
    album_obj = song.get("album") or song.get("al") or {}
    if not isinstance(album_obj, dict):
        album_obj = {}
    title = song.get("name") or song.get("title") or ""
    album = album_obj.get("name") or song.get("albumName") or ""
    artwork = (
        album_obj.get("picUrl")
        or song.get("picUrl")
        or song.get("cover")
        or song.get("artwork")
        or ""
    )
    duration = song.get("duration") or song.get("dt") or song.get("duration_ms") or 0
    return {
        "id": str(sid),
        "song_id": str(sid),
        "netease_id": str(sid),
        "title": title,
        "name": title,
        "artist": artist,
        "artists": artist,
        "album": album,
        "artwork": artwork,
        "cover": artwork,
        "duration": duration,
        "duration_ms": duration,
        "platform": "netease",
        "source": "netease",
        "type": "netease",
    }


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        if isinstance(v, str):
            return int(float(v))
        return int(v)
    except Exception:
        return default


def _parse_cookie_string(cookie_str: str) -> dict:
    cookies = {}
    if not cookie_str:
        return cookies
    for part in cookie_str.replace("\n", ";").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k, v = k.strip(), v.strip()
        if not k:
            continue
        # 忽略从浏览器复制的 Cookie 属性
        if k.lower() in ("path", "domain", "expires", "max-age", "samesite", "secure", "httponly"):
            continue
        cookies[k] = v
    return cookies


# ---------------------------------------------------------------------------
# 登录 / 账号
# ---------------------------------------------------------------------------


def _qr_weapi_post(
    path: str, payload: dict, *, with_strategy: bool = False, timeout: int = 12
) -> dict:
    """扫码登录专用请求。

    对齐原项目使用的 netease-music LoginQRService：
    - UA 用 PC 浏览器 UA，不带移动端 os/appver header
    - GetKey 不注入策略 Cookie；CheckQR 注入 os=pc 与 NMTID=some_random_id_from_strategy
    """
    cookies = load_cookies()
    if with_strategy:
        cookies["os"] = "pc"
        cookies["NMTID"] = "some_random_id_from_strategy"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 "
            "Safari/537.36"
        ),
        "Referer": f"{BASE_URL}/",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={cookies[k]}" for k in sorted(cookies))
    resp = requests.post(
        BASE_URL + path, data=weapi_params(payload), headers=headers, timeout=timeout
    )
    resp.raise_for_status()
    data = resp.json()

    # 对齐原项目 http.Client 的 CookieJar 行为：把响应 Set-Cookie 收集回本地 jar，
    # 后续轮询 / 登录校验会继续携带网易云下发的设备与风控 Cookie。
    changed = False
    for c in resp.cookies:
        if c.name and c.value is not None:
            cookies[c.name] = c.value
            changed = True
    if changed:
        save_cookies(cookies)
    return data


def _ensure_qr_device_cookie() -> tuple[dict, str]:
    """准备并持久化 sDeviceId，让 GetKey / CheckQR 使用同一个设备 ID。

    原项目中 sDeviceId 存在全局 CookieJar 里（会随登录 Cookie 一起持久化）；
    这里显式保存到 netease_cookie.json，避免每次生成 chainId 都用新随机值。
    """
    cookies = load_cookies()
    s_device_id = str(cookies.get("sDeviceId") or "")
    if not s_device_id:
        s_device_id = "".join(random.choice("0123456789ABCDEF") for _ in range(52))
        cookies["sDeviceId"] = s_device_id
        save_cookies(cookies)
    return cookies, s_device_id


def _generate_chain_id(cookies: dict) -> str:
    s_device_id = str(cookies.get("sDeviceId") or "")
    if not s_device_id:
        s_device_id = "".join(random.choice("0123456789ABCDEF") for _ in range(52))
    return f"v1_{s_device_id}_web_login_{int(time.time() * 1000)}"


def get_qr_key() -> dict:
    """申请网易云登录二维码（对齐 musicfox LoginQRService.GetKey）。"""
    from qrcode.main import QRCode

    cookies, _s_device_id = _ensure_qr_device_cookie()
    chain_id = _generate_chain_id(cookies)
    data = _qr_weapi_post(
        "/weapi/login/qrcode/unikey",
        {
            "type": 1,
            "noCheckToken": True,
        },
        with_strategy=False,
        timeout=12,
    )
    code = data.get("code")
    unikey = data.get("unikey") or ""
    if _safe_int(code) != 200 or not unikey:
        raise RuntimeError(
            f"二维码申请失败 code={code} msg={data.get('message', '')}"
        )
    qr_url = (
        f"http://music.163.com/login?codekey={urllib.parse.quote(unikey)}"
        f"&chainId={urllib.parse.quote(chain_id)}"
    )
    qr = QRCode(version=1, box_size=8, border=2)
    qr.add_data(qr_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return {
        "unikey": unikey,
        "qr_url": qr_url,
        "chain_id": chain_id,
        "qr_image": f"data:image/png;base64,{b64}",
        "expire_seconds": 240,
    }


def check_qr_login(unikey: str) -> dict:
    data = _qr_weapi_post(
        "/weapi/login/qrcode/client/login",
        {
            "type": 1,
            "noCheckToken": True,
            "key": unikey,
        },
        with_strategy=True,
        timeout=12,
    )
    code = data.get("code")
    message = data.get("message", "")
    if _safe_int(code) != 801:
        log.info("网易云扫码轮询: unikey=%s code=%s message=%s", unikey, code, message)
    result = {
        "success": True,
        "code": code,
        "message": message,
        "logged_in": False,
    }
    if _safe_int(code) == 803:
        cookies = _parse_cookie_string(data.get("cookie", ""))
        if not cookies.get("MUSIC_U"):
            result.update(success=False, message="登录成功但未拿到 MUSIC_U")
            return result
        # 保留当前扫码会话的 sDeviceId，其余旧凭据先清再写，避免换号时混入上一账号
        old_cookies = load_cookies()
        device_id = old_cookies.get("sDeviceId")
        if device_id and not cookies.get("sDeviceId"):
            cookies["sDeviceId"] = device_id
        clear_cookies()
        save_cookies(cookies)
        result["logged_in"] = True
        result["message"] = "登录成功"
        account = get_account()
        if account:
            result["account"] = account
        else:
            result["success"] = False
            result["logged_in"] = False
            result["message"] = "Cookie 已保存但账号校验失败"
            clear_cookies()
    return result


def login_with_cookie(cookie_str: str) -> dict:
    """使用浏览器/客户端复制的 Cookie 字符串登录网易云。"""
    cookies = _parse_cookie_string(cookie_str or "")
    if not cookies.get("MUSIC_U"):
        return {"success": False, "message": "Cookie 中缺少 MUSIC_U"}
    old = load_cookies()
    clear_cookies()
    save_cookies(cookies)
    account = get_account()
    if not account:
        clear_cookies()
        if old:
            save_cookies(old)
        return {"success": False, "message": "Cookie 校验失败，请确认已登录且未过期"}
    log.info("网易云 Cookie 登录成功: %s", account.get("nickname", ""))
    return {"success": True, "logged_in": True, "account": account}


def get_account() -> dict | None:
    cookies = load_cookies()
    if not cookies.get("MUSIC_U"):
        return None
    try:
        data = weapi_post(
            "/weapi/w/nuser/account/get",
            {"csrf_token": cookies.get("__csrf", "")},
            cookies=cookies,
        )
    except Exception as e:
        log.warning("获取网易云账号信息失败: %s", e)
        return None
    profile = data.get("profile") or {}
    uid = profile.get("userId")
    if not uid:
        return None
    return {
        "userId": uid,
        "uid": uid,
        "nickname": profile.get("nickname") or "",
        "avatarUrl": profile.get("avatarUrl") or "",
        "vipType": profile.get("vipType", 0),
    }


def get_status() -> dict:
    cookies = load_cookies()
    if not cookies.get("MUSIC_U"):
        return {"logged_in": False, "account": None, "config": get_config()}
    account = get_account()
    if not account:
        return {
            "logged_in": False,
            "account": None,
            "expired": True,
            "config": get_config(),
        }
    return {"logged_in": True, "account": account, "config": get_config()}


# ---------------------------------------------------------------------------
# 搜索 / 热搜 / 歌曲详情
# ---------------------------------------------------------------------------


def search_songs(keyword: str, limit: int = 30, offset: int = 0) -> dict:
    """歌曲搜索：匿名请求（不带账号 Cookie），避免登录态被网易云 405 风控；失败回退旧 web 接口。"""
    try:
        data = weapi_post(
            "/weapi/search/get",
            {
                "s": keyword,
                "type": 1,
                "limit": limit,
                "offset": offset,
                "total": True,
            },
            cookies={},
        )
        code = data.get("code")
        if code is not None and code != 200:
            msg = data.get("message") or data.get("msg") or ""
            raise RuntimeError(f"网易云接口返回 {code}: {msg}")
        result = data.get("result") or {}
        songs = result.get("songs") or []
        return {
            "success": True,
            "data": [_format_track(s) for s in songs],
            "tracks": [_format_track(s) for s in songs],
            "total": _safe_int(result.get("songCount"), len(songs)),
            "platform": "netease",
        }
    except Exception as e:
        if "网易云接口返回" in str(e):
            log.warning("netease search blocked: %s", e)
            return {"success": False, "error": str(e), "data": [], "tracks": [], "total": 0}
        log.warning("weapi 搜索失败，回退旧接口: %s", e)
        resp = requests.get(
            f"{BASE_URL}/api/search/get/web",
            params={"s": keyword, "type": 1, "limit": limit, "offset": offset},
            headers={"User-Agent": "Mozilla/5.0", "Referer": f"{BASE_URL}/"},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        result = data.get("result") or {}
        songs = result.get("songs") or []
        return {
            "success": True,
            "data": [_format_track(s) for s in songs],
            "tracks": [_format_track(s) for s in songs],
            "total": _safe_int(result.get("songCount"), len(songs)),
            "platform": "netease",
        }


def search_type(
    keyword: str, typ: str = "song", limit: int = 20, offset: int = 0
) -> dict:
    """多类型搜索：song / playlist / artist / album。"""
    type_map = {"song": 1, "playlist": 1000, "artist": 100, "album": 10}
    if typ not in type_map:
        return {"success": False, "error": f"不支持的搜索类型 {typ}"}
    if typ == "song":
        return search_songs(keyword, limit=limit, offset=offset)
    cookies = load_cookies()
    data = weapi_post(
        "/weapi/search/get",
        {
            "s": keyword,
            "type": type_map[typ],
            "limit": limit,
            "offset": offset,
            "total": True,
        },
        cookies=cookies,
    )
    result = data.get("result") or {}
    if typ == "playlist":
        items = []
        for p in result.get("playlists") or []:
            items.append(
                {
                    "id": str(p.get("id")),
                    "name": p.get("name") or "",
                    "cover": p.get("coverImgUrl") or p.get("picUrl") or "",
                    "cover_url": p.get("coverImgUrl") or p.get("picUrl") or "",
                    "playCount": p.get("playCount") or 0,
                    "play_count": p.get("playCount") or 0,
                    "trackCount": p.get("trackCount") or 0,
                    "track_count": p.get("trackCount") or 0,
                    "creator": (p.get("creator") or {}).get("nickname", ""),
                }
            )
        return {
            "success": True,
            "type": "playlist",
            "data": items,
            "playlists": items,
            "total": _safe_int(result.get("playlistCount"), len(items)),
        }
    if typ == "artist":
        items = []
        for a in result.get("artists") or []:
            items.append(
                {
                    "id": str(a.get("id")),
                    "name": a.get("name") or "",
                    "pic_url": a.get("picUrl") or "",
                    "cover": a.get("picUrl") or "",
                    "alias": a.get("alias") or [],
                    "music_size": a.get("musicSize") or 0,
                    "album_size": a.get("albumSize") or 0,
                }
            )
        return {
            "success": True,
            "type": "artist",
            "data": items,
            "artists": items,
            "total": _safe_int(result.get("artistCount"), len(items)),
        }
    # album
    items = []
    for a in result.get("albums") or []:
        artist_obj = a.get("artist") or {}
        artist_name = artist_obj.get("name", "") if isinstance(artist_obj, dict) else ""
        if not artist_name:
            artist_name = "/".join(
                x.get("name", "")
                for x in (a.get("artists") or [])
                if isinstance(x, dict) and x.get("name")
            )
        pic = a.get("picUrl") or ""
        items.append(
            {
                "id": str(a.get("id")),
                "name": a.get("name") or "",
                "artist": artist_name,
                "pic_url": pic,
                "cover": pic,
                "songs_count": a.get("songsCount") or a.get("size") or 0,
                "publish_time": a.get("publishTime") or 0,
            }
        )
    return {
        "success": True,
        "type": "album",
        "data": items,
        "albums": items,
        "total": _safe_int(result.get("albumCount"), len(items)),
    }


def get_hot_searches() -> list:
    cookies = load_cookies()
    data = weapi_post("/weapi/search/hot", {"type": 1111}, cookies=cookies)
    hots = ((data.get("result") or {}).get("hots")) or []
    return [x.get("first", "") for x in hots if x.get("first")]


def get_song_detail(ids: list) -> list:
    clean = []
    for x in ids:
        try:
            clean.append(int(x))
        except Exception:
            pass
    if not clean:
        return []
    out: dict[int, dict] = {}
    for start in range(0, len(clean), 500):
        batch = clean[start : start + 500]
        payload = {
            "c": json.dumps([{"id": i} for i in batch], separators=(",", ":")),
            "ids": json.dumps(batch, separators=(",", ":")),
        }
        data = weapi_post("/weapi/v3/song/detail", payload, cookies=load_cookies())
        for song in data.get("songs") or []:
            t = _format_track(song)
            out[_safe_int(t["id"])] = t
    return [out[i] for i in clean if i in out]


# ---------------------------------------------------------------------------
# 歌单 / 专辑 / 歌手
# ---------------------------------------------------------------------------


def get_playlist_detail(playlist_id: str) -> dict:
    cookies = load_cookies()
    data = weapi_post(
        "/weapi/v3/playlist/detail",
        {"id": str(playlist_id), "n": 100000, "s": 8},
        cookies=cookies,
    )
    playlist = data.get("playlist") or {}
    tracks = playlist.get("tracks") or []
    track_ids = [
        _safe_int(x.get("id"))
        for x in (playlist.get("trackIds") or [])
        if isinstance(x, dict) and x.get("id")
    ]
    # 大歌单 tracks 会被截断，按 trackIds 分批补歌曲详情
    if track_ids and len(tracks) < len(track_ids):
        by_id = {_safe_int(_format_track(s)["id"]): _format_track(s) for s in tracks}
        missing = [i for i in track_ids if i not in by_id]
        for start in range(0, len(missing), 500):
            part = get_song_detail(missing[start : start + 500])
            for t in part:
                by_id[_safe_int(t["id"])] = t
        tracks = [by_id[i] for i in track_ids if i in by_id]
    formatted = [_format_track(s) for s in tracks]
    creator = playlist.get("creator") or {}
    return {
        "success": True,
        "id": str(playlist.get("id") or playlist_id),
        "name": playlist.get("name", ""),
        "cover": playlist.get("coverImgUrl", ""),
        "description": playlist.get("description") or "",
        "creator": {
            "userId": creator.get("userId"),
            "nickname": creator.get("nickname", ""),
            "avatarUrl": creator.get("avatarUrl", ""),
        },
        "playCount": playlist.get("playCount", 0),
        "trackCount": playlist.get("trackCount", len(formatted)),
        "data": formatted,
        "tracks": formatted,
    }


def get_album_detail(album_id: str) -> dict:
    data = weapi_post(
        f"/weapi/v1/album/{album_id}", {}, cookies=load_cookies()
    )
    album = data.get("album") or {}
    songs = data.get("songs") or album.get("songs") or []
    artist_obj = album.get("artist") or {}
    artist_name = artist_obj.get("name", "") if isinstance(artist_obj, dict) else ""
    if not artist_name:
        artist_name = "/".join(
            a.get("name", "")
            for a in (album.get("artists") or [])
            if isinstance(a, dict) and a.get("name")
        )
    formatted = [_format_track(s) for s in songs]
    return {
        "success": True,
        "id": str(album.get("id") or album_id),
        "name": album.get("name", ""),
        "cover": album.get("picUrl", ""),
        "artist": artist_name,
        "publishTime": album.get("publishTime", 0),
        "trackCount": len(formatted),
        "data": formatted,
        "tracks": formatted,
    }


def get_artist_page(artist_id: str) -> dict:
    data = weapi_post(
        f"/weapi/v1/artist/{artist_id}", {}, cookies=load_cookies()
    )
    artist = data.get("artist") or {}
    if not artist.get("id") and not artist.get("name"):
        raise RuntimeError("歌手详情响应里没有 artist")
    hot_songs = data.get("hotSongs") or []
    tracks = [_format_track(s) for s in hot_songs]
    albums: list = []
    try:
        albums = get_artist_albums(artist_id)
    except Exception as e:
        log.warning("获取歌手专辑失败: %s", e)
    return {
        "success": True,
        "id": str(artist.get("id") or artist_id),
        "name": artist.get("name", ""),
        "cover": artist.get("picUrl", ""),
        "artist": {
            "id": str(artist.get("id") or artist_id),
            "name": artist.get("name", ""),
            "pic_url": artist.get("picUrl", ""),
            "alias": artist.get("alias") or [],
            "desc": artist.get("briefDesc") or "",
            "music_size": _safe_int(artist.get("musicSize")),
            "album_size": _safe_int(artist.get("albumSize")),
        },
        "data": tracks,
        "tracks": tracks,
        "albums": albums,
    }


def get_artist_songs(
    artist_id: str, offset: int = 0, limit: int = 50, order: str = "hot"
) -> dict:
    try:
        limit = max(1, min(int(limit), 50))
    except Exception:
        limit = 50
    try:
        offset = max(0, int(offset))
    except Exception:
        offset = 0
    if order != "time":
        order = "hot"
    payload = {
        "id": str(artist_id),
        "offset": str(offset),
        "limit": str(limit),
        "order": order,
    }
    last_err = None
    data = None
    for path in (f"/weapi/v1/artist/songs", "/weapi/v1/artist/songs"):
        try:
            data = weapi_post(path, payload, cookies=load_cookies())
            if data:
                break
        except Exception as e:
            last_err = e
    if data is None:
        # 某些版本使用 /api/v1/artist/songs（同样走 weapi 加密）
        data = weapi_post(
            "/api/v1/artist/songs", payload, cookies=load_cookies()
        )
    songs = data.get("songs") or []
    tracks = [_format_track(s) for s in songs]
    return {
        "success": True,
        "data": tracks,
        "tracks": tracks,
        "more": bool(data.get("more")),
        "total": data.get("total"),
    }


def get_artist_albums(artist_id: str) -> list:
    data = weapi_post(
        f"/weapi/artist/albums/{artist_id}",
        {"limit": "50", "offset": "0"},
        cookies=load_cookies(),
    )
    albums = data.get("hotAlbums") or []
    out = []
    for a in albums:
        if not a.get("id") or not a.get("name"):
            continue
        artist_obj = a.get("artist") or {}
        artist_name = artist_obj.get("name", "") if isinstance(artist_obj, dict) else ""
        if not artist_name:
            artist_name = "/".join(
                x.get("name", "")
                for x in (a.get("artists") or [])
                if isinstance(x, dict) and x.get("name")
            )
        out.append(
            {
                "id": str(a.get("id")),
                "name": a.get("name", ""),
                "pic_url": a.get("picUrl", ""),
                "cover": a.get("picUrl", ""),
                "artist": artist_name,
                "publish_time": a.get("publishTime", 0),
            }
        )
    return out


# ---------------------------------------------------------------------------
# 推荐 / 榜单 / 新碟 / FM / 心动
# ---------------------------------------------------------------------------


def get_toplist() -> list:
    data = weapi_post("/weapi/toplist", {}, cookies=load_cookies())
    items = data.get("list") or []
    return [
        {
            "id": str(x.get("id")),
            "name": x.get("name", ""),
            "cover": x.get("coverImgUrl", ""),
            "updateFrequency": x.get("updateFrequency", ""),
            "trackCount": x.get("trackCount", 0),
            "playCount": x.get("playCount", 0),
        }
        for x in items
        if x.get("id")
    ]


def get_personalized_playlists(limit: int = 12) -> list:
    cookies = load_cookies()
    data = weapi_post(
        "/weapi/personalized/playlist",
        {"limit": limit, "offset": 0, "total": True, "n": 1000},
        cookies=cookies,
    )
    items = data.get("result") or []
    out = []
    for x in items:
        if not x.get("id"):
            continue
        cover = x.get("picUrl") or x.get("coverImgUrl") or ""
        out.append(
            {
                "id": str(x.get("id")),
                "name": x.get("name", ""),
                "cover": cover,
                "pic_url": cover,
                "playCount": x.get("playCount", 0),
                "play_count": x.get("playCount", 0),
                "trackCount": x.get("trackCount", 0),
                "track_count": x.get("trackCount", 0),
                "copywriter": x.get("copywriter", ""),
            }
        )
    return out


def get_recommend_playlists(limit: int = 12) -> dict:
    """登录态每日推荐歌单；未登录/失败时降级到全局个性化歌单。"""
    try:
        data = weapi_post(
            "/weapi/v1/discovery/recommend/resource",
            {},
            cookies=load_cookies(),
            timeout=12,
        )
        items = data.get("recommend") or []
        out = []
        for x in items:
            if not x.get("id"):
                continue
            cover = x.get("picUrl") or x.get("coverImgUrl") or ""
            out.append(
                {
                    "id": str(x.get("id")),
                    "name": x.get("name", ""),
                    "cover": cover,
                    "pic_url": cover,
                    "playCount": x.get("playcount") or x.get("playCount") or 0,
                    "play_count": x.get("playcount") or x.get("playCount") or 0,
                    "trackCount": x.get("trackCount") or 0,
                    "track_count": x.get("trackCount") or 0,
                    "copywriter": x.get("copywriter", ""),
                }
            )
        if out:
            return {"success": True, "source": "recommend", "data": out[:limit]}
    except Exception as e:
        log.warning("获取登录态推荐歌单失败，降级个性化: %s", e)
    fallback = get_personalized_playlists(limit)
    return {"success": True, "source": "personalized", "data": fallback}


def get_daily_songs() -> dict:
    cookies = load_cookies()
    if not cookies.get("MUSIC_U"):
        return {"success": False, "error": "请先扫码登录网易云", "data": []}
    data = weapi_post(
        "/weapi/v3/discovery/recommend/songs", {}, cookies=cookies
    )
    songs = ((data.get("data") or {}).get("dailySongs")) or []
    tracks = [_format_track(s) for s in songs]
    return {"success": True, "data": tracks, "tracks": tracks}


def get_new_albums() -> list:
    data = weapi_post(
        "/weapi/album/new",
        {"area": "ALL", "limit": 30, "offset": 0},
        cookies=load_cookies(),
    )
    albums = data.get("albums") or []
    out = []
    for a in albums:
        if not a.get("id"):
            continue
        artist_obj = a.get("artist") or {}
        artist_name = artist_obj.get("name", "") if isinstance(artist_obj, dict) else ""
        if not artist_name:
            artist_name = "/".join(
                x.get("name", "")
                for x in (a.get("artists") or [])
                if isinstance(x, dict) and x.get("name")
            )
        pic = a.get("picUrl", "")
        out.append(
            {
                "id": str(a.get("id")),
                "name": a.get("name", ""),
                "pic_url": pic,
                "cover": pic,
                "artist": artist_name,
                "publish_time": a.get("publishTime", 0),
            }
        )
    return out


def get_fm() -> list:
    cookies = load_cookies()
    if not cookies.get("MUSIC_U"):
        return []
    try:
        data = weapi_post("/weapi/v1/radio/get", {}, cookies=cookies)
    except Exception as e:
        log.warning("获取私人 FM 失败: %s", e)
        return []
    items = data.get("data") or []
    out = []
    for item in items:
        main = item.get("mainSong") if isinstance(item, dict) else None
        song = main if isinstance(main, dict) else item
        if not isinstance(song, dict) or not song.get("id"):
            continue
        out.append(_format_track(song))
    return out


def get_hotmode(seed_song_id: str, playlist_id: str = "") -> dict:
    payload = {
        "songId": str(seed_song_id),
        "type": "fromPlayOne",
        "playlistId": str(playlist_id or ""),
        "startMusicId": str(seed_song_id),
        "count": "200",
    }
    data = weapi_post(
        "/weapi/playmode/intelligence/list", payload, cookies=load_cookies()
    )
    code = _safe_int(data.get("code"), 0)
    if code not in (200, 0):
        return {
            "success": False,
            "error": f"心动模式失败 code={code}",
            "data": [],
        }
    out = []
    seen = set()
    for item in data.get("data") or []:
        song = item.get("songInfo") or {}
        privilege = song.get("privilege") or {}
        st = _safe_int(privilege.get("st"), 0)
        sid = song.get("id")
        if not sid or sid in seen or st < 0:
            continue
        seen.add(sid)
        out.append(_format_track(song))
    return {"success": True, "data": out, "tracks": out}


# ---------------------------------------------------------------------------
# 账号歌单 / 喜欢
# ---------------------------------------------------------------------------


def get_user_playlists(uid: str | None = None) -> list:
    if not uid:
        account = get_account()
        if not account:
            raise RuntimeError("请先登录网易云")
        uid = str(account.get("userId"))
    data = weapi_post(
        "/weapi/user/playlist",
        {"uid": str(uid), "limit": "1000", "offset": "0"},
        cookies=load_cookies(),
    )
    out = []
    for p in data.get("playlist") or []:
        if not p.get("id"):
            continue
        out.append(
            {
                "id": str(p.get("id")),
                "name": p.get("name", ""),
                "cover": p.get("coverImgUrl", ""),
                "trackCount": p.get("trackCount", 0),
                "track_count": p.get("trackCount", 0),
                "playCount": p.get("playCount", 0),
                "play_count": p.get("playCount", 0),
                "specialType": p.get("specialType", 0),
                "special_type": p.get("specialType", 0),
                "subscribed": p.get("subscribed", False),
            }
        )
    return out


def get_liked_playlist_id(uid: str | None = None) -> str:
    for p in get_user_playlists(uid):
        if _safe_int(p.get("specialType")) == 5:
            return str(p.get("id"))
    raise RuntimeError("没找到「我喜欢的音乐」歌单")


def get_liked_ids(uid: str | None = None) -> list:
    if not uid:
        account = get_account()
        if not account:
            raise RuntimeError("请先登录网易云")
        uid = str(account.get("userId"))
    data = weapi_post(
        "/weapi/song/like/get",
        {"uid": str(uid)},
        cookies=load_cookies(),
        identity="pc-client",
    )
    code = _safe_int(data.get("code"), 0)
    if code not in (200, 0):
        raise RuntimeError(f"喜欢列表失败 code={code}")
    return [str(x) for x in (data.get("ids") or [])]


def like_song(song_id: str, like: bool = True) -> dict:
    cookies = load_cookies()
    if not cookies.get("MUSIC_U"):
        return {"success": False, "error": "请先登录网易云"}
    data = weapi_post(
        "/weapi/radio/like",
        {
            "alg": "itembased",
            "trackId": str(song_id),
            "like": "true" if like else "false",
            "time": "3",
        },
        cookies=cookies,
        identity="pc-client",
    )
    code = _safe_int(data.get("code"), 0)
    if code not in (200, 0):
        return {"success": False, "error": f"收藏失败 code={code}"}
    return {"success": True, "song_id": str(song_id), "liked": bool(like)}


# ---------------------------------------------------------------------------
# 歌词 / 取流 / 权益
# ---------------------------------------------------------------------------


def parse_lrc(text: str) -> list:
    """解析 LRC，返回 [{t_ms, text}]，一行可有多个时间戳。"""
    if not text or not text.strip():
        return []
    stamp_re = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
    out = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        stamps = []
        pos = 0
        while True:
            m = stamp_re.match(line, pos)
            if not m:
                break
            mm = int(m.group(1))
            sec = int(m.group(2))
            frac = m.group(3) or ""
            if len(frac) == 3:
                ms = int(frac)
            elif len(frac) == 2:
                ms = int(frac) * 10
            elif len(frac) == 1:
                ms = int(frac) * 100
            else:
                ms = 0
            stamps.append(mm * 60000 + sec * 1000 + ms)
            pos = m.end()
        lyric_text = line[pos:].strip()
        if not stamps or not lyric_text:
            continue
        for t in stamps:
            out.append({"t_ms": t, "text": lyric_text})
    out.sort(key=lambda x: x["t_ms"])
    return out


def get_lyric(song_id) -> dict:
    cookies = load_cookies()
    data = weapi_post(
        "/weapi/song/lyric",
        {"id": int(song_id), "lv": 1, "kv": 1, "tv": -1},
        cookies=cookies,
    )
    lrc = ((data.get("lrc") or {}).get("lyric")) or ""
    tlyric = ((data.get("tlyric") or {}).get("lyric")) or ""
    lines = parse_lrc(lrc)
    tr = parse_lrc(tlyric)
    if tr and lines:
        by_t = {x["t_ms"]: x["text"] for x in tr}
        for line in lines:
            trans = by_t.get(line["t_ms"])
            if trans and trans != line["text"]:
                line["text"] = f"{line['text']} / {trans}"
    return {
        "success": True,
        "rawLrc": lrc,
        "tlyric": tlyric,
        "lines": lines,
    }


def get_song_url_info(ids: list, quality: str | None = None) -> dict:
    """批量取直链与可播区间，返回 {song_id: info}。"""
    cfg = get_config()
    quality = quality if quality in VALID_QUALITIES else cfg.get("quality", "exhigh")
    identity = cfg.get("identity", "pc-client")
    encode = "flac" if quality in FLAC_QUALITIES else "mp3"
    cookies = load_cookies()
    clean = []
    for x in ids:
        try:
            clean.append(int(x))
        except Exception:
            pass
    out: dict[str, dict] = {}
    for start in range(0, len(clean), 20):
        batch = clean[start : start + 20]
        data = weapi_post(
            "/weapi/song/enhance/player/url/v1",
            {
                "ids": json.dumps(batch, separators=(",", ":")),
                "level": quality,
                "encodeType": encode,
            },
            cookies=cookies,
            identity=identity,
            timeout=15,
        )
        for item in data.get("data") or []:
            url = item.get("url") or ""
            if not url:
                continue
            free_trial = item.get("freeTrialInfo") or {}
            start_ms = _safe_int(free_trial.get("start")) * 1000 if free_trial else 0
            end_ms = _safe_int(free_trial.get("end")) * 1000 if free_trial else 0
            out[str(item.get("id"))] = {
                "id": str(item.get("id")),
                "url": url,
                "expi": item.get("expi") or 0,
                "clip_ms": item.get("time") or 0,
                "br": item.get("br") or 0,
                "level": item.get("level") or "",
                "code": item.get("code"),
                "trial_start_ms": start_ms,
                "trial_end_ms": end_ms,
                "is_trial": bool(end_ms > 0),
            }
    return out


def get_song_url(song_id, quality: str | None = None) -> tuple[str, str]:
    """返回 (url, 说明)。只有试听片段或没有版权时 url 为空。"""
    cookies = load_cookies()
    if not cookies.get("MUSIC_U"):
        return "", "缺少网易云 Cookie"
    info = get_song_url_info([song_id], quality=quality).get(str(song_id))
    if not info:
        return "", "无可用直链（版权/VIP 限制）"
    if info.get("is_trial"):
        return "", "仅试听片段"
    return info["url"], (
        f"ok(code={info.get('code')}, br={info.get('br')}, "
        f"level={info.get('level')}, identity={get_config().get('identity')})"
    )


def get_listening_rights() -> dict:
    """查询「看广告免费听」剩余权益（纯查询，不领取）。"""
    cookies = load_cookies()
    if not cookies.get("MUSIC_U"):
        return {"success": False, "error": "请先登录网易云"}
    resp = post_plain(
        f"{BASE_URL}/api/ad/homepage/free/tab/extend/v2",
        {"entrance": "FREE_LISTEN_RN"},
        cookies=cookies,
    )
    if resp.status_code != 200:
        return {
            "success": False,
            "error": f"权益查询 HTTP {resp.status_code}",
        }
    if not resp.text:
        return {"success": False, "error": "权益查询返回空响应"}
    data = resp.json()
    code = _safe_int(data.get("code"), 0)
    if code != 200:
        return {"success": False, "error": f"权益查询失败 code={code}"}
    item = data.get("data") or {}
    return {
        "success": True,
        "remaining_ms": _safe_int(item.get("rightsRemainingTime")),
        "title": item.get("title") or "",
        "action_title": item.get("actionTitle") or "",
        "status": item.get("status") or "",
        "upper_limit": bool(item.get("rightsUpperLimit")),
    }