"""报价与预算。

核心公式（与项目讲解一致）：

    单镜期望成本 = 单镜基准成本 × 期望尝试次数
    期望尝试次数 = 1 + (1-p) + (1-p)^2 + ...   （p = 实测一次通过率，截断到 MAX_ATTEMPTS）

也就是说：失败重试同样要算钱。基准成本自己乘一次通过率倒数的做法会给出一条
没有上界的期望值，截断后才是可报价、可承诺的区间。
"""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable

from .domain import ProductionPlan, Shot

# 单镜最多重试次数（含首次）
MAX_ATTEMPTS = 3

# 小样本先验：样本不足时把实测值向先验收缩，避免「跑 1 条就 100%」被当真
DEFAULT_PRIOR_RATE = 0.60
DEFAULT_PRIOR_SAMPLES = 10


class PricingError(ValueError):
    """报价参数非法。"""


class BudgetExceeded(Exception):
    """预算不足或结算超额。"""


@dataclass(frozen=True)
class PricingRule:
    """计费规则。三种模式覆盖主流供应商。"""

    kind: str  # per_second | per_generation | per_credit
    unit_price_cny: float
    included_seconds: float = 0.0
    credits_per_second: float = 0.0

    def __post_init__(self) -> None:
        if self.kind not in {"per_second", "per_generation", "per_credit"}:
            raise PricingError(f"未知计费模式: {self.kind}")
        if self.unit_price_cny < 0:
            raise PricingError("单价不能为负")

    def base_cost(self, duration: float) -> float:
        if duration <= 0:
            raise PricingError("时长必须为正")
        if self.kind == "per_second":
            billable = max(0.0, duration - self.included_seconds)
            return round(self.unit_price_cny * billable, 4)
        if self.kind == "per_generation":
            return round(self.unit_price_cny, 4)
        return round(self.credits_per_second * duration * self.unit_price_cny, 4)


@dataclass(frozen=True)
class Measured:
    """实测指标。厂商不会给真实失败率，只能自己跑。"""

    first_pass_rate: float | None = None
    samples: int = 0

    def rate(self) -> float:
        """向先验收缩后的一次通过率。"""
        if self.first_pass_rate is None or self.samples <= 0:
            return DEFAULT_PRIOR_RATE
        if not 0.0 < self.first_pass_rate <= 1.0:
            raise PricingError("一次通过率必须落在 (0, 1]")
        blended = (
            self.first_pass_rate * self.samples + DEFAULT_PRIOR_RATE * DEFAULT_PRIOR_SAMPLES
        ) / (self.samples + DEFAULT_PRIOR_SAMPLES)
        return round(blended, 4)


@dataclass(frozen=True)
class ModelProfile:
    """模型能力矩阵 + 价格。路由与报价都基于它。"""

    model_id: str
    provider: str
    region: str  # cn | global，用于判断数据出境
    durations: tuple[float, ...]
    resolutions: tuple[str, ...]
    supports_first_frame: bool
    supports_last_frame: bool
    max_multi_ref: int
    supports_audio: bool
    pricing: PricingRule
    measured: Measured

    def supports_duration(self, duration: float) -> bool:
        return any(math.isclose(duration, d, abs_tol=1e-6) for d in self.durations)

    def base_cost(self, duration: float) -> float:
        return self.pricing.base_cost(duration)


@dataclass(frozen=True)
class ShotEstimate:
    shot_id: str
    duration: float
    base_cny: float
    expected_cny: float
    max_cny: float
    pass_rate: float


@dataclass(frozen=True)
class PlanEstimate:
    shots: tuple[ShotEstimate, ...]
    min_cny: float
    expected_cny: float
    max_cny: float
    pass_rate: float


def expected_attempts(pass_rate: float, max_attempts: int = MAX_ATTEMPTS) -> float:
    """期望尝试次数：1 + (1-p) + (1-p)^2 + ...，截断到 max_attempts。"""
    if not 0.0 < pass_rate <= 1.0:
        raise PricingError("一次通过率必须落在 (0, 1]")
    if max_attempts < 1:
        raise PricingError("至少允许 1 次尝试")
    total = 0.0
    weight = 1.0
    for _ in range(max_attempts):
        total += weight
        weight *= 1.0 - pass_rate
    return total


def estimate_shot(shot: Shot, profile: ModelProfile) -> ShotEstimate:
    if not profile.supports_duration(shot.duration):
        raise PricingError(
            f"{profile.model_id} 不支持 {shot.duration}s 档位，可选: {profile.durations}"
        )
    base = profile.base_cost(shot.duration)
    rate = profile.measured.rate()
    expected = base * expected_attempts(rate)
    return ShotEstimate(
        shot_id=shot.shot_id,
        duration=shot.duration,
        base_cny=round(base, 2),
        expected_cny=round(expected, 2),
        max_cny=round(base * MAX_ATTEMPTS, 2),
        pass_rate=rate,
    )


def estimate_plan(
    plan: ProductionPlan,
    profile: ModelProfile,
    *,
    post_cny_per_shot: float = 1.2,
    audio_cny: float = 8.0,
    multi_aspect_cny: float = 6.0,
) -> PlanEstimate:
    """整份计划的报价区间。

    区间而不是单值：一次通过率有方差、模型可能限流换档、审核拦截会触发重生成。
    """
    if not plan.shots:
        raise PricingError("计划为空，无法报价")
    shots = tuple(estimate_shot(s, profile) for s in plan.shots)
    overhead = post_cny_per_shot * len(shots) + audio_cny + multi_aspect_cny
    return PlanEstimate(
        shots=shots,
        min_cny=round(sum(s.base_cny for s in shots) + overhead, 2),
        expected_cny=round(sum(s.expected_cny for s in shots) + overhead, 2),
        max_cny=round(sum(s.max_cny for s in shots) + overhead, 2),
        pass_rate=profile.measured.rate(),
    )


@dataclass(frozen=True)
class Quote:
    """报价快照。模型涨价、汇率变动都不能影响已报出的价。"""

    quote_id: str
    model_id: str
    pricing_version: str
    min_cny: float
    expected_cny: float
    max_cny: float
    created_at: str
    valid_until: str

    @property
    def spread_cny(self) -> float:
        return round(self.max_cny - self.min_cny, 2)

    def is_valid(self, now: datetime) -> bool:
        return now < datetime.fromisoformat(self.valid_until)


def make_quote(
    estimate: PlanEstimate,
    *,
    model_id: str,
    pricing_version: str,
    now: datetime,
    ttl_hours: int = 24,
) -> Quote:
    if ttl_hours <= 0:
        raise PricingError("报价有效期必须为正")
    return Quote(
        quote_id=uuid.uuid4().hex[:12],
        model_id=model_id,
        pricing_version=pricing_version,
        min_cny=estimate.min_cny,
        expected_cny=estimate.expected_cny,
        max_cny=estimate.max_cny,
        created_at=now.isoformat(timespec="seconds"),
        valid_until=(now + timedelta(hours=ttl_hours)).isoformat(timespec="seconds"),
    )


@dataclass
class BudgetHold:
    """额度冻结 / 结算。

    先冻结再执行，绝不「跑完再算账」：跑到一半余额不足是最糟的体验。
    """

    cap_cny: float
    reserved_cny: float = 0.0
    spent_cny: float = 0.0

    def __post_init__(self) -> None:
        if self.cap_cny <= 0:
            raise PricingError("预算上限必须为正")

    @property
    def available_cny(self) -> float:
        return round(self.cap_cny - self.reserved_cny - self.spent_cny, 2)

    def hold(self, amount_cny: float) -> None:
        if amount_cny <= 0:
            raise PricingError("冻结金额必须为正")
        if amount_cny > self.available_cny + 1e-9:
            raise BudgetExceeded(
                f"预算不足：需要 {amount_cny:.2f}，可用 {self.available_cny:.2f}"
            )
        self.reserved_cny = round(self.reserved_cny + amount_cny, 2)

    def settle(self, actual_cny: float) -> float:
        """按实际支出结算，释放冻结余额，返回释放的差额。"""
        if actual_cny < 0:
            raise PricingError("实际支出不能为负")
        if actual_cny > self.reserved_cny + 1e-9:
            raise BudgetExceeded(
                f"结算超额：实际 {actual_cny:.2f} > 冻结 {self.reserved_cny:.2f}"
            )
        released = round(self.reserved_cny - actual_cny, 2)
        self.spent_cny = round(self.spent_cny + actual_cny, 2)
        self.reserved_cny = 0.0
        return released


def choose_profile(
    profiles: Iterable[ModelProfile], duration: float, *, region: str | None = None
) -> ModelProfile:
    """按「能跑 + 最便宜」选模型，用于草稿档路由。"""
    candidates = [
        p
        for p in profiles
        if p.supports_duration(duration) and (region is None or p.region == region)
    ]
    if not candidates:
        raise PricingError(f"没有模型支持 {duration}s 档位（region={region}）")
    return min(candidates, key=lambda p: p.base_cost(duration))
