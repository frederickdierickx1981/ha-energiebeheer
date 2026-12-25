"""Charge control: target power per mode (F7), limits (F8), phases and current (F9)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

VOLTAGE = 230.0

MODE_OFF = "uit"
MODE_PV = "zon"
MODE_FAST = "snel"
MODE_PLAN = "planning"  # resolved by the coordinator to zon/snel per planned quarter
MODES = [MODE_OFF, MODE_PV, MODE_FAST, MODE_PLAN]

REASON_OFF = "uit"
REASON_NO_CAR = "geen_auto"
REASON_WAIT_SUN = "wacht_op_zon"
REASON_SUN = "zon"
REASON_FAST = "snel"
REASON_PEAK = "piekgrens"
REASON_NO_GRID = "netmeting_weg"
REASON_PLANNED = "gepland"
REASON_WAIT_TARIFF = "wacht_op_tarief"
REASON_TARGET = "doel_bereikt"
REASON_BUFFER = "noodbuffer"
REASONS = [
    REASON_OFF,
    REASON_NO_CAR,
    REASON_WAIT_SUN,
    REASON_SUN,
    REASON_FAST,
    REASON_PEAK,
    REASON_NO_GRID,
    REASON_PLANNED,
    REASON_WAIT_TARIFF,
    REASON_TARGET,
    REASON_BUFFER,
]

START_DELAY = timedelta(seconds=60)
STOP_DELAY = timedelta(seconds=180)
PHASE_UP_DELAY = timedelta(minutes=5)
PHASE_DOWN_DELAY = timedelta(seconds=180)
PHASE_MIN_INTERVAL = timedelta(minutes=5)
# up only well above the 3-phase minimum, down below it: with one threshold both ways it keeps toggling
PHASE_UP_MARGIN_W = 460.0
# The charger power is polled while the grid meter is live, so a ramp shows as house load for one cycle.
FORCED_DOWN_DELAY = timedelta(seconds=30)
NO_GRID_HOLD = timedelta(seconds=60)
DIP_SHARE = 0.5  # the car takes less than this share of the command: keep the command as it is


@dataclass
class ChargeInputs:
    mode: str
    connected: bool
    grid_ok: bool
    surplus_w: float  # F4: charger power minus net power
    allowed_w: float  # F5 limited by fuse and charger maximum
    min_a: int = 6
    max_a: int = 16
    grid_share: float = 0.0  # solar mode: max grid fraction of the minimum power, to start with little sun
    charge_w: float = 0.0  # measured charger power
    grid_over: bool = False  # grid import above the peak limit right now


@dataclass(frozen=True)
class ChargeCommand:
    current_a: int  # 0 = pause
    phases: int
    target_w: float
    reason: str


def _p(phases: int, current_a: float) -> float:
    return phases * VOLTAGE * current_a


@dataclass
class ChargeController:
    """Stateful because of the start/stop and phase-switch delays (LR-02, LR-04)."""

    phases: int = 3
    _enabled: bool = False
    _start_since: datetime | None = None
    _stop_since: datetime | None = None
    _up_since: datetime | None = None
    _down_since: datetime | None = None
    _last_switch: datetime | None = None
    _forced_since: datetime | None = None
    _no_grid_since: datetime | None = None
    last: ChargeCommand | None = field(default=None)

    def _pv_enable(self, now: datetime, surplus_w: float, p_min: float) -> bool:
        """Hysteresis on the 1-phase minimum so clouds do not toggle charging."""
        if surplus_w >= p_min:
            self._stop_since = None
            if not self._enabled:
                self._start_since = self._start_since or now
                if now - self._start_since >= START_DELAY:
                    self._enabled = True
        else:
            self._start_since = None
            if self._enabled:
                self._stop_since = self._stop_since or now
                if now - self._stop_since >= STOP_DELAY:
                    self._enabled = False
        return self._enabled

    def _choose_phases(self, now: datetime, p: float, p_3min: float, forced_down: bool) -> int:
        if forced_down and self.phases == 3:
            self._forced_since = self._forced_since or now
            if now - self._forced_since >= FORCED_DOWN_DELAY:
                self._switch(now, 1)
            return self.phases
        self._forced_since = None
        recent = self._last_switch is not None and now - self._last_switch < PHASE_MIN_INTERVAL
        if self.phases == 1 and p >= p_3min + PHASE_UP_MARGIN_W:
            self._down_since = None
            self._up_since = self._up_since or now
            if now - self._up_since >= PHASE_UP_DELAY and not recent:
                self._switch(now, 3)
        elif self.phases == 3 and p < p_3min:
            self._up_since = None
            self._down_since = self._down_since or now
            if now - self._down_since >= PHASE_DOWN_DELAY and not recent:
                self._switch(now, 1)
        else:
            self._up_since = self._down_since = None
        return self.phases

    def _switch(self, now: datetime, phases: int) -> None:
        self.phases = phases
        self._last_switch = now
        self._up_since = self._down_since = self._forced_since = None

    def step(self, now: datetime, inp: ChargeInputs) -> ChargeCommand:
        cmd = self._compute(now, inp)
        last = self.last
        if (
            last is not None
            and 0 < cmd.current_a < last.current_a
            and cmd.phases == last.phases
            and not inp.grid_over
            and inp.charge_w < DIP_SHARE * last.target_w
        ):
            # the car takes (almost) nothing for a moment, which makes the room look smaller; lowering only jolts it
            cmd = ChargeCommand(last.current_a, last.phases, last.target_w, cmd.reason)
        self.last = cmd
        return cmd

    def _compute(self, now: datetime, inp: ChargeInputs) -> ChargeCommand:
        p_min_1 = _p(1, inp.min_a)
        p_min_3 = _p(3, inp.min_a)
        p_max = _p(3, inp.max_a)

        if inp.mode == MODE_OFF:
            self._enabled = False
            return ChargeCommand(0, self.phases, 0.0, REASON_OFF)
        if not inp.connected:
            self._enabled = False
            self._start_since = self._stop_since = None
            return ChargeCommand(0, self.phases, 0.0, REASON_NO_CAR)
        if not inp.grid_ok:
            self._no_grid_since = self._no_grid_since or now
            if self.last is not None and now - self._no_grid_since < NO_GRID_HOLD:
                return self.last  # a short gap in the grid reading: keep going as before
            # FS-01: without a grid reading the peak cannot be guarded, so fall back to the minimum.
            if self.phases != 1:
                self._switch(now, 1)
            return ChargeCommand(inp.min_a, 1, p_min_1, REASON_NO_GRID)
        self._no_grid_since = None

        if inp.mode == MODE_FAST:
            target, reason = p_max, REASON_FAST
        else:
            share = min(max(inp.grid_share, 0.0), 0.9)
            if not self._pv_enable(now, inp.surplus_w, p_min_1 * (1 - share)):
                return ChargeCommand(0, self.phases, 0.0, REASON_WAIT_SUN)
            target, reason = max(inp.surplus_w, p_min_1), REASON_SUN

        power = min(target, inp.allowed_w, p_max)
        if inp.allowed_w < target:
            reason = REASON_PEAK
        if power < p_min_1:
            return ChargeCommand(0, self.phases, 0.0, REASON_PEAK if inp.allowed_w < p_min_1 else reason)

        forced_down = inp.allowed_w < p_min_3
        if self.last is None or self.last.current_a == 0:
            # starting: the switch delays only apply while charging, else 3 phases start at 4.1 kW
            self.phases = 3 if power >= p_min_3 + PHASE_UP_MARGIN_W else 1
            self._up_since = self._down_since = None
        phases = self._choose_phases(now, power, p_min_3, forced_down)
        if phases == 3 and power < p_min_3:
            power = p_min_3  # waiting for the down-switch delay, never below the 3-phase minimum
        current = int(power // (phases * VOLTAGE))
        current = max(inp.min_a, min(inp.max_a, current))
        return ChargeCommand(current, phases, _p(phases, current), reason)
