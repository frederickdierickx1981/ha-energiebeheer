from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from logic.energy import RiemannCounter
from logic.peak import (
    PeakTracker,
    allowed_charge_power_w,
    budget_wh,
    charge_power_cap_w,
    confirmed_room_w,
    effective_limit_kw,
    fuse_charge_current_a,
    quarter_start,
)

BRUSSELS = ZoneInfo("Europe/Brussels")
T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def feed(tracker: PeakTracker, start: datetime, seconds: int, power: float, step: int = 10):
    results = []
    for s in range(0, seconds + 1, step):
        results += tracker.update(start + timedelta(seconds=s), power)
    return results


def test_quarter_start_alignment():
    assert quarter_start(datetime(2026, 11, 30, 12, 14, 59, tzinfo=UTC)) == T0
    assert quarter_start(datetime(2026, 11, 30, 12, 15, tzinfo=UTC)) == T0 + timedelta(minutes=15)


def test_constant_power_gives_quarter_average():
    tracker = PeakTracker(BRUSSELS)
    results = feed(tracker, T0, 15 * 60, 4000)
    assert len(results) == 1
    assert results[0].avg_kw == pytest.approx(4.0)
    assert results[0].coverage == pytest.approx(1.0)
    assert tracker.month_peak_kw == pytest.approx(4.0)


def test_export_does_not_reduce_offtake():
    tracker = PeakTracker(BRUSSELS)
    feed(tracker, T0, 450, 6000)
    results = feed(tracker, T0 + timedelta(seconds=450), 450, -6000)
    # Half a quarter at 6 kW offtake, half exporting: offtake register counts only the first half.
    assert results[0].avg_kw == pytest.approx(3.0, abs=0.07)


def test_interval_split_at_boundary():
    tracker = PeakTracker(BRUSSELS)
    tracker.update(T0 + timedelta(minutes=14), 2000)
    results = tracker.update(T0 + timedelta(minutes=16), 2000)
    assert len(results) == 1
    # Only 1 minute of the first quarter was observed.
    assert results[0].avg_kw == pytest.approx(2.0 / 15)
    assert tracker.energy_wh == pytest.approx(2000 / 60)


def test_gap_is_not_integrated():
    tracker = PeakTracker(BRUSSELS, max_gap_s=300)
    tracker.update(T0, 5000)
    tracker.update(T0 + timedelta(minutes=10), 5000)
    assert tracker.energy_wh == 0.0


def test_unknown_power_is_not_integrated():
    tracker = PeakTracker(BRUSSELS)
    tracker.update(T0, None)
    tracker.update(T0 + timedelta(seconds=60), 3000)
    assert tracker.energy_wh == 0.0


def test_month_reset_and_history():
    tracker = PeakTracker(BRUSSELS)
    start = datetime(2026, 11, 30, 22, 45, tzinfo=UTC)  # 23:45 local, last quarter of November
    feed(tracker, start, 15 * 60, 7000)
    assert tracker.month == "2026-12"
    assert tracker.month_peak_kw == 0.0
    assert tracker.history["2026-11"] == pytest.approx(7.0)


def test_restore_does_not_integrate_downtime():
    tracker = PeakTracker(BRUSSELS)
    feed(tracker, T0, 300, 4000)
    energy = tracker.energy_wh
    restored = PeakTracker(BRUSSELS)
    restored.restore(tracker.to_dict())
    restored.update(T0 + timedelta(seconds=600), 4000)
    assert restored.energy_wh == pytest.approx(energy)
    assert restored.quarter_start == tracker.quarter_start


def test_restore_after_long_downtime_closes_quarters():
    tracker = PeakTracker(BRUSSELS)
    feed(tracker, T0, 300, 4000)
    restored = PeakTracker(BRUSSELS)
    restored.restore(tracker.to_dict())
    results = restored.update(T0 + timedelta(hours=1, minutes=1), 1000)
    assert len(results) == 4
    assert restored.quarter_start == T0 + timedelta(hours=1)


def test_raise_to_takes_only_a_higher_peak():
    tracker = PeakTracker(BRUSSELS)
    feed(tracker, T0, 15 * 60, 4000)
    assert not tracker.raise_to(3.5)
    assert tracker.month_peak_at == T0
    assert tracker.raise_to(5.594)
    assert tracker.month_peak_kw == 5.594
    assert tracker.month_peak_at is None


def test_projected_and_average():
    tracker = PeakTracker(BRUSSELS)
    now = T0 + timedelta(minutes=5)
    feed(tracker, T0, 300, 3000)
    assert tracker.average_kw(now) == pytest.approx(3.0)
    assert tracker.projected_kw(now, 6000) == pytest.approx((250 + 1000) * 4 / 1000)


def test_effective_limit():
    assert effective_limit_kw(5.0, 6.97, dynamic=False) == 5.0
    assert effective_limit_kw(5.0, 6.97, dynamic=True) == 6.97
    assert effective_limit_kw(5.0, 3.0, dynamic=True) == 5.0


def test_budget():
    assert budget_wh(5.0, 5.0) == pytest.approx(1187.5)


def test_f5_start_of_quarter():
    # 5 kW, 5 % margin, nothing used yet, 15 min left, house 1 kW, no PV, not charging.
    allowed = allowed_charge_power_w(5.0, 5.0, 0.0, 900, p_net_w=1000, p_charge_w=0)
    assert allowed == pytest.approx(4750 - 1000)


def test_f5_pv_adds_room():
    # Exporting 2 kW while charging 0: house - pv = -2 kW, so 2 kW extra room.
    allowed = allowed_charge_power_w(5.0, 0.0, 0.0, 900, p_net_w=-2000, p_charge_w=0, p_pv_w=2500)
    assert allowed == pytest.approx(7000)


def test_f5_charger_power_is_not_double_counted():
    # Net 5 kW of which 4 kW is the charger: other load 1 kW.
    allowed = allowed_charge_power_w(5.0, 0.0, 0.0, 900, p_net_w=5000, p_charge_w=4000)
    assert allowed == pytest.approx(4000)


def test_f5_budget_exhausted_is_zero():
    allowed = allowed_charge_power_w(5.0, 5.0, 1300, 300, p_net_w=1000, p_charge_w=0)
    assert allowed == 0.0


def test_f5_minimum_rest_time():
    near_end = allowed_charge_power_w(5.0, 0.0, 1200, 5, p_net_w=0, p_charge_w=0)
    assert near_end == pytest.approx(50 / (60 / 3600))


def test_f5_unused_quarter_never_lifts_power_above_limit():
    # 25/12 06:12: 425 Wh used, 126 s left, so the quarter alone would allow 38 kW
    allowed = allowed_charge_power_w(7.216, 1.0, 425, 126, p_net_w=500, p_charge_w=0)
    assert allowed == pytest.approx(7216 * 0.99 - 500)


def test_charge_power_cap():
    assert charge_power_cap_w(29000, 32) == pytest.approx(3 * 230 * 16)
    assert charge_power_cap_w(29000, 10) == pytest.approx(3 * 230 * 10)
    assert charge_power_cap_w(3000, 32) == pytest.approx(3000)


def test_f6_fuse():
    assert fuse_charge_current_a(2300, 0, 32) == pytest.approx(22.0)
    assert fuse_charge_current_a(-3000, 0, 32) == pytest.approx(32.0)
    assert fuse_charge_current_a(10000, 9000, 32) == pytest.approx(32 - 1000 / 230)


def test_riemann_counter():
    counter = RiemannCounter()
    counter.update(T0, 3600)
    counter.update(T0 + timedelta(seconds=60), 0)
    assert counter.total_kwh == pytest.approx(0.06)
    counter.update(T0 + timedelta(minutes=30), 1000)  # gap after a value of 0: nothing added
    assert counter.total_kwh == pytest.approx(0.06)


def test_riemann_restore_skips_downtime():
    counter = RiemannCounter()
    counter.restore(12.5)
    counter.update(T0, 5000)
    counter.update(T0 + timedelta(seconds=36), 5000)
    assert counter.total_kwh == pytest.approx(12.55)


def test_f5_meters_out_of_step_give_no_phantom_room():
    # 25/12 06:41:34: charger already at 4.75 kW, grid meter still at 1.3 kW, no sun
    allowed = allowed_charge_power_w(7.216, 1.0, 0.0, 900, p_net_w=1322, p_charge_w=4750)
    assert allowed == pytest.approx(7216 * 0.99)


def test_room_change_needs_two_readings():
    assert confirmed_room_w(3600, 6000, 6000, False) == 6000  # one low reading (25/12 07:00:28)
    assert confirmed_room_w(6000, 3600, 6000, False) == 6000  # and it is gone again
    assert confirmed_room_w(10500, 6000, 6000, False) == 6000  # one phantom high reading (06:41:34)
    assert confirmed_room_w(4000, 4000, 6000, False) == 4000  # a real drop, seen twice
    assert confirmed_room_w(7000, 7000, 6000, False) == 7000  # a real rise, seen twice
    assert confirmed_room_w(3000, 6000, 6000, True) == 3000  # grid above the limit: at once
