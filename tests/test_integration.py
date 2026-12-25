"""Integration tests with a real Home Assistant core (pytest-homeassistant-custom-component)."""

import asyncio
from datetime import timedelta
import struct
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util

from custom_components.energiebeheer.const import (
    CONF_AMTRON_HOST,
    CONF_AMTRON_PORT,
    CONF_AMTRON_UNIT,
    CONF_APS_HOST,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_NIKO_PEAK,
    CONF_SMA_HOST,
    CONF_SMA_PORT,
    CONF_SMA_UNIT,
    DOMAIN,
)
from custom_components.energiebeheer.devices.apsystems import ApsReading
from custom_components.energiebeheer.frank import FrankTokens
from custom_components.energiebeheer.logic.plan import ChargePlan
from custom_components.energiebeheer.logic.prices import PriceSlot

IMP = "sensor.niko_afname"
EXP = "sensor.niko_injectie"
PEAK = "sensor.niko_maandpiek"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def public_prices():
    """No network in tests: one flat public price for the whole day."""

    async def fake(self, day):
        start = dt_util.start_of_local_day(day)
        return [PriceSlot(start + timedelta(hours=h), start + timedelta(hours=h + 1), 0.10, 0.12) for h in range(24)]

    with patch("custom_components.energiebeheer.frank.FrankClient.public_prices", fake):
        yield


def _grid(hass: HomeAssistant, imp: float, exp: float) -> None:
    hass.states.async_set(IMP, str(imp), {"unit_of_measurement": "W"})
    hass.states.async_set(EXP, str(exp), {"unit_of_measurement": "W"})


async def _setup(hass: HomeAssistant, **extra) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={CONF_GRID_IMPORT: IMP, CONF_GRID_EXPORT: EXP, CONF_NIKO_PEAK: PEAK, **extra},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _value(hass: HomeAssistant, entity_id: str) -> float:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return float(state.state)


async def test_grid_only(hass: HomeAssistant, hass_storage) -> None:
    _grid(hass, 1500, 0)
    hass.states.async_set(PEAK, "6966", {"unit_of_measurement": "W"})
    entry = await _setup(hass)

    assert _value(hass, "sensor.net_vermogen") == 1500
    assert _value(hass, "sensor.huis_vermogen") == 1500
    assert _value(hass, "number.piekgrens") == 5.0
    assert _value(hass, "sensor.piekgrens_actief") == 5.0
    assert 0 < _value(hass, "sensor.toegelaten_laadvermogen")
    assert hass.states.get("sensor.maandpiek").attributes["niko_maandpiek_kw"] == pytest.approx(6.966)
    assert _value(hass, "sensor.maandpiek") == pytest.approx(6.966)  # Niko's higher peak is taken over
    # Saved while running, not only at a clean stop: a power cut must not lose the monthly peak.
    await hass.async_block_till_done()
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert stored["peak"]["month_peak_kw"] == pytest.approx(6.966)
    assert hass.states.get("sensor.pv_sma_vermogen") is None  # not configured

    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.piekgrens", "value": 6.5}, blocking=True
    )
    await hass.async_block_till_done()
    assert _value(hass, "sensor.piekgrens_actief") == 6.5

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.dynamische_piek"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("switch.dynamische_piek").state == "on"

    assert _value(hass, "sensor.stroomprijs_afname") == pytest.approx(0.12 + 0.115502, abs=1e-5)
    assert _value(hass, "sensor.stroomprijs_injectie") == pytest.approx(0.10 - 0.02)
    assert hass.states.get("sensor.stroomprijs_afname").attributes["bron"] == "publiek"
    assert hass.states.get("sensor.prijsadvies").state in ("goed", "normaal", "duur")
    assert hass.states.get("select.laden_modus") is None  # no charger configured

    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.tarief_netkost", "value": 6.54}, blocking=True
    )
    await hass.async_block_till_done()
    assert _value(hass, "sensor.stroomprijs_afname") == pytest.approx(0.12 + 0.125502, abs=1e-5)

    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
@patch("custom_components.energiebeheer.coordinator.CHARGER_WARMUP", 0)
async def test_charger_control(hass: HomeAssistant) -> None:
    writes: list[tuple[int, list[int]]] = []
    registers = {122: [2], 131: [6], 1000: [16], 1002: [0xFFFF]}

    async def handle(reader, writer):
        while True:
            try:
                tid, _p, length, unit = struct.unpack(">HHHB", await reader.readexactly(7))
                pdu = await reader.readexactly(length - 1)
            except asyncio.IncompleteReadError:
                break
            func, addr, count = struct.unpack(">BHH", pdu[:5])
            if func == 0x10:
                values = list(struct.unpack(f">{count}H", pdu[6 : 6 + 2 * count]))
                writes.append((addr, values))
                reply = struct.pack(">BHH", func, addr, count)
            else:
                words = registers.get(addr, [0] * count)
                payload = b"".join(struct.pack(">H", w) for w in words)[: 2 * count].ljust(2 * count, b"\0")
                reply = bytes([func, len(payload)]) + payload
            writer.write(struct.pack(">HHHB", tid, 0, len(reply) + 1, unit) + reply)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    _grid(hass, 1000, 0)
    entry = await _setup(hass, **{CONF_AMTRON_HOST: "127.0.0.1", CONF_AMTRON_PORT: port, CONF_AMTRON_UNIT: 1})

    assert hass.states.get("switch.laadsturing_simulatie") is None
    assert hass.states.get("select.laden_modus").state == "snel"
    assert hass.states.get("sensor.laad_reden").state in ("snel", "piekgrens")
    assert writes == []  # nothing written before the entities restored their settings

    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert any(addr == 1002 and v[0] in (3725, 0xFFFF) for addr, v in writes)  # phases depend on the peak room
    assert any(addr == 1000 and 6 <= v[0] <= 16 for addr, v in writes)
    assert (131, [0]) in writes  # FS-08: stop charging when the connection is lost

    writes.clear()
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.laden_modus", "option": "uit"}, blocking=True
    )
    await hass.async_block_till_done()
    assert (1000, [0]) in writes

    # The planning type is greyed out until the charge mode is "planning".
    assert hass.states.get("select.laden_planning").state == "unavailable"
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.laden_modus", "option": "planning"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("select.laden_planning").state == "auto_tarief"
    # flat prices make the current quarter one of the cheapest
    assert hass.states.get("sensor.laad_reden").state in ("gepland", "piekgrens")
    plan = hass.states.get("sensor.laadplan")
    assert plan.state != "unavailable"
    assert plan.attributes["nodig_kwh"] == pytest.approx(21.33, abs=0.01)  # 100 km x Macan 19.2 kWh/100 km / 0.9
    assert plan.attributes["nodig_km"] == 100
    assert plan.attributes["kwartieren"]
    assert hass.states.get("time.vertrektijd").state == "07:00:00"
    uitleg = hass.states.get("sensor.laad_uitleg")
    assert uitleg.state.startswith("Gepland: 100 km")
    assert "**Doel**: 100 km" in uitleg.attributes["tekst"]

    sim = await hass.services.async_call(
        "energiebeheer",
        "simuleer",
        {"laadplanning": "auto_tarief", "laaddoel_km": 50, "netaandeel": 70},
        blocking=True,
        return_response=True,
    )
    assert sim["laadmodus"] == "planning"
    assert sim["plan"]["nodig_kwh"] == pytest.approx(10.67, abs=0.01)
    assert "Netaandeel 70 %" in sim["uitleg"]
    assert _value(hass, "number.laad_doel_km") == 100  # simulation changes nothing

    sim = await hass.services.async_call(
        "energiebeheer", "simuleer", {"auto": "mini_se", "laaddoel_km": 100}, blocking=True, return_response=True
    )
    assert sim["plan"]["nodig_kwh"] == pytest.approx(17.89, abs=0.01)  # 16.1 kWh/100 km / 0.9
    assert "Mini Cooper SE" in sim["uitleg"]

    assert hass.states.get("select.laad_auto").state == "macan"
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.laad_auto", "option": "mini_se"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.laadplan").attributes["nodig_kwh"] == pytest.approx(17.89, abs=0.01)

    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.laad_doel_km", "value": 0}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.laad_reden").state == "doel_bereikt"
    assert hass.states.get("sensor.laad_uitleg").state == "Laaddoel bereikt (0 km)."

    # Target reached: sun only, without grid top-up whatever the grid share setting.
    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.laad_net_aandeel", "value": 70}, blocking=True
    )
    coordinator = entry.runtime_data
    now = dt_util.utcnow()
    assert coordinator._charge_mode(now, True, 20.0, ChargePlan(departure=now, need_wh=0)) == (
        "zon",
        {"wacht_op_zon": "doel_bereikt"},
        0.0,
    )
    assert coordinator._charge_mode(now, True, 0.0, ChargePlan(departure=now, need_wh=1000))[2] == 0.7

    assert await hass.config_entries.async_unload(entry.entry_id)
    server.close()
    await server.wait_closed()


async def test_apsystems_panels(hass: HomeAssistant) -> None:
    async def read(self):
        return ApsReading(power_w=300, energy_kwh=5.5, panel_power_w=(180, 120), panel_energy_kwh=(3.0, 2.5))

    _grid(hass, 0, 0)
    with patch("custom_components.energiebeheer.devices.apsystems.ApsystemsEz1.read", read):
        entry = await _setup(hass, **{CONF_APS_HOST: "127.0.0.1"})

    assert _value(hass, "sensor.pv_apsystems_vermogen") == 300
    assert _value(hass, "sensor.pv_apsystems_paneel_1_vermogen") == 180
    assert _value(hass, "sensor.pv_apsystems_paneel_2_vermogen") == 120
    assert _value(hass, "sensor.pv_apsystems_energie") == 5.5
    assert _value(hass, "sensor.pv_apsystems_paneel_1_energie") == 3.0
    assert _value(hass, "sensor.pv_apsystems_paneel_2_energie") == 2.5
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_grid_unavailable(hass: HomeAssistant) -> None:
    hass.states.async_set(IMP, "unavailable")
    hass.states.async_set(EXP, "0", {"unit_of_measurement": "W"})
    entry = await _setup(hass)
    assert hass.states.get("sensor.net_vermogen").state == "unavailable"
    assert hass.states.get("sensor.toegelaten_laadvermogen").state == "unavailable"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
async def test_sma_via_fake_modbus_server(hass: HomeAssistant) -> None:
    async def handle(reader, writer):
        while True:
            try:
                tid, _p, _l, unit, func, addr, count = struct.unpack(">HHHBBHH", await reader.readexactly(12))
            except asyncio.IncompleteReadError:
                break
            if addr == 30775:
                payload = struct.pack(">i", 2500)
            elif addr == 30513:
                payload = struct.pack(">Q", 12_345_000)
            else:
                payload = bytes(2 * count)
            pdu = bytes([func, len(payload)]) + payload
            writer.write(struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    _grid(hass, 0, 1000)
    entry = await _setup(hass, **{CONF_SMA_HOST: "127.0.0.1", CONF_SMA_PORT: port, CONF_SMA_UNIT: 3})

    assert _value(hass, "sensor.pv_sma_vermogen") == 2500
    assert _value(hass, "sensor.pv_totaal_vermogen") == 2500
    assert _value(hass, "sensor.net_vermogen") == -1000
    assert _value(hass, "sensor.huis_vermogen") == 1500  # F3: -1000 + 2500 - 0
    assert _value(hass, "sensor.zonneoverschot") == 1000  # F4
    assert _value(hass, "sensor.pv_sma_energie") == pytest.approx(12345.0)

    assert await hass.config_entries.async_unload(entry.entry_id)
    server.close()
    await server.wait_closed()


async def test_config_flow(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GRID_IMPORT: IMP, CONF_GRID_EXPORT: EXP, CONF_SMA_HOST: "http://x/"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_SMA_HOST: "invalid_host"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GRID_IMPORT: IMP, CONF_GRID_EXPORT: EXP, CONF_SMA_HOST: " 10.0.0.5 "}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "frank"

    with patch("custom_components.energiebeheer.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SMA_HOST] == "10.0.0.5"
    assert "frank_auth_token" not in result["data"]


async def test_frank_login_keeps_no_password(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_GRID_IMPORT: IMP, CONF_GRID_EXPORT: EXP}
    )
    with (
        patch(
            "custom_components.energiebeheer.config_flow.FrankClient.login",
            return_value=FrankTokens("auth", "refresh"),
        ),
        patch(
            "custom_components.energiebeheer.config_flow.FrankClient.site_reference",
            return_value="site-1",
        ),
        patch("custom_components.energiebeheer.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"frank_email": "a@b.be", "frank_password": "secret"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["frank_auth_token"] == "auth"
    assert result["data"]["frank_site"] == "site-1"
    assert "secret" not in str(result["data"])


async def test_niko_setback_and_restore(hass: HomeAssistant) -> None:
    """Flat prices: the whole day is one expensive block, so Auto lowers right away."""
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant_custom_component.common import async_mock_service

    registry = er.async_get(hass)
    for uid, object_id in (("t1", "keuken"), ("t2", "badkamer"), ("t3", "berging")):
        registry.async_get_or_create("climate", "nhc2", uid, suggested_object_id=object_id)
    calls = async_mock_service(hass, "climate", "set_temperature")
    hass.states.async_set("climate.keuken", "off", {"preset_mode": "comfort", "temperature": 21})
    hass.states.async_set("climate.badkamer", "off", {"preset_mode": "comfort", "temperature": 23})
    hass.states.async_set("climate.berging", "off", {"preset_mode": "eco", "temperature": 16})
    _grid(hass, 500, 0)
    entry = await _setup(hass, niko_exclude=["climate.badkamer"])
    assert hass.states.get("sensor.niko_verlaging_status").state == "uit"
    assert calls == []

    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.niko_tariefverlaging", "option": "auto"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.niko_verlaging_status").state == "actief"
    assert [(c.data["entity_id"], c.data["temperature"]) for c in calls] == [("climate.keuken", 20.5)]

    hass.states.async_set("climate.keuken", "off", {"preset_mode": "comfort", "temperature": 20.5})
    calls.clear()
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.niko_tariefverlaging", "option": "off"}, blocking=True
    )
    await hass.async_block_till_done()
    assert [(c.data["entity_id"], c.data["temperature"]) for c in calls] == [("climate.keuken", 21.0)]
    assert hass.states.get("sensor.niko_verlaging_status").attributes["verlaagd"] == {}

    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("socket_enabled")
async def test_no_charger_commands_right_after_start(hass: HomeAssistant) -> None:
    # 25/12 06:45:53: the first cycle after a restart computed 3.6 kW instead of 6 kW and switched to 1 phase
    writes: list[int] = []

    async def handle(reader, writer):
        while True:
            try:
                tid, _p, length, unit = struct.unpack(">HHHB", await reader.readexactly(7))
                pdu = await reader.readexactly(length - 1)
            except asyncio.IncompleteReadError:
                break
            func, addr, count = struct.unpack(">BHH", pdu[:5])
            if func == 0x10:
                writes.append(addr)
                reply = struct.pack(">BHH", func, addr, count)
            else:
                reply = bytes([func, 2 * count]) + b"\0" * (2 * count)
            writer.write(struct.pack(">HHHB", tid, 0, len(reply) + 1, unit) + reply)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    _grid(hass, 1000, 0)
    entry = await _setup(hass, **{CONF_AMTRON_HOST: "127.0.0.1", CONF_AMTRON_PORT: port, CONF_AMTRON_UNIT: 1})
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert writes == []
    server.close()
