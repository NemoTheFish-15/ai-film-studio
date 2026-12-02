"""产品宣传片：确定性分镜模板。

设计原则
--------
剧本模式和宣传片模式在**系统层**分开下单，不让模型猜用户意图：
- 剧本模式 → `/api/plan`：解析剧本文本，产出场次与镜头。
- 宣传片模式 → `/api/promo/plan`：结构化表单按固定模板生成镜头，全程无 LLM 调用。

模板输出与剧本模式共用同一套 ProductionPlan / 校验 / 定板 / 生成链路，
因此下游 five-page 流程、审核与溯源完全复用。
"""
from __future__ import annotations

from dataclasses import dataclass

from .domain import (
    CameraMove,
    CharacterRef,
    CharacterSpec,
    CharacterVersion,
    ProductionPlan,
    Scene,
    Shot,
    ShotSize,
)

#: 画风选项。label 给前端展示，prompt 会确定性写进每一条镜头提示词。
VISUAL_STYLES: dict[str, dict[str, str]] = {
    "live_action": {
        "label": "真人实拍",
        "prompt": "真人实拍质感，自然光影，浅景深，电影摄影",
    },
    "cinematic": {
        "label": "电影质感",
        "prompt": "电影级布光与调色，氛围感强，写实画面",
    },
    "animation_2d": {
        "label": "二维动画",
        "prompt": "二维动画风格，扁平插画，线条干净，色彩明快",
    },
    "animation_3d": {
        "label": "3D 动画",
        "prompt": "3D 动画渲染，柔和材质，圆润造型，干净背景",
    },
}

DEFAULT_STYLE = "live_action"

PRODUCT_ID = "p1"

# 8 镜 × 4s = 32s，落在 30–45s 的全局不变量内。
_SHOT_SECONDS = 4.0


@dataclass(frozen=True)
class PromoSpec:
    """产品宣传片下单表单（结构化，非自然语言）。"""

    product_name: str
    tagline: str = ""
    features: tuple[str, ...] = ()
    audience: str = ""
    aspect: str = "9:16"
    visual_style: str = DEFAULT_STYLE

    @classmethod
    def from_dict(cls, data: dict) -> "PromoSpec":
        def clean(value: object, limit: int = 120) -> str:
            return str(value or "").strip()[:limit]

        features = data.get("features") or ()
        if isinstance(features, str):
            features = [part for part in features.replace("，", ",").split(",")]
        feature_tuple = tuple(
            clean(item, 60) for item in features if clean(item, 60)
        )[:4]
        style = clean(data.get("visual_style"), 40) or DEFAULT_STYLE
        if style not in VISUAL_STYLES:
            style = DEFAULT_STYLE
        aspect = clean(data.get("aspect"), 10) or "9:16"
        if aspect not in {"9:16", "16:9", "1:1"}:
            aspect = "9:16"
        return cls(
            product_name=clean(data.get("product_name"), 40) or "未命名产品",
            tagline=clean(data.get("tagline"), 80),
            features=feature_tuple,
            audience=clean(data.get("audience"), 60),
            aspect=aspect,
            visual_style=style,
        )


@dataclass(frozen=True)
class PromoBuild:
    plan: ProductionPlan
    character: CharacterVersion
    script: str
    style_label: str


def build_promo_plan(spec: PromoSpec) -> PromoBuild:
    """由模板生成计划。同一份表单永远得到同一份分镜，可预期、可复现。"""
    style = VISUAL_STYLES[spec.visual_style]
    feature = list(spec.features) or ["设计质感", "核心功能", "使用体验"]
    while len(feature) < 3:
        feature.append(feature[-1] if feature else "产品细节")
    tagline = spec.tagline or f"认识{spec.product_name}"
    audience = spec.audience or "目标用户"

    def action(text: str) -> str:
        return f"{style['prompt']}；{text}"

    ref = (CharacterRef(PRODUCT_ID, 1),)
    shots = (
        Shot("S01", "promo", _SHOT_SECONDS, ShotSize.WIDE, CameraMove.PUSH_IN,
             action(f"光影中的{spec.product_name}剪影缓缓浮现，画面标语「{tagline}」渐显"), ref),
        Shot("S02", "promo", _SHOT_SECONDS, ShotSize.MEDIUM, CameraMove.LIGHT_SWEEP,
             action(f"{spec.product_name}正面完整亮相，光线扫过轮廓与材质"), ref),
        Shot("S03", "promo", _SHOT_SECONDS, ShotSize.CLOSE, CameraMove.PUSH_IN,
             action(f"微距特写：{feature[0]}，突出工艺与细节"), ref),
        Shot("S04", "promo", _SHOT_SECONDS, ShotSize.CLOSE, CameraMove.ORBIT,
             action(f"环绕展示：{feature[1]}，结构清晰、画面稳定"), ref),
        Shot("S05", "promo", _SHOT_SECONDS, ShotSize.MEDIUM, CameraMove.PAN,
             action(f"使用场景横移：{feature[2]}在真实环境中的表现"), ref),
        Shot("S06", "promo", _SHOT_SECONDS, ShotSize.WIDE, CameraMove.PUSH_IN,
             action(f"{audience}自然使用{spec.product_name}，氛围真实不摆拍"), ref),
        Shot("S07", "promo", _SHOT_SECONDS, ShotSize.CLOSE, CameraMove.STATIC,
             action(f"{spec.product_name}材质与做工特写，稳定画面突出质感"), ref),
        Shot("S08", "promo", _SHOT_SECONDS, ShotSize.MEDIUM, CameraMove.LIGHT_SWEEP,
             action(f"{spec.product_name}定格收尾，标语「{tagline}」再次出现"), ref),
    )
    plan = ProductionPlan(
        scenes=(Scene(scene_id="promo", shots=shots),),
        budget_cap_cny=200.0,
    )
    character = CharacterVersion(
        character_id=PRODUCT_ID,
        name=spec.product_name,
        version=1,
        spec=CharacterSpec(
            face="产品主体",
            hair="—",
            body=f"主打卖点：{'、'.join(feature[:3])}",
            wardrobe=f"目标受众：{audience}",
            accessories=f"画幅：{spec.aspect}",
            age="—",
            style=style["label"],
        ),
        locked_at="promo-template",
    )
    script = (
        f"【产品宣传片】{spec.product_name}\n"
        f"标语：{tagline}\n"
        f"卖点：{'、'.join(feature[:3])}\n"
        f"受众：{audience}\n"
        f"画幅：{spec.aspect}　画风：{style['label']}"
    )
    return PromoBuild(
        plan=plan,
        character=character,
        script=script,
        style_label=style["label"],
    )
