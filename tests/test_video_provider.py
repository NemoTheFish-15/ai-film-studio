"""视频 provider 单测：不联网，用假 provider 验证契约与回退行为。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.settings import ProviderConfig  # noqa: E402
from app.video_provider import (  # noqa: E402
    FAILED,
    SUCCEEDED,
    OpenAIVideoProvider,
    RelayRouterVeoProvider,
    VideoError,
    VideoTask,
    _pick,
    build_provider,
    save_video,
)


class StubProvider:
    """可控的假 provider：验证 Web 层行为，不依赖网络。"""

    name = "stub"

    def __init__(self, *, submit_error: str = "", task: VideoTask | None = None) -> None:
        self.submit_error = submit_error
        self.task = task or VideoTask("running", "t1")
        self.submitted: list[tuple[str, float]] = []
        self.downloaded: list[str] = []

    def submit(self, prompt: str, duration: float) -> str:
        if self.submit_error:
            raise VideoError(self.submit_error)
        self.submitted.append((prompt, duration))
        return "t1"

    def poll(self, task_id: str) -> VideoTask:
        return self.task

    def download(self, video_url: str) -> bytes:
        self.downloaded.append(video_url)
        return b"\x00" * 2048


class TestPick(unittest.TestCase):
    def test_nested_paths(self) -> None:
        data = {"output": {"task_id": "abc"}, "data": {"items": [{"url": "u"}]}}
        self.assertEqual(_pick(data, "id", "output.task_id"), "abc")
        self.assertEqual(_pick(data, "data.items.0.url"), "u")
        self.assertEqual(_pick(data, "missing"), "")

    def test_ignores_empty_values(self) -> None:
        self.assertEqual(_pick({"status": "", "id": "x"}, "status", "id"), "x")


class TestProviderConfig(unittest.TestCase):
    def test_build_provider_requires_url_and_key(self) -> None:
        self.assertIsNone(build_provider(ProviderConfig()))
        self.assertIsNone(build_provider(ProviderConfig(video_base_url="https://x/v1")))
        self.assertIsNone(build_provider(ProviderConfig(video_api_key="k")))

    def test_build_provider_ok(self) -> None:
        p = build_provider(ProviderConfig(
            video_base_url="https://api.example.com/v1/",
            video_api_key="secret",
            video_model="model-x",
        ))
        self.assertIsInstance(p, OpenAIVideoProvider)
        self.assertEqual(p.base_url, "https://api.example.com/v1")
        self.assertEqual(p.model, "model-x")

    def test_secret_masked_for_frontend(self) -> None:
        # 密钥必须留在内存里供调用使用，但回传前端的 masked() 只能有后 4 位
        cfg = ProviderConfig(video_base_url="https://x", video_api_key="super-secret-key")
        masked = cfg.masked()
        self.assertNotIn("super-secret-key", str(masked))
        self.assertTrue(masked["video_api_key"].endswith("****key") or masked["video_api_key"].startswith("****"))


class TestStubContract(unittest.TestCase):
    def test_submit_and_poll(self) -> None:
        stub = StubProvider(task=VideoTask("succeeded", "t1", video_url="http://v"))
        tid = stub.submit("一只猫走过街道", 5.0)
        self.assertEqual(tid, "t1")
        self.assertEqual(stub.submitted, [("一只猫走过街道", 5.0)])
        task = stub.poll(tid)
        self.assertEqual(task.status, "succeeded")
        self.assertEqual(stub.download(task.video_url), b"\x00" * 2048)

    def test_submit_error(self) -> None:
        stub = StubProvider(submit_error="HTTP 401")
        with self.assertRaises(VideoError):
            stub.submit("x", 5.0)


class TestRelayRouterVeo(unittest.TestCase):
    """RelayRouter VEO 契约：路径、参数、任务号、轮询都必须对齐文档。"""

    def test_build_provider_selects_veo_for_relayrouter(self) -> None:
        p = build_provider(ProviderConfig(
            video_base_url="https://api.relayrouter.ai/v1",
            video_api_key="k",
            video_model="veo_3_1-fast",
        ))
        self.assertIsInstance(p, RelayRouterVeoProvider)

    def test_build_provider_selects_veo_by_model(self) -> None:
        p = build_provider(ProviderConfig(
            video_base_url="https://other.example.com/v1",
            video_api_key="k",
            video_model="veo-3.0-generate-001",
        ))
        self.assertIsInstance(p, RelayRouterVeoProvider)

    def test_build_provider_keeps_openai_for_others(self) -> None:
        p = build_provider(ProviderConfig(
            video_base_url="https://api.openai.com/v1",
            video_api_key="k",
            video_model="sora-2",
        ))
        self.assertIsInstance(p, OpenAIVideoProvider)
        self.assertNotIsInstance(p, RelayRouterVeoProvider)

    def test_submit_body_and_task_id(self) -> None:
        p = RelayRouterVeoProvider("https://api.relayrouter.ai/v1", "k", "veo_3_1-fast")
        captured: dict = {}
        import app.video_provider as vp

        original = vp._request_json

        def fake(url, *, method, body, api_key, timeout):
            captured.update(url=url, method=method, body=body)
            return {"code": 0, "data": {"task_id": "task_abc123"}, "message": "success"}

        vp._request_json = fake
        try:
            tid = p.submit("一只猫走过街道", 5.0)
        finally:
            vp._request_json = original
        self.assertEqual(tid, "task_abc123")
        self.assertEqual(captured["url"], "https://api.relayrouter.ai/v1/video/create")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["body"]["model"], "veo_3_1-fast")
        self.assertEqual(captured["body"]["prompt"], "一只猫走过街道")
        self.assertEqual(captured["body"]["seconds"], 5)
        self.assertEqual(captured["body"]["aspect_ratio"], "16:9")

    def test_poll_uses_querystring_and_parses_result(self) -> None:
        p = RelayRouterVeoProvider("https://api.relayrouter.ai/v1", "k", "veo_3_1-fast")
        captured: dict = {}
        import app.video_provider as vp

        original = vp._request_json

        def fake(url, *, api_key, timeout):
            captured["url"] = url
            return {"status": "succeeded", "id": "task_abc123", "video_url": "https://v.example/mp4"}

        vp._request_json = fake
        try:
            task = p.poll("task_abc123")
        finally:
            vp._request_json = original
        self.assertTrue(captured["url"].startswith("https://api.relayrouter.ai/v1/video/query?"))
        self.assertIn("id=task_abc123", captured["url"])
        self.assertIn("model=veo_3_1-fast", captured["url"])
        self.assertEqual(task.status, "succeeded")
        self.assertEqual(task.video_url, "https://v.example/mp4")

    def test_poll_failed_carries_reason(self) -> None:
        p = RelayRouterVeoProvider("https://api.relayrouter.ai/v1", "k", "veo_3_1-fast")
        import app.video_provider as vp

        original = vp._request_json

        def fake(url, *, api_key, timeout):
            return {"status": "failed", "id": "t1", "error": "余额不足"}

        vp._request_json = fake
        try:
            task = p.poll("t1")
        finally:
            vp._request_json = original
        self.assertEqual(task.status, "failed")
        self.assertIn("余额不足", task.error)


class TestSaveVideo(unittest.TestCase):
    def test_atomic_write(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = save_video(b"\x00" * 1024, Path(tmp), "S01_1.mp4")
            self.assertTrue(path.exists())
            self.assertEqual(path.read_bytes(), b"\x00" * 1024)
            self.assertFalse(path.with_suffix(".mp4.tmp").exists())


class TestHttpErrorDetail(unittest.TestCase):
    """HTTP 4xx 必须带出服务端错误体，不能只显示 Bad Request。"""

    def test_error_body_is_surfaced(self) -> None:
        import io
        import urllib.error
        import app.video_provider as vp

        body = b'{"error": {"message": "model not found: veo_3_1-fast"}}'
        exc = urllib.error.HTTPError("http://x", 400, "Bad Request", {}, io.BytesIO(body))
        original = vp.urllib.request.urlopen

        def fake(request, timeout):
            raise exc

        vp.urllib.request.urlopen = fake
        try:
            with self.assertRaises(VideoError) as ctx:
                vp._request_json("http://x", method="POST", body={}, timeout=1)
        finally:
            vp.urllib.request.urlopen = original
        msg = str(ctx.exception)
        self.assertIn("HTTP 400", msg)
        self.assertIn("model not found", msg)


class TestStatusSets(unittest.TestCase):
    def test_common_status_words(self) -> None:
        for word in ("succeeded", "completed", "success", "done"):
            self.assertIn(word, SUCCEEDED)
        for word in ("failed", "error", "cancelled"):
            self.assertIn(word, FAILED)


if __name__ == "__main__":
    unittest.main()
