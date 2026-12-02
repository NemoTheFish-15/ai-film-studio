"""产品宣传片模板：确定性、不变量、画风/表单注入。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.promo import (  # noqa: E402
    DEFAULT_STYLE,
    PRODUCT_ID,
    VISUAL_STYLES,
    PromoSpec,
    build_promo_plan,
)
from app.settings import ProviderConfig, SettingsStore  # noqa: E402
from app.validate import validate_plan  # noqa: E402


def spec(**kwargs) -> PromoSpec:
    base = {
        "product_name": "晨光台灯",
        "tagline": "把夜晚调成喜欢的颜色",
        "features": ["无级调光", "护眼光型", "无线充电"],
        "audience": "夜间阅读的人",
        "aspect": "16:9",
        "visual_style": "animation_2d",
    }
    base.update(kwargs)
    return PromoSpec.from_dict(base)


class TestPromoTemplate(unittest.TestCase):
    def test_plan_fits_global_invariants(self):
        built = build_promo_plan(spec())
        self.assertEqual(built.plan.shot_count, 8)
        self.assertEqual(built.plan.total_duration, 32.0)
        self.assertEqual(
            validate_plan(
                built.plan,
                locked_versions={built.character.character_id: built.character.version},
            ),
            [],
        )

    def test_deterministic(self):
        first = build_promo_plan(spec())
        second = build_promo_plan(spec())
        self.assertEqual(first.plan, second.plan)
        self.assertEqual(first.script, second.script)

    def test_product_and_style_are_in_actions(self):
        built = build_promo_plan(spec())
        actions = " ".join(shot.action for shot in built.plan.shots)
        self.assertIn("晨光台灯", actions)
        self.assertIn("无级调光", actions)
        self.assertIn("护眼光型", actions)
        self.assertIn(VISUAL_STYLES["animation_2d"]["prompt"], actions)
        self.assertIn("夜间阅读的人", actions)

    def test_every_shot_references_product_version(self):
        built = build_promo_plan(spec())
        for shot in built.plan.shots:
            self.assertEqual(shot.characters[0].character_id, PRODUCT_ID)
            self.assertEqual(shot.characters[0].version, 1)
        self.assertEqual(built.character.name, "晨光台灯")

    def test_invalid_form_values_fall_back(self):
        fallback = spec(visual_style="unknown", aspect="21:9", product_name="")
        self.assertEqual(fallback.visual_style, DEFAULT_STYLE)
        self.assertEqual(fallback.aspect, "9:16")
        self.assertEqual(fallback.product_name, "未命名产品")

    def test_string_features_and_missing_features(self):
        parsed = PromoSpec.from_dict({"features": "卖点甲，卖点乙,卖点丙"})
        self.assertEqual(parsed.features, ("卖点甲", "卖点乙", "卖点丙"))
        built = build_promo_plan(PromoSpec.from_dict({"product_name": "X"}))
        self.assertEqual(len(built.plan.shots), 8)
        self.assertIn("设计质感", built.plan.shots[2].action)


class TestImageConfigSlot(unittest.TestCase):
    def test_image_fields_round_trip_and_mask(self):
        store = SettingsStore(None)
        cfg = store.update(
            {
                "image_base_url": "https://img.example/v1",
                "image_api_key": "img-key-9876",
                "image_model": "image-v2",
            }
        )
        self.assertTrue(cfg.image_ready)
        masked = cfg.masked()
        self.assertEqual(masked["image_api_key"], "****9876")
        self.assertNotIn("img-key", str(masked))

    def test_masked_image_key_does_not_overwrite(self):
        store = SettingsStore(None)
        store.update({"image_api_key": "img-key-9876"})
        store.update({"image_api_key": "****9876"})
        self.assertEqual(store.config.image_api_key, "img-key-9876")

    def test_image_ready_needs_base_and_key(self):
        self.assertFalse(ProviderConfig(image_api_key="k").image_ready)
        self.assertFalse(ProviderConfig(image_base_url="https://x").image_ready)
        self.assertTrue(
            ProviderConfig(image_base_url="https://x", image_api_key="k").image_ready
        )


if __name__ == "__main__":
    unittest.main()
