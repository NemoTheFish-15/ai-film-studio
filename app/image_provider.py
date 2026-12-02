"""图片生成 Provider：画风驱动的人物三视图。

设计要点：
1. 画风是确定性映射（VISUAL_STYLES），不是让 AI 猜；不同画风 → 不同风格提示词。
2. 契约对齐 RelayRouter / OpenAI 兼容图像接口：
   POST {base}/images/generations
   body = {model, prompt, n, size, image_input?}
   → data[0].url 或 data[0].b64_json
3. 三视图一致性：正视图先生成，侧视 / 背视把正视图 URL 作为参考图传入，
   让模型沿用同一人物的面部与服装，避免三张图三个人。
4. 全程标准库 urllib，零新增依赖；失败抛 ImageError，由上层决定回退。
"""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from pathlib import Path

from .settings import ProviderConfig

IMAGE_TIMEOUT = 45.0
DOWNLOAD_TIMEOUT = 30.0

# 画风 → 英文风格描述（写进图片提示词，确定性，不让模型自由发挥）
STYLE_PROMPT: dict[str, str] = {
    "live_action": "photorealistic live-action portrait, natural lighting, shallow depth of field, cinematic photography",
    "cinematic": "cinematic film still, dramatic studio lighting, rich color grading, photorealistic",
    "animation_2d": "2D animation style, flat illustration, clean linework, bright palette",
    "animation_3d": "3D animated character render, soft materials, rounded shapes, clean background",
}
DEFAULT_STYLE_PROMPT = STYLE_PROMPT["live_action"]

# 三个视角各自的构图要求
VIEW_DIRECTIVE: dict[str, str] = {
    "front": "front-facing character reference sheet, neutral expression, full upper body, plain solid background, symmetrical",
    "side": "side profile view of the SAME character, facing left, matching outfit and hairstyle, plain solid background",
    "back": "back view of the SAME character, matching outfit and hairstyle, plain solid background",
}


class ImageError(RuntimeError):
    """图片生成失败：网络、鉴权、返回格式都归到这里（消息不含密钥）。"""


def style_prompt(style_key: str) -> str:
    return STYLE_PROMPT.get(style_key, DEFAULT_STYLE_PROMPT)


def build_prompt(character_name: str, spec: dict, view: str, style_key: str) -> str:
    """把角色特征 + 画风 + 视角拼成一条确定性提示词。"""
    traits = []
    for key in ("hair", "wardrobe", "accessories", "face", "body"):
        value = (spec or {}).get(key)
        if value:
            traits.append(f"{key}: {value}")
    trait_text = ", ".join(traits) if traits else "distinctive appearance"
    return (
        f"{style_prompt(style_key)}. "
        f"Character: {character_name}. {trait_text}. "
        f"{VIEW_DIRECTIVE.get(view, VIEW_DIRECTIVE['front'])}. "
        f"Character reference sheet, consistent design, no text, no watermark."
    )


def _request(url: str, *, body: dict, api_key: str, timeout: float) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                detail = str(parsed.get("message") or parsed.get("error") or "")
            if not detail:
                detail = raw.strip()
        except (ValueError, OSError):
            pass
        detail = detail[:200].replace("\n", " ")
        raise ImageError(f"HTTP {exc.code}: {detail}" if detail else f"HTTP {exc.code}: {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ImageError(f"地址不通或超时：{type(exc).__name__}") from exc
    except json.JSONDecodeError as exc:
        raise ImageError("返回不是 JSON，可能不是兼容的图像接口") from exc
    if not isinstance(payload, dict):
        raise ImageError("返回结构不是 JSON 对象")
    return payload


def _extract_image(payload: dict) -> str:
    data = payload.get("data")
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, dict):
            url = first.get("url") or first.get("image_url")
            if isinstance(url, str) and url.startswith("http"):
                return url
            b64 = first.get("b64_json") or first.get("image")
            if isinstance(b64, str) and b64.startswith("data:"):
                return b64
            if isinstance(b64, str) and len(b64) > 100:
                return "data:image/png;base64," + b64
    # 兼容部分中转把 url 放在顶层
    for key in ("image_url", "url", "output"):
        value = payload.get(key)
        if isinstance(value, str) and value.startswith("http"):
            return value
    raise ImageError("返回里没有图片地址（检查 data[0].url）")


def generate_view(
    config: ProviderConfig,
    *,
    name: str,
    spec: dict,
    view: str,
    style_key: str,
    reference_url: str = "",
) -> str:
    """生成单张视图，返回图片 URL 或 data URL。reference_url 用于保持角色一致。"""
    if not (config.image_base_url.strip() and config.image_api_key.strip()):
        raise ImageError("图片模型未配置")
    base = config.image_base_url.rstrip("/")
    body: dict[str, object] = {
        "model": config.image_model or "doubao-seedream-4-5-251128",
        "prompt": build_prompt(name, spec, view, style_key),
        "n": 1,
        "size": "1024x1024",
    }
    if reference_url:
        body["image_input"] = [reference_url]
    payload = _request(base + "/images/generations", body=body,
                       api_key=config.image_api_key, timeout=IMAGE_TIMEOUT)
    return _extract_image(payload)


def download_image(url: str) -> bytes:
    """把图片 URL 下载为字节；data URL 直接解码。"""
    if url.startswith("data:"):
        try:
            return base64.b64decode(url.split(",", 1)[1])
        except (IndexError, ValueError) as exc:
            raise ImageError("data URL 解码失败") from exc
    request = urllib.request.Request(url, headers={"User-Agent": "ai-film-studio/1.0"}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
            content = response.read()
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
        raise ImageError(f"下载图片失败：{type(exc).__name__}") from exc
    if len(content) < 1024:
        raise ImageError("下载到的图片过小")
    return content


def save_image(content: bytes, dest_dir: Path, filename: str) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / filename
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(content)
    tmp.replace(path)
    return path
