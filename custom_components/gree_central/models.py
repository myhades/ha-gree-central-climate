from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


DEFAULT_AC_OPTIONS = {
    "Pow": 0,
    "Mod": 0,
    "WdSpd": 0,
    "SetTem": 26,
    "SwhSlp": 0,
    "Quiet": 0,
    "Tur": 6,
    "Add0.1": 0,
}


def default_ac_options() -> dict[str, int]:
    """Return a mutable copy of the default protocol state."""
    return DEFAULT_AC_OPTIONS.copy()


@dataclass(slots=True)
class GreeControllerInfo:
    mac: str
    host: str
    name: str
    sub_count: int = 0
    manufacturer: str | None = None
    catalog: str | None = None
    model: str | None = None
    model_id: str | None = None
    firmware: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class GreeSubDeviceInfo:
    mac: str
    name: str
    manufacturer: str | None = None
    catalog: str | None = None
    model: str | None = None
    model_id: str | None = None
    firmware: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class GreeSubDeviceState:
    available: bool = False
    current_temperature: float | None = None
    options: dict[str, int] = field(default_factory=default_ac_options)


@dataclass(frozen=True, slots=True)
class GreeDeviceSnapshot:
    info: GreeSubDeviceInfo
    state: GreeSubDeviceState


@dataclass(frozen=True, slots=True)
class GreeDataSnapshot:
    controller: GreeControllerInfo | None = None
    devices: dict[str, GreeDeviceSnapshot] = field(default_factory=dict)
