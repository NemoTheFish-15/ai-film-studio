"""改稿影响面：角色升级版本后，哪些镜头需要重做、要花多少钱。

这是「镜头绑定 (character_id, version)」这个数据决定的直接产物——不是额外写的功能。
生产中这条查询等价于：

    SELECT s.shot_id, s.duration, m.unit_price
    FROM   shot s
    JOIN   shot_character sc ON sc.shot_id = s.shot_id
    WHERE  sc.character_id = :cid
      AND  sc.character_version < :new_version
      AND  s.state IN ('ready', 'approved', 'rendered');
"""
from __future__ import annotations

from dataclasses import dataclass

from .domain import ProductionPlan, Shot
from .pricing import ModelProfile, estimate_shot


@dataclass(frozen=True)
class ImpactReport:
    character_id: str
    from_version: int
    to_version: int
    shot_ids: tuple[str, ...]
    total_duration: float
    #: 只需重做受影响镜头，不必整片重跑
    expected_cost_cny: float
    #: 整片重跑的成本，用于对比「省了多少」
    full_rerun_cost_cny: float

    @property
    def shot_count(self) -> int:
        return len(self.shot_ids)

    @property
    def saved_cny(self) -> float:
        return round(self.full_rerun_cost_cny - self.expected_cost_cny, 2)


def affected_shots(
    plan: ProductionPlan, character_id: str, new_version: int
) -> tuple[Shot, ...]:
    """返回引用了该角色旧版本的镜头（按计划顺序，去重）。"""
    if new_version < 1:
        raise ValueError("版本号从 1 开始")
    seen: set[str] = set()
    result: list[Shot] = []
    for shot in plan.shots:
        if shot.shot_id in seen:
            continue
        for ref in shot.characters:
            if ref.character_id == character_id and ref.version < new_version:
                seen.add(shot.shot_id)
                result.append(shot)
                break
    return tuple(result)


def build_impact(
    plan: ProductionPlan,
    *,
    character_id: str,
    from_version: int,
    to_version: int,
    profile: ModelProfile,
) -> ImpactReport:
    """生成影响面报告，可直接展示给用户确认「影响 N 镜 / ¥X / 预计 Y 分钟」。"""
    if to_version <= from_version:
        raise ValueError("目标版本必须高于当前版本")

    hits = affected_shots(plan, character_id, to_version)
    affected_cost = sum(estimate_shot(s, profile).expected_cny for s in hits)
    full_cost = sum(estimate_shot(s, profile).expected_cny for s in plan.shots)

    return ImpactReport(
        character_id=character_id,
        from_version=from_version,
        to_version=to_version,
        shot_ids=tuple(s.shot_id for s in hits),
        total_duration=round(sum(s.duration for s in hits), 3),
        expected_cost_cny=round(affected_cost, 2),
        full_rerun_cost_cny=round(full_cost, 2),
    )
