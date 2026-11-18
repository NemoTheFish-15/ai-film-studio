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


def list_models(base_url: str, api_key: str, *, timeout: float = 8.0) -> list[str]:
    """拉取 OpenAI 兼容的可用模型列表（GET /models）。

    失败时抛 LLMError，错误信息按类型区分，便于前端展示：
    - 401/403 → 密钥无效或权限不足
    - 连接失败 → 地址不通
    - 结构异常 → 该服务不是 OpenAI 兼容接口
    """
    if not base_url or not api_key:
        raise LLMError("需要 Base URL 和 API Key")

    url = base_url.rstrip("/") + "/models"
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {api_key}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise LLMError(f"密钥无效或权限不足（HTTP {exc.code}）") from exc
        raise LLMError(f"HTTP {exc.code}: {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise LLMError("地址不通或超时，检查 Base URL") from exc
    except json.JSONDecodeError as exc:
        raise LLMError("返回不是 JSON，可能不是 OpenAI 兼容接口") from exc

    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise LLMError("返回结构里没有 data 列表")
    models = sorted({str(item.get("id")) for item in items if isinstance(item, dict) and item.get("id")})
    if not models:
        raise LLMError("该账号下没有可用模型")
    return models


#: 该接口拉不到（视频服务通常不是 OpenAI 兼容）时的常见候选，仅作输入提示
VIDEO_MODEL_HINTS = [
    "wan2.5-i2v-preview",
    "wan2.2-i2v-flash",
    "kling-v1",
    "kling-v1-5",
    "cogvideox-2",
    "MiniMax-Hailuo-02",
]
