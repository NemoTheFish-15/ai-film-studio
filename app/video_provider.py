"""视频生成 Provider：统一接口 + 通用异步视频 API 适配器 + 占位兜底。

设计要点：
1. 接口三件套：submit（提交）→ poll（查状态）→ download（取文件）。
   换厂商只需实现一个 adapter，不改上层状态机与审核逻辑。
2. base_url / api_key / model 全部来自前端设置面板的 ProviderConfig，
   不进代码、不进环境变量、不写日志。
3. 全程标准库 urllib，零新增依赖；所有网络调用带超时。
4. 解析响应时兼容多家厂商常见的字段名变体，但契约边界写清楚：
   假设的是"异步任务型"视频 API（提交返回任务号，轮询返回视频直链）。

无配置时调用方应走占位兜底，本模块不负责产生占位图。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from .settings import ProviderConfig

SUBMIT_TIMEOUT = 20.0
POLL_TIMEOUT = 8.0
DOWNLOAD_TIMEOUT = 60.0
MAX_WAIT_SECONDS = 600.0

SUCCEEDED = {"succeeded", "success", "completed", "complete", "finished", "done"}
FAILED = {"failed", "failure", "error", "cancelled", "canceled", "rejected"}


class VideoError(RuntimeError):
    """调用失败：网络、鉴权、返回格式都归到这里（消息里不含密钥）。"""


@dataclass(frozen=True)
class VideoTask:
    """一次轮询的结果。status ∈ running | succeeded | failed。"""

    status: str
    task_id: str
    video_url: str = ""
    error: str = ""


@runtime_checkable
class VideoProvider(Protocol):
    """视频生成服务契约。任何实现都要保证三件事都带超时。"""

    name: str

    def submit(self, prompt: str, duration: float) -> str:
        """提交生成任务，返回任务号。"""

    def poll(self, task_id: str) -> VideoTask:
        """查询任务状态；视频就绪时带 video_url。"""

    def download(self, video_url: str) -> bytes:
        """下载视频字节；失败抛 VideoError。"""


def _pick(data: object, *paths: str) -> str:
    """按候选路径取值，路径用 '.' 分隔；命中非空字符串即返回。"""
    for path in paths:
        node: object = data
        for part in path.split("."):
            if isinstance(node, dict):
                node = node.get(part)
            elif isinstance(node, list) and part.isdigit():
                index = int(part)
                node = node[index] if index < len(node) else None
            else:
                node = None
        if isinstance(node, str) and node.strip():
            return node.strip()
        if isinstance(node, (int, float)) and not isinstance(node, bool):
            return str(node)
    return ""


def _request_json(url: str, *, method: str = "GET", body: dict | None = None,
                  api_key: str = "", timeout: float) -> dict:
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # 不回显请求头，避免密钥进日志；但服务端返回的错误体是排错关键，要带出来
        detail = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                detail = _pick(parsed, "message", "error", "error.message", "detail", "msg")
                if not detail:
                    err = parsed.get("error")
                    detail = json.dumps(err, ensure_ascii=False) if isinstance(err, (dict, list)) else str(err or "")
            if not detail:
                detail = raw.strip()
        except (ValueError, OSError):
            pass
        detail = detail[:200].replace("\n", " ")  # 截断，避免超长响应灌进页面
        if exc.code in (401, 403):
            raise VideoError(f"密钥无效或权限不足（HTTP {exc.code}）：{detail}") from exc
        raise VideoError(f"HTTP {exc.code}: {exc.reason} — {detail}" if detail
                         else f"HTTP {exc.code}: {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise VideoError(f"地址不通或超时：{type(exc).__name__}") from exc
    except json.JSONDecodeError as exc:
        raise VideoError("返回不是 JSON，可能不是兼容的视频接口") from exc
    if not isinstance(payload, dict):
        raise VideoError("返回结构不是 JSON 对象")
    return payload


class OpenAIVideoProvider:
    """通用异步视频 API 适配器。

    假定的契约（可用子类覆盖路径）：
    - POST {base_url}/videos/generations  body={model?, prompt, seconds}
      → 返回 id / task_id / data.id / output.task_id
    - GET  {base_url}/videos/generations/{task_id}
      → status ∈ succeeded/failed/其他(视为进行中)，video_url 为视频直链
    - GET  video_url → 视频字节

    字段名做了常见变体兼容；遇到私有协议时，继承并覆盖三个路径 + 解析方法即可。
    """

    name = "openai-compatible"

    submit_path = "/videos/generations"
    poll_path = "/videos/generations/{task_id}"

    def __init__(self, base_url: str, api_key: str, model: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model.strip()

    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return self.base_url + path

    def submit(self, prompt: str, duration: float) -> str:
        body: dict[str, object] = {"prompt": prompt, "seconds": int(round(duration))}
        if self.model:
            body["model"] = self.model
        payload = _request_json(
            self._url(self.submit_path),
            method="POST",
            body=body,
            api_key=self.api_key,
            timeout=SUBMIT_TIMEOUT,
        )
        task_id = _pick(payload, "id", "task_id", "job_id", "data.id", "output.task_id")
        if not task_id:
            raise VideoError("提交成功但没有拿到任务号（检查返回结构）")
        return task_id

    def poll(self, task_id: str) -> VideoTask:
        quoted = urllib.parse.quote(task_id, safe="")
        payload = _request_json(
            self._url(self.poll_path.format(task_id=quoted)),
            api_key=self.api_key,
            timeout=POLL_TIMEOUT,
        )
        raw_status = _pick(
            payload, "status", "task_status", "state", "data.status",
            "output.task_status", "output.status",
        ).lower()
        if raw_status in SUCCEEDED:
            url = _pick(
                payload, "video_url", "url", "video", "data.video_url", "data.url",
                "output.video_url", "output.url", "results.0.url",
            )
            if not url:
                return VideoTask("running", task_id)
            return VideoTask("succeeded", task_id, video_url=url)
        if raw_status in FAILED:
            reason = _pick(payload, "error", "message", "reason", "data.error") or "生成服务返回失败"
            return VideoTask("failed", task_id, error=reason[:300])
        return VideoTask("running", task_id)

    def download(self, video_url: str) -> bytes:
        request = urllib.request.Request(
            video_url,
            headers={"Authorization": f"Bearer {self.api_key}"} if self.api_key else {},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
                content = response.read()
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            raise VideoError(f"下载视频失败：{type(exc).__name__}") from exc
        if len(content) < 1024:
            raise VideoError("下载到的内容过小，可能不是视频文件")
        return content


class RelayRouterVeoProvider(OpenAIVideoProvider):
    """RelayRouter 的 VEO 统一视频接口。

    实测契约（doc.relayrouter.ai + 真实 key 验证）：
    - 提交：POST {base}/video/create
        body = {model, prompt, aspect_ratio, seconds}
        返回 id / task_id / status=queued
      注：/video/generations 会返回 400 "Unsupported model type"，
          veo_3_1-fast 必须走 /video/create。
    - 轮询：GET {base}/video/query?id={task_id}&model={model}
        返回 status(queued/running/succeeded/failed) / video_url / progress / error
    - 下载：video_url 直链（沿用父类）

    这里用「路径 + 参数 + 解析」三处覆盖，不动上层状态机。
    """

    name = "relayrouter-veo"

    submit_path = "/video/create"
    poll_path = "/video/query"

    def submit(self, prompt: str, duration: float) -> str:
        body: dict[str, object] = {
            "model": self.model or "veo_3_1-fast",
            "prompt": prompt,
            "aspect_ratio": "16:9",
            "seconds": max(4, min(8, int(round(duration)))),
        }
        payload = _request_json(
            self._url(self.submit_path),
            method="POST",
            body=body,
            api_key=self.api_key,
            timeout=SUBMIT_TIMEOUT,
        )
        task_id = _pick(payload, "id", "task_id", "data.task_id", "data.id")
        if not task_id:
            raise VideoError("提交成功但没拿到任务号（检查 id / task_id）")
        return task_id

    def poll(self, task_id: str) -> VideoTask:
        # 轮询接口把任务号放在 querystring，不是路径里
        params = urllib.parse.urlencode({"id": task_id, "model": self.model or "veo_3_1-fast"})
        url = self._url(self.poll_path) + "?" + params
        payload = _request_json(url, api_key=self.api_key, timeout=POLL_TIMEOUT)
        raw_status = _pick(payload, "status", "task_status", "state", "data.status").lower()
        if raw_status in SUCCEEDED:
            video_url = _pick(payload, "video_url", "url", "video", "data.video_url", "data.url")
            if not video_url:
                return VideoTask("running", task_id)
            return VideoTask("succeeded", task_id, video_url=video_url)
        if raw_status in FAILED:
            reason = _pick(payload, "error", "message", "reason", "detail") or "生成服务返回失败"
            return VideoTask("failed", task_id, error=reason[:300])
        # 兼容 progress：100% 但还没给 url 视为仍在生成
        return VideoTask("running", task_id)


def build_provider(config: ProviderConfig) -> OpenAIVideoProvider | None:
    """从前端配置构造 provider；未配置完整时返回 None（走占位兜底）。

    自动选适配器：base_url 含 relayrouter / model 含 veo → RelayRouter VEO 契约；
    否则走通用 OpenAI 兼容契约。选择是确定性的，不依赖 AI 猜意图。
    """
    if not (config.video_base_url.strip() and config.video_api_key.strip()):
        return None
    base = config.video_base_url.strip()
    model = config.video_model.strip().lower()
    if "relayrouter" in base.lower() or "veo" in model:
        return RelayRouterVeoProvider(base_url=base, api_key=config.video_api_key, model=config.video_model)
    return OpenAIVideoProvider(
        base_url=base,
        api_key=config.video_api_key,
        model=config.video_model,
    )


def save_video(content: bytes, dest_dir: Path, filename: str) -> Path:
    """把视频字节写到静态目录，返回绝对路径；文件名由调用方生成（不含用户输入）。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / filename
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(content)
    tmp.replace(path)
    return path
