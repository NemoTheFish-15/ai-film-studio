"""剧本 → 计划测试：规则兜底、模型输出裁剪、失败回退。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.domain import CameraMove  # noqa: E402
from app.planning import (  # noqa: E402
    DEFAULT_SCRIPT,
    _coerce_plan,
    fallback_plan,
    plan_from_script,
)
from app.settings import ProviderConfig  # noqa: E402
from app.validate import validate_plan  # noqa: E402

LOCKED = {"c1": 1}


class TestFallbackPlan(unittest.TestCase):
    def test_produces_valid_plan(self):
        plan = fallback_plan(DEFAULT_SCRIPT)
        self.assertEqual(plan.shot_count, 8)
        self.assertAlmostEqual(plan.total_duration, 40.0)
        self.assertEqual(validate_plan(plan, locked_versions=LOCKED), [])

    def test_empty_script_still_produces_plan(self):
        plan = fallback_plan("")
        self.assertEqual(plan.shot_count, 8)
        self.assertEqual(validate_plan(plan, locked_versions=LOCKED), [])

    def test_first_five_shots_have_character(self):
        plan = fallback_plan(DEFAULT_SCRIPT)
        with_char = [s for s in plan.shots if s.characters]
        self.assertEqual(len(with_char), 5)

    def test_camera_moves_stay_in_whitelist(self):
        plan = fallback_plan(DEFAULT_SCRIPT)
        for shot in plan.shots:
            self.assertIn(shot.camera_move, set(CameraMove))


class TestCoerce(unittest.TestCase):
    def test_clamps_duration_and_unknown_move(self):
        data = {
            "scenes": [
                {
                    "scene_id": "sc1",
                    "shots": [
                        {"shot_id": "S01", "duration": 12, "camera_move": "handheld_shake",
                         "shot_size": "huge", "action": "测试", "character_id": "c1"},
                    ],
                }
            ]
        }
        plan = _coerce_plan(data, budget_cny=100.0, allowed_ids=("c1",))
        shot = plan.shots[0]
        self.assertEqual(shot.duration, 6.0)          # 12 → 上限 6
        self.assertEqual(shot.camera_move, CameraMove.STATIC)  # 非法运镜 → static
        self.assertTrue(shot.has_character)

    def test_drops_unknown_character(self):
        data = {"scenes": [{"shots": [{"action": "x", "character_id": "路人甲"}]}]}
        plan = _coerce_plan(data, budget_cny=100.0, allowed_ids=("c1",))
        self.assertFalse(plan.shots[0].has_character)

    def test_missing_scenes_raises(self):
        with self.assertRaises(Exception):
            _coerce_plan({"foo": 1}, budget_cny=100.0)


class TestPlanFromScript(unittest.TestCase):
    def test_without_llm_config_uses_fallback(self):
        result = plan_from_script(DEFAULT_SCRIPT, ProviderConfig(), locked_versions=LOCKED)
        self.assertEqual(result.source, "fallback")
        self.assertGreaterEqual(result.elapsed_ms, 0)
        self.assertIn("未配置", result.note)
        self.assertEqual(result.issues, [])

    def test_fallback_plan_is_valid_even_with_custom_script(self):
        script = "第一句。第二句！第三句？"
        result = plan_from_script(script, ProviderConfig(), locked_versions=LOCKED)
        self.assertEqual(result.source, "fallback")
        self.assertEqual(validate_plan(result.plan, locked_versions=LOCKED), [])

    def test_unreachable_llm_falls_back_fast(self):
        """配了假地址也必须快速回退，不能把演示卡住。"""
        cfg = ProviderConfig(
            llm_base_url="http://127.0.0.1:9/v1",  # 必定连接失败
            llm_api_key="sk-fake",
            llm_model="fake",
        )
        result = plan_from_script("一段剧本。", cfg, timeout=1.0)
        self.assertEqual(result.source, "fallback")
        self.assertLess(result.elapsed_ms, 8000)


if __name__ == "__main__":
    unittest.main()
