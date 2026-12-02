"""计划校验测试：6 项不变量逐条验证。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.domain import CameraMove  # noqa: E402
from app.validate import validate_plan  # noqa: E402
from _fixtures import make_plan  # noqa: E402

LOCKED = {"c1": 1, "c2": 1}


def codes(plan, **kwargs) -> list[str]:
    kwargs.setdefault("locked_versions", LOCKED)
    return [issue.code for issue in validate_plan(plan, **kwargs)]


class TestValidPlan(unittest.TestCase):
    def test_default_plan_passes(self):
        """8 镜头 × 5s = 40s，落在 30–45s 区间内。"""
        self.assertEqual(codes(make_plan()), [])


class TestInvariants(unittest.TestCase):
    def test_shot_duration_too_long(self):
        plan = make_plan(duration=7.0)
        self.assertIn("shot_duration", codes(plan))

    def test_shot_duration_too_short(self):
        plan = make_plan(duration=2.0)
        self.assertIn("shot_duration", codes(plan))

    def test_plan_duration_too_short(self):
        # 6 镜 × 4s = 24s < 30s
        plan = make_plan(shots=6, duration=4.0)
        self.assertIn("plan_duration", codes(plan))

    def test_shot_count_too_few(self):
        plan = make_plan(shots=5, duration=6.0)  # 30s 合法，但镜头数 5 < 8
        found = codes(plan)
        self.assertIn("shot_count", found)
        self.assertNotIn("plan_duration", found)

    def test_shot_count_too_many(self):
        plan = make_plan(shots=15, duration=4.5)  # 67.5s 会同时超时长
        self.assertIn("shot_count", codes(plan))

    def test_character_not_locked(self):
        plan = make_plan(characters=(("c_unknown", 1),))
        self.assertIn("character_not_locked", codes(plan))

    def test_character_version_ahead_of_lock(self):
        plan = make_plan(characters=(("c1", 3),))
        self.assertIn("character_version_ahead", codes(plan))

    def test_budget_cap_exceeded(self):
        plan = make_plan(budget=10.0)
        self.assertIn("budget_cap", codes(plan, expected_cost_cny=99.0))

    def test_budget_within_cap(self):
        plan = make_plan(budget=500.0)
        self.assertNotIn("budget_cap", codes(plan, expected_cost_cny=99.0))


class TestCameraWhitelist(unittest.TestCase):
    def test_allowed_moves_are_accepted(self):
        for move in CameraMove:
            plan = make_plan(camera_move=move)
            self.assertNotIn("camera_move", codes(plan), msg=move.value)

    def test_unknown_move_is_rejected(self):
        # 绕过枚举校验，模拟模型返回了不认识的运镜名
        plan = make_plan()
        object.__setattr__(plan.shots[0], "camera_move", "handheld_shake")
        self.assertIn("camera_move", codes(plan))


class TestIssueRendering(unittest.TestCase):
    def test_issue_contains_shot_id(self):
        plan = make_plan(duration=9.0)
        issues = validate_plan(plan, locked_versions=LOCKED)
        self.assertTrue(any("S01" in str(issue) for issue in issues))


class TestDataIntegrity(unittest.TestCase):
    def test_duplicate_shot_id_is_rejected(self):
        plan = make_plan()
        object.__setattr__(plan.shots[1], "shot_id", plan.shots[0].shot_id)
        self.assertIn("duplicate_shot_id", codes(plan))

    def test_unknown_shot_size_is_rejected(self):
        plan = make_plan()
        object.__setattr__(plan.shots[0], "shot_size", "huge")
        self.assertIn("shot_size", codes(plan))

    def test_missing_scene_is_rejected(self):
        plan = make_plan()
        object.__setattr__(plan.shots[0], "scene_id", "sc_unknown")
        self.assertIn("scene_missing", codes(plan))


if __name__ == "__main__":
    unittest.main()
