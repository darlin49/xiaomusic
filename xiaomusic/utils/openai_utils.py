#!/usr/bin/env python3
"""用于AI大模型调用的工具类"""

import asyncio
import json
import logging
from typing import Any

import aiohttp

log = logging.getLogger(__package__)

# 简化提示词，让 AI 自行理解歌手别称并输出网易云可搜索的正式名称
MUSIC_ANALYSIS_PROMPT = """
你是音乐播放口令解析器，解析结果将直接用于网易云音乐搜索。
请从用户指令中识别歌名和歌手，自行理解歌手的常见外号、简称、中英文拼写差异并转换成正式名称；只给歌名但能确定原唱时自动补全原唱歌手；歌名里的“的”不要拆错（如“你的答案”是歌名）；不确定的字段留空，不要编造，只输出 JSON：{"name": "歌曲名", "artist": "歌手名"}，不要任何解释或 Markdown。
"""


def create_openai_client(base_url: str, api_key: str) -> dict:
    """
    创建API客户端配置，返回包含base_url和api_key的字典

    Args:
        base_url: API的基础URL
        api_key: API密钥

    Returns:
        包含API配置信息的字典
    """
    return {
        "base_url": base_url,
        "api_key": api_key,
    }


# 默认使用通义千问API【阿里云百炼】: qwen-flash
async def call_openai_chat(
    client: dict,
    messages: list[dict[str, str]],
    model: str = "qwen-flash",
    temperature: float = 0.1,  # 更低的温度值以获得更一致的结果
    max_tokens: int | None = 100,  # 限制输出长度以提高速度
    timeout: int = 10,  # 减少超时时间
    extra_body: dict[str, Any] | None = None,
) -> str | None:
    """
    异步调用API聊天接口

    Args:
        client: 包含base_url和api_key的API配置字典
        messages: 消息列表，每个消息包含role和content
        model: 使用的模型名称
        temperature: 控制输出随机性的参数
        max_tokens: 最大输出token数
        timeout: 请求超时时间（秒）
        extra_body: 额外的请求体参数

    Returns:
        模型返回的内容，失败时返回None
    """
    try:
        base_url = client["base_url"]
        api_key = client["api_key"]
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        # 准备请求数据
        data = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }

        if max_tokens:
            data["max_tokens"] = max_tokens

        # 如果有额外参数，合并到请求数据中
        if extra_body:
            data.update(extra_body)

        # 使用aiohttp进行异步请求
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{base_url}/chat/completions",
                headers=headers,
                json=data,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as response:
                if response.status == 200:
                    result = await response.json()
                    content = result["choices"][0]["message"]["content"]
                    log.debug(
                        f"API call successful, response length: {len(content) if content else 0}"
                    )
                    return content
                else:
                    log.warning(
                        f"API call failed with status {response.status}: {await response.text()}"
                    )
                    return None

    except asyncio.TimeoutError:
        log.warning(f"API call timed out after {timeout} seconds")
        return None
    except Exception as e:
        log.warning(f"Error calling API: {e}")
        return None


async def analyze_music_command(
    command: str,
    # 默认使用通义千问API【阿里云百炼】: qwen-flash
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1",
    api_key: str = "",
    model: str = "qwen-flash",
    temperature: float = 0.1,  # 更低的温度值以获得更一致、更快的结果
) -> dict[str, str]:
    """
    快速分析音乐播放口令，提取歌曲名和歌手名

    Args:
        command: 用户的音乐播放指令
        base_url: API的基础URL
        api_key: API密钥
        model: 使用的模型名称
        temperature: 控制输出随机性的参数（较低值保持一致性）

    Returns:
        包含歌曲名和歌手名的字典，格式为 {"name": "歌曲名", "artist": "歌手名"}
    """
    try:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        # 准备请求数据
        data = {
            "model": model,
            "messages": [
                {"role": "system", "content": MUSIC_ANALYSIS_PROMPT},
                {"role": "user", "content": f"用户指令：{command}"},
            ],
            "temperature": temperature,
            "max_tokens": 100,  # 限制输出长度以提高速度
        }

        # 使用aiohttp进行异步请求
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{base_url}/chat/completions",
                headers=headers,
                json=data,
                timeout=aiohttp.ClientTimeout(total=10),  # 减少超时时间
            ) as response:
                if response.status == 200:
                    result = await response.json()
                    content = result["choices"][0]["message"]["content"]

                    # 快速提取JSON部分
                    start = content.find("{")
                    end = content.rfind("}") + 1
                    if start != -1 and end != 0:
                        json_str = content[start:end]
                        result = json.loads(json_str)
                        return {
                            "name": result.get("name", ""),
                            "artist": result.get("artist", ""),
                        }
                else:
                    log.debug(
                        f"API call failed with status {response.status}: {await response.text()}"
                    )
    except (asyncio.TimeoutError, json.JSONDecodeError, Exception) as e:
        log.warning("Music command analysis failed: %s", e)

    return {}


async def test_music_command(
    command: str,
    base_url: str,
    api_key: str,
    model: str,
    temperature: float = 0.1,
    timeout: int = 20,
) -> dict[str, Any]:
    """调试用：调用 AI 分析音乐口令，并返回原始内容、解析结果和耗时。"""
    import time

    started = time.monotonic()
    result: dict[str, Any] = {
        "success": False,
        "command": command,
        "request": {
            "url": f"{base_url.rstrip('/')}/chat/completions",
            "model": model,
            "temperature": temperature,
            "max_tokens": 100,
        },
        "http_status": None,
        "raw_content": None,
        "parsed": {},
        "usage": None,
        "finish_reason": None,
        "error": None,
        "elapsed_ms": None,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    data = {
        "model": model,
        "messages": [
            {"role": "system", "content": MUSIC_ANALYSIS_PROMPT},
            {"role": "user", "content": f"用户指令：{command}"},
        ],
        "temperature": temperature,
        "max_tokens": 100,
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                result["request"]["url"],
                headers=headers,
                json=data,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as response:
                result["http_status"] = response.status
                text = await response.text()
                if response.status != 200:
                    result["error"] = f"HTTP {response.status}: {text[:1000]}"
                    return result
                payload = json.loads(text)
                choice = (payload.get("choices") or [{}])[0]
                content = (choice.get("message") or {}).get("content") or ""
                result["raw_content"] = content
                result["finish_reason"] = choice.get("finish_reason")
                result["usage"] = payload.get("usage")
                start = content.find("{")
                end = content.rfind("}") + 1
                if start != -1 and end != 0:
                    try:
                        parsed = json.loads(content[start:end])
                        result["parsed"] = {
                            "name": parsed.get("name", ""),
                            "artist": parsed.get("artist", ""),
                        }
                    except json.JSONDecodeError as e:
                        result["error"] = f"JSON 解析失败: {e}"
                else:
                    result["error"] = "模型返回中没有找到 JSON"
                result["success"] = True
    except asyncio.TimeoutError:
        result["error"] = f"请求超时（{timeout} 秒）"
    except Exception as e:
        result["error"] = str(e)
    finally:
        result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
    return result


def format_openai_messages(conversation_history: list[str]) -> list[dict[str, str]]:
    """
    将对话历史格式化为API所需的格式

    Args:
        conversation_history: 对话历史列表，交替包含用户和助手的消息

    Returns:
        格式化后的消息列表
    """
    messages = []
    for i, msg in enumerate(conversation_history):
        role = "user" if i % 2 == 0 else "assistant"
        messages.append({"role": role, "content": msg})
    return messages


async def stream_openai_chat(
    client: dict,
    messages: list[dict[str, str]],
    model: str = "TBStars2-200B-A13B",
    temperature: float = 0.7,
) -> str | None:
    """
    流式调用API聊天接口

    Args:
        client: 包含base_url和api_key的API配置字典
        messages: 消息列表
        model: 使用的模型名称
        temperature: 控制输出随机性的参数

    Returns:
        完整的流式响应内容，失败时返回None
    """
    try:
        base_url = client["base_url"]
        api_key = client["api_key"]
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        # 准备请求数据
        data = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,  # 启用流式响应
        }

        # 使用aiohttp进行异步请求
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{base_url}/chat/completions", headers=headers, json=data
            ) as response:
                if response.status == 200:
                    full_content = ""
                    # 逐行读取流式响应
                    async for line in response.content:
                        line_str = line.decode("utf-8").strip()

                        if line_str.startswith("data: ") and line_str != "data: [DONE]":
                            data_str = line_str[6:]  # 移除 'data: ' 前缀
                            try:
                                chunk_data = json.loads(data_str)
                                if chunk_data["choices"] and chunk_data["choices"][0][
                                    "delta"
                                ].get("content"):
                                    content_piece = chunk_data["choices"][0]["delta"][
                                        "content"
                                    ]
                                    full_content += content_piece
                                    # 可以在这里实时处理流式返回的内容
                                    print(content_piece, end="", flush=True)
                            except json.JSONDecodeError:
                                continue

                    print()  # 换行
                    return full_content
                else:
                    log.error(
                        f"Stream API call failed with status {response.status}: {await response.text()}"
                    )
                    return None

    except Exception as e:
        log.error(f"Error in stream_openai_chat: {e}")
        return None
