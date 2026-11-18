"""改稿影响面测试。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.domain import (  # noqa: E402
    CameraMove,
    CharacterRef,
    ProductionPlan,
    Scene,
    Shot,
    ShotSize,
)
from app.impact import affected_shots, build_impact  # noqa: E402
from _fixtures import make_plan, make_profile  # noqa: E402


def plan_with_mixed_characters() -> ProductionPlan:
    """8 个镜头：前 3 个引用 c1，后 5 个引用 c2。"""
    shots = []
    for index in range(1, 9):
        refs = (
            (CharacterRef("c1", 1),)
            if index <= 3
            else (CharacterRef("c2", 1),)
        )
        shots.append(
            Shot(
                shot_id=f"S{index:02d}",
                scene_id="sc1",
                duration=5.0,
                shot_size=ShotSize.MEDIUM,
                camera_move=CameraMove.PUSH_IN,
                action="动作",
                characters=refs,
            )
        )
    return ProductionPlan(
        scenes=(Scene(scene_id="sc1", shots=tuple(shots)),), budget_cap_cny=300.0
    )


class TestAffectedShots(unittest.TestCase):
    def test_only_shots_of_that_character(self):
        plan = plan_with_mixed_characters()
        hits = affected_shots(plan, "c1", new_version=2)
        self.assertEqual([s.shot_id for s in hits], ["S01", "S02", "S03"])

    def test_same_version_is_not_affected(self):
        plan = plan_with_mixed_characters()
        self.assertEqual(affected_shots(plan, "c1", new_version=1), ())

    def test_unknown_character_yields_empty(self):
        plan = plan_with_mixed_characters()
        self.assertEqual(affected_shots(plan, "c9", new_version=2), ())

    def test_invalid_version_rejected(self):
        with self.assertRaises(ValueError):
            affected_shots(plan_with_mixed_characters(), "c1", new_version=0)


class TestImpactReport(unittest.TestCase):
    def test_report_counts_and_cost(self):
        plan = plan_with_mixed_characters()
        profile = make_profile()
        report = build_impact(
            plan,
            character_id="c1",
            from_version=1,
            to_version=2,
            profile=profile,
        )
        self.assertEqual(report.shot_count, 3)
        self.assertAlmostEqual(report.total_duration, 15.0)
        self.assertGreater(report.expected_cost_cny, 0)
        # 只重做 3 个镜头，必然低于整片重跑
        self.assertLess(report.expected_cost_cny, report.full_rerun_cost_cny)
        self.assertGreater(report.saved_cny, 0)

    def test_full_impact_when_character_appears_everywhere(self):
        plan = make_plan(shots=8)
        report = build_impact(
            plan, character_id="c1", from_version=1, to_version=2, profile=make_profile()
        )
        self.assertEqual(report.shot_count, 8)
        self.assertAlmostEqual(report.saved_cny, 0.0, places=2)

    def test_target_version_must_increase(self):
        plan = plan_with_mixed_characters()
        with self.assertRaises(ValueError):
            build_impact(
                plan, character_id="c1", from_version=2, to_version=1,
                profile=make_profile(),
            )


if __name__ == "__main__":
    unittest.main()
