from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from logic.sww import (
    KIND_PLANNED,
    KIND_SAFETY,
    KIND_SOLAR,
    SWW_ADAPTIVE,
    SWW_DAILY,
    SWW_OFF,
    ChargeMeter,
    CopModel,
    SwwInput,
    SwwSlot,
    SwwState,
    plan_sww,
)

TZ = ZoneInfo("Europe/Brussels")
Q = timedelta(minutes=15)
MORNING = datetime(2026, 12, 12, 8, 0, tzinfo=TZ)


def _slots(start: datetime, hours: int, price=lambda t: 0.30, pv_w=0.0, outdoor=lambda t: 5.0) -> list[SwwSlot]:
    out, t = [], start
    while t < start + timedelta(hours=hours):
        pv = pv_w if 11 <= t.astimezone(TZ).hour < 15 else 0.0
        out.append(SwwSlot(t, price(t), 0.05, pv, 300.0, outdoor(t)))
        t += Q
    return out


def _inp(now, temp, slots=(), strategy=SWW_ADAPTIVE, surplus=None, charging=False, outdoor_now=5.0):
    return SwwInput(
        now=now, tz=TZ, strategy=strategy, temp=temp, charging=charging, default_temp=48, solar_temp=60,
        min_temp=35, threshold_w=1500, surplus_w=surplus, slots=list(slots), outdoor_now=outdoor_now,
    )


def test_cop_model_starts_at_measured_value_and_learns():
    model = CopModel()
    assert model.cop(5) == 2.8
    assert model.cop(1) < 2.8 < model.cop(9)
    model.add(MORNING, 5.0, 3.08, 3.1, 1.0)  # 10 % better than expected
    assert round(model.cop(5), 2) == 3.08


def test_cheapest_heat_wins_even_when_the_electricity_is_not_cheapest():
    # night 02:00 is 2 c€ cheaper but 6 °C colder; midday is warmer
    cheap_night = datetime(2026, 12, 13, 2, 0, tzinfo=TZ)
    price = lambda t: 0.28 if cheap_night <= t < cheap_night + timedelta(hours=1) else 0.30  # noqa: E731
    outdoor = lambda t: 0.0 if not 8 <= t.astimezone(TZ).hour < 22 else 12.0  # noqa: E731
    plan = plan_sww(_inp(MORNING, 40, _slots(MORNING, 23, price, outdoor=outdoor)), SwwState())
    assert plan.chosen is not None and not plan.chosen.start.astimezone(TZ).hour < 8  # daytime
    assert plan.best_night is not None and plan.best_night.start == cheap_night
    assert plan.chosen.cost < plan.best_night.cost
    assert "Waarom" in plan.text and "beste nacht" in plan.text


def test_forecast_sun_counts_as_missed_injection():
    plan = plan_sww(_inp(MORNING, 40, _slots(MORNING, 23, pv_w=3000)), SwwState())
    assert plan.chosen is not None and plan.chosen.solar and plan.chosen.start.astimezone(TZ).hour == 11
    assert "zon voorspeld" in plan.summary or "zon voorspeld" in plan.text


def test_planned_charge_starts_once_per_day_and_adaptive_skips_when_warm():
    slots = _slots(MORNING, 23)
    state = SwwState()
    plan = plan_sww(_inp(MORNING, 40, slots), state)
    start = plan.next_start
    plan = plan_sww(_inp(start + timedelta(minutes=5), 40, slots), state)
    assert (plan.start_kind, plan.start_target) == (KIND_PLANNED, 48)
    state.started(KIND_PLANNED, 48, start, TZ)
    assert plan_sww(_inp(start + timedelta(hours=2), 46, slots), state).next_start is None
    # cooled below the recharge margin after the daily charge: plan again instead of waiting for the safety minimum
    again = plan_sww(_inp(start + timedelta(hours=2), 40, slots), state)
    assert again.next_start is not None and again.next_start > start
    # adaptief: only from 5 °C below the target, so no small top-ups
    assert plan_sww(_inp(MORNING, 44, slots), SwwState()).next_start is None
    assert plan_sww(_inp(MORNING, 43, slots), SwwState()).next_start is not None
    assert plan_sww(_inp(MORNING, 47, slots, strategy=SWW_DAILY), SwwState()).next_start is not None


def test_no_planned_start_before_the_night_prices_are_known():
    # 25/12 08:58: only today's prices were known, so it charged at 27 c instead of 22 c the next night
    cheap_morning = lambda t: 0.10 if t.astimezone(TZ).hour == 9 else 0.30  # noqa: E731
    today_only = _slots(MORNING, 16, cheap_morning)  # up to midnight; the night prices come around 13:00
    for temp in (42, 38):
        plan = plan_sww(_inp(MORNING, temp, today_only), SwwState())
        assert plan.next_start is not None and plan.next_start.astimezone(TZ).hour >= 13
        assert "voorlopig" in plan.text
    plan = plan_sww(_inp(MORNING, 38, _slots(MORNING, 4)), SwwState())  # nothing known after 13:00
    assert plan.next_start is None and plan.summary.startswith("Wacht")
    late = MORNING.replace(hour=14)  # prices late: use what is known
    assert plan_sww(_inp(late, 38, _slots(late, 10)), SwwState()).next_start is not None


def test_safety_and_cooldown():
    state = SwwState()
    plan = plan_sww(_inp(MORNING, 30, strategy=SWW_OFF), state)
    assert (plan.start_kind, plan.start_target) == (KIND_SAFETY, 48)
    state.started(KIND_SAFETY, 48, MORNING, TZ)
    assert plan_sww(_inp(MORNING + timedelta(minutes=10), 30), state).start_kind is None
    assert plan_sww(_inp(MORNING + timedelta(minutes=10), 30, charging=True), state).summary.startswith("Bezig")


def test_solar_charge_after_ten_minutes_of_surplus_once_a_day():
    noon = datetime(2026, 12, 12, 12, 0, tzinfo=TZ)
    state = SwwState(last_cycle="2026-12-13")
    assert plan_sww(_inp(noon, 50, surplus=2000), state).start_kind is None
    plan = plan_sww(_inp(noon + timedelta(minutes=10), 50, surplus=2000), state)
    assert (plan.start_kind, plan.start_target) == (KIND_SOLAR, 60)
    state.started(KIND_SOLAR, 60, noon + timedelta(minutes=10), TZ)
    assert plan_sww(_inp(noon + timedelta(hours=2), 50, surplus=2000), state).start_kind is None


def test_solar_charge_uses_the_ten_minute_average():
    # 27/12 12:50-13:00: ± 1.4 kW with short dips (clouds, meters out of step) never lasted 10 min unbroken
    noon = datetime(2026, 12, 12, 12, 50, tzinfo=TZ)
    state, plan = SwwState(last_cycle="2026-12-13"), None
    for i in range(41):  # every 15 s
        surplus = -1200 if i % 8 == 3 else 2000  # average 1.6 kW, threshold 1.5
        plan = plan_sww(_inp(noon + timedelta(seconds=15 * i), 38, surplus=surplus), state)
    assert (plan.start_kind, plan.start_target) == (KIND_SOLAR, 60)
    state = SwwState(last_cycle="2026-12-13")
    for i in range(41):
        plan = plan_sww(_inp(noon + timedelta(seconds=15 * i), 38, surplus=1600 if i % 2 else 200), state)
    assert plan.start_kind is None  # average 0.9 kW


def test_charge_meter_measures_cop_like_the_12_12_charge():
    meter = ChargeMeter()
    t = datetime(2026, 12, 12, 6, 48, tzinfo=TZ)
    assert meter.update(t, True, 34.0, 1000, 5.0) is None
    for _ in range(28):  # 28 min at ± 2,38 kW = 1,11 kWh
        t += timedelta(minutes=1)
        meter.update(t, True, None, 2380, 5.0)
    t += timedelta(minutes=1)
    assert meter.update(t, False, 47.0, 30, 5.0) is None
    assert meter.update(t + timedelta(minutes=10), False, 48.0, 30, 5.0) is None
    cop, heat, used, outdoor = meter.update(t + timedelta(minutes=31), False, 47.5, 30, 5.0)
    assert round(heat, 1) == 3.1 and round(used, 2) == 1.11 and round(cop, 1) == 2.8 and outdoor == 5.0


def test_charge_meter_ignores_short_or_implausible_charges():
    meter = ChargeMeter()
    t = MORNING
    meter.update(t, True, 25.0, 2000, 5.0)
    meter.update(t + timedelta(minutes=10), True, None, 2000, 5.0)
    meter.update(t + timedelta(minutes=11), False, 37.0, 30, 5.0)
    assert meter.update(t + timedelta(minutes=45), False, 37.0, 30, 5.0) is None  # only 11 min
