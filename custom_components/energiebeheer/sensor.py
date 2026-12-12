"""Sensors: measurements (5.1), peak (5.2) and energy counters (MT-06)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import EnergiebeheerConfigEntry
from .const import DISHWASHER_HOURS, NIKO_STATES, SOURCE_AMTRON, SOURCE_APS, SOURCE_SMA, SOURCE_VAILLANT, WASHER_HOURS
from .coordinator import EnergiebeheerCoordinator, EnergyData
from .devices.amtron import STATES as AMTRON_STATES
from .eebus.ship import STATES as EEBUS_STATES
from .eebus.spine import RemoteState
from .eebus_link import EebusLink
from .entity import device_info
from .logic.charge import REASONS
from .logic.prices import ADVICES

EUR_KWH = "EUR/kWh"


def _plan_attrs(d: EnergyData) -> dict[str, Any]:
    p = d.plan
    if p is None:
        return {"planning": d.plan_mode}
    return {
        "planning": d.plan_mode,
        "vertrek": p.departure.isoformat(),
        "nodig_kwh": round(p.need_wh / 1000, 2),
        "nodig_km": round(p.need_wh / 1000 / d.kwh_per_km),
        "zon_kwh": round(p.solar_wh / 1000, 2),
        "net_kwh": round(p.grid_wh / 1000, 2),
        "verwachte_kost_eur": round(p.cost_eur, 2),
        "haalbaar": p.feasible,
        "kwartieren": [q.isoformat() for q in p.grid],
    }


@dataclass(frozen=True, kw_only=True)
class EbSensorDescription(SensorEntityDescription):
    value_fn: Callable[[EnergyData], StateType]
    available_fn: Callable[[EnergyData], bool] = lambda d: True
    attrs_fn: Callable[[EnergyData], dict[str, Any]] | None = None
    device: str = "main"
    source: str | None = None


def _sww_attrs(d: EnergyData) -> dict[str, Any]:
    p = d.sww
    if p is None:
        return {}

    def run(r: Any) -> dict[str, Any] | None:
        if r is None:
            return None
        return {
            "start": r.start.isoformat(),
            "kost_ct_per_kwh_warmte": round(r.cost * 100, 2),
            "prijs_ct_per_kwh": round(r.price * 100, 2),
            "cop": round(r.cop, 2),
            "buiten": r.outdoor,
            "zon": r.solar,
        }

    return {
        "samenvatting": p.summary,
        "tekst": p.text,
        "doel": p.next_target,
        "gekozen": run(p.chosen),
        "beste_nacht": run(p.best_night),
        "beste_dag": run(p.best_day),
        "cop_nu": round(p.cop_now, 2) if p.cop_now is not None else None,
    }


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _power(key: str, value_fn, available_fn=lambda d: True, device="main", source=None, **kw):
    return EbSensorDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=value_fn,
        available_fn=available_fn,
        device=device,
        source=source,
        **kw,
    )


def _kw(key: str, value_fn, **kw):
    return EbSensorDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=value_fn,
        **kw,
    )


def _energy(key: str, value_fn, available_fn=lambda d: True, device="main", source=None):
    return EbSensorDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=value_fn,
        available_fn=available_fn,
        device=device,
        source=source,
    )


def _price(key: str, value_fn, **kw):
    return EbSensorDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement=EUR_KWH,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        value_fn=value_fn,
        **kw,
    )


SENSORS: tuple[EbSensorDescription, ...] = (
    _power("net_vermogen", lambda d: d.p_net, lambda d: d.p_net is not None),
    _power(
        "pv_sma_vermogen",
        lambda d: d.sma.power_w if d.sma else None,
        lambda d: d.sma is not None,
        device=SOURCE_SMA,
        source=SOURCE_SMA,
    ),
    _power(
        "pv_apsystems_vermogen",
        lambda d: d.aps.power_w if d.aps else None,
        lambda d: d.aps is not None,
        device=SOURCE_APS,
        source=SOURCE_APS,
    ),
    *(
        _power(
            f"pv_apsystems_paneel_{i}_vermogen",
            lambda d, i=i: d.aps.panel_power_w[i - 1] if d.aps else None,
            lambda d: d.aps is not None,
            device=SOURCE_APS,
            source=SOURCE_APS,
        )
        for i in (1, 2)
    ),
    _power("pv_totaal_vermogen", lambda d: d.p_pv, lambda d: d.p_pv is not None),
    _power(
        "laadpaal_vermogen",
        lambda d: d.amtron.power_w if d.amtron else None,
        lambda d: d.amtron is not None,
        device=SOURCE_AMTRON,
        source=SOURCE_AMTRON,
    ),
    _power("huis_vermogen", lambda d: d.p_house, lambda d: d.p_house is not None),
    _power("zonneoverschot", lambda d: d.p_surplus, lambda d: d.p_surplus is not None),
    _power(
        "toegelaten_laadvermogen",
        lambda d: d.allowed_charge_w,
        lambda d: d.allowed_charge_w is not None,
        attrs_fn=lambda d: {
            "piekruimte_w": round(d.peak_room_w) if d.peak_room_w is not None else None
        },
    ),
    _kw(
        "kwartier_gemiddelde",
        lambda d: d.quarter_avg_kw,
        attrs_fn=lambda d: {
            "kwartier_start": _iso(d.quarter_start),
            "energie_wh": round(d.quarter_energy_wh, 1),
            "resterend_s": round(d.quarter_rest_s),
        },
    ),
    _kw("kwartier_prognose", lambda d: d.quarter_projected_kw),
    _kw(
        "vorig_kwartier",
        lambda d: d.last_quarter_kw,
        attrs_fn=lambda d: {"kwartier_start": _iso(d.last_quarter_start)},
    ),
    _kw(
        "maandpiek",
        lambda d: d.month_peak_kw,
        attrs_fn=lambda d: {
            "tijdstip": _iso(d.month_peak_at),
            "niko_maandpiek_kw": d.niko_month_peak_kw,
            "verschil_met_niko_kw": (
                round(d.month_peak_kw - d.niko_month_peak_kw, 3)
                if d.niko_month_peak_kw is not None
                else None
            ),
            "historiek": d.peak_history,
        },
    ),
    _kw("piekgrens_actief", lambda d: d.peak_limit_kw),
    EbSensorDescription(
        key="piek_budget_rest",
        translation_key="piek_budget_rest",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d.budget_rest_wh,
    ),
    EbSensorDescription(
        key="zekering_laadstroom",
        translation_key="zekering_laadstroom",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda d: d.fuse_current_a,
        available_fn=lambda d: d.fuse_current_a is not None,
    ),
    EbSensorDescription(
        key="laadpaal_status",
        translation_key="laadpaal_status",
        device_class=SensorDeviceClass.ENUM,
        options=AMTRON_STATES,
        value_fn=lambda d: d.amtron.state if d.amtron else None,
        available_fn=lambda d: d.amtron is not None,
        attrs_fn=lambda d: (
            {
                "stroom_l1": d.amtron.currents_a[0],
                "stroom_l2": d.amtron.currents_a[1],
                "stroom_l3": d.amtron.currents_a[2],
                "actieve_fasen": d.amtron.active_phases,
                "fasen_instelling": d.amtron.phases_setting,
                "stroomlimiet_a": d.amtron.current_limit_a,
            }
            if d.amtron
            else {}
        ),
        device=SOURCE_AMTRON,
        source=SOURCE_AMTRON,
    ),
    _energy("net_afname_energie", lambda d: d.import_kwh),
    _energy("net_injectie_energie", lambda d: d.export_kwh),
    _energy(
        "pv_sma_energie",
        lambda d: d.device_energy_kwh.get(SOURCE_SMA),
        lambda d: SOURCE_SMA in d.device_energy_kwh,
        device=SOURCE_SMA,
        source=SOURCE_SMA,
    ),
    _energy(
        "pv_apsystems_energie",
        lambda d: d.device_energy_kwh.get(SOURCE_APS),
        lambda d: SOURCE_APS in d.device_energy_kwh,
        device=SOURCE_APS,
        source=SOURCE_APS,
    ),
    *(
        _energy(
            f"pv_apsystems_paneel_{i}_energie",
            lambda d, i=i: d.device_energy_kwh.get(f"{SOURCE_APS}_{i}"),
            lambda d, i=i: f"{SOURCE_APS}_{i}" in d.device_energy_kwh,
            device=SOURCE_APS,
            source=SOURCE_APS,
        )
        for i in (1, 2)
    ),
    _energy(
        "laadpaal_energie",
        lambda d: d.device_energy_kwh.get(SOURCE_AMTRON),
        lambda d: SOURCE_AMTRON in d.device_energy_kwh,
        device=SOURCE_AMTRON,
        source=SOURCE_AMTRON,
    ),
    _price(
        "stroomprijs_afname",
        lambda d: d.price_now,
        available_fn=lambda d: d.price_now is not None,
        attrs_fn=lambda d: {"bron": d.price_source, "prijzen": d.prices},
    ),
    _price(
        "stroomprijs_injectie",
        lambda d: d.injection_now,
        available_fn=lambda d: d.injection_now is not None,
    ),
    EbSensorDescription(
        key="goedkoopste_2u_start",
        translation_key="goedkoopste_2u_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.cheapest_start,
        available_fn=lambda d: d.cheapest_start is not None,
    ),
    _price(
        "goedkoopste_2u_prijs",
        lambda d: d.cheapest_avg,
        available_fn=lambda d: d.cheapest_avg is not None,
    ),
    EbSensorDescription(
        key="vaatwas_uitstel",
        translation_key="vaatwas_uitstel",
        native_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda d: d.dishwasher.start_h if d.dishwasher else None,
        available_fn=lambda d: d.dishwasher is not None,
        attrs_fn=lambda d: (
            {
                "klaar_over_u": d.dishwasher.end_h,
                "start": d.dishwasher.start.isoformat(),
                "programmaduur_u": DISHWASHER_HOURS,
                "gemiddelde_prijs": round(d.dishwasher.avg, 5),
                "prijs_nu_starten": round(d.dishwasher.avg_now, 5) if d.dishwasher.avg_now is not None else None,
            }
            if d.dishwasher
            else {}
        ),
    ),
    EbSensorDescription(
        key="was_klaar_over",
        translation_key="was_klaar_over",
        native_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda d: d.washer.end_h if d.washer else None,
        available_fn=lambda d: d.washer is not None,
        attrs_fn=lambda d: (
            {
                "start": d.washer.start.isoformat(),
                "programmaduur_u": WASHER_HOURS,
                "gemiddelde_prijs": round(d.washer.avg, 5),
                "prijs_nu_starten": round(d.washer.avg_now, 5) if d.washer.avg_now is not None else None,
            }
            if d.washer
            else {}
        ),
    ),
    EbSensorDescription(
        key="prijsadvies",
        translation_key="prijsadvies",
        device_class=SensorDeviceClass.ENUM,
        options=ADVICES,
        value_fn=lambda d: d.advice,
        available_fn=lambda d: d.advice is not None,
    ),
    EbSensorDescription(
        key="laad_doelstroom",
        translation_key="laad_doelstroom",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.charge.current_a if d.charge else None,
        available_fn=lambda d: d.charge is not None,
        attrs_fn=lambda d: (
            {
                "fasen": d.charge.phases,
                "doelvermogen_w": round(d.charge.target_w),
            }
            if d.charge
            else {}
        ),
        device=SOURCE_AMTRON,
        source=SOURCE_AMTRON,
    ),
    EbSensorDescription(
        key="laad_reden",
        translation_key="laad_reden",
        device_class=SensorDeviceClass.ENUM,
        options=REASONS,
        value_fn=lambda d: d.charge.reason if d.charge else None,
        available_fn=lambda d: d.charge is not None,
        device=SOURCE_AMTRON,
        source=SOURCE_AMTRON,
    ),
    EbSensorDescription(
        key="laad_sessie_energie",
        translation_key="laad_sessie_energie",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda d: d.session_kwh,
        available_fn=lambda d: d.session_kwh is not None,
        device=SOURCE_AMTRON,
        source=SOURCE_AMTRON,
    ),
    EbSensorDescription(
        key="laadplan",
        translation_key="laadplan",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.plan.next_grid(dt_util.utcnow()) if d.plan else None,
        available_fn=lambda d: d.plan is not None,
        attrs_fn=_plan_attrs,
        device=SOURCE_AMTRON,
        source=SOURCE_AMTRON,
    ),
    EbSensorDescription(
        key="laad_uitleg",
        translation_key="laad_uitleg",
        value_fn=lambda d: d.explanation.summary[:255] if d.explanation else None,
        available_fn=lambda d: d.explanation is not None,
        attrs_fn=lambda d: {"tekst": d.explanation.text} if d.explanation else {},
        device=SOURCE_AMTRON,
        source=SOURCE_AMTRON,
    ),
    EbSensorDescription(
        key="sww_planning",
        translation_key="sww_planning",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.sww.next_start if d.sww else None,
        available_fn=lambda d: d.sww is not None,
        attrs_fn=lambda d: _sww_attrs(d),
        device=SOURCE_VAILLANT,
        source=SOURCE_VAILLANT,
    ),
    EbSensorDescription(
        key="pv_prognose_nu",
        translation_key="pv_prognose_nu",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d.pv_now_w,
        available_fn=lambda d: d.pv_now_w is not None,
        attrs_fn=lambda d: {"prognose": d.pv_forecast, "kalibratie": d.pv_k, "weer": d.weather_entity},
    ),
    EbSensorDescription(
        key="pv_prognose_vandaag",
        translation_key="pv_prognose_vandaag",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=1,
        value_fn=lambda d: d.pv_today_kwh,
        available_fn=lambda d: d.pv_today_kwh is not None,
        attrs_fn=lambda d: {f"{name}_kwh": v for name, v in d.pv_today_per_array.items()},
    ),
    EbSensorDescription(
        key="pv_prognose_morgen",
        translation_key="pv_prognose_morgen",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=1,
        value_fn=lambda d: d.pv_tomorrow_kwh,
        available_fn=lambda d: d.pv_tomorrow_kwh is not None,
    ),
    EbSensorDescription(
        key="niko_verlaging_status",
        translation_key="niko_verlaging_status",
        device_class=SensorDeviceClass.ENUM,
        options=NIKO_STATES,
        value_fn=lambda d: d.niko_state,
        attrs_fn=lambda d: {"dure_blokken": d.niko_blocks, "verlaagd": d.niko_lowered},
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnergiebeheerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    configured = {
        SOURCE_SMA: coordinator.sma is not None,
        SOURCE_APS: coordinator.aps is not None,
        SOURCE_AMTRON: coordinator.amtron is not None,
        SOURCE_VAILLANT: coordinator.eebus is not None,
    }
    async_add_entities(
        EbSensor(coordinator, entry, desc)
        for desc in SENSORS
        if desc.source is None or configured[desc.source]
    )
    if coordinator.eebus is not None:
        async_add_entities([EebusStatusSensor(coordinator.eebus, entry)])
        async_add_entities(EebusValueSensor(coordinator.eebus, entry, desc) for desc in EEBUS_SENSORS)


class EbSensor(CoordinatorEntity[EnergiebeheerCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset(
        {"prijzen", "historiek", "prognose", "kwartieren", "dure_blokken", "verlaagd", "tekst"}
    )
    entity_description: EbSensorDescription

    def __init__(
        self,
        coordinator: EnergiebeheerCoordinator,
        entry: EnergiebeheerConfigEntry,
        description: EbSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self.entity_id = f"sensor.{description.key}"
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = device_info(entry, description.device)

    @property
    def available(self) -> bool:
        return super().available and self.entity_description.available_fn(self.coordinator.data)

    @property
    def native_value(self) -> StateType:
        value = self.entity_description.value_fn(self.coordinator.data)
        return round(value, 5) if isinstance(value, float) else value

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)


class EebusStatusSensor(SensorEntity):
    """Connection to the Vaillant gateway over EEBUS (fase 9, stap 1)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "eebus_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = EEBUS_STATES
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _unrecorded_attributes = frozenset({"gateway_features", "gateway_entiteiten", "gateway_use_cases", "gateway_data"})

    def __init__(self, link: EebusLink, entry: EnergiebeheerConfigEntry) -> None:
        self._link = link
        self.entity_id = "sensor.eebus_status"
        self._attr_unique_id = f"{entry.entry_id}_eebus_status"
        self._attr_device_info = device_info(entry, SOURCE_VAILLANT)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._link.add_listener(self.async_write_ha_state))

    @property
    def native_value(self) -> str | None:
        return self._link.client.state if self._link.client else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        client = self._link.client
        discovery = (client.remote_discovery if client else None) or {}
        return {
            "eigen_ski": self._link.local_ski,
            "gateway_ski": self._link.remote_ski,
            "gateway": f"{self._link.host}:{self._link.port}",
            "gateway_ship_id": client.remote_ship_id if client else None,
            "laatste_fout": client.last_error if client else None,
            "spine_berichten": client.datagrams_received if client else 0,
            "gateway_spine_adres": client.remote_device if client else None,
            "gateway_toestel": discovery.get("device_type"),
            "gateway_entiteiten": discovery.get("entities"),
            "gateway_features": discovery.get("features"),
            "gateway_use_cases": client.remote_use_cases if client else None,
            "gateway_data": client.remote.raw() if client else None,
        }


@dataclass(frozen=True, kw_only=True)
class EebusSensorDescription(SensorEntityDescription):
    value_fn: Callable[[RemoteState], StateType]
    attrs_fn: Callable[[RemoteState], dict[str, Any]] | None = None


def _setpoint_attrs(r: RemoteState) -> dict[str, Any]:
    sp = r.dhw_setpoint() or {}
    return {"min": sp.get("min"), "max": sp.get("max"), "stap": sp.get("step"), "instelbaar": sp.get("changeable")}


OVERRUN_STATES = ("inactive", "active", "running", "finished")


def _overrun_status(r: RemoteState) -> str | None:
    status = (r.dhw_overrun() or {}).get("status")
    return status if status in OVERRUN_STATES else None


def _overrun_attrs(r: RemoteState) -> dict[str, Any]:
    o = r.dhw_overrun() or {}
    return {"modus": r.dhw_mode(), "lading_aanvraagbaar": o.get("changeable")}


# 5.7 / WP-08: read over EEBUS (fase 9, stap 3)
EEBUS_SENSORS: tuple[EebusSensorDescription, ...] = (
    EebusSensorDescription(
        key="warmtepomp_vermogen",
        translation_key="warmtepomp_vermogen",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda r: r.measurement("HeatPumpAppliance", ("acPowerTotal",), "power")[0],
    ),
    EebusSensorDescription(
        key="sww_temperatuur",
        translation_key="sww_temperatuur",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.measurement("DHWCircuit", ("dhwTemperature",), "temperature")[0],
    ),
    EebusSensorDescription(
        key="sww_doeltemperatuur",
        translation_key="sww_doeltemperatuur",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        suggested_display_precision=1,
        value_fn=lambda r: (r.dhw_setpoint() or {}).get("value"),
        attrs_fn=_setpoint_attrs,
    ),
    EebusSensorDescription(
        key="sww_lading",
        translation_key="sww_lading",
        device_class=SensorDeviceClass.ENUM,
        options=list(OVERRUN_STATES),  # spine-go HvacOverrunStatusType
        value_fn=lambda r: _overrun_status(r),
        attrs_fn=_overrun_attrs,
    ),
    EebusSensorDescription(
        key="vaillant_buitentemperatuur",
        translation_key="vaillant_buitentemperatuur",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.measurement("TemperatureSensor", ("outsideAirTemperature",), "temperature")[0],
    ),
)


class EebusValueSensor(SensorEntity):
    """A value the Vaillant gateway reports over EEBUS; unavailable while not connected."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    entity_description: EebusSensorDescription

    def __init__(self, link: EebusLink, entry: EnergiebeheerConfigEntry, description: EebusSensorDescription) -> None:
        self._link = link
        self.entity_description = description
        self.entity_id = f"sensor.{description.key}"
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = device_info(entry, SOURCE_VAILLANT)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._link.add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        client = self._link.client
        return client is not None and client.conn is not None

    @property
    def native_value(self) -> StateType:
        return self.entity_description.value_fn(self._link.client.remote) if self._link.client else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None or self._link.client is None:
            return None
        return self.entity_description.attrs_fn(self._link.client.remote)
