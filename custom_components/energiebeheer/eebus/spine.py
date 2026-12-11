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
        return {"datagram": {"header": header, "payload": {"cmd": [cmd]}}}

    def read(self, function: str) -> dict[str, Any]:
        return self.datagram("read", {function: {}})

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
