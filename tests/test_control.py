from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from logic.charge import (
    MODE_FAST,
    MODE_OFF,
    MODE_PV,
    REASON_NO_CAR,
    REASON_NO_GRID,
    REASON_PEAK,
    REASON_WAIT_SUN,
    ChargeController,
    ChargeInputs,
)
from logic.prices import (
    ADVICE_EXPENSIVE,
    ADVICE_GOOD,
    ADVICE_IDEAL,
    PriceSlot,
    Tariffs,
    advice,
    best_delay,
    cheapest_window,
    consumption_price,
    injection_price,
    night_deadline,
)

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
END = T0 + timedelta(hours=24)
NO_ADDERS = Tariffs(network=0, excise=0, green_cert=0, chp_cert=0, injection_cost=0)


def _slots(prices: list[float]) -> list[PriceSlot]:
    return [
        PriceSlot(T0 + timedelta(hours=i), T0 + timedelta(hours=i + 1), p - 0.03, p)
        for i, p in enumerate(prices)
    ]


def test_prices_tr06_tr07():
    slot = PriceSlot(T0, T0 + timedelta(hours=1), market=0.18053, market_plus=0.21365)
    t = Tariffs()
    assert consumption_price(slot, t) == pytest.approx(0.21365 + 0.115502)
    assert injection_price(slot, t) == pytest.approx(0.18053 - 0.02)


def test_cheapest_window():
    slots = _slots([0.30, 0.20, 0.10, 0.12, 0.40, 0.05])
    start, avg = cheapest_window(slots, T0, NO_ADDERS)
    assert start == T0 + timedelta(hours=2)
    assert avg == pytest.approx(0.11)
    # a window that started in the past is still offered while it runs
    start, _ = cheapest_window(slots, T0 + timedelta(hours=2, minutes=30), NO_ADDERS)
    assert start == T0 + timedelta(hours=2)


def test_dishwasher_delay():
    # expensive until 06:00, cheap 06:00-10:00, then expensive again
    slots = _slots([0.40] * 6 + [0.10] * 4 + [0.40] * 14)
    now = T0 + timedelta(minutes=20)
    d = best_delay(slots, now, NO_ADDERS, 3.5, END)
    assert d.start == T0 + timedelta(hours=6)
    assert d.start_h == 6  # rounded up: starts 06:20, done 09:50 (05:20 would be 40 min expensive)
    assert d.end_h == 9  # rounded down: starts 05:50, 10 min expensive (06:50 would be 20 min)
    assert d.avg == pytest.approx(0.10)
    assert d.avg_now == pytest.approx(0.40)
    # the ideal start stays put as time passes; only the delay counts down
    later = best_delay(slots, now + timedelta(hours=2, minutes=25), NO_ADDERS, 3.5, END)
    assert later.start == d.start
    # at 05:59 rounding down (start now, 1 min expensive) beats up (06:59, 29 min expensive)
    assert best_delay(slots, T0 + timedelta(hours=5, minutes=59), NO_ADDERS, 3.5, END).start_h == 0
    # 4 h programme, only the first 3 h priced: drying may run into expensive hours
    d = best_delay(slots, now, NO_ADDERS, 4, END, 3)
    assert d.start == T0 + timedelta(hours=6)
    assert d.end_h == 10  # starts 06:20, heating done 09:20
    assert d.avg == pytest.approx(0.10)
    # unknown prices are never planned
    assert best_delay(slots[:3], now, NO_ADDERS, 3.5, END) is None


def test_washer_ready_in():
    # 2 h programme, timer counts to the end: cheap 06:00-10:00 -> ready 08:20 when set at 00:20
    slots = _slots([0.40] * 6 + [0.10] * 4 + [0.40] * 14)
    d = best_delay(slots, T0 + timedelta(minutes=20), NO_ADDERS, 2, END)
    assert d.start == T0 + timedelta(hours=6)
    assert d.end_h == 8
    assert d.avg == pytest.approx(0.10)


def test_delay_done_by_end_of_night():
    # 19:00 Brussels: cheapest hours from 12:00 the next day, but it must be done by 07:00
    brussels = ZoneInfo("Europe/Brussels")
    now = datetime(2026, 12, 22, 19, 0, tzinfo=brussels)
    slots = [
        PriceSlot(now + timedelta(hours=i), now + timedelta(hours=i + 1), 0, p)
        for i, p in enumerate([0.40] * 6 + [0.20] * 4 + [0.30] * 7 + [0.05] * 6)
    ]
    deadline = night_deadline(now, brussels, 4)
    assert deadline == datetime(2026, 12, 23, 7, 0, tzinfo=brussels)
    d = best_delay(slots, now, NO_ADDERS, 4, deadline, 3)
    assert d.start == now + timedelta(hours=6)  # 01:00, heating in the 0.20 hours
    assert (d.start_h, d.end_h) == (6, 10)
    w = best_delay(slots, now, NO_ADDERS, 2, night_deadline(now, brussels, 2))
    assert w.start == now + timedelta(hours=6)
    assert w.end_h == 8
    # at 06:00 a 4 h programme can no longer be done by 07:00: plan up to the next night
    assert night_deadline(datetime(2026, 12, 23, 6, 0, tzinfo=brussels), brussels, 4) == datetime(
        2026, 12, 24, 7, 0, tzinfo=brussels
    )


def test_advice():
    slots = _slots([0.30, 0.20, 0.10, 0.12, 0.40, 0.05, 0.25, 0.35])
    assert advice(slots, T0 + timedelta(hours=2, minutes=5), NO_ADDERS, 0) == ADVICE_GOOD
    assert advice(slots, T0 + timedelta(hours=4, minutes=5), NO_ADDERS, 0) == ADVICE_EXPENSIVE
    assert advice(slots, T0 + timedelta(hours=4), NO_ADDERS, 2500) == ADVICE_IDEAL
    assert advice([], T0, NO_ADDERS, 0) is None


def _inp(**kw):
    # charge_w: the car takes what it is offered unless a test says otherwise
    base = dict(mode=MODE_FAST, connected=True, grid_ok=True, surplus_w=0.0, allowed_w=20000.0, charge_w=1e6)
    return ChargeInputs(**{**base, **kw})


def test_fast_full_power():
    cmd = ChargeController().step(T0, _inp())
    assert (cmd.current_a, cmd.phases) == (16, 3)


def test_off_and_no_car():
    c = ChargeController()
    assert c.step(T0, _inp(mode=MODE_OFF)).current_a == 0
    cmd = c.step(T0, _inp(connected=False))
    assert (cmd.current_a, cmd.reason) == (0, REASON_NO_CAR)


def test_peak_limits_current_and_forces_one_phase():
    c = ChargeController()
    cmd = c.step(T0, _inp(allowed_w=6000))
    assert (cmd.current_a, cmd.phases, cmd.reason) == (8, 3, REASON_PEAK)
    cmd = c.step(T0 + timedelta(seconds=10), _inp(allowed_w=3000))
    assert (cmd.current_a, cmd.phases) == (6, 3)  # holds the 3-phase minimum first
    cmd = c.step(T0 + timedelta(seconds=40), _inp(allowed_w=3000))
    assert (cmd.current_a, cmd.phases) == (13, 1)
    cmd = c.step(T0 + timedelta(seconds=50), _inp(allowed_w=1000))
    assert (cmd.current_a, cmd.reason) == (0, REASON_PEAK)


def test_one_cycle_dip_does_not_switch_phases():
    # charger power lags the grid meter during a ramp: one low reading must not drop to 1 phase
    c = ChargeController()
    c.step(T0, _inp(allowed_w=7000))
    cmd = c.step(T0 + timedelta(seconds=13), _inp(allowed_w=2900))
    assert cmd.phases == 3
    cmd = c.step(T0 + timedelta(seconds=26), _inp(allowed_w=7000))
    assert (cmd.current_a, cmd.phases) == (10, 3)
    cmd = c.step(T0 + timedelta(seconds=39), _inp(allowed_w=2900))
    assert cmd.phases == 3  # the delay restarts after the dip ended


def test_pv_start_delay_and_stop_delay():
    c = ChargeController(phases=1)
    assert c.step(T0, _inp(mode=MODE_PV, surplus_w=2000)).reason == REASON_WAIT_SUN
    cmd = c.step(T0 + timedelta(seconds=61), _inp(mode=MODE_PV, surplus_w=2000))
    assert (cmd.current_a, cmd.phases) == (8, 1)
    # a cloud: keep charging at the minimum until the stop delay passes
    cmd = c.step(T0 + timedelta(seconds=70), _inp(mode=MODE_PV, surplus_w=500))
    assert cmd.current_a == 6
    cmd = c.step(T0 + timedelta(seconds=70 + 181), _inp(mode=MODE_PV, surplus_w=500))
    assert cmd.current_a == 0


def test_phase_up_switch_waits():
    c = ChargeController()
    cmd = c.step(T0, _inp(mode=MODE_FAST, allowed_w=3000))
    assert (cmd.phases, cmd.current_a) == (1, 13)
    cmd = c.step(T0 + timedelta(seconds=1), _inp(mode=MODE_FAST))
    assert cmd.phases == 1 and cmd.current_a == 16
    cmd = c.step(T0 + timedelta(seconds=62), _inp(mode=MODE_FAST))
    assert cmd.phases == 1  # room must stay above 4.6 kW for 5 minutes
    cmd = c.step(T0 + timedelta(seconds=302), _inp(mode=MODE_FAST))
    assert (cmd.phases, cmd.current_a) == (3, 16)


def test_no_phase_toggling_around_the_3_phase_minimum():
    # 18/12 night: room around 4.1-4.6 kW made it switch 1<->3 every ~5 minutes, 58 times
    c = ChargeController()
    t = T0
    cmd = c.step(t, _inp(allowed_w=4400))
    assert cmd.phases == 1  # 4.4 kW is not enough to start on 3 phases
    for allowed in (4400, 4300, 4500, 4200, 4400) * 4:
        t += timedelta(seconds=60)
        cmd = c.step(t, _inp(allowed_w=allowed))
        assert cmd.phases == 1
    c = ChargeController()
    c.step(T0, _inp(allowed_w=5000))
    t = T0
    for allowed in (4300, 4200, 4500, 4150) * 4:
        t += timedelta(seconds=60)
        cmd = c.step(t, _inp(allowed_w=allowed))
        assert cmd.phases == 3  # between 4.14 and 4.6 kW it stays where it is


def test_pv_start_uses_one_phase_from_default():
    # default controller is on 3 phases; a small solar start must not run at the 3-phase minimum (4.1 kW)
    c = ChargeController()
    c.step(T0, _inp(mode=MODE_PV, surplus_w=700, grid_share=0.5))
    cmd = c.step(T0 + timedelta(seconds=61), _inp(mode=MODE_PV, surplus_w=700, grid_share=0.5))
    assert (cmd.current_a, cmd.phases) == (6, 1)


def test_pv_grid_share_only_tops_up_to_minimum():
    # 800 W surplus is below the 1380 W minimum; with 50 % grid share (threshold 690 W) it starts at the minimum
    c = ChargeController(phases=1)
    c.step(T0, _inp(mode=MODE_PV, surplus_w=800, grid_share=0.5))
    cmd = c.step(T0 + timedelta(seconds=61), _inp(mode=MODE_PV, surplus_w=800, grid_share=0.5))
    assert (cmd.current_a, cmd.phases) == (6, 1)
    # above the minimum it follows the surplus, no extra grid power
    cmd = c.step(T0 + timedelta(seconds=62), _inp(mode=MODE_PV, surplus_w=2300, grid_share=0.5))
    assert (cmd.current_a, cmd.phases) == (10, 1)
    c = ChargeController(phases=1)
    c.step(T0, _inp(mode=MODE_PV, surplus_w=600, grid_share=0.5))
    assert c.step(T0 + timedelta(seconds=61), _inp(mode=MODE_PV, surplus_w=600, grid_share=0.5)).current_a == 0
    c = ChargeController(phases=1)
    c.step(T0, _inp(mode=MODE_PV, surplus_w=800))
    assert c.step(T0 + timedelta(seconds=61), _inp(mode=MODE_PV, surplus_w=800)).current_a == 0


def test_no_grid_fails_safe_to_minimum():
    cmd = ChargeController().step(T0, _inp(grid_ok=False))
    assert (cmd.current_a, cmd.phases, cmd.reason) == (6, 1, REASON_NO_GRID)


def test_short_grid_gap_keeps_command():
    c = ChargeController()
    cmd = c.step(T0, _inp(allowed_w=7000))
    assert (cmd.current_a, cmd.phases) == (10, 3)
    assert c.step(T0 + timedelta(seconds=13), _inp(grid_ok=False)) == cmd
    cmd = c.step(T0 + timedelta(seconds=74), _inp(grid_ok=False))
    assert (cmd.current_a, cmd.phases, cmd.reason) == (6, 1, REASON_NO_GRID)


def test_car_dip_keeps_the_command():
    # 25/12 16:49:51: the car fell to ~1 A for 40 s; the room looked smaller and the command went 16 -> 13 -> 16 A
    c = ChargeController()
    cmd = c.step(T0, _inp(allowed_w=3700))
    assert (cmd.current_a, cmd.phases) == (16, 1)
    held = c.step(T0 + timedelta(seconds=13), _inp(allowed_w=3000, charge_w=230))
    assert held == cmd
    cmd = c.step(T0 + timedelta(seconds=26), _inp(allowed_w=3000, charge_w=230, grid_over=True))
    assert cmd.current_a == 13  # the grid is really above the limit: lower at once
