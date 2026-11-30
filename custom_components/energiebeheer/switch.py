"""Switches: dynamische piek (PB-05) and charger simulation / dry-run (NF-05, FS-05)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import EnergiebeheerConfigEntry
from .coordinator import EnergiebeheerCoordinator
from .entity import device_info


@dataclass(frozen=True, kw_only=True)
class EbSwitchDescription(SwitchEntityDescription):
    setting: str
    default: bool
    needs_charger: bool = False


SWITCHES = (
    EbSwitchDescription(
        key="dynamische_piek",
        translation_key="dynamische_piek",
        entity_category=EntityCategory.CONFIG,
        setting="dynamic",
        default=False,
    ),
    EbSwitchDescription(
        key="laadsturing_simulatie",
        translation_key="laadsturing_simulatie",
        entity_category=EntityCategory.CONFIG,
        setting="dry_run",
        default=True,
        needs_charger=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnergiebeheerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        EbSwitch(coordinator, entry, desc)
        for desc in SWITCHES
        if not desc.needs_charger or coordinator.amtron is not None
    )


class EbSwitch(SwitchEntity, RestoreEntity):
    _attr_has_entity_name = True
    entity_description: EbSwitchDescription

    def __init__(
        self,
        coordinator: EnergiebeheerCoordinator,
        entry: EnergiebeheerConfigEntry,
        description: EbSwitchDescription,
    ) -> None:
        self.coordinator = coordinator
        self.entity_description = description
        self.entity_id = f"switch.{description.key}"
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = device_info(entry, "amtron" if description.needs_charger else "main")
        self._attr_is_on = description.default

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self._attr_is_on = last.state == STATE_ON
        setattr(self.coordinator.settings, self.entity_description.setting, bool(self._attr_is_on))

    async def _set(self, on: bool) -> None:
        self._attr_is_on = on
        setattr(self.coordinator.settings, self.entity_description.setting, on)
        self.async_write_ha_state()
        await self.coordinator.async_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
