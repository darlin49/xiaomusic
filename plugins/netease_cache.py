#coding: utf-8
"""XiaoMusic 插件：把网易云音乐缓存 (.uc) 解密导出为 FLAC，并加入本地音乐库.

原理：网易云音乐缓存文件逐字节 XOR 0xA3 即得到原始 FLAC 音频（只读快照，不修改缓存目录）。
导出目录默认为 <music_path>/网易云缓存，导出后自动刷新 XiaoMusic 播放列表，
在 XiaoMusic 中会多出一个名为「网易云缓存」的文件夹歌单。

用法（通过 XiaoMusic 自定义口令或 /cmd 接口触发）：
    导入网易云缓存                       -> exec#netease_cache()          仅导入完整音频
    exec#netease_cache(True)            -> 连未缓存完整的片段也一起导出
    exec#netease_cache(False, "缓存目录", "输出目录", False)  -> 自定义路径并关闭语音播报

注意：插件函数名必须与文件名相同（netease_cache.py -> netease_cache）。
"""

import asyncio
import json
import logging
import os
import shutil
import struct
import subprocess
import time

import requests

# 默认的网易云音乐 PC 端缓存目录
DEFAULT_CACHE_DIR = r"D:\28179\AppData\Local\Temp\music\Cache"
# 导出到音乐库下的子目录名（XiaoMusic 会把每个子目录识别为一个文件夹歌单）
OUT_SUB_DIR = "网易云缓存"
# 记录 歌曲ID -> 导出文件名，避免重复运行产生重复文件
MANIFEST_NAME = "netease_cache_manifest.json"

KEY = 0xA3
CHUNK = 1024 * 1024
XOR_TABLE = bytes(i ^ KEY for i in range(256))
HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://music.163.com/",
}


def _get_log():
    try:
        return log  # noqa: F821  (PluginManager 注入的全局变量)
    except NameError:
        return logging.getLogger("netease_cache")


def _decrypt_file(src, dst):
    """逐字节 XOR 0xA3 解密（用 bytes.translate 加速），读取时与网易云客户端共享只读。"""
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while True:
            buf = fin.read(CHUNK)
            if not buf:
                break
            fout.write(buf.translate(XOR_TABLE))


def _decrypt_stable(src, dst, retries=3):
    """解密时检测源文件是否在写入中发生变化，变化则重试，保证拿到一致的快照。"""
    for _ in range(retries):
        st1 = os.stat(src)
        _decrypt_file(src, dst)
        st2 = os.stat(src)
        if st1.st_size == st2.st_size and st1.st_mtime_ns == st2.st_mtime_ns:
            return
        time.sleep(0.3)
    # 多次仍变化，使用最后一次结果（文件仍在被客户端持续写入，只能尽量接近）


def _parse_flac_streaminfo(path):
    """读取 FLAC 头，返回 {sample_rate, bits, channels, duration}；不是 FLAC 返回 None。"""
    try:
        with open(path, "rb") as f:
            head = f.read(4)
            if head != b"fLaC":
                return None
            hdr = f.read(4)
            if len(hdr) < 4:
                return None
            length = int.from_bytes(hdr[1:4], "big")
            block = f.read(length)
        if len(block) < 18:
            return None
        x = int.from_bytes(block[10:18], "big")
        sr = x >> 44
        channels = ((x >> 41) & 0x7) + 1
        bits = ((x >> 36) & 0x1F) + 1
        total = x & ((1 << 36) - 1)
        return {
            "sample_rate": sr,
            "channels": channels,
            "bits": bits,
            "duration": total / sr if sr else 0,
        }
    except OSError:
        return None


def _find_ffmpeg():
    """定位 ffmpeg，用于校验 FLAC 是否能完整解码。"""
    candidates = []
    try:
        loc = xiaomusic.config.ffmpeg_location  # noqa: F821
        if loc:
            if os.path.isfile(loc):
                candidates.append(loc)
            candidates.append(os.path.join(loc, "ffmpeg.exe"))
            candidates.append(os.path.join(loc, "ffmpeg"))
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if found:
        candidates.append(found)
    for p in candidates:
        if p and os.path.isfile(p):
            return os.path.abspath(p)
    return None


def _check_decodable(ffmpeg, path, timeout=180):
    """用 ffmpeg 完整解码一遍，无报错视为完整音频。返回 (是否完整, 错误摘要)。"""
    if not ffmpeg:
        return True, "no ffmpeg"
    try:
        r = subprocess.run(
            [ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-i", path, "-f", "null", "-"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        if not err:
            return True, ""
        lines = [ln.strip() for ln in err.splitlines() if ln.strip()]
        return False, " | ".join(lines[:2])
    except subprocess.TimeoutExpired:
        return False, "ffmpeg timeout"
    except Exception as e:  # pragma: no cover
        return False, str(e)


def _web_info(music_id):
    """从网易云歌曲详情接口获取歌名、歌手、专辑。"""
    try:
        url = "https://music.163.com/api/song/detail/?ids=" + requests.utils.quote("[" + str(music_id) + "]")
        r = requests.get(url, headers=HTTP_HEADERS, timeout=10)
        r.raise_for_status()
        songs = r.json().get("songs") or []
        if not songs:
            return None
        s = songs[0]
        return {
            "title": s.get("name") or str(music_id),
            "artist": "/".join(a.get("name", "") for a in s.get("artists") or []) or "未知歌手",
            "album": (s.get("album") or {}).get("name", ""),
            "api_duration": round((s.get("duration") or 0) / 1000),
        }
    except Exception as e:
        _get_log().warning(f"netease_cache: 获取歌曲信息失败 {music_id}: {e}")
        return None


def _safe_name(name):
    for c in '\\/:*?"<>|\r\n\t':
        name = name.replace(c, "_")
    name = " ".join(name.split())
    return name.strip().rstrip(".") or "unknown"


def _get_flac_tags(path):
    """尝试读取缓存里自带的 Vorbis 注释（通常为空）。"""
    try:
        from mutagen.flac import FLAC
        f = FLAC(path)
        if not f.tags:
            return {}
        out = {}
        for k in ("title", "artist", "album"):
            v = f.get(k)
            if v:
                out[k] = v[0]
        return out
    except Exception:
        return {}


def _write_flac_tags(path, title, artist, album):
    """用 mutagen 写入 FLAC 标签（不重新编码，只改元数据块）。"""
    try:
        from mutagen.flac import FLAC
        f = FLAC(path)
        f["title"] = title
        f["artist"] = artist
        if album:
            f["album"] = album
        f.save()
        return True
    except Exception as e:
        _get_log().warning(f"netease_cache: 写入标签失败 {os.path.basename(path)}: {e}")
        return False


def _resolve_paths():
    """根据 XiaoMusic 配置解析音乐库输出目录和临时目录。"""
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        music_path = xiaomusic.config.music_path  # noqa: F821
        temp_path = xiaomusic.config.temp_path  # noqa: F821
    except Exception:
        music_path, temp_path = "music", os.path.join("music", "tmp")
    if not os.path.isabs(music_path):
        candidate = os.path.join(base, music_path)
        music_abs = candidate if os.path.isdir(candidate) else os.path.abspath(music_path)
    else:
        music_abs = music_path
    if not os.path.isabs(temp_path):
        candidate = os.path.join(base, temp_path)
        temp_abs = candidate if os.path.isdir(candidate) else os.path.abspath(temp_path)
    else:
        temp_abs = temp_path
    return music_abs, temp_abs


def _load_manifest(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_manifest(path, manifest):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        _get_log().warning(f"netease_cache: 保存 manifest 失败: {e}")


def _collect_cache_files(cache_dir):
    """按歌曲 ID 分组，每个 ID 取最新修改的非空 .uc / .uc! 文件。"""
    ids = {}
    try:
        for name in os.listdir(cache_dir):
            low = name.lower()
            if not (low.endswith(".uc") or low.endswith(".uc!")):
                continue
            p = os.path.join(cache_dir, name)
            if not os.path.isfile(p) or os.path.getsize(p) == 0:
                continue
            mid = name.split("-", 1)[0]
            ids.setdefault(mid, []).append(p)
    except FileNotFoundError:
        return {}
    return {mid: max(paths, key=os.path.getmtime) for mid, paths in ids.items()}


def _export_once(cache_dir, out_dir, tmp_dir, include_partial):
    """同步执行解密导出，返回 (成功数, 跳过数, 失败数, 明细列表)。"""
    lg = _get_log()
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(tmp_dir, exist_ok=True)
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        lg.warning("netease_cache: 未找到 ffmpeg，无法校验音频完整性，将按 idx 判断")

    manifest_path = os.path.join(out_dir, MANIFEST_NAME)
    manifest = _load_manifest(manifest_path)
    files = _collect_cache_files(cache_dir)
    if not files:
        lg.info(f"netease_cache: 缓存目录没有可用 .uc 文件: {cache_dir}")
        return 0, 0, 0, []

    succeeded, skipped, failed, details = 0, 0, 0, []
    for idx, (mid, src) in enumerate(sorted(files.items()), 1):
        tmp_flac = os.path.join(tmp_dir, f"{mid}.flac")
        try:
            _decrypt_stable(src, tmp_flac)
        except Exception as e:
            lg.warning(f"netease_cache: [{idx}/{len(files)}] {mid} 读取/解密失败: {e}")
            failed += 1
            continue

        info = _parse_flac_streaminfo(tmp_flac)
        if not info:
            lg.warning(f"netease_cache: [{idx}/{len(files)}] {mid} 解密后不是有效 FLAC，跳过")
            try:
                os.remove(tmp_flac)
            except OSError:
                pass
            failed += 1
            continue

        if ffmpeg:
            ok, err = _check_decodable(ffmpeg, tmp_flac)
        else:
            # 没有 ffmpeg 时退化为查看 .idx 是否覆盖整文件
            ok, err = True, ""
            idx_file = None
            for n in os.listdir(cache_dir):
                if n.startswith(mid) and n.endswith(".idx"):
                    idx_file = os.path.join(cache_dir, n)
                    break
            if idx_file:
                try:
                    d = json.loads(open(idx_file, encoding="utf-8").read())
                    zones = d.get("zone", [])
                    size = os.path.getsize(src)
                    ok = len(zones) == 1 and zones[0].split()[0] == "0" and int(zones[0].split()[1]) >= size - 2
                    if not ok:
                        err = "尚未缓存完整"
                except Exception:
                    pass

        if not ok and not include_partial:
            lg.info(f"netease_cache: [{idx}/{len(files)}] {mid} 音频不完整，跳过（{err[:80]}）")
            try:
                os.remove(tmp_flac)
            except OSError:
                pass
            skipped += 1
            details.append({"id": mid, "status": "skipped", "reason": err[:120]})
            continue

        tags = _get_flac_tags(tmp_flac)
        web = _web_info(mid) or {}
        title = web.get("title") or tags.get("title") or mid
        artist = web.get("artist") or tags.get("artist") or "未知歌手"
        album = web.get("album") or tags.get("album") or ""
        base = _safe_name(f"{title} - {artist}")

        owned = manifest.get(mid)
        if owned:
            filename = owned
        else:
            filename = base + ".flac"
            n = 2
            used = set(manifest.values())
            while filename in used or os.path.exists(os.path.join(out_dir, filename)):
                filename = f"{base} ({n}).flac"
                n += 1

        dst = os.path.join(out_dir, filename)
        if ok:
            _write_flac_tags(tmp_flac, title, artist, album)
        try:
            os.replace(tmp_flac, dst)
        except Exception as e:
            lg.warning(f"netease_cache: {mid} 移入音乐库失败: {e}")
            failed += 1
            continue

        manifest[mid] = filename
        _save_manifest(manifest_path, manifest)
        succeeded += 1
        state = "完整" if ok else "不完整"
        lg.info(
            f"netease_cache: [{idx}/{len(files)}] 导出成功 {filename} "
            f"({info['sample_rate']}Hz/{info['bits']}bit, {info['duration']:.0f}s, {state})"
        )
        details.append({
            "id": mid, "status": "ok" if ok else "partial", "file": filename,
            "title": title, "artist": artist, "duration": round(info["duration"], 1),
        })
        time.sleep(0.15)  # 轻微限速，避免触发接口频控

    return succeeded, skipped, failed, details


async def netease_cache(include_partial=False, cache_dir=None, out_dir=None, speak=True):
    """网易云音乐缓存 -> FLAC 导出到 XiaoMusic 音乐库.

    Args:
        include_partial: 是否把尚未缓存完整的片段也导出（默认 False，只导出可完整解码的）
        cache_dir: 网易云缓存目录，默认 DEFAULT_CACHE_DIR
        out_dir: 输出目录，默认 <music_path>/网易云缓存
        speak: 完成后是否通过音箱语音播报结果
    """
    lg = _get_log()
    cache_dir = cache_dir or DEFAULT_CACHE_DIR
    music_abs, temp_abs = _resolve_paths()
    out_dir = out_dir or os.path.join(music_abs, OUT_SUB_DIR)
    tmp_dir = os.path.join(temp_abs, "netease_cache")

    lg.info(f"netease_cache: 开始导入 cache={cache_dir} -> out={out_dir} include_partial={include_partial}")
    try:
        succeeded, skipped, failed, details = await asyncio.to_thread(
            _export_once, cache_dir, out_dir, tmp_dir, bool(include_partial)
        )
    except Exception as e:
        lg.exception(f"netease_cache: 导入失败: {e}")
        succeeded, skipped, failed, details = 0, 0, 1, []

    # 清理临时目录
    try:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception:
        pass

    lg.info(f"netease_cache: 导入完成: 成功 {succeeded}, 跳过 {skipped}, 失败 {failed}")

    # 刷新 XiaoMusic 音乐列表/歌单
    if succeeded > 0:
        try:
            await xiaomusic.gen_music_list()  # noqa: F821
            lg.info("netease_cache: 已刷新 XiaoMusic 音乐列表")
        except Exception as e:
            lg.warning(f"netease_cache: 刷新音乐列表失败，可手动说「刷新列表」: {e}")

    if speak:
        try:
            did = xiaomusic.get_cur_did()  # noqa: F821
            if did and did in xiaomusic.device_manager.devices:  # noqa: F821
                msg = f"网易云缓存导入完成，成功{succeeded}首"
                if skipped:
                    msg += f"，{skipped}首还没缓存完整"
                if failed:
                    msg += f"，{failed}首失败"
                await xiaomusic.do_tts(did, msg)  # noqa: F821
        except Exception as e:
            lg.warning(f"netease_cache: 语音播报失败: {e}")

    return {"ok": succeeded, "skipped": skipped, "failed": failed, "details": details}