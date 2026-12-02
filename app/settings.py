"""运行期配置（密钥）。

三条硬规则：
1. **密钥不进代码、不进 git**。只来自前端设置面板，或本机 `.secrets.json`（已 gitignore）。
2. **读一次，之后走内存**。`load_once()` 在启动时读盘，之后 `config` 是纯内存访问，
   不会每次请求都读文件。
3. **接口只返回掩码**。任何响应里都不出现完整密钥，只有 `****abcd`。
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, fields
from pathlib import Path

MASK_PREFIX = "****"
ALLOWED_FIELDS = (
    "llm_base_url",
    "llm_api_key",
    "llm_model",
    "video_base_url",
    "video_api_key",
    "video_model",
    "image_base_url",
    "image_api_key",
    "image_model",
)
SECRET_FIELDS = ("llm_api_key", "video_api_key", "image_api_key")


@dataclass
class ProviderConfig:
    """外部服务配置。空字符串表示未配置。"""

    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    video_base_url: str = ""
    video_api_key: str = ""
    video_model: str = ""
    image_base_url: str = ""
    image_api_key: str = ""
    image_model: str = ""

    @property
    def llm_ready(self) -> bool:
        return bool(self.llm_api_key and self.llm_base_url and self.llm_model)

    @property
    def video_ready(self) -> bool:
        return bool(self.video_api_key and self.video_base_url)

    @property
    def image_ready(self) -> bool:
        return bool(self.image_api_key and self.image_base_url)

    def masked(self) -> dict:
        """给前端看的版本：密钥只留后 4 位。"""
        data = asdict(self)
        for name in SECRET_FIELDS:
            value = data.get(name) or ""
            data[name] = f"{MASK_PREFIX}{value[-4:]}" if value else ""
        return data


def is_masked(value: str) -> bool:
    return isinstance(value, str) and value.startswith(MASK_PREFIX)


class SettingsStore:
    """线程安全的内存配置，落盘只发生在 `save()`。"""

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = Path(path) if path else None
        self._config = ProviderConfig()
        self._lock = threading.RLock()
        self._loaded = False

    @property
    def config(self) -> ProviderConfig:
        """内存快照（不读盘、不加锁，调用方只读）。"""
        return self._config

    @property
    def loaded(self) -> bool:
        return self._loaded

    def load_once(self) -> ProviderConfig:
        """启动时调用一次。之后重复调用是空操作 —— 这就是"记忆"。"""
        with self._lock:
            if self._loaded:
                return self._config
            self._loaded = True
            if self._path and self._path.exists():
                try:
                    raw = json.loads(self._path.read_text(encoding="utf-8"))
                    self._config = self._build(raw)
                except (OSError, ValueError):
                    # 配置损坏不应阻断启动，退化为未配置
                    self._config = ProviderConfig()
            return self._config

    def update(self, payload: dict) -> ProviderConfig:
        """局部更新。掩码值会被忽略，避免把 `****abcd` 当成真 Key 写回去。"""
        with self._lock:
            data = asdict(self._config)
            for key in ALLOWED_FIELDS:
                if key not in payload:
                    continue
                value = payload[key]
                if not isinstance(value, str):
                    raise ValueError(f"{key} 必须是字符串")
                if is_masked(value):
                    continue
                data[key] = value.strip()
            self._config = ProviderConfig(**data)
            return self._config

    def save(self) -> None:
        """落盘（原子替换）。文件权限尽力收紧到 0600。"""
        if self._path is None:
            return
        with self._lock:
            payload = {k: v for k, v in asdict(self._config).items() if v}
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
            try:
                os.chmod(self._path, 0o600)
            except OSError:
                pass

    def clear(self) -> ProviderConfig:
        with self._lock:
            self._config = ProviderConfig()
            if self._path and self._path.exists():
                try:
                    self._path.unlink()
                except OSError:
                    pass
            return self._config

    @staticmethod
    def _build(raw: dict) -> ProviderConfig:
        valid = {f.name for f in fields(ProviderConfig)}
        return ProviderConfig(**{k: str(v) for k, v in raw.items() if k in valid})
