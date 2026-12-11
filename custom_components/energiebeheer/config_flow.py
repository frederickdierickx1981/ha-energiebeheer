"""Config and options flow."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_AMTRON_HOST,
    CONF_AMTRON_PORT,
    CONF_AMTRON_UNIT,
    CONF_EEBUS_HOST,
    CONF_EEBUS_PORT,
    CONF_EEBUS_SKI,
    CONF_APS_HOST,
    CONF_APS_PEAK,
    CONF_FRANK_EMAIL,
    CONF_FRANK_PASSWORD,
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
    DATA_FRANK_AUTH,
    DATA_FRANK_REFRESH,
    DATA_FRANK_SITE,
    DEFAULT_AMTRON_UNIT,
    DEFAULT_APS_PEAK,
    DEFAULT_EEBUS_PORT,
    DEFAULT_GRID_EXPORT,
    DEFAULT_GRID_IMPORT,
    DEFAULT_MAIN_FUSE,
    DEFAULT_MODBUS_PORT,
    DEFAULT_NIKO_PEAK,
    DEFAULT_PV_AZIMUTH,
    DEFAULT_PV_TILT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SMA_PEAK,
    DEFAULT_SMA_UNIT,
    DEFAULT_STALE_TIMEOUT,
    DOMAIN,
    NIKO_PLATFORM,
    WEATHER_PLATFORM,
)
from .eebus.cert import is_valid_ski, normalize_ski
from .frank import FrankAuthError, FrankClient, FrankError

_HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_HOST_KEYS = (CONF_SMA_HOST, CONF_APS_HOST, CONF_AMTRON_HOST, CONF_EEBUS_HOST)

_SENSOR = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
_WEATHER = selector.EntitySelector(selector.EntitySelectorConfig(domain="weather", integration=WEATHER_PLATFORM))
_THERMOSTATS = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="climate", integration=NIKO_PLATFORM, multiple=True)
)
_TEXT = selector.TextSelector()
_EMAIL = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL))
_PASSWORD = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))


def _frank_schema(required: bool) -> vol.Schema:
    key = vol.Required if required else vol.Optional
    return vol.Schema({key(CONF_FRANK_EMAIL): _EMAIL, key(CONF_FRANK_PASSWORD): _PASSWORD})


async def _frank_login(flow: ConfigFlow, email: str, password: str) -> tuple[dict[str, str], str | None]:
    """Return the token data for entry.data, or an error key. The password is not kept."""
    client = FrankClient(async_get_clientsession(flow.hass))
    try:
        tokens = await client.login(email.strip(), password)
        site = await client.site_reference(tokens.auth)
    except FrankAuthError:
        return {}, "invalid_auth"
    except FrankError:
        return {}, "cannot_connect"
    return {DATA_FRANK_AUTH: tokens.auth, DATA_FRANK_REFRESH: tokens.refresh, DATA_FRANK_SITE: site}, None


def _int(minimum: int, maximum: int) -> vol.All:
    return vol.All(vol.Coerce(int), vol.Range(min=minimum, max=maximum))


def _schema(cfg: dict[str, Any]) -> vol.Schema:
    def suggested(key: str, default: Any = None) -> dict[str, Any]:
        return {"suggested_value": cfg.get(key, default)}

    return vol.Schema(
        {
            vol.Required(CONF_GRID_IMPORT, default=cfg.get(CONF_GRID_IMPORT, DEFAULT_GRID_IMPORT)): _SENSOR,
            vol.Required(CONF_GRID_EXPORT, default=cfg.get(CONF_GRID_EXPORT, DEFAULT_GRID_EXPORT)): _SENSOR,
            vol.Optional(CONF_NIKO_PEAK, description=suggested(CONF_NIKO_PEAK, DEFAULT_NIKO_PEAK)): _SENSOR,
            vol.Optional(CONF_SMA_HOST, description=suggested(CONF_SMA_HOST)): _TEXT,
            vol.Required(CONF_SMA_PORT, default=cfg.get(CONF_SMA_PORT, DEFAULT_MODBUS_PORT)): _int(1, 65535),
            vol.Required(CONF_SMA_UNIT, default=cfg.get(CONF_SMA_UNIT, DEFAULT_SMA_UNIT)): _int(0, 255),
            vol.Optional(CONF_APS_HOST, description=suggested(CONF_APS_HOST)): _TEXT,
            vol.Optional(CONF_AMTRON_HOST, description=suggested(CONF_AMTRON_HOST)): _TEXT,
            vol.Required(CONF_AMTRON_PORT, default=cfg.get(CONF_AMTRON_PORT, DEFAULT_MODBUS_PORT)): _int(1, 65535),
            vol.Required(CONF_AMTRON_UNIT, default=cfg.get(CONF_AMTRON_UNIT, DEFAULT_AMTRON_UNIT)): _int(0, 255),
            vol.Optional(CONF_EEBUS_HOST, description=suggested(CONF_EEBUS_HOST)): _TEXT,
            vol.Required(CONF_EEBUS_PORT, default=cfg.get(CONF_EEBUS_PORT, DEFAULT_EEBUS_PORT)): _int(1, 65535),
            vol.Optional(CONF_EEBUS_SKI, description=suggested(CONF_EEBUS_SKI)): _TEXT,
            vol.Required(CONF_MAIN_FUSE, default=cfg.get(CONF_MAIN_FUSE, DEFAULT_MAIN_FUSE)): _int(10, 125),
            vol.Optional(CONF_WEATHER, description=suggested(CONF_WEATHER)): _WEATHER,
            vol.Required(CONF_SMA_PEAK, default=cfg.get(CONF_SMA_PEAK, DEFAULT_SMA_PEAK)): _int(0, 30000),
            vol.Required(CONF_APS_PEAK, default=cfg.get(CONF_APS_PEAK, DEFAULT_APS_PEAK)): _int(0, 30000),
            vol.Required(CONF_PV_TILT, default=cfg.get(CONF_PV_TILT, DEFAULT_PV_TILT)): _int(0, 90),
            vol.Required(CONF_PV_AZIMUTH, default=cfg.get(CONF_PV_AZIMUTH, DEFAULT_PV_AZIMUTH)): _int(0, 359),
            vol.Optional(CONF_NIKO_EXCLUDE, description=suggested(CONF_NIKO_EXCLUDE, [])): _THERMOSTATS,
            vol.Required(CONF_SCAN_INTERVAL, default=cfg.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)): _int(5, 60),
            vol.Required(CONF_STALE_TIMEOUT, default=cfg.get(CONF_STALE_TIMEOUT, DEFAULT_STALE_TIMEOUT)): _int(30, 3600),
        }
    )


def _clean(user_input: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    data = {k: v.strip() if isinstance(v, str) else v for k, v in user_input.items()}
    errors: dict[str, str] = {}
    for key in _HOST_KEYS:
        if not data.get(key):
            data.pop(key, None)
        elif not _HOST_RE.match(data[key]):
            errors[key] = "invalid_host"
    if data.get(CONF_EEBUS_SKI):
        if is_valid_ski(data[CONF_EEBUS_SKI]):
            data[CONF_EEBUS_SKI] = normalize_ski(data[CONF_EEBUS_SKI])
        else:
            errors[CONF_EEBUS_SKI] = "invalid_ski"
    else:
        data.pop(CONF_EEBUS_SKI, None)
    if data.get(CONF_EEBUS_HOST) and not data.get(CONF_EEBUS_SKI):
        errors[CONF_EEBUS_SKI] = "invalid_ski"
    if not data.get(CONF_WEATHER):
        data.pop(CONF_WEATHER, None)
    if data[CONF_GRID_IMPORT] == data[CONF_GRID_EXPORT]:
        errors[CONF_GRID_EXPORT] = "same_entity"
    return data, errors


class EnergiebeheerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = _clean(user_input)
            if not errors:
                self._data = data
                return await self.async_step_frank()
        return self.async_show_form(step_id="user", data_schema=_schema(user_input or {}), errors=errors)

    async def async_step_frank(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Optional: leave empty to use the public Belgian prices."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input.get(CONF_FRANK_EMAIL, "").strip()
            password = user_input.get(CONF_FRANK_PASSWORD, "")
            if not email and not password:
                return self.async_create_entry(title="Energiebeheer", data=self._data)
            tokens, error = await _frank_login(self, email, password)
            if error is None:
                return self.async_create_entry(title="Energiebeheer", data={**self._data, **tokens})
            errors["base"] = error
        return self.async_show_form(step_id="frank", data_schema=_frank_schema(False), errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            tokens, error = await _frank_login(
                self, user_input[CONF_FRANK_EMAIL], user_input[CONF_FRANK_PASSWORD]
            )
            if error is None:
                return self.async_update_and_abort(self._get_reauth_entry(), data_updates=tokens)
            errors["base"] = error
        return self.async_show_form(step_id="reauth_confirm", data_schema=_frank_schema(True), errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return EnergiebeheerOptionsFlow()


class EnergiebeheerOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = _clean(user_input)
            if not errors:
                return self.async_create_entry(data=data)
        current = user_input or dict(self.config_entry.options or self.config_entry.data)
        return self.async_show_form(step_id="init", data_schema=_schema(current), errors=errors)
