"""Mennekes AMTRON 4You (Bender CC612/613 controller), Modbus TCP.

Register addresses follow the Bender/Mennekes Modbus TCP server documentation
(the same registers evcc uses). Registers 720/730/740 are never read: the
4You firmware closes the connection on access to them.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..modbus import ModbusExceptionResponse, ModbusTcpClient, u16, u32

REG_CP_STATE = 122  # control pilot state: 1=A, 2=B, 3/4=C, 5=E, 6=F
REG_SAFE_CURRENT = 131  # A, used when the Modbus master stops communicating
REG_CURRENTS = 212  # 3 x U32, mA
REG_TOTAL_ENERGY = 218  # U32, Wh
REG_ACTIVE_POWER = 220  # U32, W
REG_HEMS_CURRENT_LIMIT = 1000  # A
REG_HEMS_POWER_LIMIT = 1002  # W, <= 3725 means 1 phase

POWER_LIMIT_1P = 3725
POWER_LIMIT_3P = 0xFFFF

STATE_DISCONNECTED = "niet_aangesloten"
STATE_CONNECTED = "aangesloten"
STATE_CHARGING = "laden"
STATE_ERROR = "fout"
STATES = [STATE_DISCONNECTED, STATE_CONNECTED, STATE_CHARGING, STATE_ERROR]

_CP_STATES = {1: STATE_DISCONNECTED, 2: STATE_CONNECTED, 3: STATE_CHARGING, 4: STATE_CHARGING}


def _meter(b: bytes) -> int | None:
    """32-bit meter value; the highest bit marks 'not available'."""
    value = u32(b)
    return value if value < 1 << 31 else None


@dataclass
class AmtronReading:
    state: str
    power_w: float
    energy_kwh: float | None
    currents_a: tuple[float | None, float | None, float | None]
    current_limit_a: int | None
    phases_setting: int | None
    safe_current_a: int | None = None

    @property
    def active_phases(self) -> int:
        return sum(1 for c in self.currents_a if c is not None and c > 1.0)


class AmtronCharger:
    def __init__(self, client: ModbusTcpClient) -> None:
        self.client = client

    async def set_current(self, current_a: int) -> None:
        """0 A pauses charging; otherwise 6-16 A."""
        await self.client.write_registers(REG_HEMS_CURRENT_LIMIT, [int(current_a)])

    async def set_safe_current(self, current_a: int) -> None:
        await self.client.write_registers(REG_SAFE_CURRENT, [int(current_a)])

    async def set_phases(self, phases: int) -> None:
        await self.client.write_registers(
            REG_HEMS_POWER_LIMIT, [POWER_LIMIT_1P if phases == 1 else POWER_LIMIT_3P]
        )

    async def read(self) -> AmtronReading:
        state = _CP_STATES.get(u16(await self.client.read_holding(REG_CP_STATE, 1)), STATE_ERROR)
        raw_currents = await self.client.read_holding(REG_CURRENTS, 6)
        currents = tuple(
            None if (v := _meter(raw_currents[i * 4 : i * 4 + 4])) is None else v / 1000
            for i in range(3)
        )
        energy = _meter(await self.client.read_holding(REG_TOTAL_ENERGY, 2))
        power = _meter(await self.client.read_holding(REG_ACTIVE_POWER, 2))
        limit = u16(await self.client.read_holding(REG_HEMS_CURRENT_LIMIT, 1))
        try:
            power_limit = u16(await self.client.read_holding(REG_HEMS_POWER_LIMIT, 1))
            phases: int | None = 1 if power_limit <= POWER_LIMIT_1P else 3
        except ModbusExceptionResponse:
            phases = None
        try:
            safe_current: int | None = u16(await self.client.read_holding(REG_SAFE_CURRENT, 1))
        except ModbusExceptionResponse:
            safe_current = None
        return AmtronReading(
            state=state,
            power_w=float(power or 0),
            energy_kwh=None if energy is None else energy / 1000,
            currents_a=currents,  # type: ignore[arg-type]
            current_limit_a=limit,
            phases_setting=phases,
            safe_current_a=safe_current,
        )
