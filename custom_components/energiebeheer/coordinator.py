"""Coordinator: reads all sources, computes F1-F9, fetches prices and drives the charger."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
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
    CHARGER_KEEPALIVE,
    DATA_FRANK_AUTH,
    DATA_FRANK_REFRESH,
    DATA_FRANK_SITE,
    DEFAULT_AMTRON_UNIT,
    DEFAULT_MAIN_FUSE,
    DEFAULT_MODBUS_PORT,
    DEFAULT_PEAK_LIMIT_KW,
    DEFAULT_PEAK_MARGIN_PCT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SMA_UNIT,
    DEFAULT_STALE_TIMEOUT,
    DOMAIN,
    PRICE_REFRESH,
    PRICE_RETRY,
    PRICE_SOURCE_CUSTOMER,
    PRICE_SOURCE_PUBLIC,
    SOURCE_AMTRON,
    SOURCE_APS,
    SOURCE_SMA,
    STORAGE_VERSION,
)
from .devices.amtron import STATE_CHARGING, STATE_CONNECTED, AmtronCharger, AmtronReading
from .devices.apsystems import ApsReading, ApsystemsEz1
from .devices.sma import SmaInverter, SmaReading
from .frank import FrankAuthError, FrankClient, FrankError, FrankTokens
from .logic.charge import MODE_FAST, ChargeCommand, ChargeController, ChargeInputs
from .logic.energy import RiemannCounter
from .logic.peak import (
    PeakTracker,
    allowed_charge_power_w,
    budget_wh,
    charge_power_cap_w,
    effective_limit_kw,
    fuse_charge_current_a,
)
from .logic.prices import (
    PriceSlot,
    Tariffs,
    advice,
    cheapest_window,
    consumption_price,
    injection_price,
    slot_at,
)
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
    dry_run: bool = True
    tariffs: Tariffs = field(default_factory=Tariffs)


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
    advice: str | None = None
    charge: ChargeCommand | None = None
    dry_run: bool = True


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
        self._written_current: int | None = None
        self._written_phases: int | None = None
        self._written_at: datetime | None = None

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
        if self._price_task and not self._price_task.done():
            self._price_task.cancel()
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
        self._maybe_fetch_prices(now)
        price_data = self._price_data(now, p_surplus)
        charge = await self._control(now, amtron, p_net, p_surplus, allowed)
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
            dry_run=self.settings.dry_run,
            **price_data,
        )

    # --- prices (TR-01, TR-05..07) ---

    def _maybe_fetch_prices(self, now: datetime) -> None:
        if self._price_task is not None and not self._price_task.done():
            return
        if self._price_fetched is not None:
            age = (now - self._price_fetched).total_seconds()
            local = dt_util.as_local(now)
            tomorrow = local.date() + timedelta(days=1)
            missing_tomorrow = local.time() >= time(13, 0) and not any(
                dt_util.as_local(s.start).date() == tomorrow for s in self._slots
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
            "advice": advice(slots, now, tariffs, surplus_w),
        }

    # --- charger control (5.3, 5.5) ---

    async def _control(
        self,
        now: datetime,
        amtron: AmtronReading | None,
        p_net: float | None,
        p_surplus: float | None,
        allowed: float | None,
    ) -> ChargeCommand | None:
        if self.amtron is None or amtron is None:
            return None
        s = self.settings
        previous = self.controller.last
        cmd = self.controller.step(
            now,
            ChargeInputs(
                mode=s.mode,
                connected=amtron.state in (STATE_CONNECTED, STATE_CHARGING),
                grid_ok=p_net is not None,
                surplus_w=p_surplus or 0.0,
                allowed_w=allowed or 0.0,
                min_a=int(s.min_a),
                max_a=int(max(s.min_a, s.max_a)),
            ),
        )
        if previous is None or (cmd.current_a, cmd.phases, cmd.reason) != (
            previous.current_a,
            previous.phases,
            previous.reason,
        ):
            _LOGGER.info(
                "%sLaadpaal: %s A, %s fase(n), %.0f W, reden %s",
                "[simulatie] " if s.dry_run else "",
                cmd.current_a,
                cmd.phases,
                cmd.target_w,
                cmd.reason,
            )
        if s.dry_run:
            self._written_current = self._written_phases = None
            return cmd
        try:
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
