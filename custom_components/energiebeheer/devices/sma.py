"""SMA Sunny Boy via Modbus TCP (SMA Modbus profile, as in evcc template sma-inverter-modbus)."""

from __future__ import annotations

from dataclasses import dataclass

from ..modbus import ModbusTcpClient, s32, u64

REG_TOTAL_POWER = 30775  # GridMs.TotW, S32, W, input register
REG_TOTAL_YIELD = 30513  # Metering.TotWhOut, U64, Wh

NAN_S32 = -0x80000000
NAN_U64 = 0xFFFFFFFFFFFFFFFF


@dataclass
class SmaReading:
    power_w: float
    energy_kwh: float | None


class SmaInverter:
    def __init__(self, client: ModbusTcpClient) -> None:
        self.client = client

    async def read(self) -> SmaReading:
        power = s32(await self.client.read_input(REG_TOTAL_POWER, 2))
        energy = u64(await self.client.read_holding(REG_TOTAL_YIELD, 4))
        return SmaReading(
            # NaN is reported at night or during start-up: no production.
            power_w=0.0 if power == NAN_S32 else float(max(power, 0)),
            energy_kwh=None if energy == NAN_U64 else energy / 1000,
        )
