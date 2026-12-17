"""命令处理模块

负责语音指令的解析、匹配和路由。
"""

import asyncio
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from xiaomusic.xiaomusic import XiaoMusic
from xiaomusic.config import KEY_WORD_ARG_BEFORE_DICT

if TYPE_CHECKING:
    pass


class CommandHandler:
    """命令处理器

    负责解析用户的语音指令，匹配对应的命令，并路由到相应的处理方法。
    """

    def __init__(self, config, log, xiaomusic_instance: "XiaoMusic"):
        """初始化命令处理器

        Args:
            config: 配置对象
            log: 日志对象
            xiaomusic_instance: XiaoMusic 主类实例，用于调用命令执行方法
        """
        self.config = config
        self.log = log
        self.xiaomusic = xiaomusic_instance
        self.last_cmd = ""

    async def do_check_cmd(self, did="", query="", ctrl_panel=True, **kwargs):
        """检查并执行命令
        这是命令处理的入口方法，负责：
        1. 记录命令
        2. 匹配命令
        3. 执行对应的方法
        4. 处理未匹配的情况

        Args:
            did: 设备ID
            query: 用户查询/命令
            ctrl_panel: 是否来自控制面板
            **kwargs: 其他参数
        """
        self.log.info(f"收到消息:{query} 控制面板:{ctrl_panel} did:{did}")

        # 记录最后一条命令
        self.last_cmd = query

        try:
            device = self.xiaomusic.device_manager.devices[did]
            # 保存小爱原生解析出的歌曲信息，供播放流程和 AI 结果比对
            xiaoai_song = kwargs.get("xiaoai_song")
            device._xiaoai_native_song = xiaoai_song
            if xiaoai_song and (xiaoai_song.get("name") or xiaoai_song.get("artist")):
                self.log.info(
                    "小爱原生解析: %s - %s",
                    xiaoai_song.get("name", ""),
                    xiaoai_song.get("artist", ""),
                )
            # 匹配命令
            opvalue, oparg = self.match_cmd(device, query, ctrl_panel)
            if not opvalue:
                # 未匹配到 XiaoMusic 指令，说明这是普通对话/问答，应交给小爱自己回答。
                # 这里不能调用 check_replay()：默认 continue_play=False 时它会在 1 秒后
                # 调 _play()，进而 player_pause/player_stop 并重新下发歌曲，打断小爱回答。
                return

            # 播放类指令：先让网易云/本地搜索和下载准备歌曲，
            # 等音频准备就绪、真正下发 URL 前再由 _playmusic 打断小爱原生回答/播放。
            play_like_cmds = (
                "play",
                "play_next",
                "play_prev",
                "online_play",
                "online_playlist_play",
                "singer_play",
            )
            if opvalue in play_like_cmds:
                self.log.info("播放类指令: 先搜索/准备歌曲，下发播放前再打断小爱")
            else:
                # 非播放类指令执行前先停止小爱，避免播放"不支持"提示
                await device.group_force_stop_xiaoai()

            # 执行命令
            func = getattr(self.xiaomusic, opvalue)
            await func(did=did, arg1=oparg)

        except Exception as e:
            self.log.exception(f"Execption {e}")

    def match_cmd(self, device, query, ctrl_panel):
        """匹配命令

        根据用户输入的查询字符串，匹配对应的命令和参数。

        匹配策略：
        1. 优先完全匹配
        2. 然后按配置的优先级顺序进行模糊匹配
        3. 检查是否在激活命令列表中

        Args:
            device: 设备
            query: 用户查询字符串
            ctrl_panel: 是否来自控制面板

        Returns:
            tuple: (命令值, 命令参数)，未匹配返回 (None, None)
        """
        # 检查是否有待选择的歌曲
        if device._pending_selection:
            patternarg = r"^第?([零一二三四五六七八九十百千万亿]+)[个首条集]$"
            matcharg = re.match(patternarg, query)
            if matcharg:
                self.log.info(f"匹配到选择指令. query:{query}")
                return "select_index", query

        # 优先处理完全匹配
        opvalue = self.check_full_match_cmd(device, query, ctrl_panel)
        if opvalue:
            self.log.info(f"完全匹配指令. query:{query} opvalue:{opvalue}")
            # 自定义口令
            if opvalue.startswith("exec#"):
                code = opvalue.split("#", 1)[1]
                return "exec", code
            return opvalue, ""

        # 按优先级顺序进行模糊匹配
        for opkey in self.config.key_match_order:
            patternarg = rf"(.*){opkey}(.*)"
            # 匹配参数
            matcharg = re.match(patternarg, query)
            if not matcharg:
                continue

            argpre = matcharg.groups()[0]
            argafter = matcharg.groups()[1]
            self.log.debug(
                "matcharg. opkey:%s, argpre:%s, argafter:%s",
                opkey,
                argpre,
                argafter,
            )

            # 根据配置决定参数位置
            oparg = argafter
            if opkey in KEY_WORD_ARG_BEFORE_DICT:
                oparg = argpre

            opvalue = self.config.key_word_dict.get(opkey)

            # 检查是否在激活命令中
            active_cmd_arr = self.config.get_active_cmd_arr()
            if (
                not ctrl_panel
                and not device.is_playing
                and active_cmd_arr
                and opvalue not in active_cmd_arr
                and opkey not in active_cmd_arr
            ):
                self.log.info(f"不在激活命令中 {opvalue}")
                continue

            self.log.info(f"匹配到指令. opkey:{opkey} opvalue:{opvalue} oparg:{oparg}")

            # 自定义口令
            if opvalue.startswith("exec#"):
                code = opvalue.split("#", 1)[1]
                return "exec", code
            return opvalue, oparg

        self.log.info(f"未匹配到指令 {query} {ctrl_panel}")
        return None, None

    def check_full_match_cmd(self, device, query, ctrl_panel):
        """检查是否完全匹配命令

        检查查询字符串是否与配置的命令关键词完全一致。

        Args:
            device: 设备
            query: 用户查询字符串
            ctrl_panel: 是否来自控制面板

        Returns:
            str: 匹配的命令值，未匹配返回 None
        """
        if query not in self.config.key_match_order:
            return None

        active_cmd_arr = self.config.get_active_cmd_arr()
        opvalue = self.config.key_word_dict.get(query)
        # 控制面板/正在播放时允许执行/是否在激活命令中
        if (
            ctrl_panel
            or device.is_playing
            or not active_cmd_arr
            or opvalue in active_cmd_arr
        ):
            return opvalue
