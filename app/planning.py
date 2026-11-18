"""剧本 → 制作计划。

两条路径：
- 配了 LLM：让模型产出 JSON，再走严格校验；校验不过带着错误重试一次。
- 没配 / 调用失败 / 校验仍不过：**规则化兜底**，保证系统永远能出一版可人工修改的分镜。

兜底不是降级丢人，而是可用性底线：模型挂了也要能交付。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from .domain import (
    CameraMove,
    CharacterRef,
    ProductionPlan,
    Scene,
    Shot,
    ShotSize,
)
from .llm import LLMError, chat_json
from .settings import ProviderConfig
from .validate import ValidationIssue, validate_plan

DEFAULT_SCRIPT = (
    "清晨的窗边，主角端着杯子看向窗外。"
    "镜头缓慢推近，光扫过侧脸。"
    "她转身走向书架，抽出旧相册。"
    "手指划过照片，停留在一张合照上。"
    "窗外风起，窗帘轻轻摆动。"
    "她抬头，眼神从回忆里抽离。"
    "画面转向桌上摊开的信纸。"
    "最后一束光落在杯沿，画面淡出。"
)

SYSTEM_PROMPT = """你是影视分镜师。把剧本拆成镜头，只输出 JSON，不要解释。
格式：
{"scenes":[{"scene_id":"sc1","shots":[
  {"shot_id":"S01","duration":5,"shot_size":"close|medium|wide|full",
   "camera_move":"push_in|orbit|light_sweep|pan|static","action":"一句话描述"}
]}]}
硬约束：
- 镜头数 8–14，单镜时长 4–6 秒，总时长 30–45 秒
- 运镜只能取上面的枚举，禁止手持、快速旋转等大幅度动作
- 不要编造人物，角色用 character_id 表示（没有就留空）"""


@dataclass
class PlanResult:
    plan: ProductionPlan
    source: str  # llm | fallback
    elapsed_ms: int
    issues: list[ValidationIssue] = field(default_factory=list)
    note: str = ""


def _split_lines(script: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"[。！？!?\n；;]+", script or "") if p.strip()]
    return parts or ["空镜"]


def fallback_plan(
    script: str,
    *,
    character_id: str | None = "c1",
    budget_cny: float = 200.0,
    shot_count: int = 8,
) -> ProductionPlan:
    """规则兜底：一句一镜，固定 5 秒，运镜循环取白名单。"""
    lines = _split_lines(script)
    moves = [CameraMove.PUSH_IN, CameraMove.ORBIT, CameraMove.LIGHT_SWEEP, CameraMove.PAN]
    sizes = [ShotSize.CLOSE, ShotSize.MEDIUM, ShotSize.WIDE]

    shots: list[Shot] = []
    for index in range(shot_count):
        text = lines[index % len(lines)]
        refs = ()
        # 前 5 个镜头带角色，避免"全片没有人物"这种明显不合理的兜底
        if character_id and index < 5:
            refs = (CharacterRef(character_id, 1),)
        shots.append(
            Shot(
                shot_id=f"S{index + 1:02d}",
                scene_id="sc1",
                duration=5.0,
                shot_size=sizes[index % len(sizes)],
                camera_move=moves[index % len(moves)],
                action=text,
                characters=refs,
            )
        )
    return ProductionPlan(
        scenes=(Scene(scene_id="sc1", shots=tuple(shots)),),
        budget_cap_cny=budget_cny,
    )


def _coerce_plan(
    data: dict, *, budget_cny: float, allowed_ids: tuple[str, ...] = ()
) -> ProductionPlan:
    """把模型输出转成领域对象，做必要裁剪（不信任模型给的值）。"""
    scenes_raw = data.get("scenes")
    if not isinstance(scenes_raw, list) or not scenes_raw:
        raise LLMError("缺少 scenes")

    scenes: list[Scene] = []
    shot_seq = 0
    for scene_index, scene_raw in enumerate(scenes_raw):
        if not isinstance(scene_raw, dict):
            continue
        shots_raw = scene_raw.get("shots")
        if not isinstance(shots_raw, list):
            continue
        shots: list[Shot] = []
        for shot_raw in shots_raw:
            if not isinstance(shot_raw, dict):
                continue
            shot_seq += 1
            try:
                duration = float(shot_raw.get("duration", 5))
            except (TypeError, ValueError):
                duration = 5.0
            duration = round(min(6.0, max(4.0, duration)), 1)

            move_raw = str(shot_raw.get("camera_move", "push_in"))
            try:
                move = CameraMove(move_raw)
            except ValueError:
                move = CameraMove.STATIC

            size_raw = str(shot_raw.get("shot_size", "medium"))
            try:
                size = ShotSize(size_raw)
            except ValueError:
                size = ShotSize.MEDIUM

            characters: tuple[CharacterRef, ...] = ()
            cid = shot_raw.get("character_id")
            # 只接受已定板的角色 id，模型编出来的名字直接丢弃
            if isinstance(cid, str) and cid.strip() in allowed_ids:
                characters = (CharacterRef(cid.strip(), 1),)

            shots.append(
                Shot(
                    shot_id=str(shot_raw.get("shot_id") or f"S{shot_seq:02d}"),
                    scene_id=str(scene_raw.get("scene_id") or f"sc{scene_index + 1}"),
                    duration=duration,
                    shot_size=size,
                    camera_move=move,
                    action=str(shot_raw.get("action") or "未命名镜头")[:120],
                    characters=characters,
                )
            )
        if shots:
            scenes.append(
                Scene(scene_id=str(scene_raw.get("scene_id") or f"sc{scene_index + 1}"), shots=tuple(shots))
            )

    if not scenes:
        raise LLMError("没有解析出任何镜头")
    return ProductionPlan(scenes=tuple(scenes), budget_cap_cny=budget_cny)


def plan_from_script(
    script: str,
    config: ProviderConfig,
    *,
    locked_versions: dict[str, int] | None = None,
    budget_cny: float = 200.0,
    timeout: float = 20.0,
) -> PlanResult:
    """生成计划。永远返回一个可用的 plan，不会抛异常。"""
    started = time.perf_counter()
    locked = locked_versions or {}
    script = (script or "").strip() or DEFAULT_SCRIPT

    if not config.llm_ready:
        plan = fallback_plan(script, budget_cny=budget_cny)
        return PlanResult(
            plan=plan,
            source="fallback",
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            issues=validate_plan(plan, locked_versions=locked),
            note="未配置 LLM，使用规则化兜底",
        )

    prompt = f"剧本：\n{script}"
    note = ""
    plan = None
    for attempt in range(2):
        try:
            data = chat_json(config, SYSTEM_PROMPT, prompt, timeout=timeout)
            candidate = _coerce_plan(
                data, budget_cny=budget_cny, allowed_ids=tuple(locked)
            )
            issues = validate_plan(candidate, locked_versions=locked)
            if not issues:
                plan = candidate
                break
            # 把错误回给模型修一次
            note = "；".join(str(i) for i in issues[:3])
            prompt = f"{prompt}\n\n上一次的问题：{note}\n请修正后重新输出 JSON。"
        except LLMError as exc:
            note = str(exc)
            break

    if plan is None:
        plan = fallback_plan(script, budget_cny=budget_cny)
        return PlanResult(
            plan=plan,
            source="fallback",
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            issues=validate_plan(plan, locked_versions=locked),
            note=f"LLM 失败后兜底：{note}" if note else "LLM 失败后兜底",
        )

    return PlanResult(
        plan=plan,
        source="llm",
        elapsed_ms=int((time.perf_counter() - started) * 1000),
        issues=[],
        note=note,
    )
