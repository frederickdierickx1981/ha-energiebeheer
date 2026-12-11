"""Warm water planning (5.8): night charge on the cheapest hour, solar charge on surplus, safety and legionella."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, tzinfo
from typing import Any

from .plan import QUARTER, QUARTER_H, Quarter, quarter_start

SWW_OFF = "uit"
SWW_ADAPTIVE = "adaptief"
SWW_NIGHTLY = "elke_nacht"
SWW_STRATEGIES = [SWW_OFF, SWW_ADAPTIVE, SWW_NIGHTLY]

KIND_NIGHT = "nacht"
KIND_SOLAR = "zon"
KIND_SAFETY = "veiligheid"
KIND_MANUAL = "handmatig"

NIGHT_START = time(22, 0)
NIGHT_END = time(7, 0)
CHARGE_QUARTERS = 4  # the night charge gets the cheapest hour
SOLAR_HOLD = timedelta(minutes=10)
SOLAR_MARGIN = 5.0  # °C below the solar temperature before a solar charge starts
SKIP_SOLAR_KWH = 5.0  # forecast surplus tomorrow that makes the night charge unnecessary (adaptief)
SKIP_MARGIN = 3.0  # ... if the cylinder is still at least min + this
WARM_MARGIN = 2.0  # no charge needed within this of the target
COOLDOWN = timedelta(minutes=30)
LEGIONELLA_TEMP = 60.0
LEGIONELLA_EVERY = timedelta(days=7)

_DAYS = ("ma", "di", "wo", "do", "vr", "za", "zo")


def _fmt(t: datetime, tz: tzinfo) -> str:
    local = t.astimezone(tz)
    return f"{_DAYS[local.weekday()]} {local:%H:%M}"


def _num(value: float) -> str:
    return f"{value:.1f}".replace(".", ",")


@dataclass
class SwwState:
    """Persisted between restarts."""

    last_night: str | None = None  # date the last served night ended
    last_solar: str | None = None  # local date of the last solar charge
    last_hot: datetime | None = None  # last time the cylinder was at >= 60 °C
    last_start: datetime | None = None
    current_kind: str | None = None
    current_target: float | None = None
    surplus_since: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_night": self.last_night,
            "last_solar": self.last_solar,
            "last_hot": self.last_hot.isoformat() if self.last_hot else None,
            "last_start": self.last_start.isoformat() if self.last_start else None,
            "current_kind": self.current_kind,
            "current_target": self.current_target,
        }

    def restore(self, data: dict[str, Any]) -> None:
        self.last_night = data.get("last_night")
        self.last_solar = data.get("last_solar")
        self.last_hot = datetime.fromisoformat(data["last_hot"]) if data.get("last_hot") else None
        self.last_start = datetime.fromisoformat(data["last_start"]) if data.get("last_start") else None
        self.current_kind = data.get("current_kind")
        self.current_target = data.get("current_target")

    def started(self, kind: str, target: float, now: datetime, tz: tzinfo) -> None:
        self.last_start = now
        self.current_kind = kind
        self.current_target = target
        if kind == KIND_NIGHT:
            self.last_night = night_window(now, tz)[2]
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
    quarters: list[Quarter] = field(default_factory=list)


@dataclass
class SwwPlan:
    start_kind: str | None = None  # start a charge now
    start_target: float | None = None
    next_start: datetime | None = None  # planned night charge
    next_target: float | None = None
    night_skipped: bool = False
    solar_tomorrow_kwh: float | None = None
    legionella_due: bool = False
    summary: str = ""
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "  \n".join(self.lines)


def night_window(now: datetime, tz: tzinfo) -> tuple[datetime, datetime, str]:
    """The night being served: the current one, or tonight's. Returns start, end and its key (end date)."""
    local = now.astimezone(tz)
    if local.time() < NIGHT_END:
        end = datetime.combine(local.date(), NIGHT_END, tz)
    else:
        end = datetime.combine(local.date() + timedelta(days=1), NIGHT_END, tz)
    start = datetime.combine(end.date() - timedelta(days=1), NIGHT_START, tz)
    return start, end, end.date().isoformat()


def cheapest_hour(quarters: list[Quarter], start: datetime, end: datetime, now: datetime) -> datetime | None:
    """Start of the cheapest run of CHARGE_QUARTERS contiguous quarters inside [max(start, now), end)."""
    first = max(start, quarter_start(now))
    window = sorted((q for q in quarters if first <= q.start and q.start + QUARTER <= end), key=lambda q: q.start)
    best: tuple[float, datetime] | None = None
    for i in range(len(window) - CHARGE_QUARTERS + 1):
        run = window[i : i + CHARGE_QUARTERS]
        if run[-1].start - run[0].start != QUARTER * (CHARGE_QUARTERS - 1):
            continue
        cost = sum(q.price for q in run)
        if best is None or cost < best[0] - 1e-9:
            best = (cost, run[0].start)
    return best[1] if best else None


def solar_surplus_kwh(quarters: list[Quarter], start: datetime, end: datetime) -> float | None:
    day = [q for q in quarters if start <= q.start < end]
    if not day:
        return None
    return sum(max(q.pv_w - q.house_w, 0.0) * QUARTER_H for q in day) / 1000


def plan_sww(inp: SwwInput, state: SwwState) -> SwwPlan:
    now, tz = inp.now, inp.tz
    plan = SwwPlan()
    temp = inp.temp

    if temp is not None and temp >= LEGIONELLA_TEMP:
        state.last_hot = now
    plan.legionella_due = state.last_hot is None or now - state.last_hot >= LEGIONELLA_EVERY
    if inp.surplus_w is not None and inp.surplus_w >= inp.threshold_w:
        state.surplus_since = state.surplus_since or now
    else:
        state.surplus_since = None

    night_start, night_end, night_key = night_window(now, tz)
    night_target = max(inp.default_temp, LEGIONELLA_TEMP) if plan.legionella_due else inp.default_temp
    day_start = night_end
    day_end = datetime.combine(night_end.date(), NIGHT_START, tz)
    plan.solar_tomorrow_kwh = solar_surplus_kwh(inp.quarters, day_start, day_end)
    temp_txt = f"{_num(temp)} °C" if temp is not None else "onbekend"
    today = now.astimezone(tz).date().isoformat()

    # --- the night charge ---
    night_line: str
    if inp.strategy == SWW_OFF:
        night_line = "**Nacht**: strategie Uit, geen automatische ladingen."
    elif state.last_night == night_key:
        night_line = "**Nacht**: deze nacht al opgewarmd."
    elif temp is not None and temp >= night_target - WARM_MARGIN:
        night_line = f"**Nacht**: niet nodig, boiler {temp_txt} (doel {_num(night_target)} °C)."
    elif (
        inp.strategy == SWW_ADAPTIVE
        and not plan.legionella_due
        and plan.solar_tomorrow_kwh is not None
        and plan.solar_tomorrow_kwh >= SKIP_SOLAR_KWH
        and temp is not None
        and temp >= inp.min_temp + SKIP_MARGIN
    ):
        plan.night_skipped = True
        night_line = (
            f"**Nacht**: overgeslagen, morgen {_num(plan.solar_tomorrow_kwh)} kWh zonoverschot voorspeld "
            f"en boiler nog {temp_txt}."
        )
    else:
        start = cheapest_hour(inp.quarters, night_start, night_end, now)
        if start is None:
            fallback = datetime.combine(night_end.date(), time(3, 0), tz)
            start = fallback if fallback + timedelta(hours=1) > now else None
            how = "03:00, nog geen prijzen"
        else:
            how = "goedkoopste uur van de nacht"
        if start is not None:
            plan.next_start, plan.next_target = start, night_target
            extra = ", legionellalading" if night_target > inp.default_temp else ""
            night_line = f"**Nacht**: {_fmt(start, tz)} naar {_num(night_target)} °C ({how}{extra})."
        else:
            night_line = "**Nacht**: geen geschikt uur meer deze nacht."

    # --- the solar charge ---
    surplus_txt = f"{_num((inp.surplus_w or 0) / 1000)} kW" if inp.surplus_w is not None else "onbekend"
    if inp.strategy == SWW_OFF:
        solar_line = "**Zon**: strategie Uit."
    elif state.last_solar == today:
        solar_line = "**Zon**: vandaag al met zon opgewarmd."
    elif temp is not None and temp > inp.solar_temp - SOLAR_MARGIN:
        solar_line = f"**Zon**: niet nodig, boiler {temp_txt}."
    else:
        solar_line = (
            f"**Zon**: start bij ≥ {_num(inp.threshold_w / 1000)} kW overschot gedurende 10 min "
            f"(nu {surplus_txt}), naar {_num(inp.solar_temp)} °C."
        )

    safety_line = f"**Veiligheid**: onder {_num(inp.min_temp)} °C meteen opwarmen naar {_num(inp.default_temp)} °C."
    plan.lines = [night_line, solar_line, safety_line]
    if plan.legionella_due:
        plan.lines.append("**Legionella**: al 7 dagen niet ≥ 60 °C, de volgende lading gaat naar minstens 60 °C.")

    # --- what to do now ---
    cooling_down = state.last_start is not None and now - state.last_start < COOLDOWN
    if inp.charging:
        kind = state.current_kind or "Vaillant"
        target = f" naar {_num(state.current_target)} °C" if state.current_target else ""
        plan.summary = f"Bezig met opwarmen ({kind}{target}), boiler {temp_txt}"
        return plan
    if not cooling_down:
        if temp is not None and temp < inp.min_temp:
            plan.start_kind, plan.start_target = KIND_SAFETY, inp.default_temp
        elif (
            inp.strategy != SWW_OFF
            and state.last_solar != today
            and state.surplus_since is not None
            and now - state.surplus_since >= SOLAR_HOLD
            and temp is not None
            and temp <= inp.solar_temp - SOLAR_MARGIN
        ):
            target = max(inp.solar_temp, LEGIONELLA_TEMP) if plan.legionella_due else inp.solar_temp
            plan.start_kind, plan.start_target = KIND_SOLAR, target
        elif plan.next_start is not None and plan.next_start <= now < plan.next_start + timedelta(hours=1):
            plan.start_kind, plan.start_target = KIND_NIGHT, plan.next_target
    if plan.start_kind:
        plan.summary = f"Start nu: {plan.start_kind} naar {_num(plan.start_target or 0)} °C"
    elif plan.next_start is not None:
        plan.summary = f"Volgende opwarming {_fmt(plan.next_start, tz)} naar {_num(plan.next_target or 0)} °C"
    elif plan.night_skipped:
        plan.summary = "Geen nachtlading: morgen genoeg zon"
    else:
        plan.summary = f"Geen opwarming gepland, boiler {temp_txt}"
    return plan
