import asyncio
import contextlib
import json

import aiohttp
from aiohttp import web
import pytest

from eebus.cert import create_certificate, is_valid_ski, ski_from_pem, ssl_context
from eebus.eebusjson import from_eebus, to_eebus
from eebus.spine import LocalDevice, RemoteState, summarize_discovery, summarize_use_cases
from eebus.ship import (
    PATH,
    STATE_CONNECTED,
    STATE_DISCONNECTED,
    STATE_WAIT_TRUST,
    SUBPROTOCOL,
    EebusClient,
    ShipConnection,
    ShipError,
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


async def _gateway(trusted_after_pending: bool, silent: bool = False, connections: list | None = None):
    """A SHIP server that answers 'pending' first, like the VR 940 before 'Vertrouwen'."""
    cert, key = create_certificate("gateway")

    async def handler(request):
        # silent: the connection stays open but the gateway no longer answers pings (a hung peer)
        ws = web.WebSocketResponse(protocols=(SUBPROTOCOL,), autoping=not silent)
        await ws.prepare(request)
        if connections is not None:
            connections.append(1)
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
        if silent:
            await asyncio.sleep(3)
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


@pytest.mark.usefixtures("socket_enabled")
async def test_client_reconnects_when_pings_go_unanswered(monkeypatch):
    """SHIP 4.2: a websocket ping without pong ends the connection; an established one reconnects right away."""
    import eebus.ship as ship

    monkeypatch.setattr(ship, "PING_PERIOD", 0.4)
    monkeypatch.setattr(EebusClient, "RETRY_MIN", 0.1)
    connections: list = []
    runner, port, ski = await _gateway(trusted_after_pending=True, silent=True, connections=connections)
    client, session, _ = await _client(port, ski)
    task = asyncio.create_task(client.run())
    try:
        await _until(lambda: len(connections) >= 2)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await session.close()
        await runner.cleanup()


@pytest.mark.parametrize("expected_lingering_timers", [True])  # aiohttp's ping timer outlives the aborted socket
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

    dest = device.handle({"datagram": {**VR940_READ["datagram"], "payload": {"cmd": [{"nodeManagementDestinationListData": {}}]}}})
    assert dest[0]["datagram"]["header"]["cmdClassifier"] == "reply"

    call = {"datagram": {**VR940_READ["datagram"], "payload": {"cmd": [{"nodeManagementSubscriptionRequestCall": {}}]}}}
    call["datagram"]["header"] = {**VR940_READ["datagram"]["header"], "cmdClassifier": "call"}
    assert device.handle(call)[0]["datagram"]["payload"]["cmd"][0] == {"resultData": {"errorNumber": 0}}


def test_remote_state_values():
    remote = RemoteState()
    remote.set_discovery(
        {
            "entityInformation": [
                {"description": {"entityAddress": {"entity": [1]}, "entityType": "HeatPumpAppliance"}},
                {"description": {"entityAddress": {"entity": [4]}, "entityType": "DHWCircuit"}},
            ],
            "featureInformation": [
                {"description": {"featureAddress": {"entity": [4], "feature": 18}, "featureType": "Setpoint", "role": "server",
                                 "supportedFunction": [{"function": "setpointListData"}, {"function": "setpointDescriptionListData"}]}},
                {"description": {"featureAddress": {"entity": [1], "feature": 1001}, "featureType": "Generic", "role": "client"}},
            ],
        }
    )
    ((feature, functions),) = remote.readable_features()
    assert (feature["entity"], feature["feature"]) == ([4], 18)
    assert functions == ["setpointDescriptionListData", "setpointListData"]

    remote.update([1], "measurementDescriptionListData", {"measurementDescriptionData": [
        {"measurementId": 1, "measurementType": "power", "unit": "W", "scopeType": "acPowerTotal"},
        {"measurementId": 2, "measurementType": "energy", "unit": "Wh", "scopeType": "acEnergyConsumed"},
    ]})
    remote.update([1], "measurementListData", {"measurementData": [
        {"measurementId": 1, "value": {"number": 1234, "scale": 0}},
        {"measurementId": 2, "value": {"number": 56789, "scale": 1}},
    ]})
    # a notify with only one item updates that item and keeps the other
    remote.update([1], "measurementListData", {"measurementData": {"measurementId": 1, "value": {"number": 15, "scale": 2}}})
    assert remote.measurement("HeatPumpAppliance", ("acPowerTotal",), "power") == (1500, "W")
    assert remote.measurement("HeatPumpAppliance", ("acEnergyConsumed",), "energy") == (567890, "Wh")

    # as the VR 940 sends it: empty setpoints next to the absolute DHW one
    remote.update([4], "setpointDescriptionListData", {"setpointDescriptionData": [
        {"setpointId": 0, "measurementId": 0},
        {"setpointId": 1, "measurementId": 0, "setpointType": "valueAbsolute", "unit": "degC", "scopeType": "dhwTemperature"},
        {"setpointId": 2, "measurementId": 0}]})
    remote.update([4], "setpointListData", {"setpointData": [
        {"setpointId": 0}, {"setpointId": 1, "value": {"number": 48}, "isSetpointChangeable": True}, {"setpointId": 2}]})
    remote.update([4], "setpointConstraintsListData", {"setpointConstraintsData": [
        {"setpointId": 0},
        {"setpointId": 1, "setpointRangeMin": {"number": 35}, "setpointRangeMax": {"number": 7, "scale": 1}}]})
    assert remote.dhw_setpoint() == {"id": 1, "value": 48, "min": 35, "max": 70, "step": None, "changeable": True}

    remote.update([4], "hvacOverrunDescriptionListData", {"hvacOverrunDescriptionData": [
        {"overrunId": 1, "overrunType": "oneTimeDhw", "isOverrunStatusChangeable": True}]})
    remote.update([4], "hvacOverrunListData", {"hvacOverrunData": [{"overrunId": 1, "overrunStatus": "inactive"}]})
    assert remote.dhw_overrun() == {"id": 1, "status": "inactive", "changeable": True}


def test_subscribe_request():
    device = LocalDevice("d:_n:eb", "b", "m", "s")
    device.handle(VR940_READ)
    header, cmd = (lambda d: (d["header"], d["payload"]["cmd"][0]))(device.subscribe([4], 18, "Setpoint")["datagram"])
    assert header["cmdClassifier"] == "call"
    assert header["addressDestination"]["feature"] == 0
    request = cmd["nodeManagementSubscriptionRequestCall"]["subscriptionRequest"]
    assert request["serverAddress"] == {"device": "d:_i:42332_21264300203000000933225116N6_2", "entity": [4], "feature": 18}
    assert request["clientAddress"] == {"device": "d:_n:eb", "entity": [1], "feature": 1}


class _FakeConn:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_spine(self, datagram: dict) -> None:
        self.sent.append(datagram)


def _write_client() -> tuple[EebusClient, _FakeConn]:
    client = EebusClient(None, "gw", 4711, "33" * 20, None, "Energiebeheer-HomeAssistant-b81a0bf5", lambda: None)
    client.conn = conn = _FakeConn()
    client.device = LocalDevice("d:_n:eb", "b", "m", "s")
    client.device.handle(VR940_READ)
    client.remote.set_discovery({
        "entityInformation": [{"description": {"entityAddress": {"entity": [4]}, "entityType": "DHWCircuit"}}],
        "featureInformation": [
            {"description": {"featureAddress": {"entity": [4], "feature": 9}, "featureType": "HVAC", "role": "server"}},
            {"description": {"featureAddress": {"entity": [4], "feature": 18}, "featureType": "Setpoint", "role": "server"}},
        ],
    })
    client.remote.update([4], "setpointDescriptionListData", {"setpointDescriptionData": [
        {"setpointId": 1, "setpointType": "valueAbsolute", "scopeType": "dhwTemperature"}]})
    client.remote.update([4], "setpointListData", {"setpointData": [{"setpointId": 1, "value": {"number": 48}}]})
    client.remote.update([4], "hvacOverrunDescriptionListData", {"hvacOverrunDescriptionData": [
        {"overrunId": 0, "overrunType": "oneTimeDhw"}]})
    return client, conn


async def _answer(client: EebusClient, conn: _FakeConn, error: int) -> None:
    while not conn.sent:
        await asyncio.sleep(0)
    counter = conn.sent[-1]["datagram"]["header"]["msgCounter"]
    client._resolve_result({"datagram": {"header": {"cmdClassifier": "result", "msgCounterReference": counter},
                                         "payload": {"cmd": [{"resultData": {"errorNumber": error}}]}}})


async def test_write_dhw_setpoint_and_charge():
    client, conn = _write_client()
    await asyncio.gather(client.set_dhw_setpoint(55), _answer(client, conn, 0))
    header = conn.sent[0]["datagram"]["header"]
    assert header["cmdClassifier"] == "write" and header["ackRequest"] is True
    assert header["addressDestination"]["entity"] == [4] and header["addressDestination"]["feature"] == 18
    # spine-go partial write: function, filter, then the data
    assert to_eebus({"cmd": conn.sent[0]["datagram"]["payload"]["cmd"][0]})["cmd"] == [
        {"function": "setpointListData"},
        {"filter": [[{"cmdControl": [{"partial": []}]}]]},
        {"setpointListData": [{"setpointData": [[{"setpointId": 1}, {"value": [{"number": 55}, {"scale": 0}]}]]}]},
    ]
    assert client.remote.dhw_setpoint()["value"] == 55

    conn.sent.clear()
    await asyncio.gather(client.start_dhw_charge(), _answer(client, conn, 0))
    cmd = conn.sent[0]["datagram"]["payload"]["cmd"][0]
    assert conn.sent[0]["datagram"]["header"]["addressDestination"]["feature"] == 9
    assert cmd["hvacOverrunListData"] == {"hvacOverrunData": [{"overrunId": 0, "overrunStatus": "active"}]}


async def test_write_refused_by_gateway():
    client, conn = _write_client()
    with pytest.raises(ShipError, match="weigert"):
        await asyncio.gather(client.start_dhw_charge(), _answer(client, conn, 7))
    assert client._pending == {}


def _discovery(entities: list[tuple[list[int], str]], with_device: bool = True) -> dict:
    data = {
        "entityInformation": [{"description": {"entityAddress": {"entity": e}, "entityType": t}} for e, t in entities],
        "featureInformation": [
            {"description": {"featureAddress": {"entity": e, "feature": 9}, "featureType": "HVAC", "role": "server"}}
            for e, _ in entities
        ],
    }
    if with_device:
        data["deviceInformation"] = {"description": {"deviceType": "Generic"}}
    return data


def _discovery_message(data: dict, classifier: str) -> dict:
    return {"datagram": {"header": {"cmdClassifier": classifier}, "payload": {"cmd": [{"nodeManagementDetailedDiscoveryData": data}]}}}


def test_discovery_after_gateway_restart_is_completed_by_later_announcements():
    client = EebusClient(None, "gw", 4711, "33" * 20, None, "Energiebeheer-HomeAssistant-b81a0bf5", lambda: None)
    # first answer after the gateway restarted: no DHW circuit yet
    assert client._store_reply(_discovery_message(_discovery([([3], "HeatPumpAppliance")]), "reply")) == "discovery"
    assert client.remote.entity("DHWCircuit") is None
    # the eBUS parts come later as a notify with only the additions
    client._store_reply(_discovery_message(_discovery([([4], "DHWCircuit")], with_device=False), "notify"))
    assert client.remote.entity("DHWCircuit") == (4,)
    assert client.remote.server_feature("DHWCircuit", "HVAC") == ([4], 9)
    # a later, again incomplete full answer does not wipe it; an unchanged one is no news
    assert client._store_reply(_discovery_message(_discovery([([3], "HeatPumpAppliance")]), "reply")) is None
    assert client.remote.entity("DHWCircuit") == (4,)


def test_reconnect_with_same_discovery_reads_again_and_values_go_stale(monkeypatch):
    import eebus.ship as ship

    client = EebusClient(None, "gw", 4711, "33" * 20, None, "Energiebeheer-HomeAssistant-b81a0bf5", lambda: None)
    client.conn = _FakeConn()
    discovery = _discovery_message(_discovery([([4], "DHWCircuit")]), "reply")
    assert client._store_reply(discovery) == "discovery"
    # new connection (the loop resets this): the identical discovery must trigger the reads again (13/12/2026)
    client._discovered = False
    assert client._store_reply(discovery) == "discovery"

    assert not client.fresh  # nothing received yet on this connection
    client._store_reply({"datagram": {"header": {"cmdClassifier": "reply", "addressSource": {"entity": [4]}},
                                      "payload": {"cmd": [{"measurementListData": {"measurementData": [
                                          {"measurementId": 0, "value": {"number": 43}}]}}]}}})
    assert client.fresh
    monkeypatch.setattr(ship, "STALE_AFTER", 0.0)
    assert not client.fresh
