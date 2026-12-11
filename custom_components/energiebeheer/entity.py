"""Shared entity helpers."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN, SOURCE_AMTRON, SOURCE_APS, SOURCE_SMA, SOURCE_VAILLANT

_DEVICES = {
    "main": ("Energiebeheer", None, None),
    SOURCE_SMA: ("SMA Sunny Boy", "SMA", "Sunny Boy 4000"),
    SOURCE_APS: ("APsystems EZ1", "APsystems", "EZ1"),
    SOURCE_AMTRON: ("Laadpaal", "Mennekes", "AMTRON 4You 510"),
    SOURCE_VAILLANT: ("Warmtepomp", "Vaillant", "aroTHERM plus (EEBUS)"),
}


def device_info(entry: ConfigEntry, device: str) -> DeviceInfo:
    name, manufacturer, model = _DEVICES[device]
    info = DeviceInfo(identifiers={(DOMAIN, f"{entry.entry_id}_{device}")}, name=name)
    if manufacturer:
        info["manufacturer"] = manufacturer
        info["model"] = model
    return info
