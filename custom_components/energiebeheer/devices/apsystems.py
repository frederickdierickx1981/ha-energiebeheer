"""APsystems EZ1 via its local HTTP API on port 8050 (as in evcc template apsystems-ez1)."""

from __future__ import annotations

from dataclasses import dataclass

import aiohttp
from yarl import URL

API_PORT = 8050


@dataclass
class ApsReading:
    power_w: float
    energy_kwh: float
    panel_power_w: tuple[float, float] = (0.0, 0.0)
    panel_energy_kwh: tuple[float, float] = (0.0, 0.0)


class ApsystemsEz1:
    def __init__(self, session: aiohttp.ClientSession, host: str) -> None:
        self._session = session
        self._url = URL.build(scheme="http", host=host, port=API_PORT, path="/getOutputData")

    async def read(self) -> ApsReading:
        async with self._session.get(self._url, timeout=aiohttp.ClientTimeout(total=5)) as resp:
            resp.raise_for_status()
            payload = await resp.json(content_type=None)
        data = payload.get("data") or {}
        p = (float(data.get("p1") or 0), float(data.get("p2") or 0))
        e = (float(data.get("te1") or 0), float(data.get("te2") or 0))
        return ApsReading(power_w=sum(p), energy_kwh=sum(e), panel_power_w=p, panel_energy_kwh=e)
