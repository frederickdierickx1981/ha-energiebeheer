"""EEBUS link to the Vaillant gateway (5.7): certificate, mDNS announcement and the SHIP connection."""

from __future__ import annotations

from collections.abc import Callable
import logging
import socket
from typing import Any

from zeroconf.asyncio import AsyncServiceInfo

from homeassistant.components import zeroconf
from homeassistant.components.network import async_get_source_ip
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .const import EEBUS_LOCAL_PORT, EEBUS_STORAGE_KEY
from .eebus.cert import create_certificate, normalize_ski, ski_from_pem, ssl_context
from .eebus.ship import PATH, EebusClient, ShipError

_LOGGER = logging.getLogger(__name__)

BRAND = "Energiebeheer"
MODEL = "HomeAssistant"
SERVICE_TYPE = "_ship._tcp.local."


class EebusLink:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, host: str, port: int, remote_ski: str) -> None:
        self.hass = hass
        self.entry = entry
        self.host = host
        self.port = port
        self.remote_ski = normalize_ski(remote_ski)
        self.local_ski: str | None = None
        self.client: EebusClient | None = None
        self._store: Store[dict[str, Any]] = Store(hass, 1, EEBUS_STORAGE_KEY, private=True)
        self._service: AsyncServiceInfo | None = None
        self._task: Any = None
        self._listeners: list[Callable[[], None]] = []

    @callback
    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _changed(self) -> None:
        for listener in list(self._listeners):
            listener()

    async def _certificate(self) -> tuple[str, str]:
        stored = await self._store.async_load() or {}
        if stored.get("cert") and stored.get("key"):
            return stored["cert"], stored["key"]
        cert_pem, key_pem = await self.hass.async_add_executor_job(create_certificate, "Energiebeheer-HA")
        await self._store.async_save({"cert": cert_pem, "key": key_pem})
        _LOGGER.info("EEBUS: nieuw certificaat aangemaakt (SKI %s)", ski_from_pem(cert_pem))
        return cert_pem, key_pem

    async def async_start(self) -> None:
        cert_pem, key_pem = await self._certificate()
        self.local_ski = ski_from_pem(cert_pem)
        ship_id = f"{BRAND}-{MODEL}-{self.local_ski[:8]}"
        ctx = await self.hass.async_add_executor_job(ssl_context, cert_pem, key_pem)
        await self._announce(ship_id)
        self.client = EebusClient(
            async_get_clientsession(self.hass), self.host, self.port, self.remote_ski, ctx, ship_id, self._changed
        )
        self._task = self.entry.async_create_background_task(
            self.hass, self.client.run(), f"energiebeheer eebus {self.host}"
        )

    async def async_dhw_charge(self, target: float) -> None:
        """Start a one-time DHW charge with target as the DHW setpoint."""
        client = self.client
        if client is None or client.conn is None:
            raise HomeAssistantError("Niet verbonden met de Vaillant-gateway")
        try:
            setpoint = client.remote.dhw_setpoint()
            if setpoint is None or setpoint.get("value") != target:
                await client.set_dhw_setpoint(target)
            await client.start_dhw_charge()
        except ShipError as err:
            raise HomeAssistantError(f"Warmwaterlading niet gestart: {err}") from err
        _LOGGER.info("EEBUS: warmwaterlading gestart naar %s °C", target)

    async def _announce(self, ship_id: str) -> None:
        """SHIP 7.3.2: be visible in the myVAILLANT app under EEBUS → available devices."""
        assert self.local_ski
        ip = await async_get_source_ip(self.hass, target_ip=self.host)
        self._service = AsyncServiceInfo(
            SERVICE_TYPE,
            f"{BRAND}-{self.local_ski[:8]}.{SERVICE_TYPE}",
            addresses=[socket.inet_aton(ip)],
            port=EEBUS_LOCAL_PORT,
            properties={
                "txtvers": "1",
                "path": PATH,
                "id": ship_id,
                "ski": self.local_ski,
                "brand": BRAND,
                "model": MODEL,
                "type": "EnergyManagementSystem",
                "register": "false",
            },
            server=f"energiebeheer-{self.local_ski[:8]}.local.",
        )
        aiozc = await zeroconf.async_get_async_instance(self.hass)
        await aiozc.async_register_service(self._service, allow_name_change=True)

    async def async_stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self.client is not None:
            await self.client.close()
        if self._service is not None:
            aiozc = await zeroconf.async_get_async_instance(self.hass)
            await aiozc.async_unregister_service(self._service)
            self._service = None
