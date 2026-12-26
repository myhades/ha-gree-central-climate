from __future__ import annotations

from typing import Any

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MIDDLE,
    PRESET_NONE,
    PRESET_SLEEP,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    ATTR_UNIT_OF_MEASUREMENT,
    PRECISION_WHOLE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CONF_CONTROLLER_MAC,
    DEFAULT_CURRENT_TEMPERATURE,
    DEFAULT_MANUFACTURER,
    DEFAULT_TARGET_TEMP_STEP,
    MAX_TEMP,
    MIN_TEMP,
    climate_unique_id,
    default_indoor_name,
    indoor_identifier,
)
from .coordinator import GreeConfigEntry, GreeCoordinator
from .models import GreeDeviceSnapshot
from .utils import maybe_float

HVAC_MODES = [
    HVACMode.AUTO,
    HVACMode.COOL,
    HVACMode.DRY,
    HVACMode.FAN_ONLY,
    HVACMode.HEAT,
    HVACMode.OFF,
]
FAN_MEDIUM_LOW = "medium_low"
FAN_MEDIUM_HIGH = "medium_high"
FAN_TURBO = "turbo"
FAN_MODES = [
    FAN_AUTO,
    FAN_LOW,
    FAN_MEDIUM_LOW,
    FAN_MIDDLE,
    FAN_MEDIUM_HIGH,
    FAN_HIGH,
    FAN_TURBO,
]
LEGACY_FAN_MODE_ALIASES = {
    "medium-low": FAN_MEDIUM_LOW,
    "medium-high": FAN_MEDIUM_HIGH,
}
PRESET_MODES = [PRESET_NONE, PRESET_SLEEP]

TURBO_WIND_SPEED = 6
TURBO_COMMAND_DISABLED = 0
TURBO_COMMAND_ENABLED = 1
# The gateway echoes command value 1 before settling to status value 7.
TURBO_STATE_ENABLED_VALUES = frozenset((TURBO_COMMAND_ENABLED, 7))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GreeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Gree climate entities from a config entry."""
    coordinator: GreeCoordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def async_add_new_devices() -> None:
        if not coordinator.last_update_success or coordinator.data is None:
            return
        new_devices = set(coordinator.data.devices) - known_devices
        if new_devices:
            known_devices.update(new_devices)
            async_add_entities(
                [GreeClimateEntity(coordinator, mac) for mac in sorted(new_devices)]
            )

    async_add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(async_add_new_devices))


class GreeClimateEntity(CoordinatorEntity[GreeCoordinator], ClimateEntity):
    """Representation of one indoor Gree climate unit."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "indoor_unit"
    _attr_hvac_modes = HVAC_MODES
    _attr_fan_modes = FAN_MODES
    _attr_preset_modes = PRESET_MODES
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_target_temperature_step = DEFAULT_TARGET_TEMP_STEP
    _attr_precision = PRECISION_WHOLE
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, coordinator: GreeCoordinator, subdevice_mac: str) -> None:
        super().__init__(coordinator)
        self._subdevice_mac = subdevice_mac
        controller = coordinator.data.controller
        controller_mac = (
            controller.mac
            if controller is not None
            else coordinator.config_entry.data.get(CONF_CONTROLLER_MAC, "unknown")
        )
        self._attr_unique_id = climate_unique_id(controller_mac, subdevice_mac)
        self._current_temperature = DEFAULT_CURRENT_TEMPERATURE
        self._temp_sensor_entity_id = coordinator.temp_sensor_map.get(subdevice_mac)

    async def async_added_to_hass(self) -> None:
        """Register sensor listeners after the entity is added."""
        await super().async_added_to_hass()
        if self._temp_sensor_entity_id is None:
            return

        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                self._temp_sensor_entity_id,
                self._async_handle_temp_sensor_change,
            )
        )
        state = self.hass.states.get(self._temp_sensor_entity_id)
        self._update_current_temperature_from_state(state)

    @property
    def available(self) -> bool:
        snapshot = self.device_snapshot
        return super().available and snapshot is not None and snapshot.state.available

    @property
    def device_info(self) -> DeviceInfo | None:
        controller = self.coordinator.data.controller
        if controller is None or self.coordinator.controller_device_id is None:
            return None

        snapshot = self.device_snapshot
        if snapshot is None:
            return DeviceInfo(
                identifiers={indoor_identifier(controller.mac, self._subdevice_mac)},
                name=default_indoor_name(self._subdevice_mac),
                manufacturer=controller.manufacturer or DEFAULT_MANUFACTURER,
                serial_number=self._subdevice_mac,
                sw_version=controller.firmware,
                hw_version=controller.catalog,
                via_device_id=self.coordinator.controller_device_id,
            )

        device = snapshot.info
        return DeviceInfo(
            identifiers={indoor_identifier(controller.mac, device.mac)},
            manufacturer=device.manufacturer
            or controller.manufacturer
            or DEFAULT_MANUFACTURER,
            model=device.model or device.model_id,
            serial_number=device.mac,
            sw_version=device.firmware or controller.firmware,
            hw_version=device.catalog,
            via_device_id=self.coordinator.controller_device_id,
        )

    @property
    def current_temperature(self) -> float | None:
        return self._current_temperature

    @property
    def target_temperature(self) -> float:
        snapshot = self.device_snapshot
        if snapshot is None:
            return float(DEFAULT_CURRENT_TEMPERATURE)

        options = snapshot.state.options
        value = float(options.get("SetTem", 26))
        decimal = options.get("Add0.1", 0)
        if decimal:
            value += int(decimal) * 0.1
        return value

    @property
    def hvac_mode(self) -> HVACMode:
        snapshot = self.device_snapshot
        if snapshot is None:
            return HVACMode.OFF

        options = snapshot.state.options
        if options.get("Pow", 0) == 0:
            return HVACMode.OFF
        index = options.get("Mod", 0)
        if 0 <= index < len(HVAC_MODES) - 1:
            return HVAC_MODES[index]
        return HVACMode.OFF

    @property
    def fan_mode(self) -> str:
        snapshot = self.device_snapshot
        if snapshot is None:
            return FAN_AUTO

        options = snapshot.state.options
        if (
            options.get("WdSpd") == TURBO_WIND_SPEED
            and options.get("Tur") in TURBO_STATE_ENABLED_VALUES
        ):
            return FAN_TURBO

        index = options.get("WdSpd", 0)
        if 0 <= index < TURBO_WIND_SPEED:
            return FAN_MODES[index]
        return FAN_AUTO

    @property
    def preset_mode(self) -> str:
        snapshot = self.device_snapshot
        if snapshot is None:
            return PRESET_NONE

        if snapshot.state.options.get("SwhSlp", 0) != 0:
            return PRESET_SLEEP
        return PRESET_NONE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        controller = self.coordinator.data.controller
        snapshot = self.device_snapshot
        if controller is None:
            return {"device_mac": self._subdevice_mac}

        if snapshot is None:
            return {
                "device_mac": self._subdevice_mac,
                "controller_mac": controller.mac,
                "device_missing": True,
            }

        device = snapshot.info

        attributes: dict[str, Any] = {
            "device_mac": device.mac,
            "controller_mac": controller.mac,
        }

        if self._temp_sensor_entity_id:
            attributes["temperature_sensor_entity_id"] = self._temp_sensor_entity_id
        if device.model:
            attributes["device_model"] = device.model
        if device.model_id:
            attributes["device_model_id"] = device.model_id
        if device.firmware:
            attributes["device_firmware"] = device.firmware
        if controller.model:
            attributes["controller_model"] = controller.model
        if controller.model_id:
            attributes["controller_model_id"] = controller.model_id
        if controller.firmware:
            attributes["controller_firmware"] = controller.firmware

        return attributes

    async def async_turn_on(self) -> None:
        await self.coordinator.async_send_command(self._subdevice_mac, {"Pow": 1})

    async def async_turn_off(self) -> None:
        await self.coordinator.async_send_command(self._subdevice_mac, {"Pow": 0})

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return

        integer, decimal = divmod(round(float(temperature) * 10), 10)
        await self.coordinator.async_send_command(
            self._subdevice_mac,
            {"SetTem": integer, "Add0.1": decimal},
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode not in HVAC_MODES:
            raise HomeAssistantError(f"Unsupported HVAC mode: {hvac_mode}")

        if hvac_mode == HVACMode.OFF:
            await self.coordinator.async_send_command(self._subdevice_mac, {"Pow": 0})
            return

        await self.coordinator.async_send_command(
            self._subdevice_mac,
            {"Mod": HVAC_MODES.index(hvac_mode), "Pow": 1},
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        fan_mode = LEGACY_FAN_MODE_ALIASES.get(fan_mode, fan_mode)
        if fan_mode not in FAN_MODES:
            raise HomeAssistantError(f"Unsupported fan mode: {fan_mode}")

        if fan_mode == FAN_TURBO:
            await self.coordinator.async_send_command(
                self._subdevice_mac,
                {"WdSpd": TURBO_WIND_SPEED, "Tur": TURBO_COMMAND_ENABLED},
            )
            return

        await self.coordinator.async_send_command(
            self._subdevice_mac,
            {
                "WdSpd": FAN_MODES.index(fan_mode),
                "Tur": TURBO_COMMAND_DISABLED,
            },
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode == PRESET_SLEEP:
            await self.coordinator.async_send_command(
                self._subdevice_mac,
                {"SwhSlp": 1, "Quiet": 1},
            )
            return

        await self.coordinator.async_send_command(
            self._subdevice_mac,
            {"SwhSlp": 0, "Quiet": 0},
        )

    @property
    def device_snapshot(self) -> GreeDeviceSnapshot | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.devices.get(self._subdevice_mac)

    @callback
    def _async_handle_temp_sensor_change(self, event: Any) -> None:
        self._update_current_temperature_from_state(event.data["new_state"])

    @callback
    def _update_current_temperature_from_state(self, state: Any) -> None:
        if state is None:
            self._set_default_current_temperature()
            return

        value = maybe_float(state.state)
        if value is None:
            self._set_default_current_temperature()
            return

        source_unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        if source_unit in (UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT):
            value = TemperatureConverter.convert(
                value,
                source_unit,
                self._attr_temperature_unit,
            )

        self._current_temperature = value
        self.async_write_ha_state()

    @callback
    def _set_default_current_temperature(self) -> None:
        self._current_temperature = DEFAULT_CURRENT_TEMPERATURE
        self.async_write_ha_state()
