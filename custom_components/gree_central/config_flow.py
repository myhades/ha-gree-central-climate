from __future__ import annotations

import logging

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    OptionsFlowWithConfigEntry,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import device_registry as dr

from .bridge import CannotConnect, MultipleControllersFound, async_validate_connection
from .const import (
    CONF_CONTROLLER_MAC,
    CONF_FAKE_SERVER,
    CONF_TEMP_SENSORS,
    DOMAIN,
    controller_entry_title,
    default_indoor_name,
)
from .utils import clean_host, is_valid_ip_address

_LOGGER = logging.getLogger(__name__)


class GreeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow for Gree Central Climate."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> GreeOptionsFlow:
        """Return the options flow handler."""
        return GreeOptionsFlow(config_entry)

    async def async_step_user(self, user_input: dict | None = None) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            host = clean_host(user_input.get(CONF_HOST))
            if host is not None and not is_valid_ip_address(host):
                errors[CONF_HOST] = "invalid_host"
            else:
                try:
                    snapshot = await async_validate_connection(self.hass, host)
                except MultipleControllersFound:
                    errors["base"] = "multiple_controllers_found"
                except CannotConnect:
                    errors["base"] = "cannot_connect"
                except Exception:  # pragma: no cover - defensive fallback
                    _LOGGER.exception("Unexpected error while validating Gree connection")
                    errors["base"] = "unknown"
                else:
                    controller = snapshot.controller
                    assert controller is not None

                    await self.async_set_unique_id(controller.mac.lower())
                    self._abort_if_unique_id_configured(
                        updates={
                            CONF_HOST: controller.host,
                            CONF_CONTROLLER_MAC: controller.mac.lower(),
                        }
                    )

                    return self.async_create_entry(
                        title=controller_entry_title(controller.mac),
                        data={
                            CONF_HOST: controller.host,
                            CONF_CONTROLLER_MAC: controller.mac.lower(),
                        },
                    )

        suggested_host = ""
        if user_input is not None:
            suggested_host = user_input.get(CONF_HOST, "")

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_HOST,
                        description={"suggested_value": suggested_host},
                    ): str,
                }
            ),
            errors=errors,
        )


class GreeOptionsFlow(OptionsFlowWithConfigEntry):
    """Options flow for Gree Central Climate."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        super().__init__(config_entry)
        self._pending_fake_server = config_entry.options.get(CONF_FAKE_SERVER, "")
        self._pending_sensor_map = dict(config_entry.options.get(CONF_TEMP_SENSORS, {}))
        self._subdevice_macs: list[str] = []
        self._sensor_index = 0

    async def async_step_init(self, user_input: dict | None = None) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            fake_server = clean_host(user_input.get(CONF_FAKE_SERVER))
            if fake_server is not None and not is_valid_ip_address(fake_server):
                errors[CONF_FAKE_SERVER] = "invalid_host"
            else:
                self._pending_fake_server = fake_server or ""
                self._pending_sensor_map = dict(
                    self.config_entry.options.get(CONF_TEMP_SENSORS, {})
                )
                self._subdevice_macs = self._iter_subdevice_macs()
                self._sensor_index = 0
                if not self._subdevice_macs:
                    return self._create_options_entry()
                return await self.async_step_temp_sensor()

        return self.async_show_form(
            step_id="init",
            data_schema=self._build_init_schema(user_input),
            errors=errors,
        )

    async def async_step_temp_sensor(
        self, user_input: dict | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        current_mac = self._subdevice_macs[self._sensor_index]

        if user_input is not None:
            sensor_entity_id = clean_host(user_input.get("temp_sensor"))
            if sensor_entity_id is None:
                self._pending_sensor_map.pop(current_mac, None)
            else:
                try:
                    self._pending_sensor_map[current_mac] = cv.entity_id(sensor_entity_id)
                except vol.Invalid:
                    errors["temp_sensor"] = "invalid_entity_id"

            if not errors:
                self._sensor_index += 1
                if self._sensor_index >= len(self._subdevice_macs):
                    return self._create_options_entry()
                return await self.async_step_temp_sensor()

        suggested_value = self._pending_sensor_map.get(current_mac, "")
        if user_input is not None:
            suggested_value = user_input.get("temp_sensor", suggested_value)

        return self.async_show_form(
            step_id="temp_sensor",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        "temp_sensor",
                        description={"suggested_value": suggested_value},
                    ): str,
                }
            ),
            description_placeholders={
                "device_name": default_indoor_name(current_mac),
                "device_mac": current_mac.upper(),
                "current_index": str(self._sensor_index + 1),
                "total_devices": str(len(self._subdevice_macs)),
            },
            errors=errors,
        )

    def _build_init_schema(self, user_input: dict | None) -> vol.Schema:
        current_options = dict(self.config_entry.options)
        fake_server = current_options.get(CONF_FAKE_SERVER, "")
        if user_input is not None:
            fake_server = user_input.get(CONF_FAKE_SERVER, "")

        return vol.Schema(
            {
                vol.Optional(
                    CONF_FAKE_SERVER,
                    description={"suggested_value": fake_server},
                ): str,
            }
        )

    def _iter_subdevice_macs(self) -> list[str]:
        runtime_data = getattr(self.config_entry, "runtime_data", None)
        if runtime_data is not None and getattr(runtime_data, "data", None) is not None:
            return sorted(runtime_data.data.devices)

        device_registry = dr.async_get(self.hass)
        registry_devices: set[str] = set()
        for device in dr.async_entries_for_config_entry(
            device_registry, self.config_entry.entry_id
        ):
            if device.via_device is None:
                continue

            mac = (device.serial_number or "").lower()
            if not mac:
                continue

            registry_devices.add(mac)

        if registry_devices:
            return sorted(registry_devices)

        sensor_map = self.config_entry.options.get(CONF_TEMP_SENSORS, {})
        return sorted(sensor_map)

    def _create_options_entry(self) -> FlowResult:
        return self.async_create_entry(
            title="",
            data={
                CONF_FAKE_SERVER: self._pending_fake_server,
                CONF_TEMP_SENSORS: self._pending_sensor_map,
            },
        )
