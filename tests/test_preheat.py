from datetime import UTC, datetime, timedelta

from logic.preheat import SolarPreheat, preheat_target

T0 = datetime(2026, 12, 1, 11, 0, tzinfo=UTC)
M = timedelta(minutes=1)


def test_preheat_target_clamps():
    assert preheat_target(20.0, 0.5, 22.0) == 20.5
    assert preheat_target(21.8, 0.5, 22.0) == 22.0
    assert preheat_target(22.5, 0.5, 22.0) == 22.5  # never below the original


def test_starts_on_lasting_surplus_and_stops_on_import():
    p = SolarPreheat()
    assert not p.step(T0, 2000, -2000, 1500)
    assert not p.step(T0 + 9 * M, 2000, -2000, 1500)
    assert p.step(T0 + 10 * M, 2000, -2000, 1500)
    # the heat pump eats the surplus: no import, so it keeps going
    assert p.step(T0 + 20 * M, 0, 100, 1500)
    # clouds: import, but the minimum on-time holds it until 30 min after the start
    assert p.step(T0 + 21 * M, 0, 1500, 1500)
    assert p.step(T0 + 36 * M, 0, 1500, 1500)
    assert not p.step(T0 + 41 * M, 0, 1500, 1500)
    # minimum off-time before it can start again
    assert not p.step(T0 + 42 * M, 3000, -3000, 1500)
    assert not p.step(T0 + 60 * M, 3000, -3000, 1500)
    assert p.step(T0 + 71 * M, 3000, -3000, 1500)


def test_short_surplus_does_not_start():
    p = SolarPreheat()
    p.step(T0, 2000, -2000, 1500)
    p.step(T0 + 5 * M, 1000, -1000, 1500)
    assert not p.step(T0 + 11 * M, 2000, -2000, 1500)
