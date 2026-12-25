"""Quarter-hour peak tracking (capacity tariff) and the peak formulas F5/F6."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo

QUARTER = timedelta(minutes=15)
QUARTER_S = QUARTER.total_seconds()
MIN_REST_S = 60.0
VOLTAGE = 230.0
MAX_CHARGE_CURRENT_A = 16.0
CHARGER_PHASES = 3
HISTORY_MONTHS = 24


def quarter_start(t: datetime) -> datetime:
    """Return the start of the quarter that contains t (UTC)."""
    t = t.astimezone(UTC)
    return t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)


@dataclass
class QuarterResult:
    """A completed quarter."""

    start: datetime
    avg_kw: float
    coverage: float


class PeakTracker:
    """Integrates net offtake per quarter and keeps the monthly peak.

    Only positive net power counts (Fluvius offtake register, see 5.16).
    Gaps longer than max_gap_s, or with unknown power, are not integrated.
    """

    def __init__(self, tz: tzinfo, max_gap_s: float = 300.0) -> None:
        self._tz = tz
        self._max_gap_s = max_gap_s
        self.quarter_start: datetime | None = None
        self.energy_wh = 0.0
        self.coverage_s = 0.0
        self.month: str | None = None
        self.month_peak_kw = 0.0
        self.month_peak_at: datetime | None = None
        self.last_quarter: QuarterResult | None = None
        self.history: dict[str, float] = {}
        self._last_t: datetime | None = None
        self._last_p: float | None = None

    def _month_key(self, t: datetime) -> str:
        return t.astimezone(self._tz).strftime("%Y-%m")

    def _check_month(self) -> None:
        assert self.quarter_start is not None
        key = self._month_key(self.quarter_start)
        if key == self.month:
            return
        if self.month is not None:
            self.history[self.month] = round(self.month_peak_kw, 3)
            for old in sorted(self.history)[:-HISTORY_MONTHS]:
                del self.history[old]
        self.month = key
        self.month_peak_kw = 0.0
        self.month_peak_at = None

    def _close_quarter(self) -> QuarterResult:
        assert self.quarter_start is not None
        result = QuarterResult(
            start=self.quarter_start,
            avg_kw=self.energy_wh * 4 / 1000,
            coverage=min(self.coverage_s / QUARTER_S, 1.0),
        )
        if result.avg_kw > self.month_peak_kw:
            self.month_peak_kw = result.avg_kw
            self.month_peak_at = result.start
        self.last_quarter = result
        self.quarter_start += QUARTER
        self.energy_wh = 0.0
        self.coverage_s = 0.0
        self._check_month()
        return result

    def update(self, now: datetime, p_net_w: float | None) -> list[QuarterResult]:
        """Integrate the previous power up to now, then remember the new power."""
        now = now.astimezone(UTC)
        if self.quarter_start is None:
            self.quarter_start = quarter_start(now)
            self._check_month()

        p_prev: float | None = None
        start = now
        if self._last_t is not None and now > self._last_t:
            start = self._last_t
            if (now - self._last_t).total_seconds() <= self._max_gap_s:
                p_prev = self._last_p
        start = max(start, self.quarter_start)

        completed: list[QuarterResult] = []
        a = start
        while True:
            q_end = self.quarter_start + QUARTER
            seg_end = min(now, q_end)
            if p_prev is not None and seg_end > a:
                seconds = (seg_end - a).total_seconds()
                self.energy_wh += max(p_prev, 0.0) * seconds / 3600
                self.coverage_s += seconds
            if now < q_end:
                break
            completed.append(self._close_quarter())
            a = max(a, q_end)

        if self._last_t is None or now >= self._last_t:
            self._last_t = now
            self._last_p = p_net_w
        return completed

    def elapsed_s(self, now: datetime) -> float:
        if self.quarter_start is None:
            return 0.0
        return min(max((now.astimezone(UTC) - self.quarter_start).total_seconds(), 0.0), QUARTER_S)

    def rest_s(self, now: datetime) -> float:
        return QUARTER_S - self.elapsed_s(now)

    def average_kw(self, now: datetime) -> float | None:
        """Average offtake so far in this quarter."""
        elapsed = self.elapsed_s(now)
        if elapsed < 1:
            return None
        return self.energy_wh / (elapsed / 3600) / 1000

    def projected_kw(self, now: datetime, p_net_w: float | None) -> float:
        """Quarter average if the current power holds until the end of the quarter."""
        rest_h = self.rest_s(now) / 3600
        return (self.energy_wh + max(p_net_w or 0.0, 0.0) * rest_h) * 4 / 1000

    def to_dict(self) -> dict:
        return {
            "quarter_start": self.quarter_start.isoformat() if self.quarter_start else None,
            "energy_wh": self.energy_wh,
            "coverage_s": self.coverage_s,
            "month": self.month,
            "month_peak_kw": self.month_peak_kw,
            "month_peak_at": self.month_peak_at.isoformat() if self.month_peak_at else None,
            "last_quarter": (
                {
                    "start": self.last_quarter.start.isoformat(),
                    "avg_kw": self.last_quarter.avg_kw,
                    "coverage": self.last_quarter.coverage,
                }
                if self.last_quarter
                else None
            ),
            "history": dict(self.history),
        }

    def restore(self, data: dict) -> None:
        """Restore state after a restart. The downtime itself is never integrated."""
        if data.get("quarter_start"):
            self.quarter_start = datetime.fromisoformat(data["quarter_start"])
        self.energy_wh = float(data.get("energy_wh", 0.0))
        self.coverage_s = float(data.get("coverage_s", 0.0))
        self.month = data.get("month")
        self.month_peak_kw = float(data.get("month_peak_kw", 0.0))
        if data.get("month_peak_at"):
            self.month_peak_at = datetime.fromisoformat(data["month_peak_at"])
        if lq := data.get("last_quarter"):
            self.last_quarter = QuarterResult(
                datetime.fromisoformat(lq["start"]), float(lq["avg_kw"]), float(lq["coverage"])
            )
        self.history = {k: float(v) for k, v in (data.get("history") or {}).items()}
        self._last_t = None
        self._last_p = None

    def raise_to(self, peak_kw: float) -> bool:
        """Take over a higher monthly peak measured elsewhere (Niko meter); the moment is unknown."""
        if peak_kw <= self.month_peak_kw:
            return False
        self.month_peak_kw = peak_kw
        self.month_peak_at = None
        return True


def effective_limit_kw(setting_kw: float, month_peak_kw: float, dynamic: bool) -> float:
    """P_grens: the setting, or the monthly peak if 'Dynamische piek' is on and higher."""
    return max(setting_kw, month_peak_kw) if dynamic else setting_kw


def budget_wh(limit_kw: float, margin_pct: float) -> float:
    """E_budget for one quarter."""
    return limit_kw * 1000 * (1 - margin_pct / 100) * 0.25


def allowed_charge_power_w(
    limit_kw: float,
    margin_pct: float,
    energy_wh: float,
    rest_s: float,
    p_net_w: float,
    p_charge_w: float,
    p_pv_w: float = 0.0,
) -> float:
    """F5: charge power that keeps the quarter within the budget and never exceeds the limit itself.

    P_huis - P_pv equals P_net - P_laad, so the formula only needs net and charger power.
    """
    rest_h = max(rest_s, MIN_REST_S) / 3600
    # the charger and grid meters are read at different moments; the house can never be below -P_pv
    p_other = max(p_net_w - p_charge_w, -max(p_pv_w, 0.0))
    p_limit = limit_kw * 1000 * (1 - margin_pct / 100)
    quarter_room = (budget_wh(limit_kw, margin_pct) - energy_wh) / rest_h
    # without the instant cap, an unused start of the quarter lets the charger run far above the limit at its end
    return max(min(quarter_room, p_limit) - p_other, 0.0)


def charge_power_cap_w(peak_room_w: float, fuse_current_a: float) -> float:
    """F8 without the mode target: peak room, limited by the charger maximum and the fuse."""
    return min(peak_room_w, CHARGER_PHASES * VOLTAGE * min(fuse_current_a, MAX_CHARGE_CURRENT_A))


def fuse_charge_current_a(p_net_w: float, p_charge_w: float, fuse_a: float) -> float:
    """F6: worst case, all house load on one phase."""
    return max(fuse_a - max(p_net_w - p_charge_w, 0.0) / VOLTAGE, 0.0)


def confirmed_room_w(raw_w: float, prev_raw_w: float | None, used_w: float | None, over_limit: bool) -> float:
    """Charger and grid meter are read at different moments, so one reading can show a phantom change.

    A change in room only counts once two readings in a row agree (the median of both and the room in use);
    with the grid really above the limit, less room counts at once.
    """
    if prev_raw_w is None or used_w is None:
        return raw_w
    if over_limit:
        return min(raw_w, used_w)
    return sorted((raw_w, prev_raw_w, used_w))[1]
