"""Coordinator: reads all sources, computes F1-F15, fetches prices and forecast, drives charger and Niko."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfPower
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_EEBUS_HOST,
    CONF_EEBUS_PORT,
    CONF_EEBUS_SKI,
    DEFAULT_EEBUS_PORT,
    CONF_AMTRON_HOST,
    CONF_AMTRON_PORT,
    CONF_AMTRON_UNIT,
    CONF_APS_HOST,
    CONF_APS_PEAK,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_MAIN_FUSE,
    CONF_NIKO_EXCLUDE,
    CONF_NIKO_PEAK,
    CONF_PV_AZIMUTH,
    CONF_PV_TILT,
    CONF_SCAN_INTERVAL,
    CONF_SMA_HOST,
    CONF_SMA_PEAK,
    CONF_SMA_PORT,
    CONF_SMA_UNIT,
    CONF_STALE_TIMEOUT,
    CONF_WEATHER,
    CHARGER_KEEPALIVE,
    CHARGER_SAFE_CURRENT,
    CHARGER_WARMUP,
    SAVE_INTERVAL,
    CHARGE_EFFICIENCY,
    DISHWASHER_HOURS,
    DISHWASHER_PRICED_HOURS,
    WASHER_HOURS,
    DATA_FRANK_AUTH,
    DATA_FRANK_REFRESH,
    DATA_FRANK_SITE,
    DEFAULT_AMTRON_UNIT,
    DEFAULT_APS_PEAK,
    DEFAULT_MAIN_FUSE,
    DEFAULT_MODBUS_PORT,
    DEFAULT_PEAK_LIMIT_KW,
    DEFAULT_PEAK_MARGIN_PCT,
    DEFAULT_PV_AZIMUTH,
    DEFAULT_PV_TILT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SMA_PEAK,
    DEFAULT_SMA_UNIT,
    DEFAULT_STALE_TIMEOUT,
    DOMAIN,
    FORECAST_REFRESH,
    NIKO_AUTO,
    NIKO_OFF,
    NIKO_PLATFORM,
    NIKO_STATE_ACTIVE,
    NIKO_STATE_OFF,
    NIKO_STATE_WAIT,
    PRICE_REFRESH,
    PRICE_RETRY,
    PRICE_SOURCE_CUSTOMER,
    PRICE_SOURCE_PUBLIC,
    SOURCE_AMTRON,
    SOURCE_APS,
    SOURCE_SMA,
    STORAGE_VERSION,
    WEATHER_PLATFORM,
)
from .eebus_link import EebusLink
from .devices.amtron import STATE_CHARGING, STATE_CONNECTED, AmtronCharger, AmtronReading
from .devices.apsystems import ApsReading, ApsystemsEz1
from .devices.sma import SmaInverter, SmaReading
from .frank import FrankAuthError, FrankClient, FrankError, FrankTokens
from .logic.charge import (
    MODE_FAST,
    MODE_PLAN,
    MODE_PV,
    REASON_BUFFER,
    REASON_FAST,
    REASON_PLANNED,
    REASON_TARGET,
    REASON_WAIT_SUN,
    REASON_WAIT_TARIFF,
    VOLTAGE,
    ChargeCommand,
    ChargeController,
    ChargeInputs,
)
from .logic.energy import RiemannCounter
from .logic.cars import CARS, DEFAULT_CAR
from .logic.explain import ExplainInput, Explanation, explain
from .logic.house import HouseProfile
from .logic.peak import (
    PeakTracker,
    allowed_charge_power_w,
    confirmed_room_w,
    budget_wh,
    charge_power_cap_w,
    effective_limit_kw,
    fuse_charge_current_a,
)
from .logic.plan import (
    PLAN_CHEAP,
    PLAN_ONCE,
    PLAN_SUN,
    QUARTER,
    Block,
    ChargePlan,
    Quarter,
    expensive_blocks,
    plan_charge,
    quarter_start,
    setback_target,
)
from .logic.prices import (
    PriceSlot,
    Delay,
    Tariffs,
    advice,
    best_delay,
    cheapest_window,
    consumption_price,
    injection_price,
    night_deadline,
    slot_at,
)
from .logic.solar import Calibration, PvArray, forecast_quarters
from .logic.sww import KIND_MANUAL, SWW_ADAPTIVE, SwwInput, SwwPlan, SwwSlot, SwwState, plan_sww
from .modbus import ModbusError, ModbusTcpClient

_LOGGER = logging.getLogger(__name__)


def entry_config(entry: ConfigEntry) -> dict[str, Any]:
    """Options replace the initial data completely once they exist."""
    return dict(entry.options) if entry.options else dict(entry.data)


@dataclass
class Settings:
    """Values set through the number/select/switch entities."""

    limit_kw: float = DEFAULT_PEAK_LIMIT_KW
    margin_pct: float = DEFAULT_PEAK_MARGIN_PCT
    dynamic: bool = False
    min_a: float = 6
    max_a: float = 16
    mode: str = MODE_FAST
    grid_share_pct: float = 0.0
    tariffs: Tariffs = field(default_factory=Tariffs)
    plan_mode: str = PLAN_CHEAP
    target_km: float = 100.0
    buffer_km: float = 0.0
    car: str = DEFAULT_CAR
    departure: time = time(7, 0)
    niko_mode: str = NIKO_OFF
    niko_delta: float = 0.5
    niko_min_temp: float = 18.0
    niko_top_pct: float = 25.0
    niko_threshold: float = 0.0  # €/kWh, 0 = only the percentile
    niko_min_minutes: float = 60.0
    niko_max_blocks: float = 2.0
    sww_strategy: str = SWW_ADAPTIVE
    sww_default_temp: float = 48.0
    sww_solar_temp: float = 60.0
    sww_min_temp: float = 45.0
    sww_solar_threshold_kw: float = 1.5
    sww_recharge_margin: float = 5.0

    @property
    def car_consumption(self) -> float:
        return CARS.get(self.car, CARS[DEFAULT_CAR])[1]

    @property
    def kwh_per_km(self) -> float:
        """From the grid, charging losses included."""
        return self.car_consumption / 100 / CHARGE_EFFICIENCY

    @property
    def target_kwh(self) -> float:
        return self.target_km * self.kwh_per_km

    @property
    def buffer_kwh(self) -> float:
        return self.buffer_km * self.kwh_per_km


@dataclass
class EnergyData:
    p_import: float | None = None
    p_export: float | None = None
    p_net: float | None = None
    sma: SmaReading | None = None
    aps: ApsReading | None = None
    amtron: AmtronReading | None = None
    p_pv: float | None = None
    p_charge: float = 0.0
    p_house: float | None = None
    p_surplus: float | None = None
    quarter_start: datetime | None = None
    quarter_energy_wh: float = 0.0
    quarter_avg_kw: float | None = None
    quarter_projected_kw: float | None = None
    quarter_rest_s: float = 0.0
    last_quarter_kw: float | None = None
    last_quarter_start: datetime | None = None
    month_peak_kw: float = 0.0
    month_peak_at: datetime | None = None
    peak_history: dict[str, float] = field(default_factory=dict)
    niko_month_peak_kw: float | None = None
    peak_limit_kw: float = DEFAULT_PEAK_LIMIT_KW
    budget_rest_wh: float | None = None
    allowed_charge_w: float | None = None
    peak_room_w: float | None = None
    fuse_current_a: float | None = None
    import_kwh: float = 0.0
    export_kwh: float = 0.0
    device_energy_kwh: dict[str, float] = field(default_factory=dict)
    reachable: dict[str, bool] = field(default_factory=dict)
    price_now: float | None = None
    injection_now: float | None = None
    price_source: str | None = None
    prices: list[dict[str, Any]] = field(default_factory=list)
    cheapest_start: datetime | None = None
    cheapest_avg: float | None = None
    dishwasher: Delay | None = None
    washer: Delay | None = None
    advice: str | None = None
    charge: ChargeCommand | None = None
    pv_now_w: float | None = None
    pv_today_kwh: float | None = None
    pv_tomorrow_kwh: float | None = None
    pv_today_per_array: dict[str, float] = field(default_factory=dict)
    pv_forecast: list[dict[str, Any]] = field(default_factory=list)
    pv_k: float = 1.0
    weather_entity: str | None = None
    session_kwh: float | None = None
    plan: ChargePlan | None = None
    plan_mode: str = PLAN_CHEAP
    kwh_per_km: float = 0.2
    explanation: Explanation | None = None
    niko_state: str = NIKO_STATE_OFF
    niko_blocks: list[dict[str, Any]] = field(default_factory=list)
    niko_lowered: dict[str, dict[str, Any]] = field(default_factory=dict)
    sww: SwwPlan | None = None


class EnergiebeheerCoordinator(DataUpdateCoordinator[EnergyData]):
    """Polls devices every scan interval; grid changes are integrated on every state change."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        cfg = entry_config(entry)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=cfg.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
        )
        self.settings = Settings()
        self.signature: dict[str, Any] = {}
        self._grid_import: str = cfg[CONF_GRID_IMPORT]
        self._grid_export: str = cfg[CONF_GRID_EXPORT]
        self._niko_peak: str | None = cfg.get(CONF_NIKO_PEAK)
        self._stale_s: float = cfg.get(CONF_STALE_TIMEOUT, DEFAULT_STALE_TIMEOUT)
        self._fuse_a: float = cfg.get(CONF_MAIN_FUSE, DEFAULT_MAIN_FUSE)

        self.peak = PeakTracker(dt_util.get_default_time_zone())
        self.import_counter = RiemannCounter()
        self.export_counter = RiemannCounter()
        self.device_energy_kwh: dict[str, float] = {}
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._saved_at: datetime | None = None
        self._prev_allowed: float | None = None
        self._used_allowed: float | None = None
        self._grid_over = False
        self._first_cycle: datetime | None = None
        self._unsub_grid: Any = None
        self._reachable: dict[str, bool] = {}

        self.frank = FrankClient(async_get_clientsession(hass))
        self._slots: list[PriceSlot] = []
        self._price_source: str | None = None
        self._price_fetched: datetime | None = None
        self._price_task: asyncio.Task | None = None
        self._reauth_started = False
        self._own_token_update = False

        self.controller = ChargeController()
        # Set once the number/select/switch entities restored their settings; no device writes before that.
        self.controls_ready = False
        self._written_current: int | None = None
        self._written_phases: int | None = None
        self._written_at: datetime | None = None
        self._logged: ChargeCommand | None = None

        self.house = HouseProfile(dt_util.get_default_time_zone())
        self.calibration = Calibration()
        self._weather: str | None = cfg.get(CONF_WEATHER) or None
        self._pv_raw: dict[datetime, dict[str, float]] = {}
        self._outdoor_fc: dict[datetime, float] = {}  # forecast °C per hour (UTC)
        self._forecast_fetched: datetime | None = None
        self._forecast_task: asyncio.Task | None = None
        self._last_cycle: datetime | None = None
        tilt = cfg.get(CONF_PV_TILT, DEFAULT_PV_TILT)
        azimuth = cfg.get(CONF_PV_AZIMUTH, DEFAULT_PV_AZIMUTH)
        self.arrays: list[PvArray] = []
        if cfg.get(CONF_SMA_HOST):
            self.arrays.append(PvArray(SOURCE_SMA, cfg.get(CONF_SMA_PEAK, DEFAULT_SMA_PEAK), tilt, azimuth))
        if cfg.get(CONF_APS_HOST):
            self.arrays.append(PvArray(SOURCE_APS, cfg.get(CONF_APS_PEAK, DEFAULT_APS_PEAK), tilt, azimuth))

        self._session_base_kwh: float | None = None
        self._session_kwh: float | None = None
        self._plan_lock: datetime | None = None
        self.settings_listeners: list[Callable[[], None]] = []

        self._niko_exclude: set[str] = set(cfg.get(CONF_NIKO_EXCLUDE) or [])
        self._niko: dict[str, dict[str, Any]] = {}
        self.sww_state = SwwState()

        self.sma = (
            SmaInverter(
                ModbusTcpClient(
                    cfg[CONF_SMA_HOST],
                    cfg.get(CONF_SMA_PORT, DEFAULT_MODBUS_PORT),
                    cfg.get(CONF_SMA_UNIT, DEFAULT_SMA_UNIT),
                )
            )
            if cfg.get(CONF_SMA_HOST)
            else None
        )
        self.aps = (
            ApsystemsEz1(async_get_clientsession(hass), cfg[CONF_APS_HOST])
            if cfg.get(CONF_APS_HOST)
            else None
        )
        self.amtron = (
            AmtronCharger(
                ModbusTcpClient(
                    cfg[CONF_AMTRON_HOST],
                    cfg.get(CONF_AMTRON_PORT, DEFAULT_MODBUS_PORT),
                    cfg.get(CONF_AMTRON_UNIT, DEFAULT_AMTRON_UNIT),
                )
            )
            if cfg.get(CONF_AMTRON_HOST)
            else None
        )
        self.eebus = (
            EebusLink(
                hass,
                entry,
                cfg[CONF_EEBUS_HOST],
                cfg.get(CONF_EEBUS_PORT, DEFAULT_EEBUS_PORT),
                cfg[CONF_EEBUS_SKI],
            )
            if cfg.get(CONF_EEBUS_HOST) and cfg.get(CONF_EEBUS_SKI)
            else None
        )

    async def async_load_state(self) -> None:
        """Restore persisted state (FS-04) and start listening to the grid sensors."""
        if stored := await self._store.async_load():
            self.peak.restore(stored.get("peak") or {})
            self.import_counter.restore(stored.get("import_kwh", 0.0))
            self.export_counter.restore(stored.get("export_kwh", 0.0))
            self.device_energy_kwh = {k: float(v) for k, v in (stored.get("device_energy_kwh") or {}).items()}
            self.house.restore(stored.get("house") or {})
            self.calibration.restore(stored.get("pv_calibration") or {})
            self._session_base_kwh = stored.get("session_base_kwh")
            self._niko = dict(stored.get("niko") or {})
            self.sww_state.restore(stored.get("sww") or {})
        self._unsub_grid = async_track_state_change_event(
            self.hass, [self._grid_import, self._grid_export], self._handle_grid_event
        )
        if self.eebus is not None:
            await self.eebus.async_start()

    async def async_close(self) -> None:
        if self.eebus is not None:
            await self.eebus.async_stop()
        if self._unsub_grid:
            self._unsub_grid()
            self._unsub_grid = None
        if self._price_task and not self._price_task.done():
            self._price_task.cancel()
        if self._forecast_task and not self._forecast_task.done():
            self._forecast_task.cancel()
        await self._store.async_save(self._state_to_save())
        for device in (self.sma, self.amtron):
            if device is not None:
                await device.client.close()

    @callback
    def _state_to_save(self) -> dict[str, Any]:
        return {
            "peak": self.peak.to_dict(),
            "import_kwh": self.import_counter.total_kwh,
            "export_kwh": self.export_counter.total_kwh,
            "device_energy_kwh": self.device_energy_kwh,
            "house": self.house.values,
            "pv_calibration": self.calibration.history,
            "session_base_kwh": self._session_base_kwh,
            "niko": self._niko,
            "sww": self.sww_state.to_dict(),
        }

    def _power_w(self, entity_id: str, now: datetime) -> float | None:
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        last = getattr(state, "last_reported", None) or state.last_updated
        if (now - last).total_seconds() > self._stale_s:
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        unit = state.attributes.get("unit_of_measurement")
        if unit == UnitOfPower.KILO_WATT:
            value *= 1000
        return value

    def _read_grid(self, now: datetime) -> tuple[float | None, float | None, float | None]:
        p_import = self._power_w(self._grid_import, now)
        p_export = self._power_w(self._grid_export, now)
        if p_import is None or p_export is None:
            return p_import, p_export, None
        return p_import, p_export, p_import - p_export  # F1 / MT-02

    @callback
    def _integrate(self, now: datetime, p_import: float | None, p_export: float | None, p_net: float | None) -> None:
        for result in self.peak.update(now, p_net):
            _LOGGER.debug(
                "Kwartier %s afgesloten: %.3f kW (dekking %.0f %%)",
                result.start.isoformat(),
                result.avg_kw,
                result.coverage * 100,
            )
            self._save_now()
        self.import_counter.update(now, p_import)
        self.export_counter.update(now, p_export)

    @callback
    def _handle_grid_event(self, event: Event[EventStateChangedData]) -> None:
        now = dt_util.utcnow()
        self._integrate(now, *self._read_grid(now))

    async def _read_device(self, source: str, device: Any) -> Any:
        if device is None:
            return None
        try:
            reading = await device.read()
        except Exception as err:  # noqa: BLE001 - every failure means "unreachable" (FS-03)
            if self._reachable.get(source, True):
                _LOGGER.warning("%s onbereikbaar: %s", source, err)
            self._reachable[source] = False
            return None
        if not self._reachable.get(source, True):
            _LOGGER.info("%s terug bereikbaar", source)
        self._reachable[source] = True
        if (energy := getattr(reading, "energy_kwh", None)) is not None:
            self.device_energy_kwh[source] = energy
        for i, panel in enumerate(getattr(reading, "panel_energy_kwh", ()), start=1):
            self.device_energy_kwh[f"{source}_{i}"] = panel
        return reading

    @callback
    def _save_now(self) -> None:
        # async_delay_save would keep postponing while it is called every cycle, so write right away.
        self._saved_at = dt_util.utcnow()
        self.hass.async_create_task(self._store.async_save(self._state_to_save()))

    def _niko_month_peak_kw(self, now: datetime) -> float | None:
        """Niko's monthly peak, only once Niko has set it this month (no carry-over at the month change)."""
        if (kw := self._niko_peak_kw()) is None or (state := self.hass.states.get(self._niko_peak)) is None:
            return None
        month = dt_util.as_local(now).strftime("%Y-%m")
        return kw if dt_util.as_local(state.last_changed).strftime("%Y-%m") == month else None

    def _niko_peak_kw(self) -> float | None:
        if not self._niko_peak or (state := self.hass.states.get(self._niko_peak)) is None:
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        unit = state.attributes.get("unit_of_measurement")
        return value if unit == UnitOfPower.KILO_WATT else value / 1000

    async def _async_update_data(self) -> EnergyData:
        sma, aps, amtron = await asyncio.gather(
            self._read_device(SOURCE_SMA, self.sma),
            self._read_device(SOURCE_APS, self.aps),
            self._read_device(SOURCE_AMTRON, self.amtron),
        )
        now = dt_util.utcnow()
        p_import, p_export, p_net = self._read_grid(now)
        self._integrate(now, p_import, p_export, p_net)
        if (niko_kw := self._niko_month_peak_kw(now)) is not None and self.peak.raise_to(niko_kw):
            _LOGGER.info("Maandpiek overgenomen van Niko: %.3f kW", niko_kw)
            self._save_now()

        # Unreachable inverters count as 0 W (EZ1 switches off at night); the sensors show them unavailable.
        pv_sources = [r.power_w for r in (sma, aps) if r is not None]
        p_pv = sum(pv_sources) if pv_sources else (0.0 if (self.sma or self.aps) else None)  # F2
        p_charge = amtron.power_w if amtron is not None else 0.0

        p_house = p_surplus = allowed = peak_room = fuse = None
        if p_net is not None:
            p_house = p_net + (p_pv or 0.0) - p_charge  # F3
            p_surplus = p_charge - p_net  # F4

        limit_kw = effective_limit_kw(self.settings.limit_kw, self.peak.month_peak_kw, self.settings.dynamic)
        rest_s = self.peak.rest_s(now)
        budget_rest = budget_wh(limit_kw, self.settings.margin_pct) - self.peak.energy_wh
        if p_net is not None:
            peak_room = allowed_charge_power_w(
                limit_kw, self.settings.margin_pct, self.peak.energy_wh, rest_s, p_net, p_charge, p_pv or 0.0
            )  # F5
            fuse = fuse_charge_current_a(p_net, p_charge, self._fuse_a)  # F6
            allowed = charge_power_cap_w(peak_room, fuse)
            # the meters are read at different moments: a change in room must show in two cycles in a row,
            # unless the grid is really above the limit, then less room counts at once
            raw_allowed, prev = allowed, self._prev_allowed
            self._prev_allowed = raw_allowed
            over = p_net > limit_kw * 1000 * (1 - self.settings.margin_pct / 100)
            allowed = confirmed_room_w(raw_allowed, prev, self._used_allowed, over)
            self._used_allowed = allowed
            self._grid_over = over

        if self._saved_at is None or (now - self._saved_at).total_seconds() >= SAVE_INTERVAL:
            self._save_now()
        self._maybe_fetch_prices(now)
        self._maybe_fetch_forecast(now)
        if amtron is not None:
            self.house.update(now, p_house)
        pv_data = self._pv_data(now, p_pv)
        price_data = self._price_data(now, p_surplus)
        session = self._session(amtron)
        connected = amtron is not None and amtron.state in (STATE_CONNECTED, STATE_CHARGING)
        plan = self._plan(now, limit_kw, connected, session)
        mode, reasons, grid_share = self._charge_mode(now, connected, session, plan)
        charge = await self._control(now, amtron, p_net, p_surplus, allowed, mode, reasons, grid_share)
        explanation = (
            self._explain(
                now, self.settings, limit_kw, connected, session, plan, price_data.get("price_now"),
                charge.reason if charge else None,
            )
            if self.amtron is not None
            else None
        )
        niko_state, blocks = await self._niko_control(now)
        sww = await self._sww_control(now, p_surplus, p_pv)
        self._last_cycle = now
        last_q = self.peak.last_quarter
        return EnergyData(
            p_import=p_import,
            p_export=p_export,
            p_net=p_net,
            sma=sma,
            aps=aps,
            amtron=amtron,
            p_pv=p_pv,
            p_charge=p_charge,
            p_house=p_house,
            p_surplus=p_surplus,
            quarter_start=self.peak.quarter_start,
            quarter_energy_wh=self.peak.energy_wh,
            quarter_avg_kw=self.peak.average_kw(now),
            quarter_projected_kw=self.peak.projected_kw(now, p_net),
            quarter_rest_s=rest_s,
            last_quarter_kw=last_q.avg_kw if last_q else None,
            last_quarter_start=last_q.start if last_q else None,
            month_peak_kw=self.peak.month_peak_kw,
            month_peak_at=self.peak.month_peak_at,
            peak_history=dict(self.peak.history),
            niko_month_peak_kw=self._niko_peak_kw(),
            peak_limit_kw=limit_kw,
            budget_rest_wh=budget_rest,
            allowed_charge_w=allowed,
            peak_room_w=peak_room,
            fuse_current_a=fuse,
            import_kwh=self.import_counter.total_kwh,
            export_kwh=self.export_counter.total_kwh,
            device_energy_kwh=dict(self.device_energy_kwh),
            reachable=dict(self._reachable),
            charge=charge,
            session_kwh=session,
            plan=plan,
            plan_mode=self.settings.plan_mode,
            kwh_per_km=self.settings.kwh_per_km,
            explanation=explanation,
            niko_state=niko_state,
            niko_blocks=[
                {"start": b.start.isoformat(), "einde": b.end.isoformat(), "prijs": round(b.avg_price, 5)}
                for b in blocks
            ],
            niko_lowered={
                eid: {"origineel": e["orig"], "verlaagd": e["set"], "handmatig": e["manual"]}
                for eid, e in self._niko.items()
            },
            sww=sww,
            **price_data,
            **pv_data,
        )

    # --- prices (TR-01, TR-05..07) ---

    def _maybe_fetch_prices(self, now: datetime) -> None:
        if self._price_task is not None and not self._price_task.done():
            return
        if self._price_fetched is not None:
            age = (now - self._price_fetched).total_seconds()
            local = dt_util.as_local(now)
            # the whole coming night is needed (until 07:00), not just the first hour after midnight
            night_end = datetime.combine(local.date() + timedelta(days=1), time(6, 0), local.tzinfo)
            missing_tomorrow = local.time() >= time(13, 0) and not any(
                dt_util.as_local(s.start) >= night_end for s in self._slots
            )
            if age < (PRICE_RETRY if missing_tomorrow else PRICE_REFRESH):
                return
        self._price_fetched = now
        self._price_task = self.config_entry.async_create_background_task(
            self.hass, self._fetch_prices(), "energiebeheer_prices"
        )

    def _tokens(self) -> FrankTokens | None:
        data = self.config_entry.data
        if not data.get(DATA_FRANK_AUTH) or not data.get(DATA_FRANK_SITE):
            return None
        return FrankTokens(data[DATA_FRANK_AUTH], data.get(DATA_FRANK_REFRESH, ""))

    def _store_tokens(self, tokens: FrankTokens) -> None:
        self._own_token_update = True
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={**self.config_entry.data, DATA_FRANK_AUTH: tokens.auth, DATA_FRANK_REFRESH: tokens.refresh},
        )
        self._own_token_update = False

    @callback
    def frank_login_changed(self) -> None:
        """New login from the reauth flow: fetch customer prices right away."""
        if self._own_token_update:
            return
        self._reauth_started = False
        self._price_fetched = None

    def _request_login(self, why: str) -> None:
        if not self._reauth_started:
            _LOGGER.warning("Frank-login nodig (%s); tot dan publieke BE-prijzen", why)
            self._reauth_started = True
            self.config_entry.async_start_reauth(self.hass)

    async def _customer_prices(self, days: list) -> list[PriceSlot] | None:
        tokens = self._tokens()
        if tokens is None:
            self._request_login("geen login")
            return None
        site = self.config_entry.data[DATA_FRANK_SITE]
        for attempt in (1, 2):
            try:
                slots: list[PriceSlot] = []
                for day in days:
                    slots += await self.frank.customer_prices(tokens.auth, site, day)
                return slots
            except FrankAuthError as err:
                if attempt == 2 or not tokens.refresh:
                    self._request_login(str(err))
                    return None
                try:
                    tokens = await self.frank.renew(tokens)
                except FrankError as renew_err:
                    self._request_login(str(renew_err))
                    return None
                self._store_tokens(tokens)
        return None

    async def _fetch_prices(self) -> None:
        today = dt_util.now().date()
        days = [today, today + timedelta(days=1)]
        try:
            slots = await self._customer_prices(days)
            source = PRICE_SOURCE_CUSTOMER
            if not slots:
                slots, source = [], PRICE_SOURCE_PUBLIC
                for day in days:
                    slots += await self.frank.public_prices(day)
        except FrankError as err:
            _LOGGER.warning("Frank-prijzen niet opgehaald: %s", err)
            return
        if slots:
            self._slots = sorted({s.start: s for s in slots}.values(), key=lambda s: s.start)
            self._price_source = source
            await self.async_request_refresh()

    def _price_data(self, now: datetime, surplus_w: float | None) -> dict[str, Any]:
        tariffs = self.settings.tariffs
        slots = [s for s in self._slots if s.end > now - timedelta(hours=24)]
        current = slot_at(slots, now)
        window = cheapest_window(slots, now, tariffs)
        tz = dt_util.get_default_time_zone()
        return {
            "price_now": consumption_price(current, tariffs) if current else None,
            "injection_now": injection_price(current, tariffs) if current else None,
            "price_source": self._price_source,
            "prices": [
                {
                    "start": s.start.isoformat(),
                    "einde": s.end.isoformat(),
                    "afname": round(consumption_price(s, tariffs), 5),
                    "injectie": round(injection_price(s, tariffs), 5),
                }
                for s in slots
            ],
            "cheapest_start": window[0] if window else None,
            "cheapest_avg": window[1] if window else None,
            "dishwasher": best_delay(
                slots,
                now,
                tariffs,
                DISHWASHER_HOURS,
                night_deadline(now, tz, DISHWASHER_HOURS),
                DISHWASHER_PRICED_HOURS,
            ),
            "washer": best_delay(slots, now, tariffs, WASHER_HOURS, night_deadline(now, tz, WASHER_HOURS)),
            "advice": advice(slots, now, tariffs, surplus_w),
        }

    # --- PV forecast (WE-01..03, F10) ---

    def _weather_entity(self) -> str | None:
        if self._weather:
            return self._weather
        for entry in er.async_get(self.hass).entities.values():
            if entry.domain == "weather" and entry.platform == WEATHER_PLATFORM and not entry.disabled_by:
                return entry.entity_id
        return None

    def _maybe_fetch_forecast(self, now: datetime) -> None:
        if not self.arrays or (self._forecast_task is not None and not self._forecast_task.done()):
            return
        if self._forecast_fetched is not None and (now - self._forecast_fetched).total_seconds() < FORECAST_REFRESH:
            return
        self._forecast_fetched = now
        self._forecast_task = self.config_entry.async_create_background_task(
            self.hass, self._fetch_forecast(), "energiebeheer_forecast"
        )

    def _retry_forecast_soon(self) -> None:
        self._forecast_fetched = dt_util.utcnow() - timedelta(seconds=FORECAST_REFRESH - 60)

    async def _fetch_forecast(self) -> None:
        if (entity := self._weather_entity()) is None:
            _LOGGER.warning("Geen KMI-weerentity gevonden: geen PV-prognose")
            return
        if self.hass.states.get(entity) is None:
            self._retry_forecast_soon()  # weather integration not loaded yet after a restart
            return
        try:
            response = await self.hass.services.async_call(
                "weather",
                "get_forecasts",
                {"entity_id": entity, "type": "hourly"},
                blocking=True,
                return_response=True,
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Weerbericht %s niet opgehaald: %s", entity, err)
            self._retry_forecast_soon()
            return
        items = ((response or {}).get(entity) or {}).get("forecast") or []
        forecast = sorted(
            (start, item.get("condition") or "")
            for item in items
            if (start := dt_util.parse_datetime(str(item.get("datetime")))) is not None
        )
        if not forecast:
            return
        quarters = forecast_quarters(
            self.arrays, forecast, forecast[0][0], self.hass.config.latitude, self.hass.config.longitude
        )
        self._pv_raw.update(quarters)
        for item in items:
            start = dt_util.parse_datetime(str(item.get("datetime")))
            if start is not None and isinstance(item.get("temperature"), (int, float)):
                self._outdoor_fc[dt_util.as_utc(start).replace(minute=0, second=0, microsecond=0)] = float(
                    item["temperature"]
                )
        keep_from = dt_util.start_of_local_day() - timedelta(days=1)
        self._pv_raw = {t: v for t, v in self._pv_raw.items() if t >= keep_from}
        self._outdoor_fc = {t: v for t, v in self._outdoor_fc.items() if t >= keep_from}

    def _pv_raw_total(self, t: datetime) -> float | None:
        values = self._pv_raw.get(quarter_start(t))
        return sum(values.values()) if values is not None else None

    def _pv_data(self, now: datetime, p_pv: float | None) -> dict[str, Any]:
        today = dt_util.as_local(now).date()
        raw_now = self._pv_raw_total(now)
        if p_pv is not None and raw_now is not None and self._last_cycle is not None:
            hours = min((now - self._last_cycle).total_seconds(), 60) / 3600
            self.calibration.update(today, hours, p_pv, raw_now)
        k = self.calibration.factor(today)

        def day_kwh(day) -> float | None:
            rows = [sum(v.values()) for t, v in self._pv_raw.items() if dt_util.as_local(t).date() == day]
            return round(sum(rows) * k * 0.25 / 1000, 2) if rows else None

        per_array: dict[str, float] = {}
        for t, values in self._pv_raw.items():
            if dt_util.as_local(t).date() == today:
                for name, w in values.items():
                    per_array[name] = per_array.get(name, 0.0) + w * k * 0.25 / 1000
        start = dt_util.start_of_local_day()
        return {
            "pv_now_w": raw_now * k if raw_now is not None else None,
            "pv_today_kwh": day_kwh(today),
            "pv_tomorrow_kwh": day_kwh(today + timedelta(days=1)),
            "pv_today_per_array": {name: round(v, 2) for name, v in per_array.items()},
            "pv_forecast": [
                {"start": t.isoformat(), "w": round(sum(v.values()) * k)}
                for t, v in sorted(self._pv_raw.items())
                if t >= start
            ],
            "pv_k": round(k, 3),
            "weather_entity": self._weather_entity(),
        }

    # --- charge planning (5.4, F13) ---

    def _session(self, amtron: AmtronReading | None) -> float | None:
        """kWh charged since the car was plugged in (AMTRON energy register)."""
        if amtron is None:
            return self._session_kwh
        if amtron.state not in (STATE_CONNECTED, STATE_CHARGING):
            if (
                self._session_base_kwh is not None
                and self.settings.mode == MODE_PLAN
                and self.settings.plan_mode == PLAN_ONCE
                and (self._session_kwh or 0) > 0.1
            ):
                self._set_mode(MODE_PV)  # "eenmalig" ends with the session
            self._session_base_kwh = self._session_kwh = None
            return None
        if amtron.energy_kwh is None:
            return self._session_kwh
        if self._session_base_kwh is None or amtron.energy_kwh < self._session_base_kwh:
            self._session_base_kwh = amtron.energy_kwh
        self._session_kwh = amtron.energy_kwh - self._session_base_kwh
        return self._session_kwh

    def _set_mode(self, mode: str) -> None:
        _LOGGER.info("Laadmodus: %s -> %s", self.settings.mode, mode)
        self.settings.mode = mode
        self.notify_settings()

    @callback
    def notify_settings(self) -> None:
        for listener in self.settings_listeners:
            listener()

    def _departure(self, now: datetime, s: Settings | None = None) -> datetime:
        departure = (s or self.settings).departure
        local = dt_util.as_local(now)
        dep = local.replace(hour=departure.hour, minute=departure.minute, second=0, microsecond=0)
        return dep if dep > local else dep + timedelta(days=1)

    def _quarters(self, now: datetime) -> list[Quarter]:
        tariffs = self.settings.tariffs
        k = self.calibration.factor(dt_util.as_local(now).date())
        first = quarter_start(now)
        out: list[Quarter] = []
        for slot in self._slots:
            price = consumption_price(slot, tariffs)
            t = slot.start
            while t < slot.end:
                if t >= first:
                    out.append(Quarter(t, price, (self._pv_raw_total(t) or 0.0) * k, self.house.expected(t)))
                t += QUARTER
        return out

    def _plan(
        self,
        now: datetime,
        limit_kw: float,
        connected: bool,
        session: float | None,
        s: Settings | None = None,
    ) -> ChargePlan | None:
        s = s or self.settings
        if self.amtron is None or s.mode != MODE_PLAN:
            return None
        quarters = self._quarters(now)
        if not quarters:
            return None  # FS-02: no prices, the manual mode applies
        need = s.target_kwh * 1000 - ((session or 0.0) * 1000 if connected else 0.0)
        return plan_charge(
            s.plan_mode,
            quarters,
            now,
            self._departure(now, s),
            need,
            budget_w=limit_kw * 1000 * (1 - s.margin_pct / 100),
            p_min_w=VOLTAGE * s.min_a,
            p_max_w=3 * VOLTAGE * max(s.min_a, s.max_a),
        )

    def _charge_mode(
        self, now: datetime, connected: bool, session: float | None, plan: ChargePlan | None
    ) -> tuple[str, dict[str, str], float]:
        """Resolve laadmodus "planning" to zon/snel per quarter; returns the mode, reason renames and grid share."""
        s = self.settings
        share = s.grid_share_pct / 100
        if s.mode != MODE_PLAN:
            self._plan_lock = None
            return s.mode, {}, share
        if plan is None or not connected:
            self._plan_lock = None
            return MODE_PV, {}, share  # FS-02: without prices only sun charging
        if (session or 0.0) < s.buffer_kwh:
            return MODE_FAST, {REASON_FAST: REASON_BUFFER}, share  # LP-02
        if plan.need_wh <= 0:
            self._plan_lock = None
            return MODE_PV, {REASON_WAIT_SUN: REASON_TARGET}, 0.0  # extra only from real surplus
        current = quarter_start(now)
        if self._plan_lock == current or plan.in_grid_quarter(now):
            self._plan_lock = current  # a started quarter is finished, even if the plan shifts
            return MODE_FAST, {REASON_FAST: REASON_PLANNED}, share
        self._plan_lock = None
        wait = REASON_WAIT_TARIFF if plan.next_grid(now) is not None else REASON_WAIT_SUN
        return MODE_PV, {REASON_WAIT_SUN: wait}, share

    def _explain(
        self,
        now: datetime,
        s: Settings,
        limit_kw: float,
        connected: bool,
        session: float | None,
        plan: ChargePlan | None,
        price_now: float | None,
        reason: str | None,
    ) -> Explanation:
        return explain(
            ExplainInput(
                now=now,
                tz=dt_util.get_default_time_zone(),
                mode=s.mode,
                plan_mode=s.plan_mode,
                connected=connected,
                session_kwh=session,
                target_km=s.target_km,
                kwh_per_km=s.kwh_per_km,
                car=CARS.get(s.car, CARS[DEFAULT_CAR])[0],
                consumption=s.car_consumption,
                buffer_km=s.buffer_km,
                grid_share_pct=s.grid_share_pct,
                limit_kw=limit_kw,
                margin_pct=s.margin_pct,
                min_a=int(s.min_a),
                max_a=int(max(s.min_a, s.max_a)),
                month_peak_kw=self.peak.month_peak_kw,
                price_now=price_now,
                plan=plan,
                house_w=self.house.expected,
                reason=reason,
            )
        )

    def simulate(self, overrides: dict[str, Any]) -> dict[str, Any]:
        """What-if for energiebeheer.simuleer: the car plugged in now, nothing is sent to the charger."""
        s = replace(self.settings, **overrides)
        now = dt_util.utcnow()
        limit_kw = effective_limit_kw(s.limit_kw, self.peak.month_peak_kw, s.dynamic)
        session = self._session_kwh or 0.0
        plan = self._plan(now, limit_kw, True, session, s)
        price_now = self.data.price_now if self.data else None
        result = self._explain(now, s, limit_kw, True, session, plan, price_now, None)
        response: dict[str, Any] = {
            "samenvatting": result.summary,
            "uitleg": result.text,
            "laadmodus": s.mode,
            "auto": CARS.get(s.car, CARS[DEFAULT_CAR])[0],
            "verbruik": s.car_consumption,
            "laaddoel_km": s.target_km,
            "laaddoel_kwh": round(s.target_kwh, 2),
        }
        if plan is not None:
            response["plan"] = {
                "planning": s.plan_mode,
                "vertrek": plan.departure.isoformat(),
                "nodig_kwh": round(plan.need_wh / 1000, 2),
                "zon_kwh": round(plan.solar_wh / 1000, 2),
                "net_kwh": round(plan.grid_wh / 1000, 2),
                "verwachte_kost_eur": round(plan.cost_eur, 2),
                "haalbaar": plan.feasible,
                "kwartieren": [q.isoformat() for q in plan.grid],
            }
        return response

    # --- charger control (5.3, 5.5) ---

    async def _control(
        self,
        now: datetime,
        amtron: AmtronReading | None,
        p_net: float | None,
        p_surplus: float | None,
        allowed: float | None,
        mode: str,
        reasons: dict[str, str],
        grid_share: float,
    ) -> ChargeCommand | None:
        if self.amtron is None or amtron is None:
            return None
        self._first_cycle = self._first_cycle or now
        if (now - self._first_cycle).total_seconds() < CHARGER_WARMUP:
            # the first readings after a restart are incomplete; the charger keeps its last current meanwhile
            return None
        s = self.settings
        cmd = self.controller.step(
            now,
            ChargeInputs(
                mode=mode,
                connected=amtron.state in (STATE_CONNECTED, STATE_CHARGING),
                grid_ok=p_net is not None,
                surplus_w=p_surplus or 0.0,
                allowed_w=allowed or 0.0,
                min_a=int(s.min_a),
                max_a=int(max(s.min_a, s.max_a)),
                grid_share=grid_share,
                charge_w=amtron.power_w or 0.0,
                grid_over=self._grid_over,
            ),
        )
        if cmd.reason in reasons:
            cmd = replace(cmd, reason=reasons[cmd.reason])
        previous = self._logged
        if previous is None or (cmd.current_a, cmd.phases, cmd.reason) != (
            previous.current_a,
            previous.phases,
            previous.reason,
        ):
            _LOGGER.info(
                "Laadpaal: %s A, %s fase(n), %.0f W, reden %s",
                cmd.current_a,
                cmd.phases,
                cmd.target_w,
                cmd.reason,
            )
        self._logged = cmd
        if not self.controls_ready:
            return cmd
        try:
            if amtron.safe_current_a is not None and amtron.safe_current_a != CHARGER_SAFE_CURRENT:
                _LOGGER.info(
                    "Laadpaal: veilige stroom bij verbindingsverlies %s A -> %s A",
                    amtron.safe_current_a,
                    CHARGER_SAFE_CURRENT,
                )
                await self.amtron.set_safe_current(CHARGER_SAFE_CURRENT)
            if cmd.current_a > 0 and cmd.phases != self._written_phases:
                await self.amtron.set_phases(cmd.phases)
                self._written_phases = cmd.phases
            stale = self._written_at is None or (now - self._written_at).total_seconds() >= CHARGER_KEEPALIVE
            if cmd.current_a != self._written_current or stale:
                await self.amtron.set_current(cmd.current_a)
                self._written_current = cmd.current_a
                self._written_at = now
        except ModbusError as err:
            _LOGGER.warning("Laadpaal niet aangestuurd: %s", err)
            self._written_current = self._written_phases = None
        return cmd

    # --- Niko setback during expensive blocks (5.9, F15) ---

    # --- warm water (5.8) ---

    async def async_sww_charge(self, target: float, kind: str = KIND_MANUAL) -> None:
        """Start a DHW charge to target (raises HomeAssistantError when the gateway refuses)."""
        assert self.eebus is not None
        await self.eebus.async_dhw_charge(target)
        self.sww_state.started(kind, target, dt_util.utcnow(), dt_util.get_default_time_zone())
        self._save_now()

    def _sww_slots(self, now: datetime) -> list[SwwSlot]:
        tariffs = self.settings.tariffs
        k = self.calibration.factor(dt_util.as_local(now).date())
        first = quarter_start(now)
        out: list[SwwSlot] = []
        for slot in self._slots:
            price, injection = consumption_price(slot, tariffs), injection_price(slot, tariffs)
            t = slot.start
            while t < slot.end:
                if t >= first:
                    hour = dt_util.as_utc(t).replace(minute=0, second=0, microsecond=0)
                    out.append(
                        SwwSlot(
                            t,
                            price,
                            injection,
                            (self._pv_raw_total(t) or 0.0) * k,
                            self.house.expected(t),
                            self._outdoor_fc.get(hour),
                        )
                    )
                t += QUARTER
        return out

    async def _sww_control(
        self, now: datetime, p_surplus: float | None, p_pv: float | None = None
    ) -> SwwPlan | None:
        link = self.eebus
        if link is None or link.client is None or not link.client.fresh or not self.controls_ready:
            return None  # never plan on old values
        remote = link.client.remote
        status = (remote.dhw_overrun() or {}).get("status")
        charging = status in ("active", "running")
        s = self.settings
        temp = remote.measurement("DHWCircuit", ("dhwTemperature",), "temperature")[0]
        outdoor = remote.measurement("TemperatureSensor", ("outsideAirTemperature",), "temperature")[0]
        power = remote.measurement("HeatPumpAppliance", ("acPowerTotal",), "power")[0]
        if (measured := self.sww_state.meter.update(now, charging, temp, power, outdoor)) is not None:
            cop, heat, used, t_out = measured
            self.sww_state.cop.add(now, t_out, cop, heat, used)
            _LOGGER.info("Warm water: COP %.2f (%.2f kWh warmte / %.2f kWh stroom, %s °C)", cop, heat, used, t_out)
            self._save_now()
        if not charging and self.sww_state.current_kind is not None and self.sww_state.last_start is not None:
            if now - self.sww_state.last_start > timedelta(minutes=2):
                await self._sww_restore_setpoint(s.sww_default_temp)
        plan = plan_sww(
            SwwInput(
                now=now,
                tz=dt_util.get_default_time_zone(),
                strategy=s.sww_strategy,
                temp=temp,
                charging=charging,
                default_temp=s.sww_default_temp,
                solar_temp=s.sww_solar_temp,
                min_temp=s.sww_min_temp,
                threshold_w=s.sww_solar_threshold_kw * 1000,
                recharge_margin=s.sww_recharge_margin,
                # the car's power counts (boiler before car), but only as far as the panels deliver it
                surplus_w=min(p_surplus, p_pv or 0.0) if p_surplus is not None else None,
                slots=self._sww_slots(now),
                outdoor_now=outdoor,
            ),
            self.sww_state,
        )
        if plan.start_kind and plan.start_target is not None:
            try:
                await self.async_sww_charge(plan.start_target, plan.start_kind)
                _LOGGER.info("Warm water: %s-lading gestart naar %s °C", plan.start_kind, plan.start_target)
            except HomeAssistantError as err:
                _LOGGER.warning("Warm water: %s-lading niet gestart: %s", plan.start_kind, err)
                self.sww_state.last_start = now  # retry after the cooldown
        return plan

    async def _sww_restore_setpoint(self, default: float) -> None:
        """SW-02: after a charge the Vaillant's DHW setpoint goes back to the default temperature."""
        assert self.eebus is not None and self.eebus.client is not None
        self.sww_state.current_kind = self.sww_state.current_target = None
        self._save_now()
        if (self.eebus.client.remote.dhw_setpoint() or {}).get("value") == default:
            return
        try:
            await self.eebus.client.set_dhw_setpoint(default)
        except Exception as err:  # noqa: BLE001 - next charge sets it again
            _LOGGER.warning("Warm water: doeltemperatuur niet teruggezet: %s", err)

    def _niko_blocks(self, now: datetime) -> list[Block]:
        s = self.settings
        today = dt_util.as_local(now).date()
        slots = [
            (slot.start, slot.end, consumption_price(slot, s.tariffs))
            for slot in self._slots
            if dt_util.as_local(slot.start).date() == today
        ]
        return expensive_blocks(
            slots, s.niko_top_pct, s.niko_threshold, timedelta(minutes=s.niko_min_minutes), int(s.niko_max_blocks)
        )

    def _niko_thermostats(self) -> list[tuple[str, str | None]]:
        """Niko climate entities (minus exclusions, NK-06) with the overrule switch of the same device."""
        registry = er.async_get(self.hass)
        result = []
        for entry in registry.entities.values():
            if entry.domain != "climate" or entry.platform != NIKO_PLATFORM or entry.disabled_by:
                continue
            if entry.entity_id in self._niko_exclude:
                continue
            overrule = None
            if entry.device_id:
                overrule = next(
                    (
                        e.entity_id
                        for e in er.async_entries_for_device(registry, entry.device_id)
                        if e.domain == "switch" and e.entity_id.endswith("_overrule_active")
                    ),
                    None,
                )
            result.append((entry.entity_id, overrule))
        return result

    async def _set_temperature(self, entity_id: str, temperature: float) -> None:
        await self.hass.services.async_call(
            "climate", "set_temperature", {"entity_id": entity_id, "temperature": temperature}, blocking=True
        )

    async def _niko_restore(self, entity_id: str, entry: dict[str, Any]) -> None:
        """NK-04/05: only when the setpoint is still ours. Ending the overrule returns to the Niko program."""
        state = self.hass.states.get(entity_id)
        if state is None or entry["manual"]:
            return
        current = state.attributes.get("temperature")
        if current is None or abs(float(current) - entry["set"]) > 0.01:
            _LOGGER.info("Niko: %s handmatig gewijzigd, niet hersteld", entity_id)
            return
        if entry.get("overrule"):
            await self.hass.services.async_call(
                "switch", "turn_off", {"entity_id": entry["overrule"]}, blocking=True
            )
        else:
            await self._set_temperature(entity_id, entry["orig"])
        _LOGGER.info("Niko: %s hersteld naar %.1f °C", entity_id, entry["orig"])

    async def _niko_control(self, now: datetime) -> tuple[str, list[Block]]:
        s = self.settings
        blocks = self._niko_blocks(now)
        active = s.niko_mode == NIKO_AUTO and any(b.start <= now < b.end for b in blocks)
        state = NIKO_STATE_OFF if s.niko_mode != NIKO_AUTO else NIKO_STATE_ACTIVE if active else NIKO_STATE_WAIT
        if not self.controls_ready or (not active and not self._niko):
            return state, blocks
        changed = False
        try:
            if active:
                block = next(b for b in blocks if b.start <= now < b.end)
                changed = await self._niko_lower(now, block)
            else:
                for entity_id, entry in list(self._niko.items()):
                    await self._niko_restore(entity_id, entry)
                    del self._niko[entity_id]
                    changed = True
        except HomeAssistantError as err:
            _LOGGER.warning("Niko-thermostaat niet aangestuurd: %s", err)
        if changed:
            self._store.async_delay_save(self._state_to_save, 5)
        return state, blocks

    async def _niko_lower(self, now: datetime, block: Block) -> bool:
        s = self.settings
        changed = False
        for entity_id, overrule in self._niko_thermostats():
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            temp = state.attributes.get("temperature")
            preset = state.attributes.get("preset_mode")
            overrule_on = overrule is not None and self.hass.states.is_state(overrule, "on")
            entry = self._niko.get(entity_id)
            if entry is not None:
                if entry["manual"] or now.timestamp() - entry["at"] < 60:
                    continue
                if preset != "comfort" or (overrule_on and temp is not None and abs(float(temp) - entry["set"]) > 0.01):
                    entry["manual"] = True  # NK-05: the user took over
                    changed = True
                    _LOGGER.info("Niko: %s handmatig aangepast tijdens dure periode", entity_id)
                elif overrule is not None and not overrule_on:
                    await self._set_temperature(entity_id, entry["set"])  # Niko overrule (240 min) expired
                    entry["at"] = now.timestamp()
                continue
            # Only "day" (comfort) without a running overrule; Niko's hvac state is the heat demand, not on/off.
            if preset != "comfort" or temp is None or overrule_on:
                continue
            target = setback_target(float(temp), s.niko_delta, s.niko_min_temp)
            if target >= float(temp) - 0.01:
                continue
            await self._set_temperature(entity_id, target)
            self._niko[entity_id] = {
                "orig": float(temp),
                "set": target,
                "manual": False,
                "overrule": overrule,
                "at": now.timestamp(),
            }
            changed = True
            _LOGGER.info(
                "Niko: %s %.1f -> %.1f °C tot %s",
                entity_id,
                float(temp),
                target,
                dt_util.as_local(block.end).strftime("%H:%M"),
            )
        return changed
