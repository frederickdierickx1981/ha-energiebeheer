"""Energiebeheer: measurements, peak, Frank prices and charger control."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import EnergiebeheerCoordinator, entry_config

PLATFORMS = [Platform.SENSOR, Platform.NUMBER, Platform.SELECT, Platform.SWITCH, Platform.TIME]

type EnergiebeheerConfigEntry = ConfigEntry[EnergiebeheerCoordinator]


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
