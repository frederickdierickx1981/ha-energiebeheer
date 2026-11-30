import asyncio
import struct

import pytest

from modbus import (
    ModbusExceptionResponse,
    ModbusTcpClient,
    build_read_request,
    parse_read_response,
    s32,
    u64,
)


def test_build_request():
    assert build_read_request(1, 3, 0x04, 30775, 2) == bytes.fromhex("0001000000060304783700 02".replace(" ", ""))


def test_parse_response_and_exception():
    assert parse_read_response(3, 1, bytes([3, 2, 0x12, 0x34])) == b"\x12\x34"
    with pytest.raises(ModbusExceptionResponse):
        parse_read_response(3, 1, bytes([0x83, 2]))


def test_decoders():
    assert s32(struct.pack(">i", -1234)) == -1234
    assert u64(struct.pack(">Q", 12_345_678_901)) == 12_345_678_901


@pytest.mark.usefixtures("socket_enabled")
def test_client_roundtrip_against_fake_server():
    async def run():
        async def handle(reader, writer):
            while True:
                try:
                    tid, _p, _l, unit, func, addr, count = struct.unpack(">HHHBBHH", await reader.readexactly(12))
                except asyncio.IncompleteReadError:
                    break
                payload = struct.pack(">i", 3210) if addr == 30775 else bytes(2 * count)
                pdu = bytes([func, len(payload)]) + payload
                writer.write(struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu)
                await writer.drain()
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = ModbusTcpClient("127.0.0.1", port, 3)
        try:
            assert s32(await client.read_input(30775, 2)) == 3210
            assert s32(await client.read_input(30775, 2)) == 3210
        finally:
            await client.close()
            server.close()
            await server.wait_closed()

    asyncio.run(run())
