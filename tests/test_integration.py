"""Integration tests with a real Home Assistant core (pytest-homeassistant-custom-component)."""

import asyncio
import struct
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.energiebeheer.const import (
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_NIKO_PEAK,
    CONF_SMA_HOST,
    CONF_SMA_PORT,
    CONF_SMA_UNIT,
    DOMAIN,
)

IMP = "sensor.niko_afname"
EXP = "sensor.niko_injectie"
PEAK = "sensor.niko_maandpiek"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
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


async def test_grid_only(hass: HomeAssistant) -> None:
    _grid(hass, 1500, 0)
    hass.states.async_set(PEAK, "6966", {"unit_of_measurement": "W"})
    entry = await _setup(hass)

    assert _value(hass, "sensor.net_vermogen") == 1500
    assert _value(hass, "sensor.huis_vermogen") == 1500
    assert _value(hass, "number.piekgrens") == 5.0
    assert _value(hass, "sensor.piekgrens_actief") == 5.0
    assert 0 < _value(hass, "sensor.toegelaten_laadvermogen")
    assert hass.states.get("sensor.maandpiek").attributes["niko_maandpiek_kw"] == pytest.approx(6.966)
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

    with patch("custom_components.energiebeheer.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_GRID_IMPORT: IMP, CONF_GRID_EXPORT: EXP, CONF_SMA_HOST: " 10.0.0.5 "}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SMA_HOST] == "10.0.0.5"
