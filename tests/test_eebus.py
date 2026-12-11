import asyncio
import json

import aiohttp
from aiohttp import web
import pytest

from eebus.cert import create_certificate, is_valid_ski, ski_from_pem, ssl_context
from eebus.eebusjson import from_eebus, to_eebus
from eebus.spine import LocalDevice, summarize_discovery, summarize_use_cases
from eebus.ship import (
    PATH,
    STATE_CONNECTED,
    STATE_DISCONNECTED,
    STATE_WAIT_TRUST,
    SUBPROTOCOL,
    EebusClient,
    ShipConnection,
)

# ship-go ship/helper_test.go
EEBUS = '{"datagram":[{"header":[{"specificationVersion":"1.2.0"},{"addressSource":[{"device":"d:_i:3210_EVSE"},{"entity":[1,1]},{"feature":6}]},{"addressDestination":[{"device":"d:_i:3210_HEMS"},{"entity":[1]},{"feature":1}]},{"msgCounter":194},{"msgCounterReference":4890},{"cmdClassifier":"reply"}]},{"payload":[{"cmd":[[{"deviceClassificationManufacturerData":[{"deviceName":""},{"deviceCode":""},{"brandName":""},{"powerSource":"mains3Phase"}]}]]}]}]}'
PLAIN = '{"datagram":{"header":{"specificationVersion":"1.2.0","addressSource":{"device":"d:_i:3210_EVSE","entity":[1,1],"feature":6},"addressDestination":{"device":"d:_i:3210_HEMS","entity":[1],"feature":1},"msgCounter":194,"msgCounterReference":4890,"cmdClassifier":"reply"},"payload":{"cmd":[{"deviceClassificationManufacturerData":{"deviceName":"","deviceCode":"","brandName":"","powerSource":"mains3Phase"}}]}}}'


def test_eebus_json_both_ways():
    assert from_eebus(json.loads(EEBUS)) == json.loads(PLAIN)
    assert json.dumps(to_eebus(json.loads(PLAIN)), separators=(",", ":")) == EEBUS
    assert from_eebus(to_eebus({"accessMethodsRequest": {}})) == {"accessMethodsRequest": {}}


def test_ski():
    cert_pem, _ = create_certificate("test")
    ski = ski_from_pem(cert_pem)
    assert is_valid_ski(ski)
    assert is_valid_ski("334AD0D4 F9BBAB57-39DAD63635A6B3A4E279B3DE")
    assert not is_valid_ski("334ad0")


async def _gateway(trusted_after_pending: bool):
    """A SHIP server that answers 'pending' first, like the VR 940 before 'Vertrouwen'."""
    cert, key = create_certificate("gateway")

    async def handler(request):
        ws = web.WebSocketResponse(protocols=(SUBPROTOCOL,))
        await ws.prepare(request)
        conn = ShipConnection(ws, client=False, local_ship_id="vr940-test")
        await conn._cmi()
        await conn._receive(5)  # client hello 'ready'
        await conn.send_control({"connectionHello": {"phase": "pending", "waiting": 60000}})
        if not trusted_after_pending:
            await conn.send_control({"connectionHello": {"phase": "aborted"}})
            await ws.close()
            return ws
        await conn.send_control({"connectionHello": {"phase": "ready", "waiting": 60000}})
        await conn._protocol()
        await conn._pin_and_access()
        await conn.send_spine({"datagram": {"header": {"msgCounter": 1}}})
        await conn.receive_spine(timeout=5)
        return ws

    app = web.Application()
    app.router.add_get(PATH, handler)
    runner = web.AppRunner(app)
    await runner.setup()
    ctx = await asyncio.to_thread(ssl_context, cert, key, server=True)
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ctx)
    await site.start()
    return runner, runner.addresses[0][1], ski_from_pem(cert)


async def _client(port: int, gateway_ski: str):
    cert, key = create_certificate("energiebeheer")
    ctx = await asyncio.to_thread(ssl_context, cert, key)
    states: list[str] = []
    session = aiohttp.ClientSession()
    client = EebusClient(session, "127.0.0.1", port, gateway_ski, ctx, "eb-test", lambda: states.append(client.state))
    return client, session, states


async def _until(predicate, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


@pytest.mark.usefixtures("socket_enabled")
async def test_client_waits_for_trust_then_connects():
    runner, port, ski = await _gateway(trusted_after_pending=True)
    client, session, states = await _client(port, ski)
    task = asyncio.create_task(client.run())
    try:
        await _until(lambda: client.datagrams_received == 1)
        assert states[:3] == ["verbinden", STATE_WAIT_TRUST, STATE_CONNECTED]
        assert client.remote_ship_id == "vr940-test"
    finally:
        task.cancel()
        await session.close()
        await runner.cleanup()


@pytest.mark.parametrize(("wrong_ski", "error"), [(True, "SKI"), (False, "brak")])
@pytest.mark.usefixtures("socket_enabled")
async def test_client_disconnects_on_wrong_ski_or_abort(wrong_ski, error):
    runner, port, ski = await _gateway(trusted_after_pending=False)
    client, session, _ = await _client(port, "0" * 40 if wrong_ski else ski)
    task = asyncio.create_task(client.run())
    try:
        await _until(lambda: client.state == STATE_DISCONNECTED and bool(client.last_error))
        assert error in client.last_error
    finally:
        task.cancel()
        await session.close()
        await runner.cleanup()


# The first datagram the VR 940 sent (HA debug log, 11/12/2026)
VR940_READ = {
    "datagram": {
        "header": {
            "specificationVersion": "1.3.0",
            "addressSource": {"device": "d:_i:42332_21264300203000000933225116N6_2", "entity": [0], "feature": 0},
            "addressDestination": {"entity": [0], "feature": 0},
            "msgCounter": 5,
            "cmdClassifier": "read",
            "ackRequest": True,
        },
        "payload": {"cmd": [{"nodeManagementDetailedDiscoveryData": {}}]},
    }
}


def test_spine_answers_vr940_discovery_read():
    device = LocalDevice("d:_n:Energiebeheer_HomeAssistant-b81a0bf5", "Energiebeheer", "HomeAssistant", "b81a0bf5")
    (answer,) = device.handle(VR940_READ)
    header = answer["datagram"]["header"]
    assert header["cmdClassifier"] == "reply"
    assert header["msgCounterReference"] == 5
    assert header["addressDestination"] == {
        "device": "d:_i:42332_21264300203000000933225116N6_2",
        "entity": [0],
        "feature": 0,
    }
    # survives the EEBUS JSON round trip and reads back as our own announcement
    data = from_eebus(json.loads(json.dumps(to_eebus(answer))))["datagram"]["payload"]["cmd"][0]
    summary = summarize_discovery(data["nodeManagementDetailedDiscoveryData"])
    assert summary["device_type"] == "EnergyManagementSystem"
    assert summary["entities"] == ["[0] DeviceInformation", "[1] CEM"]

    use_cases = device.handle({"datagram": {**VR940_READ["datagram"], "payload": {"cmd": [{"nodeManagementUseCaseData": {}}]}}})
    data = from_eebus(json.loads(json.dumps(to_eebus(use_cases[0]))))["datagram"]["payload"]["cmd"][0]
    assert any("optimizationOfSelfConsumptionByHeatPumpCompressorFlexibility" in uc for uc in summarize_use_cases(data["nodeManagementUseCaseData"]))

    call = {"datagram": {**VR940_READ["datagram"], "payload": {"cmd": [{"nodeManagementSubscriptionRequestCall": {}}]}}}
    call["datagram"]["header"] = {**VR940_READ["datagram"]["header"], "cmdClassifier": "call"}
    assert device.handle(call)[0]["datagram"]["payload"]["cmd"][0] == {"resultData": {"errorNumber": 0}}
