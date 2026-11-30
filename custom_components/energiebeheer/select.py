"""Selects: charge mode (5.3), charge planning (5.4) and the Niko setback (5.9)."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import EnergiebeheerConfigEntry
from .const import NIKO_MODES, NIKO_OFF
from .coordinator import EnergiebeheerCoordinator
from .entity import device_info
from .logic.charge import MODE_FAST, MODES
from .logic.plan import PLAN_MODES, PLAN_OFF


@dataclass(frozen=True, kw_only=True)
class EbSelectDescription(SelectEntityDescription):
    setting: str
    default: str
    needs_charger: bool = False


SELECTS = (
    EbSelectDescription(
        key="laden_modus", translation_key="laden_modus", options=MODES, setting="mode", default=MODE_FAST,
        needs_charger=True,
    ),
    EbSelectDescription(
        key="laden_planning", translation_key="laden_planning", options=PLAN_MODES, setting="plan_mode",
        default=PLAN_OFF, needs_charger=True,
    ),
    EbSelectDescription(
        key="niko_tariefverlaging", translation_key="niko_tariefverlaging", options=NIKO_MODES,
        setting="niko_mode", default=NIKO_OFF,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnergiebeheerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        EbSelect(coordinator, entry, desc)
        for desc in SELECTS
        if not desc.needs_charger or coordinator.amtron is not None
    )


class EbSelect(SelectEntity, RestoreEntity):
    _attr_has_entity_name = True
    entity_description: EbSelectDescription

    def __init__(
        self,
        coordinator: EnergiebeheerCoordinator,
        entry: EnergiebeheerConfigEntry,
        description: EbSelectDescription,
    ) -> None:
        self.coordinator = coordinator
        self.entity_description = description
        self.entity_id = f"select.{description.key}"
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = device_info(entry, "amtron" if description.needs_charger else "main")
        self._attr_current_option = description.default

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in (self.entity_description.options or []):
            self._attr_current_option = last.state
        setattr(self.coordinator.settings, self.entity_description.setting, self._attr_current_option)
        self.coordinator.plan_mode_listeners.append(self._sync)
        self.async_on_remove(lambda: self.coordinator.plan_mode_listeners.remove(self._sync))

    @callback
    def _sync(self) -> None:
        """The coordinator may switch "eenmalig" back to off after the session."""
        value = getattr(self.coordinator.settings, self.entity_description.setting)
        if value != self._attr_current_option:
            self._attr_current_option = value
            self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        self._attr_current_option = option
        setattr(self.coordinator.settings, self.entity_description.setting, option)
        self.async_write_ha_state()
        await self.coordinator.async_refresh()
