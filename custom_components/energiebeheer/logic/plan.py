"""Charge planning (5.4, F13) and expensive blocks for the Niko setback (F15)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

PLAN_OFF = "off"
PLAN_ONCE = "eenmalig"
PLAN_CHEAP = "auto_tarief"
PLAN_SUN = "auto_zon"
PLAN_MODES = [PLAN_OFF, PLAN_ONCE, PLAN_CHEAP, PLAN_SUN]

QUARTER = timedelta(minutes=15)
QUARTER_H = 0.25


@dataclass(frozen=True)
class Quarter:
    start: datetime
    price: float  # €/kWh consumption price (TR-06)
    pv_w: float  # forecast PV
    house_w: float  # expected house consumption (F11)


@dataclass
class ChargePlan:
    departure: datetime
    need_wh: float
    grid: list[datetime] = field(default_factory=list)  # planned grid quarters, sorted
    solar_wh: float = 0.0
    grid_wh: float = 0.0
    cost_eur: float = 0.0
    feasible: bool = True

    def in_grid_quarter(self, now: datetime) -> bool:
        return any(q <= now < q + QUARTER for q in self.grid)

    def next_grid(self, now: datetime) -> datetime | None:
        return next((q for q in self.grid if q + QUARTER > now), None)


def quarter_start(t: datetime) -> datetime:
    return t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)


def plan_charge(
    mode: str,
    quarters: list[Quarter],
    now: datetime,
    departure: datetime,
    need_wh: float,
    budget_w: float,
    p_min_w: float,
    p_max_w: float,
) -> ChargePlan:
    """F13. budget_w = peak limit minus margin; the car gets what the house leaves (OP-02).

    - eenmalig / auto_tarief: the whole need on the cheapest quarters; sun is used on top
      whenever there is a surplus, which lowers the need and so the planned quarters.
    - auto_zon: forecast surplus first, only the shortfall on the cheapest quarters.
    """
    plan = ChargePlan(departure=departure, need_wh=max(need_wh, 0.0))
    first = quarter_start(now)
    window = [q for q in quarters if first <= q.start < departure]

    solar = {q.start: 0.0 for q in window}
    if mode == PLAN_SUN:
        for q in window:
            surplus = min(max(q.pv_w - q.house_w, 0.0), p_max_w)
            if surplus >= p_min_w:
                solar[q.start] = surplus * QUARTER_H
        plan.solar_wh = min(sum(solar.values()), plan.need_wh)

    deficit = plan.need_wh - plan.solar_wh
    options = []
    for q in window:
        power = min(p_max_w, budget_w - q.house_w)
        energy = power * QUARTER_H - solar[q.start]
        if power >= p_min_w and energy > 0:
            options.append((q.price, q.start, energy))
    options.sort()

    chosen: list[datetime] = []
    for price, start, energy in options:
        if deficit <= 0 and price >= 0:  # LP-04: negative prices are always taken
            break
        take = min(energy, max(deficit, 0.0)) if price >= 0 else energy
        chosen.append(start)
        plan.grid_wh += take
        plan.cost_eur += take / 1000 * price
        deficit -= take
    plan.grid = sorted(chosen)
    plan.feasible = deficit <= 1e-6
    return plan


@dataclass(frozen=True)
class Block:
    start: datetime
    end: datetime
    avg_price: float


def expensive_blocks(
    slots: list[tuple[datetime, datetime, float]],
    top_pct: float,
    threshold: float,
    min_duration: timedelta,
    max_blocks: int,
) -> list[Block]:
    """F15 on the price slots of one day: (start, end, €/kWh), sorted. threshold <= 0 disables it."""
    if not slots:
        return []
    ranked = sorted(p for _, _, p in slots)
    idx = min(len(ranked) - 1, max(0, round(len(ranked) * (100 - top_pct) / 100)))
    cutoff = ranked[idx]

    blocks: list[list[tuple[datetime, datetime, float]]] = []
    for slot in slots:
        start, end, price = slot
        expensive = price >= cutoff or (threshold > 0 and price >= threshold)
        if not expensive:
            continue
        if blocks and blocks[-1][-1][1] == start:
            blocks[-1].append(slot)
        else:
            blocks.append([slot])

    result = []
    for b in blocks:
        duration = b[-1][1] - b[0][0]
        if duration < min_duration:
            continue
        hours = sum((e - s).total_seconds() for s, e, _ in b)
        avg = sum(p * (e - s).total_seconds() for s, e, p in b) / hours
        result.append(Block(b[0][0], b[-1][1], avg))
    result.sort(key=lambda b: -b.avg_price)
    return sorted(result[: max(max_blocks, 0)], key=lambda b: b.start)


def setback_target(original: float, delta: float, minimum: float) -> float:
    """F15: never below the minimum and never above the original (NK-07/08)."""
    return min(original, max(original - delta, minimum))
