"""图片 provider 单测：画风映射、提示词构造、返回解析，不联网。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.image_provider import (  # noqa: E402
    STYLE_PROMPT,
    ImageError,
    _extract_image,
    build_prompt,
    download_image,
    save_image,
    style_prompt,
)


class TestStylePrompt(unittest.TestCase):
    def test_all_styles_map_distinctly(self) -> None:
        values = list(STYLE_PROMPT.values())
        self.assertEqual(len(values), len(set(values)))
        self.assertIn("photorealistic", STYLE_PROMPT["live_action"])
        self.assertIn("2D animation", STYLE_PROMPT["animation_2d"])
        self.assertIn("3D", STYLE_PROMPT["animation_3d"])

    def test_unknown_style_falls_back(self) -> None:
        self.assertEqual(style_prompt("nonsense"), STYLE_PROMPT["live_action"])

    def test_prompt_includes_style_and_view(self) -> None:
        spec = {"hair": "短发", "wardrobe": "米色风衣"}
        a = build_prompt("小林", spec, "front", "animation_2d")
        b = build_prompt("小林", spec, "side", "animation_2d")
        c = build_prompt("小林", spec, "front", "live_action")
        self.assertIn("小林", a)
        self.assertIn("短发", a)
        self.assertIn("2D animation", a)
        self.assertIn("front-facing", a)
        self.assertIn("side profile", b)
        self.assertNotEqual(a, b)   # 视角不同 → 提示词不同
        self.assertNotEqual(a, c)   # 画风不同 → 提示词不同


class TestExtractImage(unittest.TestCase):
    def test_url(self) -> None:
        self.assertEqual(_extract_image({"data": [{"url": "https://x/a.png"}]}), "https://x/a.png")

    def test_b64(self) -> None:
        out = _extract_image({"data": [{"b64_json": "A" * 200}]})
        self.assertTrue(out.startswith("data:image/png;base64,"))

    def test_missing(self) -> None:
        with self.assertRaises(ImageError):
            _extract_image({"data": []})


class TestImageIO(unittest.TestCase):
    def test_data_url_download(self) -> None:
        import base64
        raw = b"\x89PNG\r\n\x1a\n" + b"\x00" * 1024
        url = "data:image/png;base64," + base64.b64encode(raw).decode()
        self.assertEqual(download_image(url), raw)

    def test_atomic_save(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = save_image(b"\x00" * 2048, Path(tmp), "p1_live_action_front.png")
            self.assertTrue(path.exists())
            self.assertFalse(path.with_suffix(".png.tmp").exists())


if __name__ == "__main__":
    unittest.main()
