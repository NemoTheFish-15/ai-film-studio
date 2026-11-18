"""极简 OpenAI 兼容客户端。

只用标准库（urllib），不引入额外依赖。所有调用都带超时 —— 演示不能卡死。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from .settings import ProviderConfig

DEFAULT_TIMEOUT = 20.0


class LLMError(RuntimeError):
    """调用失败：网络、鉴权、返回格式都归到这里。"""


def _extract_json(text: str) -> dict:
    """从模型输出里抠出第一个 JSON 对象（容忍 ```json 包裹）。"""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    if start == -1:
        raise LLMError("模型输出里没有 JSON")
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start : index + 1])
                except json.JSONDecodeError as exc:
                    raise LLMError(f"JSON 解析失败: {exc}") from exc
    raise LLMError("JSON 不完整")


def chat_json(
    config: ProviderConfig,
    system: str,
    user: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """调用 /chat/completions，返回解析后的 JSON。"""
    if not config.llm_ready:
        raise LLMError("LLM 未配置")

    url = config.llm_base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": config.llm_model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.2,
        "max_tokens": 1600,
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config.llm_api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # 注意：不回显请求头，避免密钥进日志
        raise LLMError(f"HTTP {exc.code}: {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise LLMError(f"调用失败: {type(exc).__name__}") from exc

    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("响应结构不符合预期") from exc
    return _extract_json(content)
