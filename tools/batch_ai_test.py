# -*- coding: utf-8 -*-
"""
200 条口语化点歌用例批量测试：
  1) GET /api/ai/test?command=...        -> DeepSeek 解析出 name / artist
  2) GET /api/netease/search?keyword=...&limit=1 -> 网易云第一条结果
  3) 自动粗判 + 追加写入 CSV（支持断点续跑，已跑过的 id 会跳过）
用法： .venv\Scripts\python.exe tools\batch_ai_test.py
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8090"
ROOT = Path(__file__).resolve().parent
CASES = ROOT / "ai_test_cases.json"
OUT = ROOT / "ai_test_results.csv"
SLEEP_BETWEEN_CASES = 6.0   # 每条之间停 6 秒：2 秒实测会被网易云 405 限流
TIMEOUT = 30

ALIAS = {
    "gem": "邓紫棋", "jay chou": "周杰伦", "jay": "周杰伦",
    "charlie puth": "charlie puth", "justin bieber": "justin bieber",
    "taylor swift": "taylor swift", "ed sheeran": "ed sheeran",
    "the weeknd": "the weeknd", "billie eilish": "billie eilish",
    "bruno mars": "bruno mars", "adele": "adele",
}


def norm(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[\(（\[【].*?[\)）\]】]", "", s)
    s = re.sub(r"[\s\-_·'’\",，.。!！?？/\\&]", "", s)
    return s


def get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "batch-ai-test"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def artist_hit(exp_artist: str, got_artist: str) -> bool:
    exp_artist = exp_artist or ""
    got_artist = got_artist or ""
    e = norm(ALIAS.get(exp_artist.lower(), exp_artist))
    g = norm(got_artist)
    if not e:
        return True
    if not g:
        return False
    return e in g or g in e or any(tok and len(tok) >= 2 and tok in g for tok in [e])


def title_hit(exp_title: str, got_title: str) -> str:
    """返回 full / partial / none"""
    if not exp_title:
        return "full"
    e, g = norm(exp_title), norm(got_title)
    if not g:
        return "none"
    if e == g:
        return "full"
    if e in g or g in e:
        return "partial"
    # 字符重合度
    common = len(set(e) & set(g))
    ratio = common / max(1, len(set(e)))
    return "partial" if ratio >= 0.7 else "none"


def judge(case, ai_name, ai_artist, song_title, song_artist):
    th = title_hit(case.get("title", ""), song_title)
    ah = artist_hit(case.get("artist", ""), song_artist)
    if th == "full" and ah:
        return "通过"
    if th == "full" and not ah:
        return "半通过"
    if th == "partial" and ah:
        return "半通过"
    return "失败"


def main():
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    ai_only = "--ai-only" in sys.argv
    out = ROOT / "ai_only_results.csv" if ai_only else OUT
    sleep_s = 0.5 if ai_only else SLEEP_BETWEEN_CASES
    done = set()
    if out.exists():
        with out.open("r", encoding="utf-8-sig") as f:
            for line in f:
                parts = line.strip().split(",", 1)
                if parts and parts[0].isdigit():
                    done.add(int(parts[0]))

    new_file = not out.exists()
    with out.open("a", encoding="utf-8-sig", newline="") as f:
        if new_file:
            f.write("id,group,cmd,ai_name,ai_artist,cloud_title,cloud_artist,verdict,ai_ms,ai_raw,error\n")

        stats = {"通过": 0, "半通过": 0, "失败": 0}
        for c in cases:
            cid = c["id"]
            if cid in done:
                continue
            cmd = c["cmd"]
            ai_name = ai_artist = ai_ms = ai_raw = ""
            err = ""
            cloud_title = cloud_artist = ""

            try:
                q = urllib.parse.quote(cmd)
                ai = get_json(f"{BASE}/api/ai/test?command={q}")
                parsed = ai.get("parsed") or {}
                ai_name = (parsed.get("name") or "").strip()
                ai_artist = (parsed.get("artist") or "").strip()
                ai_ms = ai.get("elapsed_ms") or ""
                ai_raw = (ai.get("raw_content") or "").replace("\n", " ").replace('"', "'")[:80]
                if ai.get("error"):
                    err = str(ai["error"])[:80]
            except Exception as e:  # noqa
                err = f"ai_exc:{e}"[:80]

            keyword = (ai_name + " " + ai_artist).strip()
            rate_blocked = False
            if ai_only:
                verdict = judge(c, ai_name, ai_artist, ai_name, ai_artist)
                if not ai_name and not ai_artist:
                    verdict = "失败"
                    if not err:
                        err = "ai_empty"
            elif keyword:
                backoffs = [30, 60, 120, 180, 300]
                for attempt in range(len(backoffs) + 1):
                    try:
                        q = urllib.parse.quote(keyword)
                        res = get_json(f"{BASE}/api/netease/search?keyword={q}&limit=1")
                        data = res.get("data") or res.get("tracks") or []
                        if res.get("success") and data:
                            cloud_title = str(data[0].get("title") or data[0].get("name") or "")
                            cloud_artist = str(data[0].get("artist") or data[0].get("artists") or "")
                            break
                        err_text = str(res.get("error") or "")
                        if "405" in err_text or "频繁" in err_text:
                            rate_blocked = True
                            if attempt < len(backoffs):
                                wait = backoffs[attempt]
                                print(f"    ⏳ 网易云限流(405)，等待 {wait}s 后重试 #{cid} ...", flush=True)
                                time.sleep(wait)
                                continue
                            err = "cloud_rate_limited"
                        elif not err:
                            err = "cloud_empty"
                        break
                    except Exception as e:  # noqa
                        err = (err + " | " if err else "") + f"cloud_exc:{e}"[:80]
                        break

            if rate_blocked and err == "cloud_rate_limited":
                print(f"#{cid} 被网易云限流，本条不写入结果，稍后重跑。", flush=True)
                break

            if not ai_only:
                verdict = judge(c, ai_name, ai_artist, cloud_title, cloud_artist)
            stats[verdict] += 1

            def esc(v):
                return str(v).replace(",", "，").replace('"', "'").replace("\n", " ")

            f.write(",".join(esc(x) for x in [
                cid, c.get("group", ""), cmd, ai_name, ai_artist,
                cloud_title, cloud_artist, verdict, ai_ms, ai_raw, err
            ]) + "\n")
            f.flush()

            print(f"#{cid} [{verdict}] 「{cmd}」", flush=True)
            print(f"    AI   → {ai_name or '-'} / {ai_artist or '-'}  ({ai_ms}ms)", flush=True)
            if not ai_only:
                print(f"    云   → {cloud_title or '-'} - {cloud_artist or '-'}", flush=True)
            if err:
                print(f"    错误 → {err}", flush=True)

            time.sleep(sleep_s)

    total = sum(stats.values())
    print("\n===== 本次跑完 =====", flush=True)
    print(f"共 {total} 条：通过 {stats['通过']}  半通过 {stats['半通过']}  失败 {stats['失败']}", flush=True)
    print(f"结果文件：{out}", flush=True)


if __name__ == "__main__":
    main()