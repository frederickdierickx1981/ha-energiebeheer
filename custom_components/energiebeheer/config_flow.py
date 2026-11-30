"""Config and options flow."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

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
    DEFAULT_GRID_EXPORT,
    DEFAULT_GRID_IMPORT,
    DEFAULT_MAIN_FUSE,
    DEFAULT_MODBUS_PORT,
    DEFAULT_NIKO_PEAK,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SMA_UNIT,
    DEFAULT_STALE_TIMEOUT,
    DOMAIN,
)

_HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_HOST_KEYS = (CONF_SMA_HOST, CONF_APS_HOST, CONF_AMTRON_HOST)

_SENSOR = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
_TEXT = selector.TextSelector()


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
            vol.Required(CONF_MAIN_FUSE, default=cfg.get(CONF_MAIN_FUSE, DEFAULT_MAIN_FUSE)): _int(10, 125),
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
    if data[CONF_GRID_IMPORT] == data[CONF_GRID_EXPORT]:
        errors[CONF_GRID_EXPORT] = "same_entity"
    return data, errors


class EnergiebeheerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = _clean(user_input)
            if not errors:
                return self.async_create_entry(title="Energiebeheer", data=data)
        return self.async_show_form(step_id="user", data_schema=_schema(user_input or {}), errors=errors)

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
