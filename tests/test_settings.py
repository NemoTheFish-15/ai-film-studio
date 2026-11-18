"""配置存储测试：掩码、记忆（只读一次）、落盘与清除。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.settings import ProviderConfig, SettingsStore, is_masked  # noqa: E402

# 临时目录放在项目内，避免沙箱对系统 %TEMP% 的写限制
TMP_ROOT = Path(__file__).resolve().parent / ".tmp"
TMP_ROOT.mkdir(exist_ok=True)


class _TempDir:
    """轻量临时目录：退出时尽力清理，不因只读属性抛错。"""

    def __init__(self) -> None:
        self.path = TMP_ROOT / uuid.uuid4().hex
        self.path.mkdir(parents=True, exist_ok=True)

    def __enter__(self) -> str:
        return str(self.path)

    def __exit__(self, *exc) -> bool:
        shutil.rmtree(self.path, ignore_errors=True)
        return False


def temp_dir() -> _TempDir:
    return _TempDir()


class TestMasking(unittest.TestCase):
    def test_masked_hides_full_key(self):
        cfg = ProviderConfig(llm_api_key="dummy-llm-key-3456", video_api_key="dummy-video-key-9999")
        masked = cfg.masked()
        self.assertEqual(masked["llm_api_key"], "****3456")
        self.assertEqual(masked["video_api_key"], "****9999")
        self.assertNotIn("dummy-llm", json.dumps(masked))
        self.assertNotIn("dummy-video-key", json.dumps(masked))

    def test_empty_key_stays_empty(self):
        self.assertEqual(ProviderConfig().masked()["llm_api_key"], "")

    def test_is_masked_detects_placeholder(self):
        self.assertTrue(is_masked("****3456"))
        self.assertFalse(is_masked("real-key-1234"))


class TestUpdate(unittest.TestCase):
    def test_update_sets_values(self):
        store = SettingsStore(None)
        cfg = store.update({"llm_api_key": " k1 ", "llm_model": "m1"})
        self.assertEqual(cfg.llm_api_key, "k1")  # 去空格
        self.assertEqual(cfg.llm_model, "m1")

    def test_masked_value_does_not_overwrite_real_key(self):
        """前端回传 ****abcd 时不能把真 Key 覆盖成掩码。"""
        store = SettingsStore(None)
        store.update({"llm_api_key": "real-key-1234"})
        store.update({"llm_api_key": "****1234"})
        self.assertEqual(store.config.llm_api_key, "real-key-1234")

    def test_unknown_field_rejected(self):
        store = SettingsStore(None)
        with self.assertRaises(ValueError):
            store.update({"llm_api_key": 123})

    def test_ready_flags(self):
        store = SettingsStore(None)
        self.assertFalse(store.config.llm_ready)
        store.update({"llm_base_url": "https://x/v1", "llm_api_key": "k", "llm_model": "m"})
        self.assertTrue(store.config.llm_ready)
        self.assertFalse(store.config.video_ready)


class TestMemoryNotDisk(unittest.TestCase):
    def test_load_once_then_file_can_disappear(self):
        """核心诉求：配置只在启动时读一次，之后走内存。"""
        with temp_dir() as tmp:
            path = Path(tmp) / ".secrets.json"
            path.write_text(json.dumps({"llm_api_key": "cached-key-1234"}), encoding="utf-8")

            store = SettingsStore(path)
            store.load_once()
            self.assertEqual(store.config.llm_api_key, "cached-key-1234")

            # 删掉文件后仍然可用 —— 证明没有再读盘
            path.unlink()
            self.assertEqual(store.config.llm_api_key, "cached-key-1234")
            self.assertTrue(store.loaded)

    def test_load_once_is_idempotent(self):
        with temp_dir() as tmp:
            path = Path(tmp) / "s.json"
            path.write_text(json.dumps({"llm_model": "first"}), encoding="utf-8")
            store = SettingsStore(path)
            store.load_once()
            path.write_text(json.dumps({"llm_model": "second"}), encoding="utf-8")
            store.load_once()  # 第二次不应生效
            self.assertEqual(store.config.llm_model, "first")

    def test_corrupted_file_falls_back_to_empty(self):
        with temp_dir() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{not json", encoding="utf-8")
            store = SettingsStore(path)
            store.load_once()
            self.assertEqual(store.config.llm_api_key, "")


class TestPersistence(unittest.TestCase):
    def test_save_then_reload(self):
        with temp_dir() as tmp:
            path = Path(tmp) / "s.json"
            store = SettingsStore(path)
            store.update({"llm_api_key": "key-1", "llm_model": "m"})
            store.save()
            self.assertTrue(path.exists())

            again = SettingsStore(path)
            again.load_once()
            self.assertEqual(again.config.llm_api_key, "key-1")
            self.assertEqual(again.config.llm_model, "m")

    def test_empty_values_are_not_written(self):
        with temp_dir() as tmp:
            path = Path(tmp) / "s.json"
            store = SettingsStore(path)
            store.update({"llm_model": "m"})
            store.save()
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("llm_api_key", raw)

    def test_clear_removes_file_and_memory(self):
        with temp_dir() as tmp:
            path = Path(tmp) / "s.json"
            store = SettingsStore(path)
            store.update({"llm_api_key": "key-1"})
            store.save()
            store.clear()
            self.assertFalse(path.exists())
            self.assertEqual(store.config.llm_api_key, "")


if __name__ == "__main__":
    unittest.main()
