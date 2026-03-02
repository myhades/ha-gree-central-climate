from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .bridge import GreeBridgeError, GreeProtocolClient
from .const import (
    CONF_CONTROLLER_MAC,
    CONF_FAKE_SERVER,
    CONF_TEMP_SENSORS,
    DEFAULT_CONTROLLER_NAME,
    DEFAULT_MANUFACTURER,
    DEFAULT_SCAN_INTERVAL,
    controller_entry_title,
    controller_identifier,
    indoor_identifier,
)
from .models import GreeDataSnapshot

_LOGGER = logging.getLogger(__name__)


def _should_migrate_controller_name(current_name: str | None, mac: str) -> bool:
    """Return whether a controller device name should be updated to the new default."""
    if current_name is None:
        return True

    legacy_names = {
        DEFAULT_CONTROLLER_NAME,
        f"Gree {mac.upper()}",
    }
    return current_name in legacy_names


class GreeCoordinator(DataUpdateCoordinator[GreeDataSnapshot]):
    """Wrap the low-level protocol client in a HA-friendly coordinator."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"gree_central_{config_entry.entry_id}",
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self.config_entry = config_entry
        self.client = GreeProtocolClient(
            hass,
            config_entry.data.get(CONF_HOST),
            config_entry.data.get(CONF_CONTROLLER_MAC),
            fake_server_ip=config_entry.options.get(CONF_FAKE_SERVER),
        )
        self._remove_listener = self.client.async_add_listener(self._handle_client_push)

    @property
    def temp_sensor_map(self) -> dict[str, str]:
        """Return the configured indoor-unit temperature sensor mappings."""
        return dict(self.config_entry.options.get(CONF_TEMP_SENSORS, {}))

    async def async_initialize(self) -> None:
        """Connect once before entities are created."""
        snapshot = await self.client.async_connect()
        self.async_set_updated_data(snapshot)
        self.async_sync_entry()
        self.async_sync_device_registry()

    async def async_shutdown(self) -> None:
        """Stop background resources."""
        self._remove_listener()
        await self.client.async_shutdown()

    async def async_send_command(
        self, subdevice_mac: str, options: dict[str, int]
    ) -> None:
        """Send a command and immediately push the updated snapshot."""
        try:
            snapshot = await self.client.async_send_command(subdevice_mac, options)
        except GreeBridgeError as err:
            raise UpdateFailed(str(err)) from err

        self.async_set_updated_data(snapshot)
        self.async_sync_entry()
        self.async_sync_device_registry()

    async def _async_update_data(self) -> GreeDataSnapshot:
        try:
            snapshot = await self.client.async_refresh_all()
        except GreeBridgeError as err:
            raise UpdateFailed(str(err)) from err

        self.async_sync_entry()
        self.async_sync_device_registry()
        return snapshot

    @callback
    def async_sync_entry(self) -> None:
        """Persist runtime-resolved host metadata back into the config entry."""
        controller = self.client.controller
        host = self.client.host
        if controller is None or host is None:
            return

        new_data = dict(self.config_entry.data)
        changed = False

        if new_data.get(CONF_HOST) != host:
            new_data[CONF_HOST] = host
            changed = True

        controller_mac = controller.mac.lower()
        if new_data.get(CONF_CONTROLLER_MAC) != controller_mac:
            new_data[CONF_CONTROLLER_MAC] = controller_mac
            changed = True

        title = controller_entry_title(controller.mac)
        if changed or title != self.config_entry.title:
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data=new_data,
                title=title,
            )

    @callback
    def async_sync_device_registry(self) -> None:
        """Create or update devices in the HA device registry."""
        if self.data is None or self.data.controller is None:
            return

        controller = self.data.controller
        device_registry = dr.async_get(self.hass)
        controller_id = controller_identifier(controller.mac)
        controller_device = device_registry.async_get_device(identifiers={controller_id})
        controller_kwargs = {
            "config_entry_id": self.config_entry.entry_id,
            "identifiers": {controller_id},
            "manufacturer": controller.manufacturer or DEFAULT_MANUFACTURER,
            "model": controller.model or controller.model_id,
            "serial_number": controller.mac,
            "sw_version": controller.firmware,
            "hw_version": controller.catalog,
        }
        if controller_device is None:
            controller_kwargs["name"] = controller.name

        controller_device = device_registry.async_get_or_create(
            **controller_kwargs
        )

        if (
            controller_device.name_by_user is None
            and _should_migrate_controller_name(controller_device.name, controller.mac)
            and controller_device.name != controller.name
        ):
            device_registry.async_update_device(
                controller_device.id,
                name=controller.name,
            )

        for snapshot in self.data.devices.values():
            device = snapshot.info
            indoor_id = indoor_identifier(controller.mac, device.mac)
            indoor_device = device_registry.async_get_device(identifiers={indoor_id})
            indoor_kwargs = {
                "config_entry_id": self.config_entry.entry_id,
                "identifiers": {indoor_id},
                "manufacturer": device.manufacturer
                or controller.manufacturer
                or DEFAULT_MANUFACTURER,
                "model": device.model or device.model_id,
                "serial_number": device.mac,
                "sw_version": device.firmware or controller.firmware,
                "hw_version": device.catalog,
                "via_device": controller_id,
            }
            if indoor_device is None:
                indoor_kwargs["name"] = device.name

            device_registry.async_get_or_create(
                **indoor_kwargs
            )

    @callback
    def _handle_client_push(self) -> None:
        snapshot = self.client.snapshot
        self.async_set_updated_data(snapshot)
