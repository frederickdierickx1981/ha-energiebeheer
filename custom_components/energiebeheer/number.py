"""Settings as number entities: peak, charging and planning, tariffs, the Niko setback and warm water."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.number import (
    NumberEntityDescription,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfLength,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EnergiebeheerConfigEntry
from .const import DEFAULT_PEAK_LIMIT_KW, DEFAULT_PEAK_MARGIN_PCT, SOURCE_VAILLANT
from .coordinator import EnergiebeheerCoordinator
from .entity import device_info
from .logic.prices import Tariffs

CT_KWH = "c€/kWh"
EUR_KWH = "EUR/kWh"
_T = Tariffs()


@dataclass(frozen=True, kw_only=True)
class EbNumberDescription(NumberEntityDescription):
    default: float
    setting: str  # attribute path on coordinator.settings, e.g. "tariffs.network"
    needs_charger: bool = False
    needs_eebus: bool = False
    vaillant_range: bool = False  # min/max from the Vaillant's DHW setpoint constraints


def _config(
    key: str,
    default: float,
    setting: str,
    minimum: float,
    maximum: float,
    step: float,
    unit: str | None,
    needs_charger: bool = False,
    needs_eebus: bool = False,
    vaillant_range: bool = False,
) -> EbNumberDescription:
    return EbNumberDescription(
        key=key,
        translation_key=key,
        native_min_value=minimum,
        native_max_value=maximum,
        native_step=step,
        native_unit_of_measurement=unit,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        default=default,
        setting=setting,
        needs_charger=needs_charger,
        needs_eebus=needs_eebus,
        vaillant_range=vaillant_range,
    )


def _current(key: str, default: float, setting: str) -> EbNumberDescription:
    return EbNumberDescription(
        key=key,
        translation_key=key,
        native_min_value=6,
        native_max_value=16,
        native_step=1,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        default=default,
        setting=setting,
    )


def _tariff(key: str, default: float, setting: str, maximum: float = 20.0) -> EbNumberDescription:
    return EbNumberDescription(
        key=key,
        translation_key=key,
        native_min_value=0.0,
        native_max_value=maximum,
        native_step=0.0001,
        native_unit_of_measurement=CT_KWH,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        default=default,
        setting=setting,
    )


def _sww_temp(key: str, default: float, setting: str) -> EbNumberDescription:
    return _config(
        key, default, setting, 35, 70, 1, UnitOfTemperature.CELSIUS, needs_eebus=True, vaillant_range=True
    )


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
    _current("laad_min_stroom", 6, "min_a"),
    _current("laad_max_stroom", 16, "max_a"),
    _tariff("tarief_netkost", _T.network, "tariffs.network"),
    _tariff("tarief_accijns", _T.excise, "tariffs.excise"),
    _tariff("tarief_groenestroom", _T.green_cert, "tariffs.green_cert", 5.0),
    _tariff("tarief_wkk", _T.chp_cert, "tariffs.chp_cert", 5.0),
    _tariff("tarief_injectiekost", _T.injection_cost, "tariffs.injection_cost", 10.0),
    _config("laad_net_aandeel", 0, "grid_share_pct", 0, 90, 5, PERCENTAGE, needs_charger=True),
    _config("laad_doel_km", 100, "target_km", 0, 600, 10, UnitOfLength.KILOMETERS, needs_charger=True),
    _config("laad_noodbuffer_km", 0, "buffer_km", 0, 300, 10, UnitOfLength.KILOMETERS, needs_charger=True),
    _config("niko_verlaging", 0.5, "niko_delta", 0.5, 3, 0.5, UnitOfTemperature.CELSIUS),
    _config("niko_min_temp", 18, "niko_min_temp", 10, 25, 0.5, UnitOfTemperature.CELSIUS),
    _config("niko_duur_aandeel", 25, "niko_top_pct", 5, 50, 5, PERCENTAGE),
    _config("niko_prijsdrempel", 0, "niko_threshold", 0, 1, 0.01, EUR_KWH),
    _config("niko_min_duur", 60, "niko_min_minutes", 15, 240, 15, UnitOfTime.MINUTES),
    _config("niko_max_blokken", 2, "niko_max_blocks", 1, 6, 1, None),
    # fallback 35-70 °C until the gateway sent its own limits
    _sww_temp("sww_standaard_temperatuur", 48, "sww_default_temp"),
    _sww_temp("sww_zon_temperatuur", 60, "sww_solar_temp"),
    # a trigger of our own, not a Vaillant setpoint: may go below the Vaillant's minimum setpoint
    _config("sww_minimum_temperatuur", 45, "sww_min_temp", 25, 60, 1, UnitOfTemperature.CELSIUS, needs_eebus=True),
    _config("sww_herlaadmarge", 5, "sww_recharge_margin", 2, 15, 1, UnitOfTemperature.CELSIUS, needs_eebus=True),
    _config("sww_zon_drempel", 1.5, "sww_solar_threshold_kw", 0.5, 5, 0.1, UnitOfPower.KILO_WATT, needs_eebus=True),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnergiebeheerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        EbNumber(coordinator, entry, desc)
        for desc in NUMBERS
        if (not desc.needs_charger or coordinator.amtron is not None)
        and (not desc.needs_eebus or coordinator.eebus is not None)
    )


def _device(description: EbNumberDescription) -> str:
    if description.needs_charger:
        return "amtron"
    return SOURCE_VAILLANT if description.needs_eebus else "main"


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
        self._attr_device_info = device_info(entry, _device(description))
        self._attr_native_value = description.default
        self._shown_limits: tuple[float | None, float | None] = (None, None)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_number_data()) and last.native_value is not None:
            self._attr_native_value = last.native_value
        self._apply()
        if self.entity_description.vaillant_range and self.coordinator.eebus is not None:
            self.async_on_remove(self.coordinator.eebus.add_listener(self._vaillant_changed))

    def _vaillant_limit(self, key: str) -> float | None:
        link = self.coordinator.eebus
        if not self.entity_description.vaillant_range or link is None or link.client is None:
            return None
        return (link.client.remote.dhw_setpoint() or {}).get(key)

    def _vaillant_changed(self) -> None:
        limits = (self._vaillant_limit("min"), self._vaillant_limit("max"))
        if limits != self._shown_limits:
            self._shown_limits = limits
            self.async_write_ha_state()

    @property
    def native_min_value(self) -> float:
        value = self._vaillant_limit("min")
        return value if value is not None else self.entity_description.native_min_value

    @property
    def native_max_value(self) -> float:
        value = self._vaillant_limit("max")
        return value if value is not None else self.entity_description.native_max_value

    def _apply(self) -> None:
        *path, name = self.entity_description.setting.split(".")
        target = self.coordinator.settings
        for part in path:
            target = getattr(target, part)
        setattr(target, name, self._attr_native_value)

    async def async_set_native_value(self, value: float) -> None:
        self._attr_native_value = value
        self._apply()
        self.async_write_ha_state()
        await self.coordinator.async_refresh()
