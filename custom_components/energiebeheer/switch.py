"""Switch: dynamische piek (PB-05)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON, EntityCategory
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
    async_add_entities([DynamicPeakSwitch(entry.runtime_data, entry)])


class DynamicPeakSwitch(SwitchEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "dynamische_piek"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: EnergiebeheerCoordinator, entry: EnergiebeheerConfigEntry) -> None:
        self.coordinator = coordinator
        self.entity_id = "switch.dynamische_piek"
        self._attr_unique_id = f"{entry.entry_id}_dynamische_piek"
        self._attr_device_info = device_info(entry, "main")
        self._attr_is_on = False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self._attr_is_on = last.state == STATE_ON
        self.coordinator.settings.dynamic = bool(self._attr_is_on)

    async def _set(self, on: bool) -> None:
        self._attr_is_on = on
        self.coordinator.settings.dynamic = on
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
