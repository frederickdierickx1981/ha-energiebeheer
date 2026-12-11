"""EEBUS JSON: every object is written as an array of single-key objects (ship-go ship/helper.go)."""

from __future__ import annotations

from typing import Any


def _encode(value: Any) -> Any:
    if isinstance(value, dict):
        return [{key: _encode(item)} for key, item in value.items()]
    if isinstance(value, list):
        return [_encode(item) for item in value]
    return value


def to_eebus(message: dict[str, Any]) -> dict[str, Any]:
    """Plain JSON → EEBUS JSON. The top level stays an object with one key, as in ship-go."""
    if len(message) != 1:
        raise ValueError("an EEBUS message has exactly one top-level key")
    ((key, value),) = message.items()
    return {key: _encode(value)}


def _is_object(items: list[Any]) -> bool:
    if not all(isinstance(item, dict) and len(item) == 1 for item in items):
        return False
    keys = [next(iter(item)) for item in items]
    return len(set(keys)) == len(keys)


def from_eebus(value: Any) -> Any:
    """EEBUS JSON → plain JSON. An empty array becomes an empty object, as in ship-go."""
    if isinstance(value, dict):
        return {key: from_eebus(item) for key, item in value.items()}
    if isinstance(value, list):
        if not value:
            return {}
        if _is_object(value):
            return {key: from_eebus(item) for entry in value for key, item in entry.items()}
        return [from_eebus(item) for item in value]
    return value
