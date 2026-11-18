"""状态机测试。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.state import InvalidTransition, Stage, Task  # noqa: E402


class TestTransitions(unittest.TestCase):
    def test_happy_path_reaches_delivered(self):
        task = Task(task_id="t1")
        stages = [
            "submit",
            "plan_ready",
            "casting_ready",
            "lock_casting",
            "storyboard_start",
            "board_ready",
            "lock_board",
            "start_generate",
            "qa",
            "qa_pass",
            "compose_done",
            "approve",
        ]
        for event in stages:
            task.fire(event)
        self.assertEqual(task.stage, Stage.DELIVERED)
        self.assertTrue(task.is_terminal)

    def test_generation_is_impossible_before_board_lock(self):
        """生成只能在 BOARD_LOCKED 之后——由转移表结构保证，不靠 if 判断。"""
        task = Task(task_id="t2")
        task.advance("submit", "plan_ready", "casting_ready", "lock_casting")
        self.assertEqual(task.stage, Stage.CASTING_LOCKED)
        with self.assertRaises(InvalidTransition):
            task.fire("start_generate")

    def test_gates_are_waiting_states(self):
        task = Task(task_id="t3")
        task.advance("submit", "plan_ready", "casting_ready")
        self.assertTrue(task.is_waiting_human)
        self.assertEqual(task.stage, Stage.AWAITING_CASTING_LOCK)

    def test_reject_goes_to_revising_not_failed(self):
        """客户改需求不是系统失败。"""
        task = Task(task_id="t4")
        task.advance("submit", "plan_ready", "casting_ready")
        task.fire("reject")
        self.assertEqual(task.stage, Stage.REVISING)

    def test_failure_recovers_to_planning(self):
        task = Task(task_id="t5")
        task.advance("submit")
        task.fire("fail")
        self.assertEqual(task.stage, Stage.FAILED)
        task.fire("retry")
        self.assertEqual(task.stage, Stage.PLANNING)

    def test_invalid_event_lists_options(self):
        task = Task(task_id="t6")
        with self.assertRaises(InvalidTransition) as ctx:
            task.fire("lock_board")
        self.assertIn("submit", str(ctx.exception))

    def test_qa_fail_enters_repairing_then_back(self):
        task = Task(task_id="t7")
        task.advance(
            "submit", "plan_ready", "casting_ready", "lock_casting",
            "storyboard_start", "board_ready", "lock_board",
            "start_generate", "qa",
        )
        task.fire("qa_fail")
        self.assertEqual(task.stage, Stage.REPAIRING)
        task.fire("qa")
        self.assertEqual(task.stage, Stage.QA)


class TestPersistence(unittest.TestCase):
    def test_round_trip_keeps_stage_and_history(self):
        task = Task(task_id="t8", budget_cap_cny=120.0)
        task.advance("submit", "plan_ready", "casting_ready")
        data = task.to_dict()

        restored = Task.from_dict(data)
        self.assertEqual(restored.stage, Stage.AWAITING_CASTING_LOCK)
        self.assertEqual(restored.budget_cap_cny, 120.0)
        self.assertEqual(len(restored.history), len(task.history))
        # 恢复后仍可继续推进，说明挂起态是真的可恢复
        restored.fire("lock_casting")
        self.assertEqual(restored.stage, Stage.CASTING_LOCKED)

    def test_history_records_every_event(self):
        task = Task(task_id="t9")
        task.advance("submit", "plan_ready")
        events = [item["event"] for item in task.history]
        self.assertEqual(events, ["<init>", "submit", "plan_ready"])


if __name__ == "__main__":
    unittest.main()
