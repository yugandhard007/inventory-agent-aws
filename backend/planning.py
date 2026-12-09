"""Inventory planning maths, kept free of I/O and LLM code so it can be unit tested
and back-tested on its own.

Policy: continuous review (s, Q).
  - Reorder point  s  = expected demand over the lead time + safety stock
  - Safety stock   SS = z * sqrt(L * sigma_d^2 + d^2 * sigma_L^2)
                        (covers both demand noise and supplier lead-time noise)
  - Order quantity Q  = economic order quantity, rounded up to the supplier MOQ,
                        and never less than what is needed to get back above s.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from statistics import NormalDist, fmean, pstdev
from typing import Sequence


@dataclass(frozen=True)
class DemandStats:
    window_days: int
    mean_daily: float
    std_daily: float
    last_7d_mean: float
    trend_pct: float          # last half of the window vs first half
    zero_days_pct: float      # share of days with no sales (intermittency)

    def to_dict(self) -> dict:
        return {k: round(v, 3) if isinstance(v, float) else v for k, v in asdict(self).items()}


@dataclass(frozen=True)
class ReorderPlan:
    on_hand: int
    on_order: int
    inventory_position: int
    mean_daily_demand: float
    lead_time_mean: float
    lead_time_std: float
    service_level: float
    safety_stock: float
    reorder_point: float
    eoq: float
    reorder_now: bool
    order_qty: int
    days_of_cover: float

    def to_dict(self) -> dict:
        return {k: round(v, 2) if isinstance(v, float) else v for k, v in asdict(self).items()}


def demand_stats(daily_units: Sequence[float]) -> DemandStats:
    """Summarise a daily demand series (oldest first)."""
    if not daily_units:
        raise ValueError("demand history is empty")
    xs = [float(x) for x in daily_units]
    half = len(xs) // 2
    first, second = (fmean(xs[:half]) if half else fmean(xs)), fmean(xs[half:])
    return DemandStats(
        window_days=len(xs),
        mean_daily=fmean(xs),
        std_daily=pstdev(xs) if len(xs) > 1 else 0.0,
        last_7d_mean=fmean(xs[-7:]),
        trend_pct=((second - first) / first * 100.0) if first > 0 else 0.0,
        zero_days_pct=sum(1 for x in xs if x == 0) / len(xs) * 100.0,
    )


def z_for(service_level: float) -> float:
    if not 0.5 <= service_level < 1.0:
        raise ValueError("service_level must be in [0.5, 1.0)")
    return NormalDist().inv_cdf(service_level)


def safety_stock(mean_d: float, std_d: float, lt_mean: float, lt_std: float, service_level: float) -> float:
    if min(mean_d, std_d, lt_mean, lt_std) < 0:
        raise ValueError("inputs must be non-negative")
    return z_for(service_level) * math.sqrt(lt_mean * std_d ** 2 + (mean_d ** 2) * (lt_std ** 2))


def eoq(annual_demand: float, order_cost: float, unit_cost: float, holding_rate: float) -> float:
    h = unit_cost * holding_rate
    if annual_demand <= 0 or order_cost <= 0 or h <= 0:
        return 0.0
    return math.sqrt(2 * annual_demand * order_cost / h)


def round_up(qty: float, moq: int) -> int:
    moq = max(1, int(moq))
    return int(math.ceil(max(qty, 0) / moq) * moq)


def reorder_plan(
    *,
    on_hand: int,
    on_order: int,
    mean_d: float,
    std_d: float,
    lt_mean: float,
    lt_std: float,
    unit_cost: float,
    order_cost: float,
    holding_rate: float = 0.25,
    moq: int = 1,
    service_level: float = 0.95,
) -> ReorderPlan:
    ss = safety_stock(mean_d, std_d, lt_mean, lt_std, service_level)
    rop = mean_d * lt_mean + ss
    q_eoq = eoq(mean_d * 365, order_cost, unit_cost, holding_rate)
    position = on_hand + on_order
    reorder_now = position <= rop
    order_qty = 0
    if reorder_now:
        # EOQ, but at least enough to lift the position back above the reorder point
        order_qty = round_up(max(q_eoq, rop - position + 1), moq)
    cover = on_hand / mean_d if mean_d > 0 else math.inf
    return ReorderPlan(
        on_hand=int(on_hand),
        on_order=int(on_order),
        inventory_position=int(position),
        mean_daily_demand=mean_d,
        lead_time_mean=lt_mean,
        lead_time_std=lt_std,
        service_level=service_level,
        safety_stock=ss,
        reorder_point=rop,
        eoq=q_eoq,
        reorder_now=reorder_now,
        order_qty=order_qty,
        days_of_cover=cover if math.isfinite(cover) else 9999.0,
    )


def baseline_plan(*, on_hand: int, mean_d: float, lt_mean: float, safety_units: int) -> tuple[bool, int]:
    """The starter template's rule, kept for comparison in the back-test:
    reorder point = d * L + a fixed safety buffer; order = reorder point + d * L - on hand."""
    rop = mean_d * lt_mean + safety_units
    if on_hand <= rop:
        return True, max(0, int(rop + mean_d * lt_mean - on_hand))
    return False, 0
