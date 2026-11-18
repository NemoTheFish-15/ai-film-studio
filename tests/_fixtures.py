"""测试夹具：构造计划与模型档位，避免每个用例重复样板。"""
from __future__ import annotations

from app.domain import (
    CameraMove,
    CharacterRef,
    CharacterSpec,
    CharacterVersion,
    ProductionPlan,
    Scene,
    Shot,
    ShotSize,
)
from app.pricing import Measured, ModelProfile, PricingRule


def make_profile(
    *,
    model_id: str = "kling-test",
    price_per_second: float = 0.6,
    first_pass_rate: float | None = 0.72,
    samples: int = 20,
) -> ModelProfile:
    return ModelProfile(
        model_id=model_id,
        provider="test",
        region="cn",
        durations=(4.0, 5.0, 6.0),
        resolutions=("720p", "1080p"),
        supports_first_frame=True,
        supports_last_frame=False,
        max_multi_ref=2,
        supports_audio=False,
        pricing=PricingRule(kind="per_second", unit_price_cny=price_per_second),
        measured=Measured(first_pass_rate=first_pass_rate, samples=samples),
    )


def make_character(character_id: str = "c1", version: int = 1) -> CharacterVersion:
    return CharacterVersion(
        character_id=character_id,
        name="主角",
        version=version,
        spec=CharacterSpec(face="鹅蛋脸", hair="短发", wardrobe="米色风衣"),
        locked_at="2026-11-18T10:00:00+00:00",
    )


def make_plan(
    *,
    shots: int = 8,
    duration: float = 5.0,
    characters: tuple[tuple[str, int], ...] = (("c1", 1),),
    budget: float = 200.0,
    camera_move: CameraMove = CameraMove.PUSH_IN,
) -> ProductionPlan:
    refs = tuple(CharacterRef(cid, ver) for cid, ver in characters)
    shot_list = tuple(
        Shot(
            shot_id=f"S{index:02d}",
            scene_id="sc1",
            duration=duration,
            shot_size=ShotSize.MEDIUM,
            camera_move=camera_move,
            action=f"动作 {index}",
            characters=refs,
        )
        for index in range(1, shots + 1)
    )
    return ProductionPlan(scenes=(Scene(scene_id="sc1", shots=shot_list),), budget_cap_cny=budget)
