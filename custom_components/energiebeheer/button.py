"""Button: start a DHW charge now (5.8, WP-05)."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EnergiebeheerConfigEntry
from .const import SOURCE_VAILLANT
from .coordinator import EnergiebeheerCoordinator
from .entity import device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnergiebeheerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if coordinator.eebus is not None:
        async_add_entities([SwwNowButton(coordinator, entry)])


class SwwNowButton(ButtonEntity):
    """Charges the cylinder once to the default DHW temperature."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "sww_nu_laden"

    def __init__(self, coordinator: EnergiebeheerCoordinator, entry: EnergiebeheerConfigEntry) -> None:
        self.coordinator = coordinator
        self.entity_id = "button.sww_nu_laden"
        self._attr_unique_id = f"{entry.entry_id}_sww_nu_laden"
        self._attr_device_info = device_info(entry, SOURCE_VAILLANT)

    async def async_added_to_hass(self) -> None:
        assert self.coordinator.eebus is not None
        self.async_on_remove(self.coordinator.eebus.add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        link = self.coordinator.eebus
        return link is not None and link.client is not None and link.client.conn is not None

    async def async_press(self) -> None:
        assert self.coordinator.eebus is not None
        await self.coordinator.eebus.async_dhw_charge(self.coordinator.settings.sww_default_temp)
