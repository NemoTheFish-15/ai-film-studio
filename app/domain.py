"""领域模型。

设计约束（与项目讲解文档一致）：
- 数据层不依赖任何模型 API，也不做 IO，纯数据结构 + 不变量常量。
- 角色定板后是**不可变快照**（CharacterVersion 为 frozen dataclass），镜头只引用 (character_id, version)。
- 时长区间取 4–6 秒：长片段形变率随长度线性上升，长片靠多镜头拼接。
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field


# ---- 业务不变量（集中定义，便于校验与调参）----
SHOT_DURATION_MIN = 4.0
SHOT_DURATION_MAX = 6.0
PLAN_DURATION_MIN = 30.0
PLAN_DURATION_MAX = 45.0
PLAN_SHOT_MIN = 8
PLAN_SHOT_MAX = 14


class ShotSize(str, enum.Enum):
    """景别。"""

    CLOSE = "close"
    MEDIUM = "medium"
    WIDE = "wide"
    FULL = "full"


class CameraMove(str, enum.Enum):
    """运镜。刻意只保留低幅度动作，避免商品/人物形变。"""

    PUSH_IN = "push_in"
    ORBIT = "orbit"
    LIGHT_SWEEP = "light_sweep"
    PAN = "pan"
    STATIC = "static"


ALLOWED_CAMERA_MOVES = frozenset(CameraMove)


@dataclass(frozen=True)
class CharacterRef:
    """镜头对某个角色版本的引用。版本一旦定板就不再变化。"""

    character_id: str
    version: int


@dataclass(frozen=True)
class CharacterSpec:
    """槽位化的角色设定。

    刻意拆成槽位而不是一整段 prompt：用户说「换个发型」时，
    只有 hair 变化，其余槽位可以保留，支持局部重绘而不是整张重抽。
    """

    face: str = ""
    hair: str = ""
    body: str = ""
    wardrobe: str = ""
    accessories: str = ""
    age: str = ""
    style: str = ""

    def change(self, **kwargs: str) -> "CharacterSpec":
        """返回修改后的新规格（原对象不变）。"""
        data = {
            "face": self.face,
            "hair": self.hair,
            "body": self.body,
            "wardrobe": self.wardrobe,
            "accessories": self.accessories,
            "age": self.age,
            "style": self.style,
        }
        unknown = set(kwargs) - set(data)
        if unknown:
            raise KeyError(f"未知槽位: {sorted(unknown)}")
        data.update(kwargs)
        return CharacterSpec(**data)


@dataclass(frozen=True)
class CharacterVersion:
    """定板后的角色快照，不可变。"""

    character_id: str
    name: str
    version: int
    spec: CharacterSpec
    locked_at: str | None = None

    def __post_init__(self) -> None:
        if self.version < 1:
            raise ValueError("版本号从 1 开始")


@dataclass(frozen=True)
class Shot:
    """一个镜头。"""

    shot_id: str
    scene_id: str
    duration: float
    shot_size: ShotSize
    camera_move: CameraMove
    action: str
    characters: tuple[CharacterRef, ...] = ()
    dialogue: str | None = None

    @property
    def has_character(self) -> bool:
        return bool(self.characters)


@dataclass(frozen=True)
class Scene:
    scene_id: str
    shots: tuple[Shot, ...]


@dataclass
class ProductionPlan:
    """制作计划：场次 → 镜头。"""

    scenes: tuple[Scene, ...]
    budget_cap_cny: float

    @property
    def shots(self) -> tuple[Shot, ...]:
        return tuple(shot for scene in self.scenes for shot in scene.shots)

    @property
    def shot_count(self) -> int:
        return len(self.shots)

    @property
    def total_duration(self) -> float:
        return round(sum(shot.duration for shot in self.shots), 3)

    def find_shot(self, shot_id: str) -> Shot | None:
        for shot in self.shots:
            if shot.shot_id == shot_id:
                return shot
        return None
