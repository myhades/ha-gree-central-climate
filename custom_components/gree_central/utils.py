from __future__ import annotations

import ipaddress
import json
from typing import Any

_JSON_DECODER = json.JSONDecoder()


def clean_host(host: str | None) -> str | None:
    """Normalize a user-provided host string."""
    if host is None:
        return None
    stripped = host.strip()
    return stripped or None


def is_valid_ip_address(host: str) -> bool:
    """Only IPv4 addresses can be used by the controller's AF_INET transport."""
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return True


def coerce_int(value: Any) -> int:
    """Best-effort conversion from protocol values to integers."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return int(str(value).strip())


def maybe_float(value: Any) -> float | None:
    """Parse a state value as float when possible."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def extract_json_messages(buffer: str) -> tuple[list[str], str]:
    """Extract complete JSON objects from a text buffer."""
    messages: list[str] = []
    index = 0
    length = len(buffer)

    while index < length:
        while index < length and buffer[index].isspace():
            index += 1
        if index >= length:
            return messages, ""
        try:
            _, end = _JSON_DECODER.raw_decode(buffer, index)
        except json.JSONDecodeError:
            return messages, buffer[index:]
        messages.append(buffer[index:end])
        index = end

    return messages, ""
