"""Peak settings: piekgrens (PB-01, PB-11) and veiligheidsmarge (PB-04)."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import (
    NumberEntityDescription,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EnergiebeheerConfigEntry
from .const import DEFAULT_PEAK_LIMIT_KW, DEFAULT_PEAK_MARGIN_PCT
from .coordinator import EnergiebeheerCoordinator
from .entity import device_info


@dataclass(frozen=True, kw_only=True)
class EbNumberDescription(NumberEntityDescription):
    default: float
    setting: str


NUMBERS = (
    EbNumberDescription(
        key="piekgrens",
        translation_key="piekgrens",
        native_min_value=1.0,
        native_max_value=25.0,
        native_step=0.1,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        default=DEFAULT_PEAK_LIMIT_KW,
        setting="limit_kw",
    ),
    EbNumberDescription(
        key="piek_marge",
        translation_key="piek_marge",
        native_min_value=0.0,
        native_max_value=20.0,
        native_step=0.5,
        native_unit_of_measurement=PERCENTAGE,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        default=DEFAULT_PEAK_MARGIN_PCT,
        setting="margin_pct",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnergiebeheerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities(EbNumber(entry.runtime_data, entry, desc) for desc in NUMBERS)


class EbNumber(RestoreNumber):
    _attr_has_entity_name = True
    entity_description: EbNumberDescription

    def __init__(
        self,
        coordinator: EnergiebeheerCoordinator,
        entry: EnergiebeheerConfigEntry,
        description: EbNumberDescription,
    ) -> None:
        self.coordinator = coordinator
        self.entity_description = description
        self.entity_id = f"number.{description.key}"
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = device_info(entry, "main")
        self._attr_native_value = description.default

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_number_data()) and last.native_value is not None:
            self._attr_native_value = last.native_value
        self._apply()

    def _apply(self) -> None:
        setattr(self.coordinator.settings, self.entity_description.setting, self._attr_native_value)

    async def async_set_native_value(self, value: float) -> None:
        self._attr_native_value = value
        self._apply()
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
