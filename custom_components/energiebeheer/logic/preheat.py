"""Pre-heating on solar surplus: raise the Niko setpoint with the sun the car leaves over."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

START_DELAY = timedelta(minutes=10)  # surplus must last this long before raising
STOP_DELAY = timedelta(minutes=15)  # grid import must last this long before restoring
MIN_ON = timedelta(minutes=30)  # no heat pump cycling
MIN_OFF = timedelta(minutes=30)
MAX_IMPORT_W = 500.0  # while pre-heating the heat pump eats the surplus, so stop on grid import instead


def preheat_target(original: float, delta: float, maximum: float) -> float:
    """Never above the maximum and never below the original."""
    return max(original, min(original + delta, maximum))


@dataclass
class SolarPreheat:
    active: bool = False
    _since: datetime | None = None
    _switched: datetime | None = None

    def reset(self) -> None:
        self.active = False
        self._since = None

    def step(
        self, now: datetime, export_w: float | None, net_w: float | None, start_w: float, car_wants_sun: bool
    ) -> bool:
        """The car goes first: start only on export it cannot take, stop when it wants more sun."""
        if self.active:
            switch = car_wants_sun or net_w is None or net_w > MAX_IMPORT_W
            delay, hold = STOP_DELAY, MIN_ON
        else:
            switch = not car_wants_sun and export_w is not None and export_w >= start_w
            delay, hold = START_DELAY, MIN_OFF
        if not switch:
            self._since = None
            return self.active
        self._since = self._since or now
        if now - self._since >= delay and (self._switched is None or now - self._switched >= hold):
            self.active = not self.active
            self._switched = now
            self._since = None
        return self.active
