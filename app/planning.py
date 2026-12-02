"""剧本 → 制作计划 + 角色草案。

两条路径：
- 配了 LLM：让模型产出 JSON（镜头 + 角色槽位），再走严格校验；校验不过带着错误重试一次。
- 没配 / 调用失败 / 校验仍不过：**规则化兜底**，保证系统永远能出一版可人工修改的分镜。

兜底不是降级丢人，而是可用性底线：模型挂了也要能交付。
角色草案来自剧本（LLM 输出优先，规则抽取兜底），供人物形象板块独立定板。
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

SYSTEM_PROMPT = """你是影视分镜师。把剧本拆成镜头，并给出角色槽位，只输出 JSON，不要解释。
格式：
{"characters":[{"character_id":"c1","name":"林","spec":{"face":"鹅蛋脸","hair":"短发"}}],
 "scenes":[{"scene_id":"sc1","shots":[
  {"shot_id":"S01","duration":5,"shot_size":"close|medium|wide|full",
   "camera_move":"push_in|orbit|light_sweep|pan|static","action":"一句话描述",
   "character_id":"c1"}
]}]}
硬约束：
- 镜头数 8–14，单镜时长 4–6 秒，总时长 30–45 秒
- 运镜只能取上面的枚举，禁止手持、快速旋转等大幅度动作
- 不要编造人物，character_id 只能用提示里给出的 id；没有就留空"""

CHARACTER_SLOTS = ("face", "hair", "body", "wardrobe", "accessories", "age", "style")


@dataclass
class PlanResult:
    plan: ProductionPlan
    source: str  # llm | fallback
    elapsed_ms: int
    issues: list[ValidationIssue] = field(default_factory=list)
    note: str = ""
    #: 角色草案，供人物形象板块定板；每项含 character_id / name / spec / version
    characters: tuple[dict, ...] = ()


def _split_lines(script: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"[。！？!?\n；;]+", script or "") if p.strip()]
    return parts or ["空镜"]


def extract_characters(script: str) -> tuple[dict, ...]:
    """从剧本抽取角色草案。LLM 不可用时至少给一个「主角」，流程不空转。"""
    text = script or ""
    names: list[str] = []
    patterns = (
        r"(?:角色|人物|主角)[：:]\s*([\u4e00-\u9fa5A-Za-z·]{1,8})",
        r"([\u4e00-\u9fa5]{2,4})(?:说道|说|道|看向|转身|抬头|拿起)",
    )
    noise = {"镜头", "画面", "窗外", "手指", "最后", "秘密", "一个人"}
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            name = match.group(1).strip()
            if name and name not in names and name not in noise:
                names.append(name)
    if not names:
        names = ["主角"]

    characters = []
    for index, name in enumerate(names[:3], start=1):
        characters.append(
            {
                "character_id": f"c{index}",
                "name": name,
                "version": 1,
                "spec": {
                    "face": "待定",
                    "hair": "短发",
                    "body": "中等身形",
                    "wardrobe": "米色风衣",
                    "accessories": "无",
                    "age": "成年",
                    "style": "写实电影感",
                },
            }
        )
    return tuple(characters)


def _resolve_characters(script: str, locked: dict[str, int]) -> tuple[dict, ...]:
    """已有定板角色时保留 id 与版本；否则按剧本生成草案。"""
    derived = extract_characters(script)
    if not locked:
        return derived
    result = []
    for index, cid in enumerate(locked):
        base = dict(derived[index]) if index < len(derived) else dict(derived[0])
        base["character_id"] = cid
        base["version"] = locked[cid]
        result.append(base)
    return tuple(result)


def _coerce_characters(data: dict) -> tuple[dict, ...]:
    """把模型给出的角色槽位裁剪成安全结构，不信任任意字段。"""
    raw = data.get("characters")
    if not isinstance(raw, list):
        return ()
    result: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        cid = str(item.get("character_id") or f"c{index + 1}").strip()[:32]
        if not cid or cid in seen:
            continue
        seen.add(cid)
        spec_raw = item.get("spec") if isinstance(item.get("spec"), dict) else {}
        spec = {
            slot: str(spec_raw.get(slot, "") or "").strip()[:40]
            for slot in CHARACTER_SLOTS
        }
        result.append(
            {
                "character_id": cid,
                "name": str(item.get("name") or cid).strip()[:20],
                "version": 1,
                "spec": spec,
            }
        )
    return tuple(result[:4])


def _merge_characters(
    base: tuple[dict, ...], incoming: tuple[dict, ...]
) -> tuple[dict, ...]:
    """LLM 角色只补全名字与槽位，id/版本以已定板的为准。"""
    if not incoming:
        return base
    indexed = {c["character_id"]: c for c in base}
    for item in incoming:
        cid = item["character_id"]
        if cid in indexed:
            updated = dict(indexed[cid])
            updated["name"] = item["name"] or updated["name"]
            updated["spec"] = {
                key: value or updated["spec"].get(key, "")
                for key, value in item["spec"].items()
            }
            indexed[cid] = updated
        else:
            indexed[cid] = item
    return tuple(indexed.values())


def fallback_plan(
    script: str,
    *,
    character_id: str | None = "c1",
    budget_cny: float = 200.0,
    shot_count: int = 8,
    character_version: int = 1,
) -> ProductionPlan:
    """规则兜底：一句一镜，固定 5 秒，运镜循环取白名单。

    character_version 跟随当前定板版本，避免角色升版后新计划仍绑 v1。
    """
    lines = _split_lines(script)
    moves = [CameraMove.PUSH_IN, CameraMove.ORBIT, CameraMove.LIGHT_SWEEP, CameraMove.PAN]
    sizes = [ShotSize.CLOSE, ShotSize.MEDIUM, ShotSize.WIDE]

    shots: list[Shot] = []
    for index in range(shot_count):
        text = lines[index % len(lines)]
        refs = ()
        # 前 5 个镜头带角色，避免"全片没有人物"这种明显不合理的兜底
        if character_id and index < 5:
            refs = (CharacterRef(character_id, character_version),)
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
    data: dict,
    *,
    budget_cny: float,
    allowed_ids: tuple[str, ...] = (),
    locked_versions: dict[str, int] | None = None,
) -> ProductionPlan:
    """把模型输出转成领域对象，做必要裁剪（不信任模型给的值）。"""
    scenes_raw = data.get("scenes")
    if not isinstance(scenes_raw, list) or not scenes_raw:
        raise LLMError("缺少 scenes")

    locked = locked_versions or {}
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
                characters = (CharacterRef(cid.strip(), locked.get(cid.strip(), 1)),)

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
                Scene(
                    scene_id=str(scene_raw.get("scene_id") or f"sc{scene_index + 1}"),
                    shots=tuple(shots),
                )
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
    """生成计划 + 角色草案。永远返回一个可用的 plan，不会抛异常。"""
    started = time.perf_counter()
    locked = locked_versions or {}
    script = (script or "").strip() or DEFAULT_SCRIPT
    characters = _resolve_characters(script, locked)

    def effective_locked(chars: tuple[dict, ...]) -> dict[str, int]:
        return {c["character_id"]: c.get("version", 1) for c in chars}

    if not config.llm_ready:
        first = characters[0]
        plan = fallback_plan(
            script,
            character_id=first["character_id"],
            character_version=first.get("version", 1),
            budget_cny=budget_cny,
        )
        return PlanResult(
            plan=plan,
            source="fallback",
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            issues=validate_plan(plan, locked_versions=effective_locked(characters)),
            note="未配置 LLM，使用规则化兜底",
            characters=characters,
        )

    character_hint = "；".join(f'{c["character_id"]}={c["name"]}' for c in characters)
    prompt = f"剧本：\n{script}\n\n已登记角色（character_id 只能用这些）：{character_hint}"
    note = ""
    plan = None
    for _attempt in range(2):
        try:
            data = chat_json(config, SYSTEM_PROMPT, prompt, timeout=timeout)
            incoming = _coerce_characters(data)
            if incoming:
                characters = _merge_characters(characters, incoming)
            current_locked = effective_locked(characters)
            candidate = _coerce_plan(
                data,
                budget_cny=budget_cny,
                allowed_ids=tuple(current_locked),
                locked_versions=current_locked,
            )
            issues = validate_plan(candidate, locked_versions=current_locked)
            if not issues:
                plan = candidate
                break
            note = "；".join(str(i) for i in issues[:3])
            prompt = f"{prompt}\n\n上一次的问题：{note}\n请修正后重新输出 JSON。"
        except LLMError as exc:
            note = str(exc)
            break

    if plan is None:
        first = characters[0]
        plan = fallback_plan(
            script,
            character_id=first["character_id"],
            character_version=first.get("version", 1),
            budget_cny=budget_cny,
        )
        return PlanResult(
            plan=plan,
            source="fallback",
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            issues=validate_plan(plan, locked_versions=effective_locked(characters)),
            note=f"LLM 失败后兜底：{note}" if note else "LLM 失败后兜底",
            characters=characters,
        )

    return PlanResult(
        plan=plan,
        source="llm",
        elapsed_ms=int((time.perf_counter() - started) * 1000),
        issues=[],
        note=note,
        characters=characters,
    )
