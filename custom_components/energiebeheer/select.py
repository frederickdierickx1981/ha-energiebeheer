"""Selects: charge mode (5.3), charge planning (5.4), warm water (5.8) and the Niko setback (5.9)."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoredExtraData, RestoreEntity

from . import EnergiebeheerConfigEntry
from .const import NIKO_MODES, NIKO_OFF, SOURCE_VAILLANT
from .coordinator import EnergiebeheerCoordinator
from .entity import device_info
from .logic.cars import CAR_OPTIONS, DEFAULT_CAR
from .logic.charge import MODE_FAST, MODE_PLAN, MODES
from .logic.plan import PLAN_CHEAP, PLAN_MODES
from .logic.sww import SWW_ADAPTIVE, SWW_STRATEGIES


@dataclass(frozen=True, kw_only=True)
class EbSelectDescription(SelectEntityDescription):
    setting: str
    default: str
    needs_charger: bool = False
    needs_planning: bool = False
    needs_eebus: bool = False


SELECTS = (
    EbSelectDescription(
        key="laden_modus", translation_key="laden_modus", options=MODES, setting="mode", default=MODE_FAST,
        needs_charger=True,
    ),
    EbSelectDescription(
        key="laden_planning", translation_key="laden_planning", options=PLAN_MODES, setting="plan_mode",
        default=PLAN_CHEAP, needs_charger=True, needs_planning=True,
    ),
    EbSelectDescription(
        key="laad_auto", translation_key="laad_auto", options=CAR_OPTIONS, setting="car", default=DEFAULT_CAR,
        needs_charger=True,
    ),
    EbSelectDescription(
        key="niko_tariefverlaging", translation_key="niko_tariefverlaging", options=NIKO_MODES,
        setting="niko_mode", default=NIKO_OFF,
    ),
    EbSelectDescription(
        key="sww_strategie", translation_key="sww_strategie", options=SWW_STRATEGIES, setting="sww_strategy",
        default=SWW_ADAPTIVE, needs_eebus=True,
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
        if (not desc.needs_charger or coordinator.amtron is not None)
        and (not desc.needs_eebus or coordinator.eebus is not None)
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
        if description.needs_charger:
            self._attr_device_info = device_info(entry, "amtron")
        else:
            self._attr_device_info = device_info(entry, SOURCE_VAILLANT if description.needs_eebus else "main")
        self._attr_current_option = description.default

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        options = self.entity_description.options or []
        extra = await self.async_get_last_extra_data()
        last = await self.async_get_last_state()
        if extra is not None and extra.as_dict().get("option") in options:
            self._attr_current_option = extra.as_dict()["option"]
        elif last is not None and last.state in options:
            self._attr_current_option = last.state
        setattr(self.coordinator.settings, self.entity_description.setting, self._attr_current_option)
        self.coordinator.settings_listeners.append(self._sync)
        self.async_on_remove(lambda: self.coordinator.settings_listeners.remove(self._sync))
        self.coordinator.notify_settings()  # availability of dependent entities

    @property
    def available(self) -> bool:
        if self.entity_description.needs_planning:
            return self.coordinator.settings.mode == MODE_PLAN
        return True

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        """Kept separately: the state is "unavailable" while greyed out."""
        return RestoredExtraData({"option": self._attr_current_option})

    @callback
    def _sync(self) -> None:
        self._attr_current_option = getattr(self.coordinator.settings, self.entity_description.setting)
        self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        self._attr_current_option = option
        setattr(self.coordinator.settings, self.entity_description.setting, option)
        self.coordinator.notify_settings()
        await self.coordinator.async_refresh()
