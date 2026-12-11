from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from logic.plan import Quarter
from logic.sww import (
    KIND_NIGHT,
    KIND_SAFETY,
    KIND_SOLAR,
    SWW_ADAPTIVE,
    SWW_NIGHTLY,
    SWW_OFF,
    SwwInput,
    SwwState,
    plan_sww,
)

TZ = ZoneInfo("Europe/Brussels")
Q = timedelta(minutes=15)


def _quarters(start: datetime, hours: int, cheap: datetime, pv_w: float = 0.0) -> list[Quarter]:
    """Price 0.30, except 0.10 for the hour from cheap; pv_w between 10 and 16 h."""
    out = []
    t = start
    while t < start + timedelta(hours=hours):
        price = 0.10 if cheap <= t < cheap + timedelta(hours=1) else 0.30
        pv = pv_w if 10 <= t.astimezone(TZ).hour < 16 else 0.0
        out.append(Quarter(t, price, pv, 300.0))
        t += Q
    return out


def _inp(now: datetime, temp: float | None, quarters=(), strategy=SWW_ADAPTIVE, surplus=None, charging=False):
    return SwwInput(
        now=now, tz=TZ, strategy=strategy, temp=temp, charging=charging, default_temp=48, solar_temp=60,
        min_temp=45, threshold_w=1500, surplus_w=surplus, quarters=list(quarters),
    )


EVENING = datetime(2026, 12, 11, 20, 0, tzinfo=TZ)
CHEAP = datetime(2026, 12, 12, 3, 15, tzinfo=TZ)
RECENT_HOT = SwwState(last_hot=EVENING - timedelta(days=1))


def test_night_charge_planned_on_cheapest_hour_and_started_then():
    quarters = _quarters(EVENING, 24, CHEAP)
    plan = plan_sww(_inp(EVENING, 45.5, quarters), RECENT_HOT)
    assert plan.next_start == CHEAP and plan.next_target == 48 and plan.start_kind is None
    plan = plan_sww(_inp(CHEAP + timedelta(minutes=5), 45.5, quarters), RECENT_HOT)
    assert (plan.start_kind, plan.start_target) == (KIND_NIGHT, 48)
    RECENT_HOT.started(KIND_NIGHT, 48, CHEAP, TZ)
    assert plan_sww(_inp(CHEAP + timedelta(minutes=40), 45.5, quarters), RECENT_HOT).next_start is None


def test_adaptive_skips_night_when_sun_tomorrow_and_cylinder_warm():
    sunny = _quarters(EVENING, 24, CHEAP, pv_w=2000)  # 6 h x 1.7 kW surplus ≈ 10 kWh
    state = SwwState(last_hot=EVENING)
    assert plan_sww(_inp(EVENING, 46, sunny), state).night_skipped is False  # 46 < 45 + 3
    plan = plan_sww(_inp(EVENING, 48 - 2.5, sunny), state)
    assert plan.next_start == CHEAP
    plan = plan_sww(_inp(EVENING, 48 - 2.5, sunny, strategy=SWW_NIGHTLY), state)
    assert plan.next_start == CHEAP
    warm = SwwInput(**{**_inp(EVENING, 45.5, sunny).__dict__, "min_temp": 40})
    plan = plan_sww(warm, state)
    assert plan.night_skipped and plan.next_start is None


def test_legionella_raises_night_target():
    plan = plan_sww(_inp(EVENING, 40 + 6, _quarters(EVENING, 24, CHEAP)), SwwState())
    assert plan.legionella_due and plan.next_target == 60


def test_safety_and_cooldown():
    state = SwwState(last_hot=EVENING)
    plan = plan_sww(_inp(EVENING, 40, strategy=SWW_OFF), state)
    assert (plan.start_kind, plan.start_target) == (KIND_SAFETY, 48)
    state.started(KIND_SAFETY, 48, EVENING, TZ)
    assert plan_sww(_inp(EVENING + timedelta(minutes=10), 40), state).start_kind is None
    assert plan_sww(_inp(EVENING + timedelta(minutes=10), 40, charging=True), state).summary.startswith("Bezig")


def test_solar_charge_after_ten_minutes_of_surplus_once_a_day():
    noon = datetime(2026, 12, 12, 12, 0, tzinfo=TZ)
    state = SwwState(last_hot=noon)
    assert plan_sww(_inp(noon, 50, surplus=2000), state).start_kind is None
    plan = plan_sww(_inp(noon + timedelta(minutes=10), 50, surplus=2000), state)
    assert (plan.start_kind, plan.start_target) == (KIND_SOLAR, 60)
    state.started(KIND_SOLAR, 60, noon + timedelta(minutes=10), TZ)
    assert plan_sww(_inp(noon + timedelta(hours=2), 50, surplus=2000), state).start_kind is None
    # a dip below the threshold restarts the 10 minutes
    other = SwwState(last_hot=noon)
    plan_sww(_inp(noon, 50, surplus=2000), other)
    plan_sww(_inp(noon + timedelta(minutes=5), 50, surplus=500), other)
    assert plan_sww(_inp(noon + timedelta(minutes=12), 50, surplus=2000), other).start_kind is None
