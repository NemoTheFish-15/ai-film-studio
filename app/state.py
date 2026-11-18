"""任务状态机。

设计要点（对应简历里的描述）：
1. 两次定板是**状态**，不是弹窗。AWAITING_* 落库后任务挂起，等审批事件推进。
2. REVISING 与 FAILED 分离：客户改需求不是系统失败，重试预算与统计口径不同。
3. 生成只能在 BOARD_LOCKED 之后发生——由转移表结构保证，而不是靠 if 判断。
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime, timezone


class Stage(str, enum.Enum):
    DRAFT = "draft"
    PLANNING = "planning"
    CASTING = "casting"
    AWAITING_CASTING_LOCK = "awaiting_casting_lock"
    CASTING_LOCKED = "casting_locked"
    STORYBOARDING = "storyboarding"
    AWAITING_BOARD_LOCK = "awaiting_board_lock"
    BOARD_LOCKED = "board_locked"
    GENERATING = "generating"
    QA = "qa"
    REPAIRING = "repairing"
    COMPOSITING = "compositing"
    AWAITING_FINAL = "awaiting_final"
    DELIVERED = "delivered"
    REVISING = "revising"
    FAILED = "failed"
    CANCELLED = "cancelled"


S = Stage

#: 转移表：当前阶段 → {事件: 下一阶段}
TRANSITIONS: dict[Stage, dict[str, Stage]] = {
    S.DRAFT: {"submit": S.PLANNING},
    S.PLANNING: {"plan_ready": S.CASTING, "fail": S.FAILED, "cancel": S.CANCELLED},
    S.CASTING: {"casting_ready": S.AWAITING_CASTING_LOCK, "fail": S.FAILED},
    S.AWAITING_CASTING_LOCK: {
        "lock_casting": S.CASTING_LOCKED,
        "reject": S.REVISING,
        "cancel": S.CANCELLED,
    },
    S.CASTING_LOCKED: {"storyboard_start": S.STORYBOARDING},
    S.STORYBOARDING: {"board_ready": S.AWAITING_BOARD_LOCK, "fail": S.FAILED},
    S.AWAITING_BOARD_LOCK: {
        "lock_board": S.BOARD_LOCKED,
        "reject": S.REVISING,
        "cancel": S.CANCELLED,
    },
    S.BOARD_LOCKED: {"start_generate": S.GENERATING},
    S.GENERATING: {"qa": S.QA, "fail": S.FAILED},
    S.QA: {"qa_pass": S.COMPOSITING, "qa_fail": S.REPAIRING},
    S.REPAIRING: {"qa": S.QA, "abandon": S.COMPOSITING},
    S.COMPOSITING: {"compose_done": S.AWAITING_FINAL},
    S.AWAITING_FINAL: {"approve": S.DELIVERED, "reject": S.REVISING},
    S.REVISING: {"revise_done": S.STORYBOARDING, "cancel": S.CANCELLED},
    S.DELIVERED: {},
    S.FAILED: {"retry": S.PLANNING},
    S.CANCELLED: {},
}

#: 需要人工介入的挂起态
GATE_STAGES = frozenset(
    {S.AWAITING_CASTING_LOCK, S.AWAITING_BOARD_LOCK, S.AWAITING_FINAL}
)

#: 终态
TERMINAL_STAGES = frozenset({S.DELIVERED, S.CANCELLED})


class InvalidTransition(Exception):
    """当前阶段不接受该事件。"""


@dataclass
class Task:
    task_id: str
    stage: Stage = S.DRAFT
    budget_cap_cny: float = 0.0
    history: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.history.append(
            {"stage": self.stage.value, "event": "<init>", "at": _now()}
        )

    # ---- 查询 ----
    def can(self, event: str) -> bool:
        return event in TRANSITIONS.get(self.stage, {})

    def allowed_events(self) -> tuple[str, ...]:
        return tuple(sorted(TRANSITIONS.get(self.stage, {})))

    @property
    def is_waiting_human(self) -> bool:
        return self.stage in GATE_STAGES

    @property
    def is_terminal(self) -> bool:
        return self.stage in TERMINAL_STAGES

    # ---- 变更 ----
    def fire(self, event: str, at: str | None = None) -> Stage:
        table = TRANSITIONS.get(self.stage, {})
        if event not in table:
            raise InvalidTransition(
                f"阶段 {self.stage.value} 不接受事件 {event!r}；"
                f"可选: {sorted(table) or '无（终态）'}"
            )
        self.stage = table[event]
        self.history.append(
            {"stage": self.stage.value, "event": event, "at": at or _now()}
        )
        return self.stage

    def advance(self, *events: str) -> Stage:
        """连续触发多个事件，便于演示与测试。"""
        for event in events:
            self.fire(event)
        return self.stage

    # ---- 持久化：审批挂起必须能落库、重启后恢复 ----
    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "stage": self.stage.value,
            "budget_cap_cny": self.budget_cap_cny,
            "history": [dict(item) for item in self.history],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Task":
        task = cls(
            task_id=data["task_id"],
            stage=Stage(data["stage"]),
            budget_cap_cny=data.get("budget_cap_cny", 0.0),
        )
        task.history = [dict(item) for item in data.get("history", task.history)]
        return task


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
