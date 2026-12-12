"""Minimal SPINE device (spine-go): answers the peer's NodeManagement reads and parses what the peer announces.

Entity [0] DeviceInformation: NodeManagement (feature 0) and DeviceClassification (feature 1).
Entity [1] CEM: one Generic client feature (feature 1), as eebus-go uses for OHPCF, MPC and MDT.
"""

from __future__ import annotations

import itertools
from typing import Any

SPEC_VERSION = "1.3.0"
CEM_ENTITY = [1]
CEM_FEATURE = 1

# eebus-go usecases/cem/ohpcf, ma/mpc, ma/mdt
USE_CASES = (
    ("CEM", "optimizationOfSelfConsumptionByHeatPumpCompressorFlexibility", [1, 2]),
    ("MonitoringAppliance", "monitoringOfPowerConsumption", [1, 2, 3, 4, 5]),
    ("MonitoringAppliance", "monitoringOfDhwTemperature", [1]),
)

_NM_FUNCTIONS = (
    ("nodeManagementDetailedDiscoveryData", True),
    ("nodeManagementUseCaseData", True),
    ("nodeManagementSubscriptionData", True),
    ("nodeManagementSubscriptionRequestCall", False),
    ("nodeManagementSubscriptionDeleteCall", False),
    ("nodeManagementBindingData", True),
    ("nodeManagementBindingRequestCall", False),
    ("nodeManagementBindingDeleteCall", False),
    ("nodeManagementDestinationListData", True),
)

ERROR_COMMAND_NOT_SUPPORTED = 6  # spine-go model/result.go


def as_list(value: Any) -> list[Any]:
    """EEBUS lists of one object decode to that object; empty lists decode to {}."""
    if value is None or value == {}:
        return []
    return value if isinstance(value, list) else [value]


def first_cmd(datagram: dict[str, Any]) -> dict[str, Any]:
    cmds = as_list(datagram.get("payload", {}).get("cmd"))
    return cmds[0] if cmds and isinstance(cmds[0], dict) else {}


def function_name(datagram: dict[str, Any]) -> str | None:
    names = [k for k in first_cmd(datagram) if k not in ("function", "filter", "manufacturerSpecificExtension")]
    return names[0] if names else None


class LocalDevice:
    def __init__(self, address: str, brand: str, model: str, serial: str) -> None:
        self.address = address
        self.brand = brand
        self.model = model
        self.serial = serial
        self._counter = itertools.count(1)
        self.remote_address: str | None = None

    def datagram(
        self,
        classifier: str,
        cmd: dict[str, Any],
        *,
        source: tuple[list[int], int] = ([0], 0),
        destination: tuple[list[int], int] = ([0], 0),
        reference: int | None = None,
        ack: bool = False,
    ) -> dict[str, Any]:
        dest: dict[str, Any] = {"entity": destination[0], "feature": destination[1]}
        if self.remote_address:
            dest = {"device": self.remote_address, **dest}
        header: dict[str, Any] = {
            "specificationVersion": SPEC_VERSION,
            "addressSource": {"device": self.address, "entity": source[0], "feature": source[1]},
            "addressDestination": dest,
            "msgCounter": next(self._counter),
        }
        if reference is not None:
            header["msgCounterReference"] = reference
        header["cmdClassifier"] = classifier
        if ack:
            header["ackRequest"] = True
        return {"datagram": {"header": header, "payload": {"cmd": [cmd]}}}

    def write_remote(self, function: str, data: dict[str, Any], entity: list[int], feature: int) -> dict[str, Any]:
        """Partial write to a server feature of the peer (spine-go NotifyOrWriteCmdType), acknowledged."""
        cmd = {"function": function, "filter": [{"cmdControl": {"partial": {}}}], function: data}
        return self.datagram(
            "write", cmd, source=(CEM_ENTITY, CEM_FEATURE), destination=(entity, feature), ack=True
        )

    def read(self, function: str) -> dict[str, Any]:
        return self.datagram("read", {function: {}})

    def read_remote(self, function: str, entity: list[int], feature: int) -> dict[str, Any]:
        """Read from our CEM client feature to a server feature of the peer."""
        return self.datagram("read", {function: {}}, source=(CEM_ENTITY, CEM_FEATURE), destination=(entity, feature))

    def subscribe(self, entity: list[int], feature: int, feature_type: str) -> dict[str, Any]:
        """Ask the peer to notify our CEM client feature of changes (nodeManagementSubscriptionRequestCall)."""
        return self.datagram(
            "call",
            {
                "nodeManagementSubscriptionRequestCall": {
                    "subscriptionRequest": {
                        "clientAddress": {"device": self.address, "entity": CEM_ENTITY, "feature": CEM_FEATURE},
                        "serverAddress": {"device": self.remote_address, "entity": entity, "feature": feature},
                        "serverFeatureType": feature_type,
                    }
                }
            },
        )

    def detailed_discovery(self) -> dict[str, Any]:
        return {
            "specificationVersionList": {"specificationVersion": [SPEC_VERSION]},
            "deviceInformation": {
                "description": {
                    "deviceAddress": {"device": self.address},
                    "deviceType": "EnergyManagementSystem",
                    "networkFeatureSet": "smart",
                }
            },
            "entityInformation": [
                {"description": {"entityAddress": {"entity": [0]}, "entityType": "DeviceInformation"}},
                {"description": {"entityAddress": {"entity": CEM_ENTITY}, "entityType": "CEM"}},
            ],
            "featureInformation": [
                {
                    "description": {
                        "featureAddress": {"entity": [0], "feature": 0},
                        "featureType": "NodeManagement",
                        "role": "special",
                        "supportedFunction": [
                            {"function": name, "possibleOperations": {"read": {}} if readable else {}}
                            for name, readable in _NM_FUNCTIONS
                        ],
                    }
                },
                {
                    "description": {
                        "featureAddress": {"entity": [0], "feature": 1},
                        "featureType": "DeviceClassification",
                        "role": "server",
                        "supportedFunction": [
                            {"function": "deviceClassificationManufacturerData", "possibleOperations": {"read": {}}}
                        ],
                    }
                },
                {
                    "description": {
                        "featureAddress": {"entity": CEM_ENTITY, "feature": CEM_FEATURE},
                        "featureType": "Generic",
                        "role": "client",
                    }
                },
            ],
        }

    def use_case_data(self) -> dict[str, Any]:
        info: dict[str, dict[str, Any]] = {}
        for actor, name, scenarios in USE_CASES:
            entry = info.setdefault(
                actor,
                {"address": {"device": self.address, "entity": CEM_ENTITY}, "actor": actor, "useCaseSupport": []},
            )
            entry["useCaseSupport"].append(
                {
                    "useCaseName": name,
                    "useCaseVersion": "1.0.0",
                    "useCaseAvailable": True,
                    "scenarioSupport": scenarios,
                    "useCaseDocumentSubRevision": "release",
                }
            )
        return {"useCaseInformation": list(info.values())}

    def destination_list(self) -> dict[str, Any]:
        return {
            "nodeManagementDestinationData": [
                {
                    "deviceDescription": {
                        "deviceAddress": {"device": self.address},
                        "deviceType": "EnergyManagementSystem",
                        "networkFeatureSet": "smart",
                    }
                }
            ]
        }

    def manufacturer_data(self) -> dict[str, Any]:
        return {
            "deviceName": f"{self.brand} {self.model}",
            "deviceCode": self.model,
            "serialNumber": self.serial,
            "brandName": self.brand,
            "vendorName": self.brand,
        }

    def handle(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        """Answers for an incoming datagram (plain JSON with a 'datagram' key)."""
        datagram = message.get("datagram", {})
        header = datagram.get("header", {})
        source = header.get("addressSource", {})
        if source.get("device") and not self.remote_address:
            self.remote_address = source["device"]
        classifier = header.get("cmdClassifier")
        function = function_name(datagram)
        own = header.get("addressDestination", {})
        local = (own.get("entity", [0]), own.get("feature", 0))
        remote = (source.get("entity", [0]), source.get("feature", 0))

        def answer(classifier: str, cmd: dict[str, Any]) -> list[dict[str, Any]]:
            return [
                self.datagram(classifier, cmd, source=local, destination=remote, reference=header.get("msgCounter"))
            ]

        if classifier == "read":
            data = {
                "nodeManagementDetailedDiscoveryData": self.detailed_discovery,
                "nodeManagementUseCaseData": self.use_case_data,
                "nodeManagementDestinationListData": self.destination_list,
                "deviceClassificationManufacturerData": self.manufacturer_data,
            }.get(function or "")
            if data:
                return answer("reply", {function: data()})
            return answer("result", {"resultData": {"errorNumber": ERROR_COMMAND_NOT_SUPPORTED}})
        if classifier == "call" or (header.get("ackRequest") and classifier in ("write", "notify")):
            return answer("result", {"resultData": {"errorNumber": 0}})
        return []


def summarize_discovery(data: dict[str, Any]) -> dict[str, Any]:
    """Device type, entities and features from a nodeManagementDetailedDiscoveryData reply."""
    desc = data.get("deviceInformation", {}).get("description", {})
    entities = [
        f"{e.get('description', {}).get('entityAddress', {}).get('entity')} {e.get('description', {}).get('entityType')}"
        for e in as_list(data.get("entityInformation"))
    ]
    features = []
    for f in as_list(data.get("featureInformation")):
        d = f.get("description", {})
        addr = d.get("featureAddress", {})
        funcs = ",".join(
            f"{fn.get('function')}({'/'.join(fn.get('possibleOperations') or {})})"
            for fn in as_list(d.get("supportedFunction"))
        )
        features.append(f"{addr.get('entity')}/{addr.get('feature')} {d.get('featureType')} [{d.get('role')}] {funcs}")
    return {"device_type": desc.get("deviceType"), "entities": entities, "features": features}


def summarize_use_cases(data: dict[str, Any]) -> list[str]:
    result = []
    for info in as_list(data.get("useCaseInformation")):
        for uc in as_list(info.get("useCaseSupport")):
            result.append(
                f"{info.get('actor')} {info.get('address', {}).get('entity')}: {uc.get('useCaseName')} "
                f"v{uc.get('useCaseVersion')} scenario's {uc.get('scenarioSupport')}"
                + ("" if uc.get("useCaseAvailable", True) else " (niet beschikbaar)")
            )
    return result


# --- remote data (fase 9, stap 3) -----------------------------------------------------------

# Functions read per server feature type, descriptions before data (spine-go model/*.go).
READS = {
    "Measurement": ("measurementDescriptionListData", "measurementConstraintsListData", "measurementListData"),
    "Setpoint": ("setpointDescriptionListData", "setpointConstraintsListData", "setpointListData"),
    "HVAC": (
        "hvacSystemFunctionDescriptionListData",
        "hvacOperationModeDescriptionListData",
        "hvacOverrunDescriptionListData",
        "hvacSystemFunctionListData",
        "hvacOverrunListData",
    ),
}

# function -> (list key, id key)
LIST_KEYS = {
    "measurementDescriptionListData": ("measurementDescriptionData", "measurementId"),
    "measurementConstraintsListData": ("measurementConstraintsData", "measurementId"),
    "measurementListData": ("measurementData", "measurementId"),
    "setpointDescriptionListData": ("setpointDescriptionData", "setpointId"),
    "setpointConstraintsListData": ("setpointConstraintsData", "setpointId"),
    "setpointListData": ("setpointData", "setpointId"),
    "hvacSystemFunctionDescriptionListData": ("hvacSystemFunctionDescriptionData", "systemFunctionId"),
    "hvacOperationModeDescriptionListData": ("hvacOperationModeDescriptionData", "operationModeId"),
    "hvacOverrunDescriptionListData": ("hvacOverrunDescriptionData", "overrunId"),
    "hvacSystemFunctionListData": ("hvacSystemFunctionData", "systemFunctionId"),
    "hvacOverrunListData": ("hvacOverrunData", "overrunId"),
}


def scaled(value: Any) -> float | None:
    """SPINE ScaledNumberType: number × 10^scale."""
    if not isinstance(value, dict) or value.get("number") is None:
        return None
    return value["number"] * 10 ** value.get("scale", 0)


class RemoteState:
    """What the gateway announced and the latest data per (entity, function), merged by id."""

    def __init__(self) -> None:
        self.entity_types: dict[tuple[int, ...], str] = {}
        self.features: list[dict[str, Any]] = []
        self._data: dict[tuple[tuple[int, ...], str], dict[Any, dict[str, Any]]] = {}

    def set_discovery(self, data: dict[str, Any], merge: bool = False) -> bool:
        """A full discovery replaces what we know; a notify (merge) adds to it. Returns True on a change."""
        def snapshot() -> tuple[dict[tuple[int, ...], str], set[tuple[Any, ...]]]:
            return dict(self.entity_types), {
                (tuple(f["entity"]), f["feature"], f["type"], f["role"], frozenset(f["functions"])) for f in self.features
            }

        before = snapshot()
        if not merge:
            self.entity_types = {}
            self.features = []
        for e in as_list(data.get("entityInformation")):
            d = e.get("description", {})
            self.entity_types[tuple(as_list(d.get("entityAddress", {}).get("entity")))] = d.get("entityType")
        for f in as_list(data.get("featureInformation")):
            d = f.get("description", {})
            addr = d.get("featureAddress", {})
            entity, number = list(as_list(addr.get("entity"))), addr.get("feature")
            self.features = [x for x in self.features if (x["entity"], x["feature"]) != (entity, number)]
            self.features.append(
                {
                    "entity": entity,
                    "feature": number,
                    "type": d.get("featureType"),
                    "role": d.get("role"),
                    "functions": {fn.get("function") for fn in as_list(d.get("supportedFunction"))},
                }
            )
        return before != snapshot()

    def readable_features(self) -> list[tuple[dict[str, Any], list[str]]]:
        """Server features we read, with the functions they support (in READS order)."""
        result = []
        for f in self.features:
            if f["role"] == "server" and f["type"] in READS:
                functions = [fn for fn in READS[f["type"]] if fn in f["functions"]]
                if functions:
                    result.append((f, functions))
        return result

    def update(self, entity: list[int], function: str, data: dict[str, Any]) -> bool:
        keys = LIST_KEYS.get(function)
        if keys is None or not isinstance(data, dict):
            return False
        list_key, id_key = keys
        store = self._data.setdefault((tuple(entity), function), {})
        for item in as_list(data.get(list_key)):
            if isinstance(item, dict):
                store.setdefault(item.get(id_key), {}).update(item)
        return True

    def items(self, entity: tuple[int, ...] | None, function: str) -> list[dict[str, Any]]:
        if entity is None:
            return []
        return list(self._data.get((entity, function), {}).values())

    def entity(self, entity_type: str) -> tuple[int, ...] | None:
        return next((e for e, t in self.entity_types.items() if t == entity_type), None)

    def server_feature(self, entity_type: str, feature_type: str) -> tuple[list[int], int] | None:
        entity = self.entity(entity_type)
        return next(
            (
                (f["entity"], f["feature"])
                for f in self.features
                if tuple(f["entity"]) == entity and f["type"] == feature_type and f["role"] == "server"
            ),
            None,
        )

    def measurement(
        self, entity_type: str, scopes: tuple[str, ...], measurement_type: str | None = None
    ) -> tuple[float | None, str | None]:
        entity = self.entity(entity_type)
        descriptions = self.items(entity, "measurementDescriptionListData")
        match = next((d for d in descriptions if d.get("scopeType") in scopes), None)
        if match is None and measurement_type:
            match = next((d for d in descriptions if d.get("measurementType") == measurement_type), None)
        if match is None:
            return None, None
        data = next(
            (m for m in self.items(entity, "measurementListData") if m.get("measurementId") == match.get("measurementId")),
            None,
        )
        return (scaled(data.get("value")) if data else None), match.get("unit")

    def dhw_setpoint(self) -> dict[str, Any] | None:
        entity = self.entity("DHWCircuit")
        # the VR 940 also lists empty setpoints without a type: use the absolute DHW temperature one
        description = next(
            (
                d
                for d in self.items(entity, "setpointDescriptionListData")
                if d.get("setpointType") == "valueAbsolute" and d.get("scopeType") == "dhwTemperature"
            ),
            None,
        )
        if description is None:
            return None
        sp = next(
            (s for s in self.items(entity, "setpointListData") if s.get("setpointId") == description.get("setpointId")),
            None,
        )
        if sp is None:
            return None
        constraints = next(
            (c for c in self.items(entity, "setpointConstraintsListData") if c.get("setpointId") == sp.get("setpointId")),
            {},
        )
        return {
            "id": sp.get("setpointId"),
            "value": scaled(sp.get("value")),
            "min": scaled(constraints.get("setpointRangeMin")),
            "max": scaled(constraints.get("setpointRangeMax")),
            "step": scaled(constraints.get("setpointStepSize")),
            "changeable": sp.get("isSetpointChangeable"),
        }

    def dhw_mode(self) -> str | None:
        entity = self.entity("DHWCircuit")
        modes = {
            m.get("operationModeId"): m.get("operationModeType")
            for m in self.items(entity, "hvacOperationModeDescriptionListData")
        }
        functions = self.items(entity, "hvacSystemFunctionListData")
        if not functions:
            return None
        return modes.get(functions[0].get("currentOperationModeId"))

    def dhw_overrun(self) -> dict[str, Any] | None:
        """The one-time DHW charge ('oneTimeDhw' overrun) and its status."""
        entity = self.entity("DHWCircuit")
        description = next(
            (d for d in self.items(entity, "hvacOverrunDescriptionListData") if d.get("overrunType") == "oneTimeDhw"),
            None,
        )
        if description is None:
            return None
        data = next(
            (o for o in self.items(entity, "hvacOverrunListData") if o.get("overrunId") == description.get("overrunId")),
            {},
        )
        return {
            "id": description.get("overrunId"),
            "status": data.get("overrunStatus"),
            "changeable": description.get("isOverrunStatusChangeable"),
        }

    def raw(self) -> dict[str, Any]:
        """Everything received, for diagnostics."""
        return {f"{list(e)} {fn}": list(items.values()) for (e, fn), items in self._data.items()}


def scaled_number(value: float) -> dict[str, int]:
    if float(value).is_integer():
        return {"number": int(value), "scale": 0}
    return {"number": round(value * 10), "scale": -1}


def setpoint_write(setpoint_id: int, value: float) -> dict[str, Any]:
    return {"setpointData": [{"setpointId": setpoint_id, "value": scaled_number(value)}]}


def overrun_write(overrun_id: int, status: str = "active") -> dict[str, Any]:
    """'active' asks the heat pump to start the one-time DHW charge (spine-go HvacOverrunStatusType)."""
    return {"hvacOverrunData": [{"overrunId": overrun_id, "overrunStatus": status}]}
