"""端到端演示：一次从「计划」到「报价 → 冻结 → 结算」再到「改稿影响面」的完整走查。

运行：python scripts/demo.py
无需任何外部依赖与 API Key。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.domain import (  # noqa: E402
    CameraMove,
    CharacterRef,
    CharacterSpec,
    CharacterVersion,
    ProductionPlan,
    Scene,
    Shot,
    ShotSize,
)
from app.impact import build_impact  # noqa: E402
from app.pricing import (  # noqa: E402
    BudgetHold,
    Measured,
    ModelProfile,
    PricingRule,
    estimate_plan,
    make_quote,
)
from app.state import Stage, Task  # noqa: E402
from app.validate import validate_plan  # noqa: E402


def build_plan() -> ProductionPlan:
    """8 镜头 × 5s = 40s，符合 30–45s 的时长约束。"""
    shots = tuple(
        Shot(
            shot_id=f"S{index:02d}",
            scene_id="sc1",
            duration=5.0,
            shot_size=ShotSize.MEDIUM if index % 2 else ShotSize.CLOSE,
            camera_move=CameraMove.PUSH_IN if index % 3 else CameraMove.LIGHT_SWEEP,
            action=f"第 {index} 个镜头的动作描述",
            characters=(CharacterRef("c1", 1),) if index <= 5 else (),
        )
        for index in range(1, 9)
    )
    return ProductionPlan(
        scenes=(Scene(scene_id="sc1", shots=shots),), budget_cap_cny=200.0
    )


def main() -> None:
    print("=" * 62)
    print("1. 剧本 → 计划")
    print("=" * 62)
    plan = build_plan()
    print(f"镜头数 {plan.shot_count}，总时长 {plan.total_duration}s")

    print("\n" + "=" * 62)
    print("2. 角色定板（快照，不可变）")
    print("=" * 62)
    hero = CharacterVersion(
        character_id="c1",
        name="主角",
        version=1,
        spec=CharacterSpec(face="鹅蛋脸", hair="短发", wardrobe="米色风衣"),
        locked_at="2026-11-18T10:00:00+00:00",
    )
    print(f"已定板：{hero.name} v{hero.version}，发型={hero.spec.hair}")

    print("\n" + "=" * 62)
    print("3. 模型档位与报价")
    print("=" * 62)
    profile = ModelProfile(
        model_id="draft-model",
        provider="example",
        region="cn",
        durations=(4.0, 5.0, 6.0),
        resolutions=("720p", "1080p"),
        supports_first_frame=True,
        supports_last_frame=False,
        max_multi_ref=2,
        supports_audio=False,
        pricing=PricingRule(kind="per_second", unit_price_cny=0.6),
        measured=Measured(first_pass_rate=0.72, samples=20),
    )
    estimate = estimate_plan(plan, profile)
    print(f"有效一次通过率（小样本已向先验收缩）: {estimate.pass_rate:.2%}")
    print(
        f"报价区间：¥{estimate.min_cny} – ¥{estimate.expected_cny} – ¥{estimate.max_cny}"
    )

    quote = make_quote(
        estimate,
        model_id=profile.model_id,
        pricing_version="2026-11-01",
        now=datetime(2026, 11, 18, 10, 0, 0),
    )
    print(f"报价快照 {quote.quote_id}，有效期至 {quote.valid_until}")

    print("\n" + "=" * 62)
    print("4. 计划校验（6 项不变量）")
    print("=" * 62)
    issues = validate_plan(
        plan, locked_versions={"c1": 1}, expected_cost_cny=estimate.expected_cny
    )
    print("通过" if not issues else "\n".join(str(i) for i in issues))

    print("\n" + "=" * 62)
    print("5. 预算冻结 → 执行 → 结算")
    print("=" * 62)
    hold = BudgetHold(cap_cny=200.0)
    hold.hold(estimate.max_cny)
    print(f"冻结 ¥{estimate.max_cny}，可用 ¥{hold.available_cny}")
    released = hold.settle(estimate.expected_cny)
    print(
        f"实际支出 ¥{estimate.expected_cny}，释放 ¥{released}，"
        f"累计已花 ¥{hold.spent_cny}，剩余额度 ¥{hold.available_cny}"
    )

    print("\n" + "=" * 62)
    print("6. 改稿影响面：主角换发型 → v2")
    print("=" * 62)
    report = build_impact(
        plan, character_id="c1", from_version=1, to_version=2, profile=profile
    )
    print(f"受影响镜头 {report.shot_count} 个：{', '.join(report.shot_ids)}")
    print(f"需重生成时长 {report.total_duration}s，预计 ¥{report.expected_cost_cny}")
    print(
        f"整片重跑需 ¥{report.full_rerun_cost_cny}，只重做受影响镜头省 "
        f"¥{report.saved_cny}"
    )

    print("\n" + "=" * 62)
    print("7. 任务状态机走查")
    print("=" * 62)
    task = Task(task_id="demo-001", budget_cap_cny=200.0)
    task.advance("submit", "plan_ready", "casting_ready")
    print(f"停在 {task.stage.value}（等待人工定板）: {task.is_waiting_human}")
    task.advance("lock_casting", "storyboard_start", "board_ready", "lock_board")
    print(f"分镜定板后进入 {task.stage.value}，此时才允许生成")
    task.advance("start_generate", "qa", "qa_pass", "compose_done", "approve")
    print(f"最终 {task.stage.value}，共 {len(task.history) - 1} 次状态转移")
    assert task.stage is Stage.DELIVERED


if __name__ == "__main__":
    main()
