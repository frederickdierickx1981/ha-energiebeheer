"""Plain-language explanation of the charge decision, for the dashboard and energiebeheer.simuleer."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, tzinfo

from .charge import MODE_FAST, MODE_OFF, MODE_PV, VOLTAGE
from .plan import PLAN_CHEAP, PLAN_ONCE, QUARTER, ChargePlan

REASON_TEXT = {
    "uit": "laadt niet",
    "geen_auto": "geen auto aangesloten",
    "wacht_op_zon": "wacht op zonne-overschot",
    "zon": "laadt op zon",
    "snel": "laadt snel",
    "piekgrens": "laadt, begrensd door de piekgrens",
    "netmeting_weg": "netmeting weg: laadt op het minimum",
    "gepland": "laadt (gepland kwartier)",
    "wacht_op_tarief": "wacht op een goedkoop kwartier",
    "doel_bereikt": "laaddoel bereikt",
    "noodbuffer": "laadt de noodbuffer snel",
}


@dataclass(frozen=True)
class ExplainInput:
    now: datetime
    tz: tzinfo
    mode: str
    plan_mode: str
    connected: bool
    session_kwh: float | None
    target_km: float
    kwh_per_km: float  # from the grid, charging losses included
    buffer_km: float
    grid_share_pct: float
    limit_kw: float  # effective limit (dynamic peak applied)
    margin_pct: float
    min_a: int
    max_a: int
    month_peak_kw: float
    price_now: float | None
    plan: ChargePlan | None
    house_w: Callable[[datetime], float]
    reason: str | None = None
    car: str | None = None  # preset name, None = own consumption
    consumption: float | None = None  # kWh/100 km as the car shows it


@dataclass(frozen=True)
class Explanation:
    summary: str
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(f"- {line}" for line in self.lines)


def charge_power(room_w: float, min_a: int, max_a: int) -> tuple[float, int, int]:
    """Power, phases and current the controller picks for this much room (F9)."""
    if room_w >= 3 * VOLTAGE * min_a:
        phases = 3
    elif room_w >= VOLTAGE * min_a:
        phases = 1
    else:
        return 0.0, 0, 0
    current = min(max_a, int(room_w // (phases * VOLTAGE)))
    return phases * VOLTAGE * current, phases, current


def _num(value: float, digits: int = 1) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def _eur(value: float) -> str:
    return f"€ {_num(value, 2)}"


def _ct(eur_kwh: float) -> str:
    return f"{_num(eur_kwh * 100)} c/kWh"


def _hm(t: datetime, tz: tzinfo) -> str:
    return t.astimezone(tz).strftime("%H:%M")


def _ranges(quarters: list[datetime], tz: tzinfo) -> list[str]:
    out: list[tuple[datetime, datetime]] = []
    for q in quarters:
        if out and out[-1][1] == q:
            out[-1] = (out[-1][0], q + QUARTER)
        else:
            out.append((q, q + QUARTER))
    return [f"{_hm(a, tz)}–{_hm(b, tz)}" for a, b in out]


def _power_text(w: float, phases: int, current: int) -> str:
    return f"{_num(w / 1000)} kW ({phases} {'fase' if phases == 1 else 'fasen'} × {current} A)"


def explain(i: ExplainInput) -> Explanation:
    budget_w = i.limit_kw * 1000 * (1 - i.margin_pct / 100)
    limit_text = f"piekgrens {_num(i.limit_kw)} kW min {_num(i.margin_pct, 0)} % marge"
    if i.mode == MODE_OFF:
        return Explanation(
            "Laden staat uit.",
            ["De laadpaal laadt niet, ook niet bij zon of een plan. Kies een andere laadmodus om te laden."],
        )
    if i.mode == MODE_FAST:
        result = _explain_fast(i, budget_w, limit_text)
    elif i.mode == MODE_PV:
        result = _explain_sun(i)
    else:
        result = _explain_plan(i, budget_w, limit_text)
    if not i.connected:
        return Explanation(f"Geen auto aangesloten. Bij aansluiten: {result.summary[0].lower()}{result.summary[1:]}", result.lines)
    return result


def _now_line(i: ExplainInput) -> list[str]:
    if not i.connected or i.reason is None:
        return []
    return [f"**Nu**: {REASON_TEXT.get(i.reason, i.reason)}."]


def _explain_fast(i: ExplainInput, budget_w: float, limit_text: str) -> Explanation:
    w, phases, current = charge_power(budget_w - i.house_w(i.now), i.min_a, i.max_a)
    lines = _now_line(i)
    if w > 0:
        lines.append(f"**Vermogen**: ongeveer {_power_text(w, phases, current)}, binnen de {limit_text}.")
    else:
        lines.append(f"**Vermogen**: het huis gebruikt nu de hele ruimte onder de {limit_text}; hij wacht.")
    if i.price_now is not None:
        lines.append(f"**Prijs**: nu {_ct(i.price_now)}. Snel laden kijkt niet naar de prijs; Planning wel.")
    if budget_w / 1000 > i.month_peak_kw + 0.05:
        lines.append(
            f"**Maandpiek**: kan stijgen van {_num(i.month_peak_kw, 2)} tot ongeveer {_num(budget_w / 1000)} kW."
        )
    return Explanation("Snel: laadt zo snel als de piekgrens toelaat.", lines)


def _grid_top_up(i: ExplainInput) -> tuple[float, float]:
    """Start threshold and maximum grid draw: the grid only tops up to the 1-phase minimum."""
    p_min = VOLTAGE * i.min_a
    share = min(max(i.grid_share_pct, 0.0), 90.0) / 100
    return p_min * (1 - share), p_min * share


def _explain_sun(i: ExplainInput) -> Explanation:
    start_w, grid_w = _grid_top_up(i)
    lines = _now_line(i)
    lines.append(
        f"**Start**: vanaf ongeveer {start_w:.0f} W overschot gedurende 1 minuut; stopt na 3 minuten te weinig."
    )
    if grid_w > 0:
        price = f" ({_ct(i.price_now)} nu)" if i.price_now is not None else ""
        lines.append(
            f"**Netaandeel {i.grid_share_pct:.0f} %**: tussen {start_w:.0f} en {VOLTAGE * i.min_a:.0f} W overschot "
            f"laadt hij al op het minimum ({_num(VOLTAGE * i.min_a / 1000)} kW) en vult het net aan, "
            f"hoogstens {grid_w:.0f} W aan de dagprijs{price}. Daarboven laadt hij enkel op zon."
        )
        return Explanation("Zon: laadt op overschot; het net vult aan tot het minimum.", lines)
    return Explanation("Zon: laadt enkel bij zonne-overschot.", lines)


def _explain_plan(i: ExplainInput, budget_w: float, limit_text: str) -> Explanation:
    p = i.plan
    if p is None:
        return Explanation(
            "Planning: geen prijzen, laadt enkel op zon.",
            ["Zonder prijzen kan hij niet plannen; tot ze er zijn laadt hij enkel bij zonne-overschot."],
        )
    tz = i.tz
    session = (i.session_kwh or 0.0) if i.connected else 0.0
    need_kwh = p.need_wh / 1000
    target_kwh = i.target_km * i.kwh_per_km
    dep = _hm(p.departure, tz)

    goal = f"**Doel**: {i.target_km:.0f} km = {_num(target_kwh)} kWh uit het net"
    if i.consumption is not None:
        who = f"{i.car}, " if i.car else ""
        goal += f" ({who}{_num(i.consumption)} kWh/100 km + 10 % laadverlies)."
    else:
        goal += " (verbruik + laadverlies)."
    if session > 0.05:
        goal += f" Al geladen: {_num(session)} kWh, nog nodig: {_num(need_kwh)} kWh (~{need_kwh / i.kwh_per_km:.0f} km)."
    lines = [goal]
    if need_kwh <= 0:
        lines.append(
            "Extra laden gebeurt enkel nog met zonne-overschot (zonder netaanvulling), "
            f"vanaf ongeveer {VOLTAGE * i.min_a:.0f} W overschot gedurende 1 minuut."
        )
        return Explanation(f"Laaddoel bereikt ({i.target_km:.0f} km).", lines)

    if i.buffer_km > 0 and session < i.buffer_km * i.kwh_per_km:
        lines.append(f"**Noodbuffer**: eerst {i.buffer_km:.0f} km meteen snel laden, daarna volgens plan.")

    need_km = need_kwh / i.kwh_per_km
    if p.grid:
        ranges = _ranges(p.grid, tz)
        avg = p.cost_eur / (p.grid_wh / 1000) if p.grid_wh > 0 else 0.0
        shown = ", ".join(ranges[:3]) + (" …" if len(ranges) > 3 else "")
        summary = f"Gepland: {need_km:.0f} km ({_num(need_kwh)} kWh) om {shown}, ~{_eur(p.cost_eur)} ({_ct(avg)})."
        lines.append(f"**Wanneer**: {', '.join(ranges)} ({len(p.grid)} kwartieren), de goedkoopste vóór vertrek om {dep}.")
        if not i.connected:
            status = "het plan start zodra je de auto aansluit."
        elif p.in_grid_quarter(i.now):
            status = "laadt (gepland kwartier)."
        else:
            nxt = p.next_grid(i.now)
            status = f"wacht tot {_hm(nxt, tz)}; tot dan laadt hij enkel bij zon." if nxt else "wacht."
        lines.append(f"**Nu**: {status}")
        cost = f"**Kost**: ongeveer {_eur(p.cost_eur)} voor {_num(p.grid_wh / 1000)} kWh, gemiddeld {_ct(avg)}."
        if i.price_now is not None and i.price_now > avg + 0.0005:
            cost += f" Nu laden kost {_ct(i.price_now)}."
        lines.append(cost)

        first = charge_power(budget_w - i.house_w(p.grid[0]), i.min_a, i.max_a)
        lines.append(f"**Vermogen**: ongeveer {_power_text(*first)}, binnen de {limit_text}.")
        peak_kw = max(i.house_w(q) + charge_power(budget_w - i.house_w(q), i.min_a, i.max_a)[0] for q in p.grid) / 1000
        if peak_kw > i.month_peak_kw + 0.05:
            lines.append(f"**Maandpiek**: stijgt van {_num(i.month_peak_kw, 2)} naar ongeveer {_num(peak_kw)} kW.")
        else:
            lines.append(f"**Maandpiek**: blijft {_num(i.month_peak_kw, 2)} kW; het laden past eronder.")
    else:
        summary = f"Gepland: {need_km:.0f} km op zon, geen netladen nodig vóór {dep}."

    if p.solar_wh > 0:
        lines.append(f"**Zon**: verwacht {_num(p.solar_wh / 1000)} kWh uit zonne-overschot; enkel het tekort komt van het net.")
    elif i.plan_mode in (PLAN_CHEAP, PLAN_ONCE):
        lines.append("**Zon**: overschot tussendoor telt mee en schrapt de duurste geplande kwartieren.")
    if not p.feasible:
        short = max(p.need_wh - p.solar_wh - p.grid_wh, 0.0) / 1000
        lines.append(
            f"**Let op**: niet haalbaar vóór {dep}; tekort ongeveer {_num(short)} kWh "
            f"(~{short / i.kwh_per_km:.0f} km). Verhoog de piekgrens of vertrek later."
        )
    if i.grid_share_pct > 0:
        start_w, grid_w = _grid_top_up(i)
        lines.append(
            f"**Netaandeel {i.grid_share_pct:.0f} %**: tussen geplande kwartieren start hij al vanaf {start_w:.0f} W zon "
            f"op het minimum en vult het net aan (hoogstens {grid_w:.0f} W, aan de dagprijs). Wat zo geladen wordt, "
            "schrapt geplande kwartieren. Op 0 % laadt hij tussendoor enkel op pure zon."
        )
    if i.plan_mode == PLAN_ONCE:
        lines.append("**Eenmalig**: na het loskoppelen springt de laadmodus naar Zon.")
    elif i.plan_mode == PLAN_CHEAP:
        lines.append("**Auto voordelig tarief**: geldt voor elke sessie, ook na het loskoppelen.")
    return Explanation(summary, lines)
