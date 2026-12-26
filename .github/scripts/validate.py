"""Offline release checks. Run from the repository root with HA installed."""

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from string import Formatter
from types import MappingProxyType
from unittest.mock import AsyncMock

from homeassistant import config_entries as ce
from homeassistant.const import UnitOfTemperature
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from custom_components.gree_central import climate, config_flow, diagnostics
from custom_components.gree_central.ciper import ciperEncrypt
from custom_components.gree_central.const import DOMAIN, MIN_HA_VERSION
from custom_components.gree_central.coordinator import GreeCoordinator

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ROOT / "custom_components" / DOMAIN


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def placeholders(data: dict) -> dict:
    return {
        key: placeholders(value)
        if isinstance(value, dict)
        else sorted(name for _, name, _, _ in Formatter().parse(value) if name)
        for key, value in data.items()
    }


def check_metadata() -> None:
    manifest = read_json(COMPONENT / "manifest.json")
    hacs = read_json(ROOT / "hacs.json")
    assert manifest["domain"] == DOMAIN and manifest["name"] == hacs["name"]
    assert hacs["homeassistant"] == MIN_HA_VERSION
    assert manifest["config_flow"]
    # HA's other integrations share the preinstalled Crypto namespace.
    assert not any(
        req.lower().startswith("pycryptodome") for req in manifest["requirements"]
    )
    schema = placeholders(read_json(COMPONENT / "strings.json"))
    translations = COMPONENT / "translations"
    assert (translations / "en.json").is_file()
    for path in translations.glob("*.json"):
        assert placeholders(read_json(path)) == schema, path


async def check_protocol(config_dir: str) -> None:
    host, controller, unit = "192.0.2.1", "001122334455", "aabbcc112233"
    hass = HomeAssistant(config_dir)
    hass.config_entries = ce.ConfigEntries(hass, {})
    entry = ce.ConfigEntry(
        domain=DOMAIN,
        title="Offline check",
        source="user",
        unique_id=controller,
        data={"host": host, "controller_mac": controller},
        options={},
        version=config_flow.GreeConfigFlow.VERSION,
        minor_version=1,
        discovery_keys=MappingProxyType({}),
        subentries_data=[],
        state=ce.ConfigEntryState.SETUP_IN_PROGRESS,
    )
    hass.config_entries._entries[entry.entry_id] = entry
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    coordinator = GreeCoordinator(hass, entry)
    entry.runtime_data = coordinator
    client = coordinator.client

    async def receive(payload: dict) -> None:
        await client._async_process_wire_message(json.dumps(payload), host)

    async def reply(request: dict, *, index: int = 0) -> None:
        match request["t"]:
            case "bind":
                await receive({"t": "bindOk", "key": "0123456789abcdef"})
            case "subDev":
                await receive({"t": "subList", "list": [{"mac": unit}]})
            case "cmd":
                await receive(
                    {
                        "t": "res",
                        "mac": unit.upper(),
                        "opt": request["opt"],
                        "val": request["p"],
                    }
                )
            case "status":
                state = {
                    "t": "dat",
                    "mac": unit.upper(),
                    "cols": ["Pow", "SetTem"],
                    "dat": [1, 25],
                }
                await receive(
                    {"t": "pack", "pack": ciperEncrypt(state, "0123456789abcdef")}
                )
            case _:
                raise AssertionError(request["t"])

    async def discover(message: dict, address: str) -> None:
        assert message == {"t": "scan"} and address == host
        device = {"t": "dev", "mac": controller, "subCnt": 1}
        await receive({"t": "pack", "pack": ciperEncrypt(device)})

    client.async_setup = AsyncMock()
    client._async_send_udp = discover
    client._async_send_packed_message = reply
    try:
        await coordinator.async_config_entry_first_refresh()
        entity = climate.GreeClimateEntity(coordinator, unit)
        assert entity.available
        assert entity.native_temperature_unit == UnitOfTemperature.CELSIUS
        assert entity.device_info.via_device_id == coordinator.controller_device_id
        assert coordinator.controller_device_id is not None
        await entity.async_set_temperature(temperature=25)
        assert entity.native_target_temperature == 25
        report = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        assert all(
            value not in json.dumps(report) for value in (host, controller, unit)
        )
        assert not client._response_waiters and not client._status_waiters
    finally:
        await coordinator.async_shutdown()


if __name__ == "__main__":
    check_metadata()
    with tempfile.TemporaryDirectory() as config_dir:
        asyncio.run(asyncio.wait_for(check_protocol(config_dir), timeout=10))
    print(f"Validated {DOMAIN} on Home Assistant {HA_VERSION}")
