from datetime import UTC, date, datetime, timedelta

import pytest

from logic.house import DEFAULT_HOUSE_W, HouseProfile
from logic.plan import (
    PLAN_CHEAP,
    PLAN_SUN,
    Quarter,
    expensive_blocks,
    plan_charge,
    setback_target,
)
from logic.solar import Calibration, PvArray, clear_sky_poa, cloud_at, forecast_quarters, sun_position

LAT, LON = 51.03, 3.81  # Destelbergen
T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
Q = timedelta(minutes=15)


def test_sun_position_noon_and_night():
    elev, az = sun_position(datetime(2026, 6, 21, 11, 45, tzinfo=UTC), LAT, LON)
    assert 60 < elev < 63  # 90 - 51 + 23.4
    assert 170 < az < 190
    elev, _ = sun_position(datetime(2026, 12, 1, 23, 0, tzinfo=UTC), LAT, LON)
    assert elev < 0


def test_clear_sky_poa_south_beats_north_in_winter():
    noon = datetime(2026, 12, 21, 11, 45, tzinfo=UTC)
    south = clear_sky_poa(noon, LAT, LON, 35, 180)
    north = clear_sky_poa(noon, LAT, LON, 35, 0)
    assert 400 < south < 1000
    assert north < south / 3
    assert clear_sky_poa(datetime(2026, 12, 21, 22, 0, tzinfo=UTC), LAT, LON, 35, 180) == 0


def test_forecast_quarters_and_clouds():
    forecast = [(T0 + timedelta(hours=h), "sunny" if h < 12 else "cloudy") for h in range(24)]
    assert cloud_at(forecast, T0 + timedelta(hours=11, minutes=30)) == 0.0
    assert cloud_at(forecast, T0 - timedelta(minutes=1)) is None
    arrays = [PvArray("sma", 4000), PvArray("apsystems", 800)]
    quarters = dict(forecast_quarters(arrays, forecast, T0, LAT, LON))
    assert len(quarters) == 96
    sunny = quarters[T0 + timedelta(hours=11, minutes=30)]
    cloudy = quarters[T0 + timedelta(hours=12)]
    assert sunny["sma"] > 1000
    assert sunny["sma"] == pytest.approx(5 * sunny["apsystems"])
    assert cloudy["sma"] < sunny["sma"] * 0.6
    assert quarters[T0]["sma"] == 0


def test_calibration():
    cal = Calibration()
    assert cal.factor(date(2026, 12, 2)) == 1.0
    cal.update(date(2026, 12, 1), 1.0, actual_w=800, forecast_w=1000)
    cal.update(date(2026, 12, 1), 1.0, actual_w=800, forecast_w=1000)
    assert cal.factor(date(2026, 12, 1)) == 1.0  # today does not count yet
    assert cal.factor(date(2026, 12, 2)) == pytest.approx(0.8)


def test_house_profile_learns_per_weekday_quarter():
    house = HouseProfile(UTC)
    assert house.expected(T0) == DEFAULT_HOUSE_W
    for s in range(0, 900, 10):
        house.update(T0 + timedelta(seconds=s), 2000)
    house.update(T0 + Q, 100)  # closes the first quarter
    assert house.expected(T0) == pytest.approx(2000)
    assert house.expected(T0 + timedelta(days=7)) == pytest.approx(2000)
    assert house.expected(T0 + timedelta(days=1)) == pytest.approx(2000)  # unknown slot: overall average
    for s in range(0, 900, 10):
        house.update(T0 + timedelta(days=7, seconds=s), 1000)
    house.update(T0 + timedelta(days=7) + Q, 100)
    assert house.expected(T0) == pytest.approx(2000 - 0.25 * 1000)


def _quarters(prices, pv=None, house=500.0):
    return [Quarter(T0 + i * Q, p, (pv or [0.0] * len(prices))[i], house) for i, p in enumerate(prices)]


def test_plan_cheapest_quarters_before_departure():
    prices = [0.30, 0.10, 0.20, 0.05, 0.40, 0.01]
    plan = plan_charge(PLAN_CHEAP, _quarters(prices), T0, T0 + 5 * Q, 4000, 5000, 1380, 11040)
    # 4.5 kW per quarter = 1125 Wh: 4 quarters needed, the last one (0.01) is after departure
    assert plan.grid == [T0, T0 + Q, T0 + 2 * Q, T0 + 3 * Q]
    assert plan.feasible
    assert plan.grid_wh == pytest.approx(4000)
    assert plan.cost_eur == pytest.approx((1125 * 0.05 + 1125 * 0.10 + 1125 * 0.20 + 625 * 0.30) / 1000)
    assert plan.in_grid_quarter(T0 + Q + timedelta(minutes=3))
    assert plan.next_grid(T0 + Q + timedelta(minutes=3)) == T0 + Q
    assert plan.next_grid(T0 + 4 * Q) is None


def test_plan_infeasible_and_negative_price():
    plan = plan_charge(PLAN_CHEAP, _quarters([0.2, 0.2]), T0, T0 + 2 * Q, 10000, 5000, 1380, 11040)
    assert not plan.feasible
    assert plan.grid_wh == pytest.approx(2 * 1125)
    plan = plan_charge(PLAN_CHEAP, _quarters([0.2, -0.01, 0.2]), T0, T0 + 3 * Q, 0, 5000, 1380, 11040)
    assert plan.grid == [T0 + Q]  # LP-04


def test_plan_sun_first():
    prices = [0.10, 0.30, 0.30, 0.30]
    pv = [0.0, 6000.0, 6000.0, 6000.0]
    sun = plan_charge(PLAN_SUN, _quarters(prices, pv), T0, T0 + 4 * Q, 3000, 5000, 1380, 11040)
    assert sun.solar_wh == pytest.approx(3000)
    assert sun.grid == []
    cheap = plan_charge(PLAN_CHEAP, _quarters(prices, pv), T0, T0 + 4 * Q, 3000, 5000, 1380, 11040)
    assert cheap.grid[0] == T0
    # peak budget minus house below the 1-phase minimum: that quarter cannot be planned
    tight = plan_charge(PLAN_CHEAP, _quarters([0.1, 0.2], house=4000), T0, T0 + 2 * Q, 1000, 5000, 1380, 11040)
    assert tight.grid == []


def _hourly(prices):
    return [(T0 + timedelta(hours=h), T0 + timedelta(hours=h + 1), p) for h, p in enumerate(prices)]


def test_expensive_blocks_f15():
    prices = [0.2] * 6 + [0.4, 0.45] + [0.2] * 9 + [0.5, 0.5, 0.48] + [0.2] * 2 + [0.41] + [0.2]
    blocks = expensive_blocks(_hourly(prices), 25, 0, timedelta(hours=1), 2)
    assert [(b.start.hour, b.end.hour) for b in blocks] == [(6, 8), (17, 20)]
    one = expensive_blocks(_hourly(prices), 25, 0, timedelta(hours=1), 1)
    assert [(b.start.hour, b.end.hour) for b in one] == [(17, 20)]
    long_only = expensive_blocks(_hourly(prices), 25, 0, timedelta(hours=3), 3)
    assert [(b.start.hour, b.end.hour) for b in long_only] == [(17, 20)]
    by_threshold = expensive_blocks(_hourly(prices), 5, 0.40, timedelta(hours=1), 5)
    assert len(by_threshold) == 3


def test_setback_target():
    assert setback_target(21, 0.5, 18) == 20.5
    assert setback_target(18.2, 0.5, 18) == 18
    assert setback_target(17, 0.5, 18) == 17  # never raised (NK-07)
