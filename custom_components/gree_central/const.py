from __future__ import annotations

from datetime import timedelta

DOMAIN = "gree_central"
PLATFORMS = ["climate"]

DEFAULT_NAME = "Gree Central Climate"
DEFAULT_MANUFACTURER = "Gree"
DEFAULT_CURRENT_TEMPERATURE = 26.0
DEFAULT_CONTROLLER_NAME = "Gree Controller"

CONF_CONTROLLER_MAC = "controller_mac"
CONF_FAKE_SERVER = "fake_server"
CONF_TEMP_SENSORS = "temp_sensors"

DEFAULT_PORT = 7000
FAKE_SERVER_PORT = 1812
BROADCAST_ADDRESS = "255.255.255.255"

DEFAULT_SCAN_INTERVAL = timedelta(seconds=30)
DISCOVERY_TIMEOUT = 5.0
BIND_TIMEOUT = 5.0
SUBDEVICE_TIMEOUT = 10.0
STATUS_TIMEOUT = 5.0
COMMAND_TIMEOUT = 5.0
REQUEST_SPACING = 0.25

MIN_TEMP = 16
MAX_TEMP = 30
DEFAULT_TARGET_TEMP_STEP = 1.0

CONTROLLER_ID_PREFIX = "controller"
INDOOR_ID_PREFIX = "indoor"


def controller_identifier(mac: str) -> tuple[str, str]:
    """Build the device registry identifier for a controller."""
    return (DOMAIN, f"{CONTROLLER_ID_PREFIX}_{mac.lower()}")


def indoor_identifier(controller_mac: str, mac: str) -> tuple[str, str]:
    """Build the device registry identifier for an indoor unit."""
    return (DOMAIN, f"{INDOOR_ID_PREFIX}_{controller_mac.lower()}_{mac.lower()}")


def climate_unique_id(controller_mac: str, mac: str) -> str:
    """Build the entity unique_id for a climate entity."""
    return f"{DOMAIN}_{controller_mac.lower()}_{mac.lower()}_climate"


def default_controller_name(mac: str) -> str:
    """Build the default controller device name."""
    return f"{DEFAULT_CONTROLLER_NAME} {mac.upper()}"


def controller_entry_title(mac: str) -> str:
    """Build the config entry title for a controller."""
    return default_controller_name(mac)


def default_indoor_name(mac: str) -> str:
    """Build the default indoor-unit device name."""
    return f"Gree {mac.upper()}"
