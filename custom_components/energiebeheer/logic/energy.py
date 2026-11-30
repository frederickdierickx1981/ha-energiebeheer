"""Energy counter by left Riemann sum of a power signal (MT-06)."""

from __future__ import annotations

from datetime import UTC, datetime


class RiemannCounter:
    """Integrates power (W) to energy (kWh). Gaps and unknown values are skipped."""

    def __init__(self, max_gap_s: float = 300.0) -> None:
        self._max_gap_s = max_gap_s
        self.total_kwh = 0.0
        self._last_t: datetime | None = None
        self._last_p: float | None = None

    def update(self, now: datetime, p_w: float | None) -> None:
        now = now.astimezone(UTC)
        if self._last_t is not None and now > self._last_t and self._last_p is not None:
            seconds = (now - self._last_t).total_seconds()
            if seconds <= self._max_gap_s:
                self.total_kwh += max(self._last_p, 0.0) * seconds / 3_600_000
        if self._last_t is None or now >= self._last_t:
            self._last_t = now
            self._last_p = p_w

    def restore(self, total_kwh: float) -> None:
        self.total_kwh = float(total_kwh)
        self._last_t = None
        self._last_p = None
