"""Diagnostics for Gree Central Climate."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_FAKE_SERVER, CONF_TEMP_SENSORS
from .coordinator import GreeConfigEntry
from .models import GreeControllerInfo, GreeSubDeviceInfo

_REDACT_FIELDS = {"mac", "host", "name"}
_DISCOVERY_FIELDS = {
    "t",
    "bc",
    "brand",
    "catalog",
    "mid",
    "model",
    "series",
    "vender",
    "ver",
    "lock",
    "subCnt",
}


def _device_info(info: GreeControllerInfo | GreeSubDeviceInfo) -> dict[str, Any]:
    result = asdict(info)
    # Export only known metadata; never include session keys or raw packets.
    result["raw"] = {
        key: value for key, value in info.raw.items() if key in _DISCOVERY_FIELDS
    }
    return async_redact_data(result, _REDACT_FIELDS)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: GreeConfigEntry
) -> dict[str, Any]:
    """Return cached state without contacting or changing the controller."""
    coordinator = getattr(entry, "runtime_data", None)
    snapshot = coordinator.data if coordinator is not None else None
    return {
        "configuration": {
            "version": entry.version,
            "fake_server_enabled": bool(entry.options.get(CONF_FAKE_SERVER)),
            "temperature_sensor_count": len(entry.options.get(CONF_TEMP_SENSORS, {})),
        },
        "last_update_success": (
            coordinator.last_update_success if coordinator is not None else None
        ),
        "controller": (
            _device_info(snapshot.controller)
            if snapshot is not None and snapshot.controller is not None
            else None
        ),
        "devices": [
            {
                "index": index,
                "info": _device_info(device.info),
                "state": asdict(device.state),
            }
            for index, device in enumerate(
                snapshot.devices.values() if snapshot is not None else (), start=1
            )
        ],
    }
