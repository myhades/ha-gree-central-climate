from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .bridge import CannotConnect, GreeBridgeError, GreeProtocolClient
from .const import (
    CONF_CONTROLLER_MAC,
    CONF_FAKE_SERVER,
    CONF_TEMP_SENSORS,
    DEFAULT_MANUFACTURER,
    DEFAULT_SCAN_INTERVAL,
    controller_identifier,
    indoor_identifier,
)
from .models import GreeDataSnapshot

_LOGGER = logging.getLogger(__name__)

type GreeConfigEntry = ConfigEntry[GreeCoordinator]


class GreeCoordinator(DataUpdateCoordinator[GreeDataSnapshot]):
    """Wrap the low-level protocol client in a HA-friendly coordinator."""

    config_entry: GreeConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: GreeConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"gree_central_{config_entry.entry_id}",
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self.client = GreeProtocolClient(
            hass,
            config_entry.data.get(CONF_HOST),
            config_entry.data.get(CONF_CONTROLLER_MAC),
            fake_server_ip=config_entry.options.get(CONF_FAKE_SERVER),
        )
        self._remove_listener = self.client.async_add_listener(self._handle_client_push)
        self._device_registry_signature: tuple[Any, ...] | None = None
        self.controller_device_id: str | None = None
        self._ready = False
        self._refreshing = False

    @property
    def temp_sensor_map(self) -> dict[str, str]:
        """Return the configured indoor-unit temperature sensor mappings."""
        return dict(self.config_entry.options.get(CONF_TEMP_SENSORS, {}))

    async def _async_setup(self) -> None:
        """Open the transport before the coordinator's first refresh."""
        try:
            await self.client.async_setup()
        except (GreeBridgeError, OSError) as err:
            raise UpdateFailed(str(err)) from err

    async def async_shutdown(self) -> None:
        """Stop background resources."""
        self._ready = False
        await super().async_shutdown()
        self._remove_listener()
        await self.client.async_shutdown()

    async def async_send_command(
        self, subdevice_mac: str, options: dict[str, int]
    ) -> None:
        """Send a command and immediately push the updated snapshot."""
        try:
            snapshot = await self.client.async_send_command(subdevice_mac, options)
        except (GreeBridgeError, OSError) as err:
            raise HomeAssistantError(str(err)) from err

        self._maybe_sync_device_registry(snapshot)
        self.async_set_updated_data(snapshot)

    async def _async_update_data(self) -> GreeDataSnapshot:
        self._refreshing = True
        try:
            snapshot = await self.client.async_refresh_all()
        except (CannotConnect, ConnectionError, TimeoutError) as err:
            raise UpdateFailedUnreachable(str(err)) from err
        except (GreeBridgeError, OSError) as err:
            raise UpdateFailed(str(err)) from err
        finally:
            self._refreshing = False

        self._maybe_sync_device_registry(snapshot)
        self._ready = True
        return snapshot

    @callback
    def async_sync_device_registry(
        self, data_snapshot: GreeDataSnapshot | None = None
    ) -> None:
        """Create or update devices in the HA device registry."""
        if data_snapshot is None:
            data_snapshot = self.data

        if data_snapshot is None or data_snapshot.controller is None:
            return

        controller = data_snapshot.controller
        device_registry = dr.async_get(self.hass)
        controller_id = controller_identifier(controller.mac)
        controller_device = device_registry.async_get_device_by_identifier(
            controller_id, self.config_entry.entry_id
        )
        controller_info = dr.DeviceInfo(
            connections={(dr.CONNECTION_NETWORK_MAC, dr.format_mac(controller.mac))},
            identifiers={controller_id},
            manufacturer=controller.manufacturer or DEFAULT_MANUFACTURER,
            model=controller.model or controller.model_id,
            serial_number=controller.mac,
            sw_version=controller.firmware,
            hw_version=controller.catalog,
        )
        if controller_device is None:
            controller_info.name = controller.name

        controller_device = device_registry.async_get_or_create_from_info(
            config_entry_id=self.config_entry.entry_id, device_info=controller_info
        )
        self.controller_device_id = controller_device.id

        for device_snapshot in data_snapshot.devices.values():
            device = device_snapshot.info
            indoor_id = indoor_identifier(controller.mac, device.mac)
            indoor_device = device_registry.async_get_device_by_identifier(
                indoor_id, self.config_entry.entry_id
            )
            indoor_info = dr.DeviceInfo(
                identifiers={indoor_id},
                manufacturer=device.manufacturer
                or controller.manufacturer
                or DEFAULT_MANUFACTURER,
                model=device.model or device.model_id,
                serial_number=device.mac,
                sw_version=device.firmware or controller.firmware,
                hw_version=device.catalog,
                via_device_id=controller_device.id,
            )
            if indoor_device is None:
                indoor_info.name = device.name

            device_registry.async_get_or_create_from_info(
                config_entry_id=self.config_entry.entry_id, device_info=indoor_info
            )

    @callback
    def _handle_client_push(self) -> None:
        # Discovery during reconnect must not mark an incomplete refresh successful.
        if not self._ready or self._refreshing:
            return
        snapshot = self.client.snapshot
        self._maybe_sync_device_registry(snapshot)
        self.async_set_updated_data(snapshot)

    @callback
    def _maybe_sync_device_registry(self, snapshot: GreeDataSnapshot) -> None:
        signature = self._build_device_registry_signature(snapshot)
        if signature == self._device_registry_signature:
            return
        self.async_sync_device_registry(snapshot)
        self._device_registry_signature = signature

    @staticmethod
    def _build_device_registry_signature(
        snapshot: GreeDataSnapshot,
    ) -> tuple[Any, ...]:
        controller = snapshot.controller
        if controller is None:
            return ("no_controller",)

        devices = tuple(
            sorted(
                (
                    mac,
                    device.info.name,
                    device.info.manufacturer,
                    device.info.catalog,
                    device.info.model,
                    device.info.model_id,
                    device.info.firmware,
                )
                for mac, device in snapshot.devices.items()
            )
        )

        return (
            controller.mac,
            controller.host,
            controller.name,
            controller.sub_count,
            controller.manufacturer,
            controller.catalog,
            controller.model,
            controller.model_id,
            controller.firmware,
            devices,
        )
