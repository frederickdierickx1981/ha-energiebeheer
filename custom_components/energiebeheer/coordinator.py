"""Coordinator: reads all sources, computes F1-F6 and tracks the quarter peak."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfPower
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_AMTRON_HOST,
    CONF_AMTRON_PORT,
    CONF_AMTRON_UNIT,
    CONF_APS_HOST,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_MAIN_FUSE,
    CONF_NIKO_PEAK,
    CONF_SCAN_INTERVAL,
    CONF_SMA_HOST,
    CONF_SMA_PORT,
    CONF_SMA_UNIT,
    CONF_STALE_TIMEOUT,
    DEFAULT_AMTRON_UNIT,
    DEFAULT_MAIN_FUSE,
    DEFAULT_MODBUS_PORT,
    DEFAULT_PEAK_LIMIT_KW,
    DEFAULT_PEAK_MARGIN_PCT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SMA_UNIT,
    DEFAULT_STALE_TIMEOUT,
    DOMAIN,
    SOURCE_AMTRON,
    SOURCE_APS,
    SOURCE_SMA,
    STORAGE_VERSION,
)
from .devices.amtron import AmtronCharger, AmtronReading
from .devices.apsystems import ApsReading, ApsystemsEz1
from .devices.sma import SmaInverter, SmaReading
from .logic.energy import RiemannCounter
from .logic.peak import (
    PeakTracker,
    allowed_charge_power_w,
    budget_wh,
    charge_power_cap_w,
    effective_limit_kw,
    fuse_charge_current_a,
)
from .modbus import ModbusTcpClient

_LOGGER = logging.getLogger(__name__)


def entry_config(entry: ConfigEntry) -> dict[str, Any]:
    """Options replace the initial data completely once they exist."""
    return dict(entry.options) if entry.options else dict(entry.data)


@dataclass
class PeakSettings:
    limit_kw: float = DEFAULT_PEAK_LIMIT_KW
    margin_pct: float = DEFAULT_PEAK_MARGIN_PCT
    dynamic: bool = False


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
        self.settings = PeakSettings()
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
        self._unsub_grid: Any = None
        self._reachable: dict[str, bool] = {}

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

    async def async_load_state(self) -> None:
        """Restore persisted state (FS-04) and start listening to the grid sensors."""
        if stored := await self._store.async_load():
            self.peak.restore(stored.get("peak") or {})
            self.import_counter.restore(stored.get("import_kwh", 0.0))
            self.export_counter.restore(stored.get("export_kwh", 0.0))
            self.device_energy_kwh = {k: float(v) for k, v in (stored.get("device_energy_kwh") or {}).items()}
        self._unsub_grid = async_track_state_change_event(
            self.hass, [self._grid_import, self._grid_export], self._handle_grid_event
        )

    async def async_close(self) -> None:
        if self._unsub_grid:
            self._unsub_grid()
            self._unsub_grid = None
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
            self._store.async_delay_save(self._state_to_save, 30)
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
        return reading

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
                limit_kw, self.settings.margin_pct, self.peak.energy_wh, rest_s, p_net, p_charge
            )  # F5
            fuse = fuse_charge_current_a(p_net, p_charge, self._fuse_a)  # F6
            allowed = charge_power_cap_w(peak_room, fuse)

        self._store.async_delay_save(self._state_to_save, 60)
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
        )
