"""计划校验：9 项不变量。

校验器是代码，不是 prompt 里的一句「请确保」。模型产出的计划必须先过这一关，
不通过就把错误信息回给模型修复（最多两次），仍失败则走规则化兜底。
"""
from __future__ import annotations

from dataclasses import dataclass

from .domain import (
    ALLOWED_CAMERA_MOVES,
    PLAN_DURATION_MAX,
    PLAN_DURATION_MIN,
    PLAN_SHOT_MAX,
    PLAN_SHOT_MIN,
    SHOT_DURATION_MAX,
    SHOT_DURATION_MIN,
    ProductionPlan,
    ShotSize,
)


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    shot_id: str | None = None

    def __str__(self) -> str:
        prefix = f"[{self.code}]"
        if self.shot_id:
            return f"{prefix} {self.shot_id}: {self.message}"
        return f"{prefix} {self.message}"


def validate_plan(
    plan: ProductionPlan,
    *,
    locked_versions: dict[str, int],
    expected_cost_cny: float | None = None,
) -> list[ValidationIssue]:
    """返回全部问题；空列表表示通过。

    参数
    ----
    locked_versions : 已定板角色 → 版本号。未登记的角色视为未定板。
    expected_cost_cny : 报价期望值，用于预算不变量检查。
    """
    issues: list[ValidationIssue] = []

    # 1. 单镜时长区间（长片段形变率线性上升）
    for shot in plan.shots:
        if not (SHOT_DURATION_MIN <= shot.duration <= SHOT_DURATION_MAX):
            issues.append(
                ValidationIssue(
                    "shot_duration",
                    f"时长 {shot.duration}s 超出允许区间 "
                    f"[{SHOT_DURATION_MIN}, {SHOT_DURATION_MAX}]",
                    shot.shot_id,
                )
            )

    # 2. 总时长区间
    total = plan.total_duration
    if not (PLAN_DURATION_MIN <= total <= PLAN_DURATION_MAX):
        issues.append(
            ValidationIssue(
                "plan_duration",
                f"总时长 {total}s 超出 [{PLAN_DURATION_MIN}, {PLAN_DURATION_MAX}]",
            )
        )

    # 3. 镜头数区间
    if not (PLAN_SHOT_MIN <= plan.shot_count <= PLAN_SHOT_MAX):
        issues.append(
            ValidationIssue(
                "shot_count",
                f"镜头数 {plan.shot_count} 超出 [{PLAN_SHOT_MIN}, {PLAN_SHOT_MAX}]",
            )
        )

    # 4. 运镜白名单
    for shot in plan.shots:
        if shot.camera_move not in ALLOWED_CAMERA_MOVES:
            issues.append(
                ValidationIssue(
                    "camera_move",
                    f"运镜 {shot.camera_move} 不在白名单内",
                    shot.shot_id,
                )
            )

    # 4b. 编号唯一：审核、片段、历史都以 shot_id 为主键，重复会静默丢数据
    seen_ids: set[str] = set()
    for shot in plan.shots:
        if shot.shot_id in seen_ids:
            issues.append(
                ValidationIssue(
                    "duplicate_shot_id",
                    f"镜头编号 {shot.shot_id} 重复",
                    shot.shot_id,
                )
            )
        seen_ids.add(shot.shot_id)

    # 4c. 景别合法
    valid_sizes = set(ShotSize)
    for shot in plan.shots:
        if shot.shot_size not in valid_sizes:
            issues.append(
                ValidationIssue(
                    "shot_size",
                    f"景别 {shot.shot_size} 不在允许集合内",
                    shot.shot_id,
                )
            )

    # 4d. 场次引用存在
    known_scenes = {scene.scene_id for scene in plan.scenes}
    for shot in plan.shots:
        if shot.scene_id not in known_scenes:
            issues.append(
                ValidationIssue(
                    "scene_missing",
                    f"场次 {shot.scene_id} 不存在",
                    shot.shot_id,
                )
            )

    # 5. 角色版本绑定 + 可溯源
    for shot in plan.shots:
        for ref in shot.characters:
            if ref.character_id not in locked_versions:
                issues.append(
                    ValidationIssue(
                        "character_not_locked",
                        f"角色 {ref.character_id} 未在剧本中登记或未定板",
                        shot.shot_id,
                    )
                )
            elif ref.version > locked_versions[ref.character_id]:
                issues.append(
                    ValidationIssue(
                        "character_version_ahead",
                        f"角色 {ref.character_id} 引用版本 v{ref.version} "
                        f"高于已定板 v{locked_versions[ref.character_id]}",
                        shot.shot_id,
                    )
                )

    # 6. 预算上限
    if expected_cost_cny is not None and expected_cost_cny > plan.budget_cap_cny:
        issues.append(
            ValidationIssue(
                "budget_cap",
                f"期望成本 {expected_cost_cny:.2f} 超过预算上限 "
                f"{plan.budget_cap_cny:.2f}",
            )
        )

    return issues


def is_valid(plan: ProductionPlan, **kwargs) -> bool:
    return not validate_plan(plan, **kwargs)
