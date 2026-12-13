"""SHIP over a websocket (ship-go ship/hs_*.go): CMI, hello, protocol, PIN, access methods, data."""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import time
from collections.abc import Callable
from typing import Any

import aiohttp

from .cert import normalize_ski, ski_from_der
from .eebusjson import from_eebus, to_eebus
from .spine import (
    LocalDevice,
    RemoteState,
    first_cmd,
    function_name,
    overrun_write,
    setpoint_write,
    summarize_discovery,
    summarize_use_cases,
)

_LOGGER = logging.getLogger(__name__)

MSG_INIT = 0
MSG_CONTROL = 1
MSG_DATA = 2
MSG_END = 3

SUBPROTOCOL = "ship"
PATH = "/ship/"
PROTOCOL_ID = "ee1.0"
HELLO_WAITING_MS = 60_000  # SHIP 13.4.4.1.3 T_hello_init
CMI_TIMEOUT = 10.0  # SHIP 4.2
ACCESS_TIMEOUT = 60.0  # SHIP 13.4.6.2.1
READ_DELAY = 5.0  # s after the gateway's discovery, unless it reads our destination list sooner
READ_RETRY = 60.0  # s, re-read the gateway's data
STALE_AFTER = 300.0  # s without fresh data (replies to the 60 s re-reads): values are no longer trusted
PING_PERIOD = 50.0  # SHIP 4.2 / ship-go ws/types.go: websocket ping interval; a missing pong closes the connection
WRITE_TIMEOUT = 10.0  # s, wait for the gateway's result on a write

# Connection states (sensor.eebus_status)
STATE_DISCONNECTED = "niet_verbonden"
STATE_CONNECTING = "verbinden"
STATE_WAIT_TRUST = "wacht_op_vertrouwen"
STATE_CONNECTED = "verbonden"
STATES = [STATE_DISCONNECTED, STATE_CONNECTING, STATE_WAIT_TRUST, STATE_CONNECTED]


class ShipError(Exception):
    """The SHIP handshake or connection failed."""


class ShipConnection:
    """One SHIP connection on an open websocket."""

    def __init__(self, ws: Any, *, client: bool, local_ship_id: str) -> None:
        self.ws = ws
        self.client = client
        self.local_ship_id = local_ship_id
        self.remote_ship_id: str | None = None
        self.on_pending: Callable[[], None] = lambda: None
        self._early_data: list[dict[str, Any]] = []

    async def _send(self, msg_type: int, message: dict[str, Any]) -> None:
        body = json.dumps(to_eebus(message), separators=(",", ":")).encode()
        await self.ws.send_bytes(bytes([msg_type]) + body)

    async def send_control(self, message: dict[str, Any]) -> None:
        await self._send(MSG_CONTROL, message)

    async def send_spine(self, datagram: dict[str, Any]) -> None:
        data = {"data": [{"header": [{"protocolId": PROTOCOL_ID}]}, {"payload": to_eebus(datagram)}]}
        await self.ws.send_bytes(bytes([MSG_DATA]) + json.dumps(data, separators=(",", ":")).encode())

    async def _receive(self, timeout: float | None) -> tuple[int, Any]:
        msg = await self.ws.receive(timeout=timeout)
        if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING):
            raise ShipError(f"websocket gesloten ({msg.data} {msg.extra})")
        if msg.type == aiohttp.WSMsgType.ERROR:
            raise ShipError(f"websocketfout: {msg.data!r}")
        data = msg.data if isinstance(msg.data, bytes) else str(msg.data).encode()
        if not data:
            raise ShipError("leeg SHIP-bericht")
        if data[0] == MSG_INIT:
            return MSG_INIT, data[1:]
        text = data[1:].rstrip(b"\x00").decode()
        return data[0], from_eebus(json.loads(text)) if text else {}

    async def handshake(self) -> None:
        await self._cmi()
        await self._hello()
        await self._protocol()
        await self._pin_and_access()

    async def _cmi(self) -> None:
        if self.client:
            await self.ws.send_bytes(bytes([MSG_INIT, 0]))
        msg_type, data = await self._receive(CMI_TIMEOUT)
        if msg_type != MSG_INIT or (data and data[0] != 0):
            raise ShipError(f"onverwacht CMI-bericht {msg_type} {data!r}")
        if not self.client:
            await self.ws.send_bytes(bytes([MSG_INIT, 0]))

    async def _hello(self) -> None:
        """Wait for 'ready'. While the peer says 'pending', the user still has to trust us in its app."""
        await self.send_control({"connectionHello": {"phase": "ready", "waiting": HELLO_WAITING_MS}})
        while True:
            _, message = await self._receive(None)
            hello = message.get("connectionHello")
            if hello is None:
                raise ShipError(f"connectionHello verwacht, kreeg {message}")
            phase = hello.get("phase")
            if phase == "ready":
                return
            if phase == "aborted":
                raise ShipError("gateway brak de hello af (nog niet vertrouwd?)")
            if phase != "pending":
                raise ShipError(f"onbekende hello-fase {phase}")
            self.on_pending()
            if hello.get("prolongationRequest"):
                await self.send_control({"connectionHello": {"phase": "ready", "waiting": HELLO_WAITING_MS}})

    @staticmethod
    def _handshake_message(handshake_type: str) -> dict[str, Any]:
        return {
            "messageProtocolHandshake": {
                "handshakeType": handshake_type,
                "version": {"major": 1, "minor": 0},
                "formats": {"format": ["JSON-UTF8"]},
            }
        }

    async def _expect_handshake(self, handshake_type: str) -> None:
        _, message = await self._receive(CMI_TIMEOUT)
        handshake = message.get("messageProtocolHandshake")
        if not handshake or handshake.get("handshakeType") != handshake_type:
            raise ShipError(f"protocol-handshake {handshake_type} verwacht, kreeg {message}")
        if handshake_type == "select":
            version = handshake.get("version", {})
            formats = handshake.get("formats", {}).get("format")
            if isinstance(formats, str):
                formats = [formats]
            if version.get("major") != 1 or version.get("minor") != 0 or formats != ["JSON-UTF8"]:
                await self.send_control({"messageProtocolHandshakeError": {"error": 3}})
                raise ShipError(f"protocolkeuze past niet: {handshake}")

    async def _protocol(self) -> None:
        if self.client:
            await self.send_control(self._handshake_message("announceMax"))
            await self._expect_handshake("select")
            await self.send_control(self._handshake_message("select"))
        else:
            await self._expect_handshake("announceMax")
            await self.send_control(self._handshake_message("select"))
            await self._expect_handshake("select")

    async def _pin_and_access(self) -> None:
        await self.send_control({"connectionPinState": {"pinState": "none"}})
        pin_ok = access_ok = request_sent = False
        deadline = time.monotonic() + ACCESS_TIMEOUT
        while not (pin_ok and access_ok):
            if pin_ok and not request_sent:
                await self.send_control({"accessMethodsRequest": {}})
                request_sent = True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ShipError("timeout bij PIN / access methods")
            msg_type, message = await self._receive(remaining)
            if msg_type == MSG_DATA:
                self._early_data.append(message)
            elif "connectionPinState" in message:
                state = message["connectionPinState"].get("pinState")
                if state != "none":
                    raise ShipError(f"PIN-toestand {state} niet ondersteund")
                pin_ok = True
            elif "accessMethodsRequest" in message:
                await self.send_control({"accessMethods": {"id": self.local_ship_id}})
            elif "accessMethods" in message:
                self.remote_ship_id = message["accessMethods"].get("id")
                access_ok = True
            elif "connectionClose" in message:
                raise ShipError(f"gateway sloot de verbinding: {message['connectionClose']}")

    async def receive_spine(self, timeout: float | None = None) -> dict[str, Any] | None:
        """Next SPINE datagram (plain JSON), or None on timeout. Answers access requests on the way."""
        if self._early_data:
            return self._early_data.pop(0).get("data", {}).get("payload")
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return None
            try:
                msg_type, message = await self._receive(remaining)
            except TimeoutError:
                return None
            if msg_type == MSG_DATA:
                return message.get("data", {}).get("payload")
            if msg_type == MSG_END or "connectionClose" in message:
                close = message.get("connectionClose", {})
                if close.get("phase") == "announce":
                    await self._send(MSG_END, {"connectionClose": {"phase": "confirm"}})
                raise ShipError(f"gateway sloot de verbinding: {close}")
            if "accessMethodsRequest" in message:
                await self.send_control({"accessMethods": {"id": self.local_ship_id}})

    async def close(self) -> None:
        try:
            await self._send(MSG_END, {"connectionClose": {"phase": "announce", "maxTime": 500, "reason": "unspecific"}})
        except Exception:  # noqa: BLE001 - closing anyway
            pass
        await self.ws.close()


class EebusClient:
    """Keeps one SHIP connection to the gateway open and reconnects when it drops."""

    RETRY_MIN = 10.0
    RETRY_MAX = 300.0

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        port: int,
        remote_ski: str,
        ssl_ctx: ssl.SSLContext,
        local_ship_id: str,
        on_change: Callable[[], None],
    ) -> None:
        self._session = session
        self.url = f"wss://{host}:{port}{PATH}"
        self.remote_ski = normalize_ski(remote_ski)
        self._ssl = ssl_ctx
        self.local_ship_id = local_ship_id
        self._on_change = on_change
        self.state = STATE_DISCONNECTED
        self.last_error: str | None = None
        self.remote_ship_id: str | None = None
        self.connected_since: float | None = None
        self.datagrams_received = 0
        self.conn: ShipConnection | None = None
        self.local_address = f"d:_n:Energiebeheer_HomeAssistant-{local_ship_id[-8:]}"
        self.remote_device: str | None = None
        self.remote_discovery: dict[str, Any] | None = None
        self.remote_use_cases: list[str] | None = None
        self.remote = RemoteState()
        self.device: LocalDevice | None = None
        self._discovered = False
        self._was_connected = False
        self.last_data: float | None = None  # monotonic time of the last data reply or notify
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}

    def _set(self, state: str, error: str | None = None) -> None:
        changed = state != self.state or (error is not None and error != self.last_error)
        self.state = state
        if error is not None:
            self.last_error = error
        if state == STATE_CONNECTED:
            self.connected_since = time.time()
        elif state != STATE_CONNECTED:
            self.connected_since = None
        if changed:
            self._on_change()

    async def run(self) -> None:
        delay = self.RETRY_MIN
        while True:
            try:
                await self._connect_once()
                delay = self.RETRY_MIN
            except asyncio.CancelledError:
                raise
            except (ShipError, aiohttp.ClientError, TimeoutError, OSError, ValueError) as err:
                _LOGGER.debug("EEBUS %s: %r", self.url, err)
                if self._was_connected:
                    # an established connection dropped: reconnect right away, back off only on failed attempts
                    delay = self.RETRY_MIN
                    _LOGGER.info("EEBUS verbinding met %s verbroken: %s", self.url, err)
                if self.state == STATE_WAIT_TRUST:
                    # the user may press 'trust' any moment: keep retrying quickly
                    delay = self.RETRY_MIN
                self._set(STATE_DISCONNECTED, str(err) or repr(err))
            await asyncio.sleep(delay)
            delay = min(delay * 2, self.RETRY_MAX)

    async def _connect_once(self) -> None:
        self._was_connected = False
        self._set(STATE_CONNECTING)
        async with self._session.ws_connect(
            self.url, protocols=(SUBPROTOCOL,), ssl=self._ssl, heartbeat=PING_PERIOD, timeout=aiohttp.ClientWSTimeout(ws_close=5)
        ) as ws:
            ssl_object = ws.get_extra_info("ssl_object")
            der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
            if der is None:
                raise ShipError("gateway stuurde geen certificaat")
            remote = ski_from_der(der)
            if remote != self.remote_ski:
                raise ShipError(f"SKI van de gateway klopt niet: {remote}")
            conn = ShipConnection(ws, client=True, local_ship_id=self.local_ship_id)
            conn.on_pending = lambda: self._set(STATE_WAIT_TRUST)
            await conn.handshake()
            self.conn = conn
            self._was_connected = True
            self.remote_ship_id = conn.remote_ship_id
            self._set(STATE_CONNECTED, "")
            _LOGGER.info("EEBUS verbonden met %s (%s)", self.url, conn.remote_ship_id)
            try:
                device = LocalDevice(self.local_address, "Energiebeheer", "HomeAssistant", self.local_ship_id[-8:])
                self.device = device
                self._discovered = False
                self.last_data = None  # what we know is from before: not fresh until the gateway answers again
                requested = False
                reads_due: float | None = None  # when to (re)send the stap-3 reads
                while True:
                    was_fresh = self.fresh
                    message = await conn.receive_spine(timeout=1.0)
                    now = time.monotonic()
                    if was_fresh and not self.fresh:
                        _LOGGER.warning("EEBUS: %d s geen nieuwe gegevens van de gateway", STALE_AFTER)
                        self._on_change()
                    if message is not None:
                        self.datagrams_received += 1
                        _LOGGER.debug("EEBUS SPINE ontvangen: %s", message)
                        for answer in device.handle(message):
                            _LOGGER.debug("EEBUS SPINE verstuurd: %s", answer)
                            await conn.send_spine(answer)
                        self._log_error_result(message)
                        self._resolve_result(message)
                        kind = self._store_reply(message)
                        if kind == "discovery":
                            # first time: the gateway may not know our device yet, wait until it read our
                            # destination list; later: read the newly announced parts soon
                            reads_due = now + READ_DELAY if reads_due is None else min(reads_due, now + 2)
                        if function_name(message.get("datagram", {})) == "nodeManagementDestinationListData" and reads_due:
                            reads_due = min(reads_due, now + 0.5)
                        if not requested and device.remote_address:
                            requested = True
                            self.remote_device = device.remote_address
                            for function in ("nodeManagementDetailedDiscoveryData", "nodeManagementUseCaseData"):
                                request = device.read(function)
                                _LOGGER.debug("EEBUS SPINE verstuurd: %s", request)
                                await conn.send_spine(request)
                    if reads_due is not None and now >= reads_due:
                        await self._request_data(conn, device)
                        reads_due = now + READ_RETRY
            finally:
                self.conn = None
                self.device = None
                for future in self._pending.values():
                    if not future.done():
                        future.set_exception(ShipError("verbinding verbroken"))

    async def _request_data(self, conn: ShipConnection, device: LocalDevice) -> None:
        """Stap 3: subscribe to and read every measurement, setpoint and HVAC feature; re-read the discovery."""
        request = device.read("nodeManagementDetailedDiscoveryData")
        _LOGGER.debug("EEBUS SPINE verstuurd: %s", request)
        await conn.send_spine(request)
        for feature, functions in self.remote.readable_features():
            requests = [device.subscribe(feature["entity"], feature["feature"], feature["type"])]
            requests += [device.read_remote(fn, feature["entity"], feature["feature"]) for fn in functions]
            for request in requests:
                _LOGGER.debug("EEBUS SPINE verstuurd: %s", request)
                await conn.send_spine(request)

    @staticmethod
    def _log_error_result(message: dict[str, Any]) -> None:
        datagram = message.get("datagram", {})
        if datagram.get("header", {}).get("cmdClassifier") != "result":
            return
        result = first_cmd(datagram).get("resultData", {})
        if result.get("errorNumber"):
            _LOGGER.info("EEBUS gateway weigert bericht %s: %s", datagram["header"].get("msgCounterReference"), result)

    @property
    def fresh(self) -> bool:
        """Connected and the gateway sent data recently; only then are the values trusted."""
        return (
            self.conn is not None
            and self.last_data is not None
            and time.monotonic() - self.last_data < STALE_AFTER
        )

    def _resolve_result(self, message: dict[str, Any]) -> None:
        datagram = message.get("datagram", {})
        header = datagram.get("header", {})
        if header.get("cmdClassifier") != "result":
            return
        future = self._pending.get(header.get("msgCounterReference"))
        if future is not None and not future.done():
            future.set_result(first_cmd(datagram).get("resultData", {}))

    async def write(self, entity_type: str, feature_type: str, function: str, data: dict[str, Any]) -> None:
        """Write to a server feature of the gateway and wait for its result."""
        conn, device = self.conn, self.device
        if conn is None or device is None:
            raise ShipError("niet verbonden met de gateway")
        address = self.remote.server_feature(entity_type, feature_type)
        if address is None:
            raise ShipError(f"gateway biedt geen {feature_type} voor {entity_type}")
        request = device.write_remote(function, data, *address)
        counter = request["datagram"]["header"]["msgCounter"]
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[counter] = future
        try:
            _LOGGER.debug("EEBUS SPINE verstuurd: %s", request)
            await conn.send_spine(request)
            result = await asyncio.wait_for(future, WRITE_TIMEOUT)
        except TimeoutError as err:
            raise ShipError(f"gateway antwoordt niet op {function}") from err
        finally:
            self._pending.pop(counter, None)
        if result.get("errorNumber"):
            raise ShipError(f"gateway weigert {function}: {result.get('description') or result}")
        self.remote.update(address[0], function, data)
        self._on_change()

    async def set_dhw_setpoint(self, value: float) -> None:
        setpoint = self.remote.dhw_setpoint()
        if setpoint is None:
            raise ShipError("gateway meldt geen SWW-doeltemperatuur")
        await self.write("DHWCircuit", "Setpoint", "setpointListData", setpoint_write(setpoint["id"], value))

    async def start_dhw_charge(self) -> None:
        overrun = self.remote.dhw_overrun()
        if overrun is None:
            raise ShipError("gateway biedt geen eenmalige SWW-lading")
        await self.write("DHWCircuit", "HVAC", "hvacOverrunListData", overrun_write(overrun["id"]))

    def _store_reply(self, message: dict[str, Any]) -> str | None:
        """Keep what the gateway announces and sends; returns 'discovery' when its discovery came in."""
        datagram = message.get("datagram", {})
        header = datagram.get("header", {})
        if header.get("cmdClassifier") not in ("reply", "notify"):
            return None
        function = function_name(datagram)
        data = first_cmd(datagram).get(function or "")
        if not isinstance(data, dict):
            return None
        kind = None
        if function == "nodeManagementDetailedDiscoveryData":
            # the VR 940 announces its eBUS parts (DHW circuit, zones) later, as a notify with only the additions
            # replace only on the first full discovery of a connection (entity numbers may change between
            # connections); afterwards only add, so an incomplete answer never wipes what we know
            first = not self._discovered
            merge = self._discovered or header.get("cmdClassifier") == "notify" or not data.get("deviceInformation")
            self._discovered = True
            # the first discovery of every connection triggers the subscriptions and reads, even when it is
            # identical to the one of the previous connection
            if self.remote.set_discovery(data, merge=merge) or first:
                kind = "discovery"
                _LOGGER.info("EEBUS gateway kondigt aan (%s, %s): %s", function, header.get("cmdClassifier"), data)
            self.remote_discovery = {
                "device_type": (self.remote_discovery or {}).get("device_type")
                or summarize_discovery(data).get("device_type"),
                "entities": [f"{list(e)} {t}" for e, t in self.remote.entity_types.items()],
                "features": [
                    f"{f['entity']}/{f['feature']} {f['type']} [{f['role']}] {','.join(sorted(f['functions'] - {None}))}"
                    for f in self.remote.features
                ],
            }
        elif function == "nodeManagementUseCaseData":
            self.remote_use_cases = summarize_use_cases(data)
            kind = "use_cases"
            _LOGGER.info("EEBUS gateway kondigt aan (%s): %s", function, data)
        elif function and self.remote.update(header.get("addressSource", {}).get("entity", []), function, data):
            kind = "data"
            self.last_data = time.monotonic()
        if kind:
            self._on_change()
        return kind

    async def close(self) -> None:
        if self.conn is not None:
            await self.conn.close()
