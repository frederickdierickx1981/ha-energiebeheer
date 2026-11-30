"""Time: departure time for the charge planning (LP-01)."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import EnergiebeheerConfigEntry
from .coordinator import EnergiebeheerCoordinator
from .entity import device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnergiebeheerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    if entry.runtime_data.amtron is not None:
        async_add_entities([DepartureTime(entry.runtime_data, entry)])


class DepartureTime(TimeEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "vertrektijd"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: EnergiebeheerCoordinator, entry: EnergiebeheerConfigEntry) -> None:
        self.coordinator = coordinator
        self.entity_id = "time.vertrektijd"
        self._attr_unique_id = f"{entry.entry_id}_vertrektijd"
        self._attr_device_info = device_info(entry, "amtron")
        self._attr_native_value = coordinator.settings.departure

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            try:
                self._attr_native_value = time.fromisoformat(last.state)
            except ValueError:
                pass
        self.coordinator.settings.departure = self._attr_native_value

    async def async_set_value(self, value: time) -> None:
        self._attr_native_value = value
        self.coordinator.settings.departure = value
        self.async_write_ha_state()
        await self.coordinator.async_refresh()
