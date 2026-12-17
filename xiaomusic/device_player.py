"""设备播放控制模块

负责单个设备的播放控制、下载管理、TTS处理等功能。
"""

import asyncio
import copy
import json
import os
import random
import re
import time
from typing import TYPE_CHECKING

import aiohttp
from miservice import miio_command

from xiaomusic import netease_service as ns
from xiaomusic.config import Device

if TYPE_CHECKING:
    from xiaomusic.xiaomusic import XiaoMusic
from xiaomusic.const import (
    NEED_USE_PLAY_MUSIC_API,
    PLAY_TYPE_ALL,
    PLAY_TYPE_ONE,
    PLAY_TYPE_RND,
    PLAY_TYPE_SEQ,
    PLAY_TYPE_SIN,
    TTS_COMMAND,
)
from xiaomusic.events import DEVICE_CONFIG_CHANGED
from xiaomusic.utils.file_utils import chmodfile
from xiaomusic.utils.text_utils import (
    custom_sort_key,
    list2str,
    parse_ordinal_suffix,
)

DEFAULT_PROXY_PROBE_TIMEOUT = 3.0
LX_SERVER_PROXY_PROBE_TIMEOUT = 8.0


class XiaoMusicDevice:
    """设备播放控制类

    负责单个小爱设备的播放控制，包括：
    - 播放控制（播放、暂停、上一首、下一首）
    - 播放列表管理
    - 下载管理
    - TTS（文字转语音）
    - 定时器管理
    - 设备状态管理
    """

    def __init__(self, xiaomusic: "XiaoMusic", device: Device, group_name: str):
        """初始化设备播放控制器

        Args:
            xiaomusic: XiaoMusic 主类实例
            device: 设备配置对象
            group_name: 设备组名
        """
        self.group_name = group_name
        self.device = device
        self.config = xiaomusic.config
        self.device_id = device.device_id
        self.log = xiaomusic.log
        self.xiaomusic = xiaomusic
        self.auth_manager = xiaomusic.auth_manager
        self.ffmpeg_location = self.config.ffmpeg_location
        self.event_bus = getattr(xiaomusic, "event_bus", None)

        self._download_proc = None  # 下载对象
        self._next_timer = None
        self.is_playing = False
        # 播放进度
        self._start_time = 0
        self._duration = 0
        self._paused_time = 0
        self._play_failed_cnt = 0

        self._play_list = []

        # 关机定时器
        self._stop_timer = None
        self._last_cmd = None
        self._pending_selection = None
        self._pending_selection_count = 0
        self.update_playlist()

        # 添加歌曲定时器
        self._add_song_timer = None
        # TTS 播放定时器
        self._tts_timer = None
        # 用于预缓存下一首的定时器
        self._prefetch_timer = None

    @property
    def did(self):
        """获取设备DID"""
        return self.device.did

    @property
    def hardware(self):
        """获取设备硬件型号"""
        return self.device.hardware

    def get_cur_music(self):
        """获取当前播放的音乐名称"""
        return self.device.cur_music

    def get_offset_duration(self):
        """获取播放偏移量和总时长"""
        duration = self._duration
        if not self.is_playing:
            return 0, duration
        offset = time.time() - self._start_time - self._paused_time
        return offset, duration

    # 自动搜歌并加入当前歌单
    async def auto_add_song(self, cur_list_name, sleep_sec=20):
        if self.xiaomusic.js_plugin_manager is None:
            return
        # 是否启用自动添加
        auto_add_song = self.xiaomusic.js_plugin_manager.get_auto_add_song()
        is_online = self.xiaomusic.music_library.is_online_music(cur_list_name)
        # 采用作者建议的黑名单模式，直接排除以 "_online_iwp_" 开头的自定义歌单
        is_allowed_list = is_online and not cur_list_name.startswith("_online_iwp_")
        # 歌单循环方式：播放全部
        play_all = self.device.play_type == PLAY_TYPE_ALL
        # 当前播放的歌曲是歌单中的最后一曲
        is_last_song = False
        cur_playlist = self._play_list
        cur_music = self.get_cur_music()
        play_list_len = len(cur_playlist)
        if play_list_len != 0:
            index = self._play_list.index(cur_music)
            is_last_song = index == play_list_len - 1
        # 四个条件都满足，才自动添加下一首
        if auto_add_song and is_allowed_list and play_all and is_last_song:
            await self._add_singer_song(cur_list_name, cur_music, sleep_sec)

    # 启用延时器，搜索当前歌曲歌手的其他不在歌单内的歌曲
    async def _add_singer_song(self, list_name, cur_music, sleep_sec):
        # 取消之前的定时器（如果存在）
        # self.cancel_add_song_timer()
        # 以 '-' 分割，获取歌手名称
        singer_name = cur_music.split("-")[1]
        # 创建新的定时器，20秒后执行
        self._add_song_timer = asyncio.create_task(
            self._delayed_add_singer_song(list_name, singer_name, sleep_sec)
        )

    async def _delayed_add_singer_song(self, list_name, singer_name, sleep_sec):
        """延迟执行添加歌手歌曲的操作"""
        try:
            await asyncio.sleep(sleep_sec)
            await self.xiaomusic.add_singer_song(list_name, singer_name)
        except asyncio.CancelledError:
            return
        finally:
            # 执行完毕后清除定时器引用
            if self._add_song_timer:  # 确保是当前任务
                self._add_song_timer = None

    def cancel_add_song_timer(self):
        """取消添加歌曲的定时器"""
        self.log.info("添加歌手歌曲的定时器已被取消")
        if self._add_song_timer:
            self._add_song_timer.cancel()
            self._add_song_timer = None
            return True
        return False

    async def play_music(self, name):
        """播放音乐（外部接口）"""
        return await self._playmusic(name)

    def update_playlist(self, force_reshuffle=False):
        """
        初始化或更新播放列表。

        【核心架构特点】：
        1. 状态保持 (Stateful Shuffle)：随机模式下，生成一次乱序列表后永久保持，避免反复洗牌导致预缓存断链和歌曲无限循环。
        2. 洗牌置顶 (Pin-to-Top)：当发生全量重洗时，将当前正在播放的歌曲强行“钉”在列表最顶端(index 0)，完美闭环预缓存机制。
        3. 增量更新 (Incremental Update)：歌单发生变化（如自动追加了歌手新歌）时，不打乱原有播放顺序，仅将新歌洗牌后追加到队尾。

        Args:
            force_reshuffle (bool): 是否强制彻底重新洗牌（用于切换模式、切换歌单、或一轮播放触底时）
        """
        # 1. 兜底保护：如果没有重置 list 且当前歌单在系统里不存在，默认切到"全部"
        if self.device.cur_playlist not in self.xiaomusic.music_library.music_list:
            self.device.cur_playlist = "全部"

        list_name = self.device.cur_playlist
        # 获取大管家（Library）里最新鲜的歌单数据
        latest_list = self.xiaomusic.music_library.music_list[list_name]

        # ==========================================
        # 随机播放模式 (PLAY_TYPE_RND) 的调度
        # ==========================================
        if self.device.play_type == PLAY_TYPE_RND:
            # 判断是否需要【全量重洗牌】的三个条件：
            # A. 外部明确要求强洗 (force_reshuffle=True)
            # B. 当前播放列表是空的 (系统刚启动)
            # C. 当前播放列表和最新的歌单毫无交集 (说明用户切了全新的歌单)
            if (
                force_reshuffle
                or not self._play_list
                or not set(self._play_list).intersection(set(latest_list))
            ):
                self._play_list = copy.copy(latest_list)
                random.shuffle(self._play_list)

                # 2：洗牌置顶 (Pin-to-Top)
                # 防止洗牌后当前歌曲位置丢失，导致下一首乱跳和预缓存错位
                cur_music = self.get_cur_music()
                if cur_music and cur_music in self._play_list:
                    self._play_list.remove(cur_music)
                    self._play_list.insert(0, cur_music)

                self.log.info(f"彻底重新洗牌 {list_name}，并将当前歌曲置顶")

            # 【增量更新牌库】
            else:
                # 3：增量更新 (Incremental Update)
                old_list = self._play_list
                # A. 剔除云端已经被删除的歌，保留依然存在的歌（绝对不改变它们的相对顺序！）
                self._play_list = [s for s in old_list if s in latest_list]

                # B. 找出最新歌单里多出来的新歌（比如 auto_add_song 追加进来的）
                new_songs = [s for s in latest_list if s not in old_list]
                if new_songs:
                    # 把新来的歌单独洗乱，然后悄悄垫在牌堆的最底下
                    random.shuffle(new_songs)
                    self._play_list.extend(new_songs)
                    self.log.info(
                        f"歌单有更新，保持原顺序并追加了 {len(new_songs)} 首新歌"
                    )

        # ==========================================
        # 顺序/循环模式的处理
        # ==========================================
        else:
            self._play_list = copy.copy(latest_list)
            is_online = self.xiaomusic.music_library.is_online_music(list_name)

            # 如果是本地目录歌单，且列表都是纯字符串，执行本地特定的字母自然排序
            # 在线歌单、网易云播放队列保持原始顺序
            if (
                not is_online
                and not self.xiaomusic.music_library.is_netease_queue_playlist(
                    list_name
                )
                and len(self._play_list) > 0
            ):
                has_non_str_item = any(
                    not isinstance(item, str) for item in self._play_list
                )
                if not has_non_str_item:
                    self._play_list.sort(key=custom_sort_key)
            self.log.info(f"顺序模式更新，不打乱 {list_name}")

    async def play(self, name="", search_key=""):
        """播放歌曲（外部接口）"""
        self._last_cmd = "play"
        return await self._play(name=name, search_key=search_key)

    async def _check_and_download_music(self, name, search_key, allow_download):
        """检查本地歌曲是否存在，如果不存在则根据参数决定是否下载

        Args:
            name: 歌曲名称
            search_key: 搜索关键词
            allow_download: 是否允许下载

        Returns:
            bool: True表示歌曲存在或下载成功，False表示歌曲不存在且不允许下载
        """
        if self.xiaomusic.music_library.is_music_exist(name):
            return True

        self.log.info(f"本地不存在歌曲{name}")

        # 根据 allow_download 参数决定行为
        if not allow_download:
            # playlocal 的行为：不下载，直接提示
            await self.do_tts(f"本地不存在歌曲{name}")
            return False

        # _play 的行为：检查配置决定是否下载
        if self.config.disable_download:
            await self.do_tts(f"本地不存在歌曲{name}")
            return False

        # 下载歌曲
        await self.download(search_key, name)
        # 把文件插入到播放列表里
        await self.add_download_music(name)
        return True

    @staticmethod
    def _norm_compare_text(value: str) -> str:
        text = str(value or "").lower()
        text = re.sub(r"\([^)]*\)|\[[^\]]*\]|（[^）]*）", "", text)
        text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text)
        return text

    _ARTIST_ALIAS_GROUPS = [
        ("queen", ["皇后乐队", "queen"]),
        ("thebeatles", ["披头士", "thebeatles", "beatles"]),
        ("justinbieber", ["比伯", "贾斯汀比伯", "贾斯汀·比伯", "justinbieber"]),
        ("theweeknd", ["盆栽", "theweeknd", "the weekend", "威肯"]),
        ("jaychou", ["周杰伦", "周董", "杰伦", "jay"]),
        ("taylorswift", ["霉霉", "泰勒·斯威夫特", "泰勒斯威夫特", "taylorswift"]),
        ("edsheeran", ["黄老板", "edsheeran"]),
        ("drake", ["公鸭", "drake"]),
        ("billieeilish", ["碧梨", "billieeilish"]),
        ("brunomars", ["火星哥", "brunomars"]),
        ("katyperry", ["水果姐", "katyperry"]),
        ("kanyewest", ["侃爷", "kanyewest"]),
        ("rihanna", ["蕾哈娜", "riri", "rihanna"]),
        ("michaeljackson", ["迈克尔杰克逊", "迈克尔·杰克逊", "mj", "michaeljackson"]),
        ("taylorswift", ["泰勒", "taylor"]),
    ]

    @classmethod
    def _canonical_artist_token(cls, token: str) -> str:
        norm = cls._norm_compare_text(token)
        for canonical, aliases in cls._ARTIST_ALIAS_GROUPS:
            if norm in {cls._norm_compare_text(a) for a in aliases}:
                return canonical
        return norm

    @classmethod
    def _artist_tokens(cls, value: str) -> set:
        text = str(value or "").lower()
        text = re.sub(r"\([^)]*\)|\[[^\]]*\]|（[^）]*）", "", text)
        parts = re.split(r"[;,，、/&]|feat\.?|ft\.?", text)
        return {
            cls._canonical_artist_token(p)
            for p in parts
            if cls._norm_compare_text(p)
        }

    @classmethod
    def _is_ai_consistent_with_xiaoai(cls, ai_result: dict, xiaoai_song: dict) -> bool:
        ai_name = cls._norm_compare_text(ai_result.get("name"))
        ai_artist = cls._norm_compare_text(ai_result.get("artist"))
        x_name = cls._norm_compare_text(xiaoai_song.get("name"))
        x_artist = cls._norm_compare_text(xiaoai_song.get("artist"))
        checks = []
        if ai_name and x_name:
            checks.append(ai_name == x_name or ai_name in x_name or x_name in ai_name)
        if ai_artist and x_artist:
            ai_parts = cls._artist_tokens(ai_result.get("artist"))
            x_parts = cls._artist_tokens(xiaoai_song.get("artist"))
            checks.append(
                bool(ai_parts & x_parts)
                or ai_artist in x_artist
                or x_artist in ai_artist
            )
        # “大概一致”：歌名或歌手有一项能对上即可；如果 AI 同时给出完整歌名/歌手，
        # 即使小爱匹配到的是翻唱版本，也优先采用 AI 的正确原唱结果。
        return bool(checks) and any(checks)

    @classmethod
    def _song_result_to_query(cls, result: dict) -> str:
        name = str(result.get("name") or "").strip()
        artist = str(result.get("artist") or "").strip()
        if name and artist:
            return f"{name} {artist}"
        if name:
            return name
        if artist:
            return f"{artist}的歌"
        return ""

    async def _call_ai_for_music(self, query: str) -> dict:
        try:
            ai_info = (
                self.xiaomusic.online_music_service.js_plugin_manager.get_aiapi_info()
            )
        except Exception as e:
            self.log.warning("读取AI配置失败: %s", e)
            return {}
        if not (ai_info.get("enabled", False) and ai_info.get("api_key", "").strip()):
            return {}
        try:
            from xiaomusic.utils.openai_utils import analyze_music_command

            self.log.info(
                "AI提取开始: keyword=%s model=%s", query, ai_info.get("model", "")
            )
            params = {"command": query, "api_key": ai_info.get("api_key")}
            if ai_info.get("base_url"):
                params["base_url"] = ai_info["base_url"]
            if ai_info.get("model"):
                params["model"] = ai_info["model"]
            started = time.monotonic()
            result = await analyze_music_command(**params)
            elapsed_ms = round((time.monotonic() - started) * 1000, 1)
            self.log.info("AI提取耗时: %.1f ms", elapsed_ms)
            if result and (result.get("name") or result.get("artist")):
                self.log.info("AI提取到的信息: %s", result)
                return result
            self.log.info("AI提取无结果，回退小爱原词: keyword=%s", query)
        except Exception as e:
            self.log.error("AI提取报错: %s", e)
        return {}

    async def _play_internal(self, name="", search_key="", allow_download=True):
        """播放歌曲的内部统一实现

        Args:
            name: 歌曲名称
            search_key: 搜索关键词
            allow_download: 是否允许下载（True: _play行为，False: playlocal行为）
        """
        # 清除旧的待选择状态
        if self._pending_selection:
            self.log.info(f"清除旧的待选择状态，重新搜索: {name}")
            self._pending_selection = None
            self._pending_selection_count = 0

        # 初始检查逻辑
        if not search_key and not name:
            if self.check_play_next():
                await self._play_next()
                return
            else:
                name = self.get_cur_music()

        self.log.info(
            f"play_internal. search_key:{search_key} name:{name} allow_download:{allow_download}"
        )

        if not name:
            self.log.info(f"没有歌曲播放了 name:{name} search_key:{search_key}")
            return

        max_results = self.config.fuzzy_match_max_results
        auto_index = None
        query_for_netease = search_key or name
        netease_track = None
        xiaoai_song = getattr(self, "_xiaoai_native_song", None)
        self._xiaoai_native_song = None
        if allow_download:
            # 周杰伦自定义本地歌曲保留本地优先；其他歌曲一律先查网易云，查不到再回退本地
            jay_keywords = ("周杰伦", "周董")
            local_candidates = self.xiaomusic.music_library.find_real_music_name(
                name, n=max_results
            )
            jay_query = any(k in query_for_netease for k in jay_keywords)
            jay_local = any(
                any(k in str(item) for k in jay_keywords) for item in local_candidates
            )
            local_first = (jay_query or jay_local) and bool(local_candidates)
            if local_first:
                self.log.info(
                    "周杰伦本地优先命中，跳过网易云解析: query=%s local=%s",
                    query_for_netease,
                    local_candidates[:3],
                )
            else:
                # 以 AI 为主：语音点歌直接采用 AI 解析结果作为网易云搜索词，
                # 不再和小爱原生解析结果比对；AI 无结果时才回退原始口令。
                ai_result = await self._call_ai_for_music(query_for_netease) if search_key else {}
                if ai_result:
                    ai_query = self._song_result_to_query(ai_result)
                    if ai_query:
                        query_for_netease = ai_query
                    self.log.info(
                        "以AI为主采用搜索词: %s", query_for_netease
                    )
                elif search_key:
                    self.log.info(
                        "AI无结果，回退原始口令搜索: %s", query_for_netease
                    )
                netease_track = await self._resolve_netease_track(query_for_netease)
                if netease_track:
                    title = str(netease_track.get("name") or "").strip()
                    first_artist = (
                        str(netease_track.get("artist") or "").split("/")[0].strip()
                    )
                    if title:
                        name = f"{title}-{first_artist}" if first_artist else title
                        # 保存本次已解析到的网易云结果，后续下载直接复用，避免再次搜索
                        if not hasattr(self, "_resolved_netease_cache"):
                            self._resolved_netease_cache = {}
                        self._resolved_netease_cache[name] = netease_track
                        self.log.info(
                            "网易云优先命中: %s - %s (%s)，播放名: %s",
                            title,
                            netease_track.get("artist", ""),
                            netease_track.get("id", ""),
                            name,
                        )
                else:
                    self.log.info(
                        "网易云未匹配到歌曲，回退本地搜索: query=%s", query_for_netease
                    )

        parsed_name, parsed_index = parse_ordinal_suffix(name)
        if parsed_index is not None:
            full_names = self.xiaomusic.music_library.find_real_music_name(
                name, n=max_results
            )
            if full_names:
                self.log.info(
                    f"完整名称'{name}'有{len(full_names)}条匹配，优先使用完整名称搜索"
                )
                names = full_names
            else:
                self.log.info(
                    f"完整名称'{name}'无匹配，使用'{parsed_name}'搜索并自动选择第{parsed_index}个"
                )
                name = parsed_name
                search_key = parsed_name
                auto_index = parsed_index
                names = self.xiaomusic.music_library.find_real_music_name(
                    name, n=max_results
                )
        else:
            names = self.xiaomusic.music_library.find_real_music_name(
                name, n=max_results
            )

        # 已命中网易云歌曲时，只接受与网易云歌曲名一致或包含该名称的本地文件，
        # 避免旧的模糊本地文件（如“THE WEEKEND的歌.mp3”）抢占云端结果。
        if netease_track and names:
            norm_target = self._norm_text(name)
            filtered = [
                item
                for item in names
                if norm_target
                and (
                    norm_target in self._norm_text(item)
                    or self._norm_text(item) in norm_target
                )
            ]
            if len(filtered) != len(names):
                self.log.info(
                    "网易云优先: 过滤不匹配的本地候选 %s -> %s",
                    names,
                    filtered,
                )
            names = filtered

        # 网易云已明确匹配到歌曲时，本地出现重复缓存/歌单条目也直接播放，不再追问第几个
        if netease_track and len(names) > 1 and auto_index is None:
            chosen = names[0]
            self.log.info(
                "网易云优先: 多个本地候选指向同一首，自动选择并直接播放: %s (候选: %s)",
                chosen,
                names,
            )
            names = [chosen]

        self.log.info(
            f"play_internal. 搜索关键词:{name} 匹配数量:{len(names)} auto_index:{auto_index}"
        )
        if len(names) > 1:
            for idx, music_name in enumerate(names, 1):
                self.log.info(f"  第{idx}个: {music_name}")

        if len(names) > 1:
            if auto_index is not None and 1 <= auto_index <= len(names):
                self._pending_selection = names
                self._pending_selection_count = len(names)
                self.log.info(f"自动选择第{auto_index}个: {names[auto_index - 1]}")
                await self.handle_selection(auto_index)
                return

            if not self.config.enable_multi_result_selection:
                action = self.config.multi_result_action
                if action == "first":
                    selected_index = 1
                else:
                    selected_index = random.randint(1, len(names))
                selected_name = names[selected_index - 1]
                self.log.info(
                    f"多结果选择已关闭，按'{action}'处理，选择第{selected_index}个: {selected_name}"
                )
                self._pending_selection = names
                self._pending_selection_count = len(names)
                await self._playmusic(selected_name)
                return

            self._pending_selection = names
            self._pending_selection_count = len(names)
            selection_text = (
                f"共找到{len(names)}条匹配记录，请重新呼叫小爱同学并告诉她第几个"
            )
            self.log.info(selection_text)
            await self.xiaomusic.do_tts(self.did, selection_text)
            return

        if not names:
            # 检查本地是否存在歌曲，不存在则根据参数决定是否下载
            if not await self._check_and_download_music(
                name, search_key, allow_download
            ):
                return

            # 播放歌曲
            await self._playmusic(name)
            return

        name = names[0]
        if name not in self._play_list:
            # 根据当前歌曲匹配歌曲列表
            self.device.cur_playlist = self.find_cur_playlist(name)
            self.update_playlist()

        self.log.debug(
            f"当前播放列表为：{list2str(self._play_list, self.config.verbose)}"
        )
        # 本地存在歌曲，直接播放
        await self._playmusic(name)

    async def _play(self, name="", search_key=""):
        """播放歌曲（内部实现）- 支持下载"""
        return await self._play_internal(
            name=name,
            search_key=search_key,
            allow_download=True,
        )

    async def play_next(self):
        """播放下一首（外部接口）"""
        return await self._play_next()

    async def _play_next(self):
        """播放下一首（内部实现）"""
        self.log.info("开始播放下一首")
        name = self.get_cur_music()
        if (
            self.device.play_type == PLAY_TYPE_ALL
            or self.device.play_type == PLAY_TYPE_RND
            or self.device.play_type == PLAY_TYPE_SEQ
            or name == ""
            or (
                (name not in self._play_list) and self.device.play_type != PLAY_TYPE_ONE
            )
        ):
            name = self.get_next_music()
            self.log.info(f"get_next_music {name}")
        self.log.info(f"_play_next. name:{name}, cur_music:{self.get_cur_music()}")
        if name == "":
            self.log.info("本地没有歌曲")
            return
        await self._play(name)

    async def play_prev(self):
        """播放上一首（外部接口）"""
        return await self._play_prev()

    async def _play_prev(self):
        """播放上一首（内部实现）"""
        self.log.info("开始播放上一首")
        name = self.get_cur_music()
        if (
            self.device.play_type == PLAY_TYPE_ALL
            or self.device.play_type == PLAY_TYPE_RND
            or self.device.play_type == PLAY_TYPE_SEQ
            or name == ""
            or (name not in self._play_list)
        ):
            name = self.get_prev_music()
        self.log.info(f"_play_prev. name:{name}, cur_music:{self.get_cur_music()}")
        if name == "":
            await self.do_tts("本地没有歌曲")
            return
        await self._play(name)

    async def playlocal(self, name=""):
        """播放本地歌曲 - 不下载"""
        self._last_cmd = "playlocal"
        return await self._play_internal(name=name, search_key="", allow_download=False)

    async def prefetch_next_song(self, sleep_sec):
        """延时后台预加载（缓存）下一首歌曲"""
        if self._prefetch_timer:
            self._prefetch_timer.cancel()

        async def _do_prefetch():
            try:
                await asyncio.sleep(sleep_sec)

                # 拿下一首歌的名字
                next_music = self.get_next_music()
                if not next_music:
                    return

                # 如果是网络音乐，触发预下载
                if self.xiaomusic.music_library.is_web_music(next_music):
                    self.log.info(f"开始后台预先缓存下一首: {next_music}")
                    cur_playlist = self.device.cur_playlist
                    # 巧妙利用我们重构过的时长函数，底层会自动走：没缓存 -> 去下载 -> 存硬盘 的闭环
                    await self.xiaomusic.music_library.get_music_duration(
                        next_music, cur_playlist
                    )
                    self.log.info(f"后台预先缓存完成: {next_music}")
            except asyncio.CancelledError:
                pass
            except Exception as e:
                self.log.error(f"预加载下一首歌曲失败: {e}")

        self._prefetch_timer = asyncio.create_task(_do_prefetch())

    async def _playmusic(self, name):
        """播放音乐的核心实现"""
        # 取消组内所有的下一首歌曲的定时器
        await self.cancel_group_next_timer()

        self.is_playing = True
        self.device.cur_music = name
        self.device.playlist2music[self.device.cur_playlist] = name
        cur_playlist = self.device.cur_playlist
        self.log.info(f"cur_music {self.get_cur_music()}")

        # 获取该歌单下的播放 URL
        url, origin_url = await self.xiaomusic.music_library.get_music_url(
            name, cur_playlist
        )

        # 1. 命中硬盘级负向缓存墓碑（url为空）的秒切拦截
        if not url:
            self._play_failed_cnt = getattr(self, "_play_failed_cnt", 0) + 1
            self.log.warning(
                f"【{name}】命中了死链墓碑标记，立刻拦截跳过！连续失败次数: {self._play_failed_cnt}"
            )

            if self._play_failed_cnt >= 5:
                self.log.error("连续获取歌曲失败达到5次，触发系统第一层熔断保护！")
                self._play_failed_cnt = 0
                await self.xiaomusic.handle_fatal_error(
                    self.did, "连续多次获取歌曲失败，已为您停止播放。"
                )
            else:
                await self.set_next_music_timeout(0.5)
            return

        # 2. 统一系统提示音/TTS 的白名单免探路、免墓碑机制
        is_system_or_tts = (
            "/music/tmp/" in url or "silence.mp3" in url or "xiaomusic_" in url
        )

        # 3. 极速探路器：帮小爱吃下所有的 404/401 炸弹
        if not is_system_or_tts and url and url.startswith("http") and "/proxy/" in url:
            probe_timeout = self._get_proxy_probe_timeout(origin_url)
            is_lx_server_music = probe_timeout == LX_SERVER_PROXY_PROBE_TIMEOUT
            self.log.info(
                "极速探路启动，触发后端代理解析: "
                f"timeout={probe_timeout}s lx_server={is_lx_server_music} url={url}"
            )
            is_url_ok = False
            try:
                timeout = aiohttp.ClientTimeout(total=probe_timeout)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(url) as resp:
                        # 如果 music.py 报了 404，在这里会直接被抓个正着！
                        if resp.status in (200, 206):
                            is_url_ok = True
                            self.log.info(f"探路成功！接口畅通，状态码: {resp.status}")
                        else:
                            self.log.warning(
                                f"探路发现死链！接口报错，状态码: {resp.status}"
                            )
            except Exception as e:
                self.log.warning(f"探路超时或网络异常(插件解析失败): {e}")

            # --- 探路失败（吃下404）处理逻辑 ---
            if not is_url_ok:
                # 统一步调！所有的失败全部使用全局唯一的 _play_failed_cnt 累计！
                self._play_failed_cnt = getattr(self, "_play_failed_cnt", 0) + 1
                self.log.warning(f"当前连续失败次数: {self._play_failed_cnt}")

                if self._play_failed_cnt >= 5:
                    self.log.error("连续 5 次获取歌曲死链，触发系统第二层熔断保护！")
                    self._play_failed_cnt = 0
                    await self.xiaomusic.handle_fatal_error(
                        self.did, "连续多次获取歌曲失败，已为您停止播放。"
                    )
                    return

                # 没到 5 次，静默 0.5 秒直接切下一首。小爱甚至都不知道发生过什么！
                if self.is_playing and self._last_cmd != "stop":
                    await asyncio.sleep(0.5)
                    await self._play_next()
                return

        # 4. 真正安全的下发播放阶段
        await self.group_force_stop_xiaoai()
        self.log.info(f"发送指令给小爱，开始播放: {url}")

        results = await self.group_player_play(url, name)
        if all(ele is None for ele in results):
            self._play_failed_cnt = getattr(self, "_play_failed_cnt", 0) + 1
            self.log.info(f"播放指令发送失败. 连续失败次数: {self._play_failed_cnt}")
            await asyncio.sleep(1)
            if (
                self.is_playing
                and self._last_cmd != "stop"
                and self._play_failed_cnt < 5
            ):
                await self._play_next()
            return

        self.log.info(f"【{name}】已经开始播放了")

        # 记录播放历史（本地/语音点歌）
        try:
            from xiaomusic import play_history

            meta: dict = {"title": name, "source": "xiaomusic", "did": getattr(self, "did", "")}
            cache = getattr(self, "_resolved_netease_cache", None) or {}
            track = cache.get(name)
            if isinstance(track, dict):
                meta.update(
                    {
                        "song_id": track.get("id") or track.get("song_id") or "",
                        "title": track.get("name") or track.get("title") or name,
                        "artist": track.get("artist") or "",
                        "cover": track.get("artwork") or track.get("cover") or "",
                        "duration": track.get("duration") or 0,
                    }
                )
            play_history.record(meta)
        except Exception as e:
            self.log.debug("record play history failed: %s", e)

        # 记录歌曲开始播放的时间
        self._start_time = time.time()
        self._paused_time = 0

        # 获取音频时长
        sec = await self.xiaomusic.music_library.get_music_duration(name, cur_playlist)
        self._duration = sec
        await self.xiaomusic.analytics.send_play_event(name, sec, self.hardware)

        is_radio = self.xiaomusic.music_library.is_web_radio_music(name)

        # 5. 时长质检阶段：拦截下载回来的残次品
        if sec <= 0.1:
            if is_radio:
                self.log.info(f"【{name}】是电台流，无限时长，免跳过")
                self._play_failed_cnt = 0
            else:
                self._play_failed_cnt = getattr(self, "_play_failed_cnt", 0) + 1
                self.log.warning(
                    f"【{name}】资源无效(获取时长为 {sec})，触发自动跳过。连续失败次数: {self._play_failed_cnt}"
                )

                if self._play_failed_cnt >= 5:
                    self.log.error(
                        "连续获取歌曲失败达到 5 次，触发第一层终极熔断保护！"
                    )
                    self._play_failed_cnt = 0
                    asyncio.ensure_future(
                        self.xiaomusic.handle_fatal_error(
                            self.did, "连续多次获取歌曲失败，已为您停止播放。"
                        )
                    )
                else:
                    await self.set_next_music_timeout(0.5)
            return

        # 只有通过了 404 探路存活 -> 发送指令成功 -> 质检测出时长正常，才允许重置清零！
        self._play_failed_cnt = 0

        # 计算自动添加歌曲的延迟时间
        if sec > 30:
            sleep_sec = min(sec / 2, 60)
            await self.auto_add_song(cur_playlist, sleep_sec)

        # 计算获取时长的执行耗时
        duration_execution_time = time.time() - self._start_time
        self.log.info(f"获取音乐时长耗时: {duration_execution_time:.3f} 秒")
        # 调整定时器时长，减去获取音乐时长的执行时间
        adjusted_sec = sec + self.config.delay_sec - duration_execution_time
        # 确保调整后的时长不会过小，最小保留0.1秒
        adjusted_sec = max(adjusted_sec, 0.1)
        self.log.info(
            f"原始歌曲时长: {sec:.3f} 秒, 调整后定时器时长: {adjusted_sec:.3f} 秒"
        )
        await self.set_next_music_timeout(adjusted_sec)
        # 发布设备配置变更事件
        if self.event_bus:
            self.event_bus.publish(DEVICE_CONFIG_CHANGED)

        # --- 🌟 新增：触发预缓存下一首 🌟 ---
        # 如果当前歌曲大于 2 秒，则在播放 20 秒后悄悄去下载下一首歌
        if sec > 20:
            await self.prefetch_next_song(20)

    def _get_proxy_probe_timeout(self, origin_url):
        try:
            if self.xiaomusic.music_library.is_lx_server_proxy_url(origin_url):
                return LX_SERVER_PROXY_PROBE_TIMEOUT
        except Exception as e:
            self.log.debug(f"判断 LX Server 探路超时失败: {e}")
        return DEFAULT_PROXY_PROBE_TIMEOUT

    async def do_tts(self, value):
        """执行TTS（文字转语音）"""
        self.log.info(f"try do_tts value:{value}")
        if not value:
            self.log.info("do_tts no value")
            return

        # await self.group_force_stop_xiaoai()
        await self.text_to_speech(value)

        # 最大等8秒
        sec = min(8, int(len(value) / 3))
        await asyncio.sleep(sec)
        self.log.info(f"do_tts ok. cur_music:{self.get_cur_music()}")
        await self.check_replay()

    async def force_stop_xiaoai(self, device_id):
        """强制停止小爱原生播放/回答，让位给 XiaoMusic 推流"""
        try:
            ret = await self.auth_manager.mina_service.player_pause(device_id)
            self.log.info(
                f"force_stop_xiaoai player_pause device_id:{device_id} ret:{ret}"
            )
            # 不等待状态查询，直接再发 stop，确保原生 TTS / 播放立即被打断
            stop_ret = await self.auth_manager.mina_service.player_stop(device_id)
            self.log.info(
                f"force_stop_xiaoai player_stop device_id:{device_id} ret:{stop_ret}"
            )
        except Exception as e:
            self.log.warning(f"Execption {e}")

    async def get_if_xiaoai_is_playing(self):
        """检查小爱是否正在播放"""
        playing_info = await self.auth_manager.mina_service.player_get_status(
            self.device_id
        )
        self.log.info(playing_info)
        # WTF xiaomi api
        is_playing = (
            json.loads(playing_info.get("data", {}).get("info", "{}")).get("status", -1)
            == 1
        )
        return is_playing

    async def stop_if_xiaoai_is_playing(self, device_id):
        """如果小爱正在播放则停止"""
        is_playing = await self.get_if_xiaoai_is_playing()
        if is_playing or self.config.enable_force_stop:
            # stop it
            ret = await self.auth_manager.mina_service.player_stop(device_id)
            self.log.info(
                f"stop_if_xiaoai_is_playing player_stop device_id:{device_id} enable_force_stop:{self.config.enable_force_stop} ret:{ret}"
            )

    def isdownloading(self):
        """检查是否正在下载"""
        if not self._download_proc:
            return False

        if self._download_proc.returncode is not None:
            self.log.info(
                f"Process exited with returncode:{self._download_proc.returncode}"
            )
            return False

        self.log.info("Download Process is still running.")
        return True

    @staticmethod
    def _prefer_netease_query(query: str) -> bool:
        """语音点歌时优先让网易云解析的意图：歌手名/热歌/歌手+歌名。"""
        query = str(query or "").strip()
        if not query:
            return False
        if XiaoMusicDevice._is_artist_query(query):
            return True
        # “歌手+的+歌名”，例如“THE WEEKEND的STAR BOY”“周杰伦的晴天”
        return bool(re.search(r"\S+的\S+", query))

    @staticmethod
    def _is_artist_query(query: str) -> bool:
        query = str(query or "").strip()
        if not query:
            return False
        return bool(
            re.match(
                r"^\s*(.+?)\s*(?:的)?(?:最)?(?:热门|热歌|热曲)(?:的)?(?:歌曲|歌|音乐|曲)?\s*$",
                query,
            )
            or re.match(r"^\s*(.+?)\s*的歌\s*$", query)
        )

    @staticmethod
    def _norm_text(value: str) -> str:
        return re.sub(r"[\s\-_·/]+", "", str(value or "").lower())

    async def _resolve_netease_track(self, search_key: str):
        """把语音点歌关键词解析成网易云歌曲；支持“某歌手最热门的歌/热门歌曲”。"""
        query = str(search_key or "").strip()
        if not query:
            return None
        query = re.sub(r"^(?:一首|歌曲|歌)\s*", "", query).strip()
        if not query:
            return None

        # “XX最热门的歌 / XX热门歌曲 / XX热歌”
        hot_match = re.match(
            r"^\s*(.+?)\s*(?:的)?(?:最)?(?:热门|热歌|热曲)(?:的)?(?:歌曲|歌|音乐|曲)?\s*$",
            query,
        )
        # “XX的歌” 优先按歌手找；如果找不到再按歌名搜
        artist_songs_match = re.match(r"^\s*(.+?)\s*的歌\s*$", query)

        artist_name = ""
        if hot_match:
            artist_name = hot_match.group(1).strip()
        elif artist_songs_match:
            artist_name = artist_songs_match.group(1).strip()

        if artist_name:
            try:
                artist_res = await asyncio.to_thread(
                    ns.search_type, artist_name, "artist", 5, 0
                )
                artists = (artist_res or {}).get("data") or []
                if artists:
                    # 直接采用网易云歌手搜索的首位结果：其排序对别名/近似拼写更准确
                    # （例如 THE WEEKEND / 盆栽 -> The Weeknd，避免被同名小歌手截胡）
                    picked = artists[0]
                    artist_id = picked.get("id")
                    if artist_id:
                        page = await asyncio.to_thread(ns.get_artist_page, artist_id)
                        tracks = (page or {}).get("data") or []
                        if tracks:
                            track = tracks[0]
                            self.log.info(
                                "网易云语音点歌解析: 歌手【%s】(%s) 最热门歌曲 -> %s - %s (id=%s)",
                                picked.get("name", artist_name),
                                artist_id,
                                track.get("name", ""),
                                track.get("artist", ""),
                                track.get("id", ""),
                            )
                            return track
            except Exception as e:
                self.log.warning("网易云歌手热歌解析失败: %s, query=%s", e, query)
            if hot_match:
                # 明确要热歌但歌手没匹配到，不能用整句话去胡乱下歌
                return None

        # 普通歌曲搜索：优先找名称/歌手匹配的候选
        try:
            song_res = await asyncio.to_thread(ns.search_songs, query, 10, 0)
            tracks = (song_res or {}).get("data") or []
            if not tracks:
                return None
            norm_query = self._norm_text(query)
            picked = tracks[0]
            for cand in tracks:
                title = self._norm_text(cand.get("name", ""))
                artist = self._norm_text(cand.get("artist", ""))
                if title == norm_query or (
                    title and (title in norm_query or norm_query in title)
                ) or (artist and artist in norm_query):
                    picked = cand
                    break
            self.log.info(
                "网易云语音点歌解析: 关键词【%s】 -> %s - %s (id=%s)",
                query,
                picked.get("name", ""),
                picked.get("artist", ""),
                picked.get("id", ""),
            )
            return picked
        except Exception as e:
            self.log.warning("网易云歌曲搜索失败: %s, query=%s", e, query)
            return None

    async def _try_download_netease(self, search_key: str, name: str) -> bool:
        """语音点歌优先从网易云搜索并下载；失败再回退原有 yt-dlp 搜索。"""
        try:
            cookies = ns.load_cookies()
            if not cookies.get("MUSIC_U"):
                self.log.info("网易云未登录，语音点歌回退默认搜索源")
                return False
            cache = getattr(self, "_resolved_netease_cache", {})
            track = cache.pop(name, None)
            if track:
                self.log.info(
                    "复用已解析的网易云结果，不再重复搜索: %s - %s (%s)",
                    track.get("name", ""),
                    track.get("artist", ""),
                    track.get("id", ""),
                )
            else:
                track = await self._resolve_netease_track(search_key)
            if not track:
                self.log.info("网易云未匹配到歌曲，回退默认搜索源: %s", search_key)
                return False
            song_id = track.get("id") or track.get("song_id") or track.get("netease_id")
            if not song_id:
                return False
            url, msg = await asyncio.to_thread(ns.get_song_url, song_id)
            if not url:
                self.log.info(
                    "网易云取流失败(song_id=%s): %s，回退默认搜索源", song_id, msg
                )
                return False

            file_path = os.path.join(self.config.download_path, f"{name}.mp3")
            tmp_path = file_path + ".part"
            os.makedirs(self.config.download_path, exist_ok=True)
            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
                ),
                "Referer": "https://music.163.com/",
            }
            timeout = aiohttp.ClientTimeout(total=120, sock_read=60)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status not in (200, 206):
                        self.log.warning("网易云音频下载失败 HTTP %s", resp.status)
                        return False
                    with open(tmp_path, "wb") as f:
                        async for chunk in resp.content.iter_chunked(64 * 1024):
                            if chunk:
                                f.write(chunk)
            if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) < 1024:
                self.log.warning("网易云音频下载文件异常，回退默认搜索源")
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                return False
            os.replace(tmp_path, file_path)
            chmodfile(file_path)
            self.log.info(
                "网易云语音点歌下载完成: %s -> %s (%s)",
                search_key,
                track.get("name", ""),
                file_path,
            )
            return True
        except Exception as e:
            self.log.warning("网易云语音点歌下载异常: %s, query=%s", e, search_key)
            return False

    async def download(self, search_key, name):
        """下载歌曲：优先网易云，失败回退 yt-dlp 搜索。"""
        if self._download_proc:
            try:
                self._download_proc.kill()
            except ProcessLookupError:
                pass

        if await self._try_download_netease(search_key, name):
            return

        sbp_args = (
            "yt-dlp",
            f"{self.config.search_prefix}{search_key}",
            "-x",
            "--audio-format",
            "mp3",
            "--audio-quality",
            "0",
            "--paths",
            self.config.download_path,
            "-o",
            f"{name}.mp3",
            "--ffmpeg-location",
            f"{self.ffmpeg_location}",
            "--no-playlist",
        )

        if self.config.proxy:
            sbp_args += ("--proxy", f"{self.config.proxy}")

        if self.config.enable_yt_dlp_cookies:
            sbp_args += ("--cookies", f"{self.config.yt_dlp_cookies_path}")

        if self.config.loudnorm:
            sbp_args += ("--postprocessor-args", f"-af {self.config.loudnorm}")

        cmd = " ".join(sbp_args)
        self.log.info(f"download cmd: {cmd}")
        self._download_proc = await asyncio.create_subprocess_exec(*sbp_args)
        await self.do_tts(f"正在下载歌曲{search_key}")
        self.log.info(f"正在下载中 {search_key} {name}")
        await self._download_proc.wait()
        # 下载完成后，修改文件权限
        file_path = os.path.join(self.config.download_path, f"{name}.mp3")
        chmodfile(file_path)

    async def check_replay(self):
        """检查是否需要继续播放被打断的歌曲"""
        if self.is_playing and not self.isdownloading():
            if not self.config.continue_play:
                # 重新播放歌曲
                self.log.info("现在重新播放歌曲")
                await self._play()
            else:
                self.log.info(
                    f"继续播放歌曲. self.config.continue_play:{self.config.continue_play}"
                )
        else:
            self.log.info(
                f"不会继续播放歌曲. isplaying:{self.is_playing} isdownloading:{self.isdownloading()}"
            )

    async def add_download_music(self, name):
        """把下载的音乐加入播放列表"""
        filepath = os.path.join(self.config.download_path, f"{name}.mp3")
        self.xiaomusic.music_library.all_music[name] = filepath
        # 应该很快，阻塞运行
        await self.xiaomusic.music_library._gen_all_music_tag({name: filepath})
        if name not in self._play_list:
            self._play_list.append(name)
            self.log.info(f"add_download_music add_music {name}")
            self.log.debug(self._play_list)

    def get_music(self, direction="next"):
        """获取下一首或上一首音乐"""
        self.update_playlist()
        play_list_len = len(self._play_list)
        if play_list_len == 0:
            self.log.warning("当前播放列表没有歌曲")
            return ""
        index = 0
        try:
            index = self._play_list.index(self.get_cur_music())
        except ValueError:
            pass

        if play_list_len == 1:
            new_index = index  # 当只有一首歌曲时保持当前索引不变
        else:
            if direction == "next":
                new_index = index + 1
                if (
                    self.device.play_type == PLAY_TYPE_SEQ
                    and new_index >= play_list_len
                ):
                    self.log.info("顺序播放结束")
                    return ""
                if new_index >= play_list_len:
                    if self.device.play_type == PLAY_TYPE_RND:
                        self.log.info("当前随机列表已播放一轮，触发重新洗牌！")
                        self.update_playlist(force_reshuffle=True)
                        # 洗完牌后，当前歌曲被强行置顶在了 0，下一首必定是 1
                        new_index = 1
                    else:
                        new_index = 0
            elif direction == "prev":
                new_index = index - 1
                if new_index < 0:
                    new_index = play_list_len - 1
            else:
                self.log.error("无效的方向参数")
                return ""

        name = self._play_list[new_index]
        if not self.xiaomusic.music_library.is_music_exist(name):
            self._play_list.pop(new_index)
            self.log.info(f"pop not exist music: {name}")
            return self.get_music(direction)
        return name

    def get_next_music(self):
        """获取下一首音乐"""
        return self.get_music(direction="next")

    def get_prev_music(self):
        """获取上一首音乐"""
        return self.get_music(direction="prev")

    def check_play_next(self):
        """判断是否需要播放下一首歌曲"""
        # 当前歌曲不在当前播放列表
        if self.get_cur_music() not in self._play_list:
            self.log.info(f"当前歌曲 {self.get_cur_music()} 不在当前播放列表")
            return True

        # 当前没我在播放的歌曲
        if self.get_cur_music() == "":
            self.log.info("当前没我在播放的歌曲")
            return True
        else:
            # 当前播放的歌曲不存在了
            if not self.xiaomusic.music_library.is_music_exist(self.get_cur_music()):
                self.log.info(f"当前播放的歌曲 {self.get_cur_music()} 不存在了")
                return True
        return False

    async def text_to_speech(self, value):
        """文字转语音"""
        try:
            # 检查设置中是否启用了语音TTS。如果是关闭，直接退出，避免后续走到小米TTS，导致token失效
            if self.config.edge_tts_voice == "disable":
                return
            # 检查是否配置了 edge-tts 语音角色
            elif self.config.edge_tts_voice:
                await self._text_to_speech_edge_tts(value)
            else:
                # 使用原有的 TTS 逻辑
                # 有 tts command 优先使用 tts command 说话
                if self.hardware in TTS_COMMAND:
                    tts_cmd = TTS_COMMAND[self.hardware]
                    self.log.info("Call MiIOService tts.")
                    value = value.replace(" ", ",")  # 不能有空格
                    await miio_command(
                        self.auth_manager.miio_service,
                        self.did,
                        f"{tts_cmd} {value}",
                    )
                else:
                    self.log.debug("Call MiNAService tts.")
                    await self.auth_manager.mina_service.text_to_speech(
                        self.device_id, value
                    )
        except Exception as e:
            self.log.exception(f"Execption {e}")

    async def _text_to_speech_edge_tts(self, value):
        """使用 edge-tts 进行文字转语音"""
        from xiaomusic.utils.music_utils import get_local_music_duration
        from xiaomusic.utils.network_utils import text_to_mp3

        self.log.info(f"_text_to_speech_edge_tts {value}")
        try:
            # 取消之前的 TTS 定时器
            if self._tts_timer:
                self._tts_timer.cancel()
                self._tts_timer = None
                self.log.info("已取消之前的 TTS 定时器")

            # 使用 edge-tts 生成 MP3 文件
            self.log.info(
                f"使用 edge-tts 生成语音: {value}, voice: {self.config.edge_tts_voice}"
            )
            mp3_path = await text_to_mp3(
                text=value,
                save_dir=self.config.temp_dir,
                voice=self.config.edge_tts_voice,
            )
            self.log.info(f"edge-tts 生成的文件路径: {mp3_path}")

            # 生成播放 URL
            url = self.xiaomusic.music_library._get_file_url(mp3_path)
            self.log.info(f"TTS 播放 URL: {url}")

            # 播放 TTS 音频
            await self.group_player_play(url)

            # 获取 MP3 时长
            duration = await get_local_music_duration(mp3_path, self.config)
            self.log.info(f"TTS 音频时长: {duration} 秒")

            # 创建定时器，时长到后停止
            if duration > 0:

                async def _tts_timeout():
                    # 增加2秒，确保小爱音箱缓存完毕后，触发后续stop
                    await asyncio.sleep(duration + 2)
                    try:
                        self.log.info("TTS 播放定时器时间到")
                        current_timer = self._tts_timer
                        if current_timer:
                            # 取消任务（防止任务被重复触发，即使sleep已结束）
                            current_timer.cancel()
                            try:
                                await current_timer  # 等待任务取消完成，避免警告
                            except asyncio.CancelledError:
                                pass
                            # 再置空引用
                            self._tts_timer = None
                            await self.stop(arg1="notts")
                    except Exception as e:
                        self.log.error(f"TTS 定时器异常: {e}")

                self._tts_timer = asyncio.create_task(_tts_timeout())
                self.log.info(f"已设置 TTS 定时器，{duration} 秒后停止")

        except Exception as e:
            self.log.exception(f"edge-tts 播放失败: {e}")

    async def group_player_play(self, url, name=""):
        """同一组设备播放"""
        device_id_list = self.xiaomusic.device_manager.get_group_device_id_list(
            self.group_name
        )
        tasks = [
            self.play_one_url(device_id, url, name) for device_id in device_id_list
        ]
        results = await asyncio.gather(*tasks)
        self.log.info(f"group_player_play {url} {device_id_list} {results}")
        return results

    async def play_one_url(self, device_id, url, name):
        """在单个设备上播放URL"""
        ret = None
        try:
            audio_id = await self._get_audio_id(name)
            if self.config.continue_play:
                ret = await self.auth_manager.mina_service.play_by_music_url(
                    device_id, url, _type=1, audio_id=audio_id
                )
                self.log.info(
                    f"play_one_url continue_play device_id:{device_id} ret:{ret} url:{url} audio_id:{audio_id}"
                )
            elif self.config.use_music_api or (
                self.hardware in NEED_USE_PLAY_MUSIC_API
            ):
                ret = await self.auth_manager.mina_service.play_by_music_url(
                    device_id, url, audio_id=audio_id
                )
                self.log.info(
                    f"play_one_url play_by_music_url device_id:{device_id} ret:{ret} url:{url} audio_id:{audio_id}"
                )
            else:
                ret = await self.auth_manager.mina_service.play_by_url(device_id, url)
                self.log.info(
                    f"play_one_url play_by_url device_id:{device_id} ret:{ret} url:{url}"
                )
        except Exception as e:
            self.log.exception(f"Execption {e}")
        return ret

    async def _get_audio_id(self, name):
        """获取音频ID"""
        audio_id = self.config.use_music_audio_id or "1582971365183456177"
        if not (self.config.use_music_api or self.config.continue_play):
            return str(audio_id)

        # 如果 name 为空（如播放 TTS 时），坚决不请求小米接口，会导致小米账号报错。
        name = name.strip() if name else ""
        if not name:
            self.log.debug(
                "歌名为空(可能是TTS播报)，直接使用默认 audio_id，跳过小米接口查询。"
            )
            return str(audio_id)
        # 修复结束

        try:
            params = {
                "query": name,
                "queryType": 1,
                "offset": 0,
                "count": 6,
                "timestamp": int(time.time_ns() / 1000),
            }
            response = await self.auth_manager.mina_service.mina_request(
                "/music/search", params
            )
            song_list = response.get("data", {}).get("songList", [])

            if song_list:
                # 先默认拿匹配到的第一首的id垫底（容错兜底）
                audio_id = song_list[0].get("audioID")
                # 把传进来的 "歌名-歌手" 拆开
                target_song = name
                target_artist = ""
                if "-" in name:
                    parts = name.split("-", 1)
                    target_song = parts[0].strip()
                    target_artist = parts[1].strip()
                # 歌手如果有多个只取第一个去匹配
                first_artist = target_artist
                if first_artist:
                    for sep in [";", "；", ",", "，", "&", "、", "/"]:
                        first_artist = first_artist.replace(sep, "|")
                    first_artist = first_artist.split("|")[0].strip()
                # 歌名完全相等，歌手 in 包含
                for song in song_list:
                    s_name = song.get("name", "")
                    s_artist = song.get("artist", {}).get("name", "")
                    if target_song.lower() == s_name.lower():
                        if not first_artist or first_artist.lower() in s_artist.lower():
                            audio_id = song.get("audioID")
                            break

            self.log.debug(f"_get_audio_id. name: {name} 最终使用的 songId:{audio_id}")

        except Exception as e:
            self.log.error(f"_get_audio_id 获取失败: {e}")

        return str(audio_id)

    async def reset_timer_when_answer(self, answer_length):
        """重置计时器（当小爱回答时）"""
        if not (self.is_playing and self.config.continue_play):
            return
        pause_time = answer_length / 5 + 1
        offset, duration = self.get_offset_duration()
        self._paused_time += pause_time
        new_time = duration - offset + pause_time
        await self.set_next_music_timeout(new_time)
        self.log.info(
            f"reset_timer 延长定时器. answer_length:{answer_length} pause_time:{pause_time}"
        )

    async def set_next_music_timeout(self, sec):
        """设置下一首歌曲的播放定时器"""
        await self.cancel_next_timer()

        async def _do_next():
            await asyncio.sleep(sec)
            try:
                self.log.info(f"定时器时间到了 did: {self.did}")
                current_timer = self._next_timer
                if current_timer:
                    # 取消任务（防止任务被重复触发，即使sleep已结束）
                    current_timer.cancel()
                    try:
                        await current_timer  # 等待任务取消完成，避免警告
                    except asyncio.CancelledError:
                        pass
                    # 再置空引用
                    self._next_timer = None
                    if self.device.play_type == PLAY_TYPE_SIN:
                        self.log.info(f"单曲播放不继续播放下一首 did: {self.did}")
                        await self.stop(arg1="notts")
                    else:
                        await self._play_next()
                else:
                    self.log.info(f"定时器时间到了但是不见了 did: {self.did}")
                    await self.stop(arg1="notts")

            except Exception as e:
                self.log.error(f"Execption {e}")

        self._next_timer = asyncio.create_task(_do_next())
        self.log.info(f"{sec} 秒后将会播放下一首歌曲 did: {self.did}")

    async def set_volume(self, volume: int):
        """设置音量"""
        self.log.info(f"set_volume.  did: {self.did} volume: {volume}")
        try:
            await self.auth_manager.mina_service.player_set_volume(
                self.device_id, volume
            )
        except Exception as e:
            self.log.exception(f"Execption {e}")

    async def get_volume(self):
        """获取音量"""
        volume = 0
        try:
            playing_info = await self.auth_manager.mina_service.player_get_status(
                self.device_id
            )
            self.log.info(f"get_volume. playing_info:{playing_info}")
            volume = json.loads(playing_info.get("data", {}).get("info", "{}")).get(
                "volume", 0
            )
        except Exception as e:
            self.log.warning(f"Execption {e}")
        volume = int(volume)
        self.log.info("get_volume. volume:%d", volume)
        return volume

    async def get_player_status(self):
        """获取完整播放状态"""
        try:
            playing_info = await self.auth_manager.mina_service.player_get_status(
                self.device_id
            )
            self.log.info(f"get_player_status. playing_info:{playing_info}")
            info = json.loads(playing_info.get("data", {}).get("info", "{}"))
            return info
        except Exception as e:
            self.log.warning(f"Execption {e}")
        return {"volume": 0, "status": 0}

    async def set_play_type(self, play_type, dotts=True):
        """设置播放类型"""
        self.device.play_type = play_type
        # 发布设备配置变更事件
        if self.event_bus:
            self.event_bus.publish(DEVICE_CONFIG_CHANGED)
        if dotts:
            tts = self.config.get_play_type_tts(play_type)
            await self.do_tts(tts)
        self.update_playlist()
        # 切换模式，强制重新洗牌
        self.update_playlist(force_reshuffle=True)

    async def play_music_list(self, list_name, music_name):
        """播放指定播放列表"""
        self._last_cmd = "play_music_list"
        self.device.cur_playlist = list_name
        # 切换歌单，强制重新洗牌
        self.update_playlist(force_reshuffle=True)
        if not music_name:
            music_name = self.device.playlist2music.get(list_name, "")
        self.log.info(f"开始播放列表{list_name} {music_name}")
        await self._play(music_name)

    async def stop(self, arg1=""):
        """停止播放"""
        self._last_cmd = "stop"
        self.is_playing = False
        if arg1 != "notts":
            await self.do_tts(self.config.stop_tts_msg)
            await asyncio.sleep(3)  # 等它说完
        # 取消组内所有的下一首歌曲的定时器
        await self.cancel_group_next_timer()
        await self.group_force_stop_xiaoai()
        self.log.info("stop now")

    async def group_force_stop_xiaoai(self):
        """强制停止组内所有设备"""
        device_id_list = self.xiaomusic.device_manager.get_group_device_id_list(
            self.group_name
        )
        self.log.info(f"group_force_stop_xiaoai {self.group_name} {device_id_list}")
        tasks = [self.force_stop_xiaoai(device_id) for device_id in device_id_list]
        results = await asyncio.gather(*tasks)
        self.log.info(f"group_force_stop_xiaoai {device_id_list} {results}")
        return results

    async def stop_after_minute(self, minute: int):
        """定时关机"""
        if self._stop_timer:
            self._stop_timer.cancel()
            self._stop_timer = None
            self.log.info("关机定时器已取消")

        async def _do_stop():
            await asyncio.sleep(minute * 60)
            try:
                await self.stop(arg1="notts")
            except Exception as e:
                self.log.exception(f"Execption {e}")

        self._stop_timer = asyncio.create_task(_do_stop())
        await self.do_tts(f"收到,{minute}分钟后将关机")

    async def cancel_next_timer(self):
        """取消下一首定时器"""
        self.log.info(f"cancel_next_timer did: {self.did}")
        if self._next_timer:
            self._next_timer.cancel()
            try:
                await self._next_timer
            except asyncio.CancelledError:
                pass
            self.log.info(f"下一曲定时器已取消 did: {self.did}")
            self._next_timer = None
        else:
            self.log.info(f"下一曲定时器不见了 did: {self.did}")

    async def cancel_group_next_timer(self):
        """取消组内所有设备的下一首定时器"""
        devices = self.xiaomusic.device_manager.get_group_devices(self.group_name)
        self.log.info(f"cancel_group_next_timer {devices}")
        for device in devices.values():
            await device.cancel_next_timer()

    def get_cur_play_list(self):
        """获取当前播放列表名称"""
        return self.device.cur_playlist

    def cancel_all_timer(self):
        """清空所有定时器"""
        self.log.info("in cancel_all_timer")
        if self._next_timer:
            self._next_timer.cancel()
            self._next_timer = None
            self.log.info("cancel_all_timer _next_timer.cancel")

        if self._stop_timer:
            self._stop_timer.cancel()
            self._stop_timer = None
            self.log.info("cancel_all_timer _stop_timer.cancel")

        if self._tts_timer:
            self._tts_timer.cancel()
            self._tts_timer = None
            self.log.info("cancel_all_timer _tts_timer.cancel")

        if self._prefetch_timer:
            self._prefetch_timer.cancel()
            self._prefetch_timer = None
            self.log.info("cancel_all_timer _prefetch_timer.cancel")

    @classmethod
    def dict_clear(cls, d):
        """清空设备字典并取消所有定时器"""
        for key in list(d):
            val = d.pop(key)
            val.cancel_all_timer()

    def find_cur_playlist(self, name):
        """根据当前歌曲匹配歌曲列表

        匹配顺序：
        1. 收藏
        2. 最近新增
        3. 排除（全部,所有歌曲,所有电台）
        4. 所有歌曲
        5. 所有电台
        6. 全部
        """
        music_list = self.xiaomusic.music_library.music_list
        if name in music_list.get("收藏", []):
            return "收藏"
        if name in music_list.get("最近新增", []):
            return "最近新增"
        for list_name, play_list in music_list.items():
            if (list_name not in ["全部", "所有歌曲", "所有电台"]) and (
                name in play_list
            ):
                return list_name
        if name in music_list.get("所有歌曲", []):
            return "所有歌曲"
        if name in music_list.get("所有电台", []):
            return "所有电台"
        return "全部"

    async def handle_selection(self, index):
        """处理用户选择第几个歌曲

        Args:
            index: 用户选择的序号（从1开始）
        """
        if (
            not self._pending_selection
            or index < 1
            or index > len(self._pending_selection)
        ):
            await self.xiaomusic.do_tts(self.did, "选择无效")
            return

        selected_name = self._pending_selection[index - 1]
        self.log.info(f"用户选择了第{index}个: {selected_name}")
        # 保持待选择状态不变，支持用户继续选择其他歌曲
        await self._playmusic(selected_name)
