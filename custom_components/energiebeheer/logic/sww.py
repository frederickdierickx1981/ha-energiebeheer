"""Warm water planning (5.8): a charge per day on the cheapest moment per kWh of heat (price ÷ COP), again when
the cylinder cools below the recharge margin, a solar charge on real surplus and a safety minimum.
The COP is measured per charge and learned."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, tzinfo
from typing import Any

from .plan import QUARTER, quarter_start

SWW_OFF = "uit"
SWW_ADAPTIVE = "adaptief"
SWW_DAILY = "elke_dag"
SWW_STRATEGIES = [SWW_OFF, SWW_ADAPTIVE, SWW_DAILY]

KIND_PLANNED = "gepland"
KIND_SOLAR = "zon"
KIND_SAFETY = "veiligheid"
KIND_MANUAL = "handmatig"

CYCLE_START = time(7, 0)  # one planned charge per day, from 07:00 to 07:00
NIGHT = (time(22, 0), time(7, 0))
CHARGE_QUARTERS = 2  # a charge to 48 °C takes ± 30 min
HEAT_PUMP_W = 2000.0  # draw during a DHW charge; forecast PV above the house covering this counts as solar
SOLAR_HOLD = timedelta(minutes=10)
SOLAR_MARGIN = 5.0  # °C below the solar temperature before a solar charge starts
DEFAULT_RECHARGE_MARGIN = 5.0  # °C below the target before a planned charge is worth it
COOLDOWN = timedelta(minutes=30)
PRICES_EXPECTED = time(13, 0)  # the next day's prices are published around then

# COP for DHW to ± 48 °C: measured 12/12/2026 (myVAILLANT and EEBUS: 3,1 kWh heat / 1,11 kWh) at 5 °C
COP_REF = 2.8
COP_REF_TEMP = 5.0
COP_SLOPE = 0.025  # relative change per °C outdoor (typical air/water heat pump)
COP_MIN, COP_MAX = 1.5, 6.0
MAX_MEASUREMENTS = 30

CYLINDER_L = 190.0  # uniTOWER
WH_PER_L_K = 1.163
MEASURE_MIN = timedelta(minutes=15)
MEASURE_MIN_RISE = 5.0
SETTLE = timedelta(minutes=30)  # the cylinder mixes after a charge; take the highest temperature in this time

_DAYS = ("ma", "di", "wo", "do", "vr", "za", "zo")


def _fmt(t: datetime, tz: tzinfo) -> str:
    local = t.astimezone(tz)
    return f"{_DAYS[local.weekday()]} {local:%H:%M}"


def _num(value: float, digits: int = 1) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


@dataclass(frozen=True)
class SwwSlot:
    start: datetime
    price: float  # consumption €/kWh
    injection: float  # €/kWh missed when own PV is used
    pv_w: float
    house_w: float
    outdoor: float | None  # forecast °C


class CopModel:
    """COP(T) = COP_REF × (1 + COP_SLOPE × (T − 5 °C)), scaled by the measured charges."""

    def __init__(self) -> None:
        self.measurements: list[dict[str, Any]] = []

    @staticmethod
    def base(outdoor: float | None) -> float:
        t = COP_REF_TEMP if outdoor is None else outdoor
        return min(max(COP_REF * (1 + COP_SLOPE * (t - COP_REF_TEMP)), COP_MIN), COP_MAX)

    @property
    def factor(self) -> float:
        if not self.measurements:
            return 1.0
        ratios = [m["cop"] / self.base(m["buiten"]) for m in self.measurements]
        return min(max(sum(ratios) / len(ratios), 0.5), 1.5)

    def cop(self, outdoor: float | None) -> float:
        return min(max(self.base(outdoor) * self.factor, COP_MIN), COP_MAX)

    def add(self, at: datetime, outdoor: float | None, cop: float, heat_kwh: float, power_kwh: float) -> None:
        self.measurements.append(
            {
                "op": at.isoformat(),
                "buiten": outdoor,
                "cop": round(cop, 2),
                "warmte_kwh": round(heat_kwh, 2),
                "stroom_kwh": round(power_kwh, 2),
            }
        )
        self.measurements = self.measurements[-MAX_MEASUREMENTS:]


@dataclass
class ChargeMeter:
    """Measures one charge: power from EEBUS, heat from the cylinder temperature rise."""

    start: datetime | None = None
    start_temp: float | None = None
    outdoor: float | None = None
    wh: float = 0.0
    last: datetime | None = None
    ended: datetime | None = None
    max_temp: float | None = None

    def _reset(self) -> None:
        self.start = self.last = self.ended = None
        self.start_temp = self.outdoor = self.max_temp = None
        self.wh = 0.0

    def update(
        self, now: datetime, charging: bool, temp: float | None, power_w: float | None, outdoor: float | None
    ) -> tuple[float, float, float, float | None] | None:
        """Returns (cop, heat_kwh, power_kwh, outdoor) once a valid charge has settled."""
        if charging:
            if self.start is None or self.ended is not None:
                self._reset()
                self.start, self.start_temp, self.outdoor = now, temp, outdoor
            elif self.last is not None and power_w is not None:
                self.wh += power_w * (now - self.last).total_seconds() / 3600
            self.last = now
            return None
        if self.start is None:
            return None
        if self.ended is None:
            self.ended = now
        if temp is not None:
            self.max_temp = temp if self.max_temp is None else max(self.max_temp, temp)
        if now - self.ended < SETTLE:
            return None
        result = None
        if (
            self.start_temp is not None
            and self.max_temp is not None
            and self.ended - self.start >= MEASURE_MIN
            and self.max_temp - self.start_temp >= MEASURE_MIN_RISE
            and self.wh > 0
        ):
            heat = CYLINDER_L * (self.max_temp - self.start_temp) * WH_PER_L_K
            cop = heat / self.wh
            if COP_MIN <= cop <= COP_MAX:
                result = (cop, heat / 1000, self.wh / 1000, self.outdoor)
        self._reset()
        return result


@dataclass
class SwwState:
    """Persisted between restarts."""

    last_cycle: str | None = None  # date the last served day (07:00 → 07:00) ends
    last_solar: str | None = None  # local date of the last solar charge
    last_start: datetime | None = None
    current_kind: str | None = None
    current_target: float | None = None
    surplus_since: datetime | None = None  # start of the uninterrupted series of surplus readings
    surplus_samples: list[tuple[datetime, float]] = field(default_factory=list)
    cop: CopModel = field(default_factory=CopModel)
    meter: ChargeMeter = field(default_factory=ChargeMeter)

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_cycle": self.last_cycle,
            "last_solar": self.last_solar,
            "last_start": self.last_start.isoformat() if self.last_start else None,
            "current_kind": self.current_kind,
            "current_target": self.current_target,
            "cop": self.cop.measurements,
        }

    def restore(self, data: dict[str, Any]) -> None:
        self.last_cycle = data.get("last_cycle")
        self.last_solar = data.get("last_solar")
        self.last_start = datetime.fromisoformat(data["last_start"]) if data.get("last_start") else None
        self.current_kind = data.get("current_kind")
        self.current_target = data.get("current_target")
        self.cop.measurements = list(data.get("cop") or [])

    def started(self, kind: str, target: float, now: datetime, tz: tzinfo) -> None:
        self.last_start = now
        self.current_kind = kind
        self.current_target = target
        if kind == KIND_PLANNED:
            self.last_cycle = cycle_window(now, tz)[2]
        elif kind == KIND_SOLAR:
            self.last_solar = now.astimezone(tz).date().isoformat()


@dataclass(frozen=True)
class SwwInput:
    now: datetime
    tz: tzinfo
    strategy: str
    temp: float | None  # measured cylinder temperature
    charging: bool  # a charge is requested or running
    default_temp: float
    solar_temp: float
    min_temp: float
    threshold_w: float
    surplus_w: float | None  # what goes to the grid plus what the car takes (boiler before car)
    recharge_margin: float = DEFAULT_RECHARGE_MARGIN
    slots: list[SwwSlot] = field(default_factory=list)
    outdoor_now: float | None = None


@dataclass(frozen=True)
class Run:
    start: datetime
    cost: float  # € per kWh of heat
    price: float  # € per kWh of electricity, averaged
    cop: float
    outdoor: float | None
    solar: bool


@dataclass
class SwwPlan:
    start_kind: str | None = None  # start a charge now
    start_target: float | None = None
    next_start: datetime | None = None
    next_target: float | None = None
    chosen: Run | None = None
    best_night: Run | None = None
    best_day: Run | None = None
    cop_now: float | None = None
    summary: str = ""
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "  \n".join(self.lines)


def cycle_window(now: datetime, tz: tzinfo) -> tuple[datetime, datetime, str]:
    """The day being served, 07:00 → 07:00. Returns start, end and its key (end date)."""
    local = now.astimezone(tz)
    end_date = local.date() if local.time() < CYCLE_START else local.date() + timedelta(days=1)
    end = datetime.combine(end_date, CYCLE_START, tz)
    return end - timedelta(days=1), end, end.date().isoformat()


def is_night(t: datetime, tz: tzinfo) -> bool:
    local = t.astimezone(tz).time()
    return local >= NIGHT[0] or local < NIGHT[1]


def slot_cost(slot: SwwSlot, cop: CopModel) -> tuple[float, float, float, bool]:
    """(€ per kWh heat, € per kWh electricity, COP, solar) for one quarter."""
    solar = slot.pv_w - slot.house_w >= HEAT_PUMP_W
    price = slot.injection if solar else slot.price
    c = cop.cop(slot.outdoor)
    return price / c, price, c, solar


def cheapest_runs(slots: list[SwwSlot], start: datetime, end: datetime, now: datetime, cop: CopModel) -> list[Run]:
    """Every run of CHARGE_QUARTERS contiguous quarters in [max(start, now), end), cheapest first."""
    first = max(start, quarter_start(now))
    window = sorted((s for s in slots if first <= s.start and s.start + QUARTER <= end), key=lambda s: s.start)
    runs = []
    for i in range(len(window) - CHARGE_QUARTERS + 1):
        part = window[i : i + CHARGE_QUARTERS]
        if part[-1].start - part[0].start != QUARTER * (CHARGE_QUARTERS - 1):
            continue
        costs = [slot_cost(s, cop) for s in part]
        temps = [s.outdoor for s in part if s.outdoor is not None]
        runs.append(
            Run(
                start=part[0].start,
                cost=sum(c[0] for c in costs) / len(costs),
                price=sum(c[1] for c in costs) / len(costs),
                cop=sum(c[2] for c in costs) / len(costs),
                outdoor=sum(temps) / len(temps) if temps else None,
                solar=all(c[3] for c in costs),
            )
        )
    return sorted(runs, key=lambda r: (r.cost, r.start))


def _run_txt(run: Run, tz: tzinfo) -> str:
    where = "zon voorspeld, gemiste injectie" if run.solar else "prijs"
    outdoor = f" bij {_num(run.outdoor, 0)} °C" if run.outdoor is not None else ""
    return (
        f"{_fmt(run.start, tz)} · {_num(run.cost * 100)} c€ per kWh warmte "
        f"({where} {_num(run.price * 100)} c€ ÷ COP {_num(run.cop)}{outdoor})"
    )


def plan_sww(inp: SwwInput, state: SwwState) -> SwwPlan:
    now, tz = inp.now, inp.tz
    plan = SwwPlan(cop_now=state.cop.cop(inp.outdoor_now))
    temp = inp.temp
    temp_txt = f"{_num(temp)} °C" if temp is not None else "onbekend"
    today = now.astimezone(tz).date().isoformat()
    # 10-minute average: passing clouds and meters out of step no longer reset the wait
    if inp.surplus_w is None:
        state.surplus_since, state.surplus_samples = None, []
    else:
        state.surplus_since = state.surplus_since or now
        state.surplus_samples = [(t, w) for t, w in state.surplus_samples if t > now - SOLAR_HOLD]
        state.surplus_samples.append((now, inp.surplus_w))
    surplus_avg = (
        sum(w for _, w in state.surplus_samples) / len(state.surplus_samples) if state.surplus_samples else None
    )

    # --- the planned daily charge ---
    cycle_start, cycle_end, cycle_key = cycle_window(now, tz)
    target = inp.default_temp
    runs = cheapest_runs(inp.slots, cycle_start, cycle_end, now, state.cop)
    plan.best_night = next((r for r in runs if is_night(r.start, tz)), None)
    plan.best_day = next((r for r in runs if not is_night(r.start, tz)), None)
    deadline = _fmt(cycle_end, tz)
    known_until = max((s.start + QUARTER for s in inp.slots), default=None)
    prices_partial = known_until is not None and known_until < cycle_end
    # before ± 13:00 the night prices are unknown: no planned start before then, the plan is re-made when they arrive
    expected = datetime.combine(now.astimezone(tz).date(), PRICES_EXPECTED, tz)
    waiting = prices_partial and now < expected
    eligible = [r for r in runs if r.start >= expected] if waiting else runs
    if inp.strategy == SWW_OFF:
        planned_line = "**Gepland**: strategie Uit, geen automatische lading."
        why_line = ""
    elif state.last_cycle == cycle_key and (temp is None or temp > target - inp.recharge_margin):
        planned_line = f"**Gepland**: vandaag al opgewarmd; volgende planning vanaf {_fmt(cycle_end, tz)}."
        why_line = ""
    elif inp.strategy == SWW_ADAPTIVE and temp is not None and temp > target - inp.recharge_margin:
        planned_line = (
            f"**Gepland**: niet nodig, boiler {temp_txt}; pas vanaf {_num(target - inp.recharge_margin)} °C "
            f"(doel {_num(target)} °C − herlaadmarge {_num(inp.recharge_margin, 0)} °C)."
        )
        why_line = ""
    elif runs and waiting and not eligible:
        planned_line = f"**Gepland**: wacht op de prijzen tot {deadline} (komen rond 13:00); boiler {temp_txt}."
        why_line = ""
    elif runs:
        best = eligible[0]
        plan.chosen = best
        plan.next_start, plan.next_target = best.start, target
        planned_line = f"**Gepland**: {_run_txt(best, tz)} → {_num(target)} °C" + (
            " (voorlopig, om 13:00 opnieuw met de nachtprijzen)." if waiting else "."
        )
        others = [
            f"beste {name}: {_run_txt(r, tz)}"
            for name, r in (("nacht (22–07)", plan.best_night), ("dag (07–22)", plan.best_day))
            if r is not None and r is not best
        ]
        why_line = f"**Waarom**: goedkoopste warmte vóór {deadline}" + (
            f". Ter vergelijking, niet gekozen: {'; '.join(others)}." if others else "."
        )
    else:
        fallback = datetime.combine(cycle_end.date(), time(3, 0), tz)
        if fallback + QUARTER * CHARGE_QUARTERS > now:
            plan.next_start, plan.next_target = max(fallback, quarter_start(now)), target
            planned_line = f"**Gepland**: {_fmt(plan.next_start, tz)} → {_num(target)} °C."
            why_line = "**Waarom**: nog geen prijzen bekend, standaard 03:00."
        else:
            planned_line = f"**Gepland**: geen geschikt moment meer vóór {deadline}."
            why_line = ""

    # --- the solar charge on real surplus ---
    surplus_txt = f"{_num((inp.surplus_w or 0) / 1000)} kW" if inp.surplus_w is not None else "onbekend"
    if inp.strategy == SWW_OFF:
        solar_line = "**Zon**: strategie Uit."
    elif state.last_solar == today:
        solar_line = "**Zon**: vandaag al met zon opgewarmd."
    elif temp is not None and temp > inp.solar_temp - SOLAR_MARGIN:
        solar_line = f"**Zon**: niet nodig, boiler {temp_txt}."
    else:
        solar_line = (
            f"**Zon**: extra lading naar {_num(inp.solar_temp)} °C bij ≥ {_num(inp.threshold_w / 1000)} kW "
            f"gemiddeld overschot over 10 min (nu {surplus_txt}"
            + (f", gemiddeld {_num(surplus_avg / 1000)} kW" if surplus_avg is not None else "")
            + ")."
        )

    safety_line = f"**Veiligheid**: onder {_num(inp.min_temp)} °C meteen naar {_num(inp.default_temp)} °C."
    n = len(state.cop.measurements)
    last = state.cop.measurements[-1] if n else None
    cop_line = (
        f"**COP**: nu {_num(plan.cop_now)}"
        + (f" bij {_num(inp.outdoor_now, 0)} °C" if inp.outdoor_now is not None else "")
        + (
            f"; laatste lading {_num(last['cop'])} ({_num(last['warmte_kwh'])} kWh warmte uit "
            f"{_num(last['stroom_kwh'], 2)} kWh stroom); {n} meting{'en' if n != 1 else ''}"
            if last
            else f"; nog geen eigen meting, vertrekpunt {_num(COP_REF)} bij {_num(COP_REF_TEMP, 0)} °C"
        )
        + "."
    )
    plan.lines = [line for line in (planned_line, why_line, solar_line, safety_line, cop_line) if line]

    # --- what to do now ---
    cooling_down = state.last_start is not None and now - state.last_start < COOLDOWN
    if inp.charging:
        kind = state.current_kind or "Vaillant"
        target_txt = f" naar {_num(state.current_target)} °C" if state.current_target else ""
        plan.summary = f"Bezig met opwarmen ({kind}{target_txt}), boiler {temp_txt}"
        return plan
    if not cooling_down:
        if temp is not None and temp < inp.min_temp:
            plan.start_kind, plan.start_target = KIND_SAFETY, inp.default_temp
        elif (
            inp.strategy != SWW_OFF
            and state.last_solar != today
            and state.surplus_since is not None
            and now - state.surplus_since >= SOLAR_HOLD
            and surplus_avg is not None
            and surplus_avg >= inp.threshold_w
            and temp is not None
            and temp <= inp.solar_temp - SOLAR_MARGIN
        ):
            plan.start_kind, plan.start_target = KIND_SOLAR, inp.solar_temp
        elif plan.next_start is not None and plan.next_start <= now < plan.next_start + QUARTER * CHARGE_QUARTERS:
            plan.start_kind, plan.start_target = KIND_PLANNED, plan.next_target
    if plan.start_kind:
        plan.summary = f"Start nu: {plan.start_kind} naar {_num(plan.start_target or 0)} °C"
    elif plan.next_start is not None and plan.chosen is not None:
        plan.summary = (
            f"Volgende opwarming {_fmt(plan.next_start, tz)} naar {_num(plan.next_target or 0)} °C · "
            f"{_num(plan.chosen.cost * 100)} c€/kWh warmte"
        )
    elif plan.next_start is not None:
        plan.summary = f"Volgende opwarming {_fmt(plan.next_start, tz)} naar {_num(plan.next_target or 0)} °C"
    elif waiting and plan.next_start is None and runs:
        plan.summary = f"Wacht op de nachtprijzen, boiler {temp_txt}"
    else:
        plan.summary = f"Geen opwarming gepland, boiler {temp_txt}"
    return plan
