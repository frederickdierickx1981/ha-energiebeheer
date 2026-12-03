from datetime import UTC, datetime, timedelta

from logic.explain import ExplainInput, charge_power, explain
from logic.plan import PLAN_CHEAP, Quarter, plan_charge

NOW = datetime(2026, 12, 1, 13, 25, tzinfo=UTC)
DEPARTURE = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
KWH_PER_KM = 0.2 / 0.9


def _quarters() -> list[Quarter]:
    """Expensive afternoon, cheap 01:00-04:00 UTC."""
    out = []
    t = datetime(2026, 12, 1, 13, 15, tzinfo=UTC)
    while t < DEPARTURE:
        out.append(Quarter(t, 0.30 if 1 <= t.hour < 4 else 0.40, 0.0, 400.0))
        t += timedelta(minutes=15)
    return out


def _input(**kw) -> ExplainInput:
    base = dict(
        now=NOW, tz=UTC, mode="planning", plan_mode=PLAN_CHEAP, connected=True, session_kwh=0.0,
        target_km=50, kwh_per_km=KWH_PER_KM, buffer_km=0, grid_share_pct=0, limit_kw=5.0, margin_pct=5.0,
        min_a=6, max_a=16, month_peak_kw=2.17, price_now=0.383, plan=None, house_w=lambda t: 400.0,
    )
    base.update(kw)
    return ExplainInput(**base)


def test_charge_power_matches_controller():
    assert charge_power(4350, 6, 16) == (4140, 3, 6)
    assert charge_power(3900, 6, 16) == (3680, 1, 16)
    assert charge_power(1000, 6, 16) == (0.0, 0, 0)


def test_explain_plan():
    plan = plan_charge(PLAN_CHEAP, _quarters(), NOW, DEPARTURE, 50 * KWH_PER_KM * 1000, 4750, 1380, 11040)
    e = explain(_input(plan=plan, grid_share_pct=70))
    assert e.summary.startswith("Gepland: 50 km (11,1 kWh) om 01:00–")
    text = e.text
    assert "**Nu**: wacht tot 01:00" in text
    assert "c/kWh. Nu laden kost 38,3 c/kWh." in text
    assert "3 fasen × 6 A" in text
    assert "stijgt van 2,17 naar ongeveer 4,5 kW" in text
    assert "Netaandeel 70 %" in text


def test_explain_not_connected_and_target_reached():
    plan = plan_charge(PLAN_CHEAP, _quarters(), NOW, DEPARTURE, 0, 4750, 1380, 11040)
    e = explain(_input(plan=plan, target_km=0))
    assert e.summary == "Laaddoel bereikt (0 km)."
    assert "enkel nog met zonne-overschot (zonder netaanvulling)" in e.text
    e = explain(_input(mode="snel", connected=False))
    assert e.summary.startswith("Geen auto aangesloten. Bij aansluiten: snel")


def test_explain_sun_grid_share():
    e = explain(_input(mode="zon", grid_share_pct=70, reason="wacht_op_zon"))
    assert "vanaf ongeveer 414 W" in e.text
    assert "tussen 414 en 1380 W overschot" in e.text
    assert "hoogstens 966 W" in e.text
    assert e.lines[0] == "**Nu**: wacht op zonne-overschot."
