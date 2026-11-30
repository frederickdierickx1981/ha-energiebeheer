"""Minimal async Modbus TCP client: read holding/input (0x03/0x04) and write multiple (0x10)."""

from __future__ import annotations

import asyncio
import struct

READ_HOLDING = 0x03
READ_INPUT = 0x04
WRITE_MULTIPLE = 0x10


class ModbusError(Exception):
    """Communication or protocol error."""


class ModbusExceptionResponse(ModbusError):
    """The device answered with a Modbus exception code."""


def build_read_request(tid: int, unit: int, function: int, address: int, count: int) -> bytes:
    return struct.pack(">HHHBBHH", tid, 0, 6, unit, function, address, count)


def build_write_request(tid: int, unit: int, address: int, values: list[int]) -> bytes:
    payload = b"".join(struct.pack(">H", v & 0xFFFF) for v in values)
    pdu = struct.pack(">BHHB", WRITE_MULTIPLE, address, len(values), len(payload)) + payload
    return struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu


def parse_write_response(pdu: bytes) -> None:
    if not pdu:
        raise ModbusError("empty response")
    if pdu[0] == WRITE_MULTIPLE | 0x80:
        code = pdu[1] if len(pdu) > 1 else -1
        raise ModbusExceptionResponse(f"exception code {code}")
    if pdu[0] != WRITE_MULTIPLE:
        raise ModbusError(f"unexpected function {pdu[0]}")


def parse_read_response(function: int, count: int, pdu: bytes) -> bytes:
    """Return the register bytes from a response PDU (function code onwards)."""
    if not pdu:
        raise ModbusError("empty response")
    if pdu[0] == function | 0x80:
        code = pdu[1] if len(pdu) > 1 else -1
        raise ModbusExceptionResponse(f"exception code {code}")
    if pdu[0] != function or len(pdu) < 2:
        raise ModbusError(f"unexpected function {pdu[0]}")
    data = pdu[2 : 2 + pdu[1]]
    if len(data) != 2 * count:
        raise ModbusError(f"expected {2 * count} bytes, got {len(data)}")
    return data


def u16(b: bytes) -> int:
    return struct.unpack(">H", b[:2])[0]


def s32(b: bytes) -> int:
    return struct.unpack(">i", b[:4])[0]


def u32(b: bytes) -> int:
    return struct.unpack(">I", b[:4])[0]


def u64(b: bytes) -> int:
    return struct.unpack(">Q", b[:8])[0]


class ModbusTcpClient:
    """One persistent connection per device; requests are serialised."""

    def __init__(self, host: str, port: int, unit: int, timeout: float = 3.0) -> None:
        self._host = host
        self._port = port
        self._unit = unit
        self._timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()
        self._tid = 0

    async def close(self) -> None:
        writer, self._reader, self._writer = self._writer, None, None
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, ConnectionError):
                pass

    async def read_holding(self, address: int, count: int) -> bytes:
        return await self._request(build_read_request, (READ_HOLDING, address, count), READ_HOLDING, count)

    async def read_input(self, address: int, count: int) -> bytes:
        return await self._request(build_read_request, (READ_INPUT, address, count), READ_INPUT, count)

    async def write_registers(self, address: int, values: list[int]) -> None:
        await self._request(build_write_request, (address, values), WRITE_MULTIPLE, 0)

    async def _request(self, build, args: tuple, function: int, count: int) -> bytes:
        async with self._lock:
            for attempt in (1, 2):
                try:
                    if self._writer is None:
                        self._reader, self._writer = await asyncio.wait_for(
                            asyncio.open_connection(self._host, self._port), self._timeout
                        )
                    return await asyncio.wait_for(self._transact(build, args, function, count), self._timeout)
                except ModbusExceptionResponse:
                    raise
                except (OSError, TimeoutError, asyncio.IncompleteReadError, ModbusError) as err:
                    await self.close()
                    if attempt == 2:
                        raise ModbusError(f"{self._host}:{self._port}: {err!r}") from err
        raise ModbusError("unreachable")

    async def _transact(self, build, args: tuple, function: int, count: int) -> bytes:
        assert self._reader is not None and self._writer is not None
        self._tid = (self._tid + 1) & 0xFFFF
        self._writer.write(build(self._tid, self._unit, *args))
        await self._writer.drain()
        tid, _proto, length, _unit = struct.unpack(">HHHB", await self._reader.readexactly(7))
        pdu = await self._reader.readexactly(length - 1)
        if tid != self._tid:
            raise ModbusError(f"transaction id {tid} != {self._tid}")
        if function == WRITE_MULTIPLE:
            parse_write_response(pdu)
            return b""
        return parse_read_response(function, count, pdu)
