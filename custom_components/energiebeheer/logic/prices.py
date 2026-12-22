"""Price formulas (TR-06/TR-07), cheapest window and the price advice (TR-05)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo
from math import ceil, floor

NIGHT_END = time(7, 0)  # appliances must be done by this local time


@dataclass(frozen=True)
class PriceSlot:
    start: datetime
    end: datetime
    market: float  # €/kWh, Belgian market price (M)
    market_plus: float  # €/kWh, market + VAT + contract markup


ADVICE_IDEAL = "ideaal"
ADVICE_GOOD = "goed"
ADVICE_NORMAL = "normaal"
ADVICE_EXPENSIVE = "duur"
ADVICES = [ADVICE_IDEAL, ADVICE_GOOD, ADVICE_NORMAL, ADVICE_EXPENSIVE]

IDEAL_SURPLUS_W = 1000.0
GOOD_MARGIN_EUR = 0.01


@dataclass
class Tariffs:
    """Regulated components in c€/kWh incl. VAT (tariff card); injection cost per contract."""

    network: float = 5.54
    excise: float = 4.4732
    green_cert: float = 1.166
    chp_cert: float = 0.371
    injection_cost: float = 2.0

    @property
    def adders_eur(self) -> float:
        return (self.network + self.excise + self.green_cert + self.chp_cert) / 100


def consumption_price(slot: PriceSlot, t: Tariffs) -> float:
    """€/kWh, TR-06."""
    return slot.market_plus + t.adders_eur


def injection_price(slot: PriceSlot, t: Tariffs) -> float:
    """€/kWh, TR-07 (no VAT on injection)."""
    return slot.market - t.injection_cost / 100


def slot_at(slots: list[PriceSlot], now: datetime) -> PriceSlot | None:
    return next((s for s in slots if s.start <= now < s.end), None)


def cheapest_window(
    slots: list[PriceSlot], now: datetime, t: Tariffs, hours: float = 2.0
) -> tuple[datetime, float] | None:
    """Start and average consumption price of the cheapest contiguous window that has not ended yet."""
    future = [s for s in slots if s.end > now]
    length = timedelta(hours=hours)
    best: tuple[datetime, float] | None = None
    for i, first in enumerate(future):
        covered = timedelta()
        cost = 0.0
        prev_end = first.start
        for s in future[i:]:
            if s.start != prev_end:
                break
            take = min(s.end - s.start, length - covered)
            cost += consumption_price(s, t) * take.total_seconds()
            covered += take
            prev_end = s.end
            if covered >= length:
                break
        if covered < length:
            break
        avg = cost / length.total_seconds()
        if best is None or avg < best[1] - 1e-9:
            best = (first.start, avg)
    return best


def average_price(slots: list[PriceSlot], start: datetime, end: datetime, t: Tariffs) -> float | None:
    """Time-weighted consumption price over [start, end); None if a part has no price."""
    covered = 0.0
    cost = 0.0
    for s in slots:
        a, b = max(s.start, start), min(s.end, end)
        if b > a:
            seconds = (b - a).total_seconds()
            covered += seconds
            cost += consumption_price(s, t) * seconds
    total = (end - start).total_seconds()
    return cost / total if total > 0 and covered >= total - 1 else None


@dataclass(frozen=True)
class Delay:
    start_h: int  # delay to set now when it counts to the start
    end_h: int  # delay to set now when it counts to the end ("klaar over")
    start: datetime  # ideal start, on a price-slot boundary so it stays put as time passes
    avg: float  # €/kWh over the priced part of the programme
    avg_now: float | None  # €/kWh when started right away


def night_deadline(now: datetime, tz: tzinfo, duration_h: float, end: time = NIGHT_END) -> datetime:
    """The first coming ``end`` (local time) by which a programme started now can still be done."""
    local = now.astimezone(tz)
    day = local.date()
    while True:
        deadline = datetime.combine(day, end, tzinfo=tz)
        if deadline >= now + timedelta(hours=duration_h):
            return deadline
        day += timedelta(days=1)


def best_delay(
    slots: list[PriceSlot],
    now: datetime,
    t: Tariffs,
    duration_h: float,
    deadline: datetime,
    priced_h: float | None = None,
) -> Delay | None:
    """Cheapest start for an appliance and the whole-hour delay settings that reach it.

    Only the first ``priced_h`` hours count for the price (e.g. a dishwasher dries without power).
    The programme must be finished by ``deadline``.
    """
    duration = timedelta(hours=duration_h)
    priced = timedelta(hours=priced_h if priced_h is not None else duration_h)
    horizon = deadline - duration
    candidates = [now] + [s.start for s in slots if now < s.start <= horizon]
    options = [
        (avg, start)
        for start in candidates
        if (avg := average_price(slots, start, start + priced, t)) is not None
    ]
    if not options:
        return None
    avg, start = min(options)

    def hours(target: datetime, lead: timedelta) -> int:
        """Round the hours until target down or up, whichever runs cheaper."""
        x = (target - now).total_seconds() / 3600
        picks = []
        for h in {floor(x), ceil(x)}:
            s = now + timedelta(hours=h) - lead
            if s >= now and s + duration <= deadline and (a := average_price(slots, s, s + priced, t)) is not None:
                picks.append((a, abs(h - x), h))
        return min(picks)[2] if picks else ceil(x)

    return Delay(
        start_h=hours(start, timedelta()),
        end_h=hours(start + duration, duration),
        start=start,
        avg=avg,
        avg_now=average_price(slots, now, now + priced, t),
    )


def advice(
    slots: list[PriceSlot], now: datetime, t: Tariffs, surplus_w: float | None
) -> str | None:
    """ideaal = solar surplus; otherwise compare the current price with the coming 24 h."""
    if surplus_w is not None and surplus_w >= IDEAL_SURPLUS_W:
        return ADVICE_IDEAL
    current = slot_at(slots, now)
    if current is None:
        return None
    horizon = [consumption_price(s, t) for s in slots if s.end > now and s.start < now + timedelta(hours=24)]
    price = consumption_price(current, t)
    ranked = sorted(horizon)
    low = ranked[len(ranked) // 4]
    high = ranked[(3 * len(ranked)) // 4]
    window = cheapest_window(slots, now, t)
    if price <= low or (window is not None and price <= window[1] + GOOD_MARGIN_EUR):
        return ADVICE_GOOD
    if price >= high:
        return ADVICE_EXPENSIVE
    return ADVICE_NORMAL
