"""Energiebeheer: measurements, peak, Frank prices and charger control."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import EnergiebeheerCoordinator, entry_config
from .logic.cars import CAR_OPTIONS
from .logic.charge import MODE_PLAN, MODES
from .logic.plan import PLAN_MODES

PLATFORMS = [Platform.SENSOR, Platform.NUMBER, Platform.SELECT, Platform.SWITCH, Platform.TIME]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# service field -> Settings attribute
SIMULATE_FIELDS = {
    "laadmodus": ("mode", vol.In(MODES)),
    "laadplanning": ("plan_mode", vol.In(PLAN_MODES)),
    "auto": ("car", vol.In(CAR_OPTIONS)),
    "laaddoel_km": ("target_km", vol.All(vol.Coerce(float), vol.Range(0, 1000))),
    "verbruik": ("consumption", vol.All(vol.Coerce(float), vol.Range(5, 60))),
    "noodbuffer_km": ("buffer_km", vol.All(vol.Coerce(float), vol.Range(0, 1000))),
    "netaandeel": ("grid_share_pct", vol.All(vol.Coerce(float), vol.Range(0, 90))),
    "piekgrens": ("limit_kw", vol.All(vol.Coerce(float), vol.Range(1, 25))),
    "vertrektijd": ("departure", cv.time),
}
SIMULATE_SCHEMA = vol.Schema({vol.Optional(k): v for k, (_, v) in SIMULATE_FIELDS.items()})

type EnergiebeheerConfigEntry = ConfigEntry[EnergiebeheerCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async def simulate(call: ServiceCall) -> ServiceResponse:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries or entries[0].runtime_data.amtron is None:
            raise ServiceValidationError("Energiebeheer met laadpaal is niet geladen.")
        overrides = {SIMULATE_FIELDS[k][0]: v for k, v in call.data.items()}
        if "plan_mode" in overrides and "mode" not in overrides:
            overrides["mode"] = MODE_PLAN
        return entries[0].runtime_data.simulate(overrides)

    hass.services.async_register(
        DOMAIN, "simuleer", simulate, schema=SIMULATE_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    return True


def _signature(entry: ConfigEntry) -> dict[str, Any]:
    """Device settings only: token refreshes must not reload the entry."""
    return {k: v for k, v in entry_config(entry).items() if not k.startswith("frank_")}


async def async_setup_entry(hass: HomeAssistant, entry: EnergiebeheerConfigEntry) -> bool:
    coordinator = EnergiebeheerCoordinator(hass, entry)
    coordinator.signature = _signature(entry)
    await coordinator.async_load_state()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.controls_ready = True
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EnergiebeheerConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_close()
    return unloaded


async def _async_update_listener(hass: HomeAssistant, entry: EnergiebeheerConfigEntry) -> None:
    if _signature(entry) != entry.runtime_data.signature:
        await hass.config_entries.async_reload(entry.entry_id)
    else:
        entry.runtime_data.frank_login_changed()
