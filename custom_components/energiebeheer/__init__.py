"""Energiebeheer: measurements and peak tracking (phase 2, read-only)."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import EnergiebeheerCoordinator

PLATFORMS = [Platform.SENSOR, Platform.NUMBER, Platform.SWITCH]

type EnergiebeheerConfigEntry = ConfigEntry[EnergiebeheerCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: EnergiebeheerConfigEntry) -> bool:
    coordinator = EnergiebeheerCoordinator(hass, entry)
    await coordinator.async_load_state()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EnergiebeheerConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_close()
    return unloaded


async def _async_update_listener(hass: HomeAssistant, entry: EnergiebeheerConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
