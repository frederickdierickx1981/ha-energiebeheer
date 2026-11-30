"""Select: charge mode (LM-01..05)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import EnergiebeheerConfigEntry
from .coordinator import EnergiebeheerCoordinator
from .entity import device_info
from .logic.charge import MODES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnergiebeheerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    if entry.runtime_data.amtron is not None:
        async_add_entities([ChargeModeSelect(entry.runtime_data, entry)])


class ChargeModeSelect(SelectEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "laden_modus"
    _attr_options = MODES

    def __init__(self, coordinator: EnergiebeheerCoordinator, entry: EnergiebeheerConfigEntry) -> None:
        self.coordinator = coordinator
        self.entity_id = "select.laden_modus"
        self._attr_unique_id = f"{entry.entry_id}_laden_modus"
        self._attr_device_info = device_info(entry, "amtron")
        self._attr_current_option = coordinator.settings.mode

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None and last.state in MODES:
            self._attr_current_option = last.state
        self.coordinator.settings.mode = self._attr_current_option

    async def async_select_option(self, option: str) -> None:
        self._attr_current_option = option
        self.coordinator.settings.mode = option
        self.async_write_ha_state()
        await self.coordinator.async_refresh()
