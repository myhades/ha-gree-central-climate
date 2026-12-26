from __future__ import annotations

import asyncio
import json
import logging
import socket
from collections import defaultdict
from typing import Any, Callable

from homeassistant.core import HomeAssistant, callback

from .ciper import CIPER_KEY, ciperDecrypt, ciperEncrypt
from .const import (
    BIND_TIMEOUT,
    COMMAND_TIMEOUT,
    DEFAULT_MANUFACTURER,
    DEFAULT_PORT,
    DISCOVERY_TIMEOUT,
    REQUEST_SPACING,
    STATUS_FAILURE_THRESHOLD,
    STATUS_TIMEOUT,
    SUBDEVICE_REFRESH_INTERVAL,
    SUBDEVICE_TIMEOUT,
    default_controller_name,
    default_indoor_name,
)
from .fake_server import GreeFakeServer
from .models import (
    GreeControllerInfo,
    GreeDataSnapshot,
    GreeDeviceSnapshot,
    GreeSubDeviceInfo,
    GreeSubDeviceState,
)
from .utils import clean_host, coerce_int, extract_json_messages

_LOGGER = logging.getLogger(__name__)

Listener = Callable[[], None]


class GreeBridgeError(Exception):
    """Base exception for the Gree protocol client."""


class CannotConnect(GreeBridgeError):
    """Raised when the integration cannot reach the controller."""


class GreeProtocolClient:
    """Async protocol client that talks to the Gree gateway."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str | None,
        controller_mac: str | None = None,
        *,
        fake_server_ip: str | None = None,
    ) -> None:
        self.hass = hass
        self._configured_host = clean_host(host)
        self._expected_controller_mac = (
            controller_mac.lower() if controller_mac else None
        )
        self._host = self._configured_host
        self._key = CIPER_KEY
        self._fake_server_ip = clean_host(fake_server_ip)

        self._controller: GreeControllerInfo | None = None
        self._subdevices: dict[str, GreeSubDeviceInfo] = {}
        self._pending_subdevices: dict[str, GreeSubDeviceInfo] | None = None
        self._subdevice_tasks: set[asyncio.Task[None]] = set()
        self._last_subdevice_refresh = 0.0
        self._states: dict[str, GreeSubDeviceState] = {}

        self._udp_socket: socket.socket | None = None
        self._udp_task: asyncio.Task[None] | None = None
        self._command_transport: str | None = None
        self._fake_server = (
            GreeFakeServer(self._async_process_wire_message, self._fake_server_ip)
            if self._fake_server_ip
            else None
        )

        self._listeners: set[Listener] = set()
        self._connect_lock = asyncio.Lock()
        self._device_locks: dict[str, asyncio.Lock] = {}
        self._bind_future: asyncio.Future[None] | None = None
        self._subdevice_event: asyncio.Event | None = None
        self._status_waiters: defaultdict[str, list[asyncio.Future[None]]] = (
            defaultdict(list)
        )
        self._status_failures: dict[str, int] = {}
        self._response_waiters: defaultdict[str, list[asyncio.Future[None]]] = (
            defaultdict(list)
        )

        self._scan_collecting = False
        self._scan_target: str | None = None
        self._scan_results: dict[str, tuple[str, dict[str, Any]]] = {}
        self._scan_event: asyncio.Event | None = None

    @property
    def host(self) -> str | None:
        """Return the currently active controller host."""
        return self._host

    @property
    def controller(self) -> GreeControllerInfo | None:
        """Return controller metadata."""
        return self._controller

    @property
    def subdevice_macs(self) -> list[str]:
        """Return a stable list of indoor-unit MACs."""
        return list(self._subdevices)

    @property
    def snapshot(self) -> GreeDataSnapshot:
        """Return the current immutable data snapshot."""
        controller = None
        if self._controller is not None:
            controller = GreeControllerInfo(
                mac=self._controller.mac,
                host=self._controller.host,
                name=self._controller.name,
                sub_count=self._controller.sub_count,
                manufacturer=self._controller.manufacturer,
                catalog=self._controller.catalog,
                model=self._controller.model,
                model_id=self._controller.model_id,
                firmware=self._controller.firmware,
                raw=dict(self._controller.raw),
            )

        devices: dict[str, GreeDeviceSnapshot] = {}
        for mac, info in self._subdevices.items():
            state = self._states.setdefault(mac, GreeSubDeviceState())
            devices[mac] = GreeDeviceSnapshot(
                info=GreeSubDeviceInfo(
                    mac=info.mac,
                    name=info.name,
                    manufacturer=info.manufacturer,
                    catalog=info.catalog,
                    model=info.model,
                    model_id=info.model_id,
                    firmware=info.firmware,
                    raw=dict(info.raw),
                ),
                state=GreeSubDeviceState(
                    available=state.available,
                    current_temperature=state.current_temperature,
                    options=dict(state.options),
                ),
            )

        return GreeDataSnapshot(controller=controller, devices=devices)

    @callback
    def async_add_listener(self, listener: Listener) -> Callable[[], None]:
        """Register a listener for immediate state pushes."""
        self._listeners.add(listener)

        @callback
        def _remove_listener() -> None:
            self._listeners.discard(listener)

        return _remove_listener

    async def async_setup(self) -> None:
        """Open sockets and optional helpers."""
        await self._async_open_udp_socket()
        if self._fake_server is not None:
            await self._fake_server.async_start()

    async def async_shutdown(self) -> None:
        """Release sockets and background tasks."""
        for task in self._subdevice_tasks:
            task.cancel()
        if self._subdevice_tasks:
            await asyncio.gather(*self._subdevice_tasks, return_exceptions=True)
        self._subdevice_tasks.clear()

        udp_task = self._udp_task
        self._udp_task = None
        if udp_task is not None:
            udp_task.cancel()
            await asyncio.gather(udp_task, return_exceptions=True)

        udp_socket = self._udp_socket
        self._udp_socket = None
        if udp_socket is not None:
            udp_socket.close()

        if self._fake_server is not None:
            await self._fake_server.async_stop()

    async def async_connect(self) -> GreeDataSnapshot:
        """Discover, bind and load sub-devices."""
        async with self._connect_lock:
            _LOGGER.debug("Connecting to Gree controller at %s", self._configured_host)
            await self.async_setup()
            await self._async_discover_controller()
            _LOGGER.debug("Controller at %s discovered; binding session", self._host)
            await self._async_bind_controller()
            _LOGGER.debug("Controller at %s bound; loading indoor units", self._host)
            await self._async_load_subdevices()
            await self._async_refresh_all_once()
            _LOGGER.debug(
                "Connected to controller at %s with %s indoor units",
                self._host,
                len(self._subdevices),
            )
            return self.snapshot

    async def async_reconnect(self) -> GreeDataSnapshot:
        """Recreate the protocol session from scratch."""
        _LOGGER.debug("Reconnecting to controller at %s", self._host)
        self._key = CIPER_KEY
        self._bind_future = None
        self._subdevice_event = None
        snapshot = await self.async_connect()
        _LOGGER.debug("Reconnected to controller at %s", self._host)
        return snapshot

    async def async_refresh_all(self) -> GreeDataSnapshot:
        """Refresh status for all known indoor units."""
        if self._controller is None or not self._subdevices:
            return await self.async_connect()

        if (
            asyncio.get_running_loop().time() - self._last_subdevice_refresh
            >= SUBDEVICE_REFRESH_INTERVAL
        ):
            async with self._connect_lock:
                try:
                    await self._async_discover_controller()
                    await self._async_load_subdevices()
                except CannotConnect as err:
                    _LOGGER.debug(
                        "Unable to refresh indoor-unit list at %s: %s", self._host, err
                    )
                finally:
                    self._last_subdevice_refresh = asyncio.get_running_loop().time()

        try:
            await self._async_refresh_all_once()
        except CannotConnect as err:
            _LOGGER.debug("Status refresh at %s failed: %s", self._host, err)
            await self.async_reconnect()
        return self.snapshot

    async def async_send_command(
        self, subdevice_mac: str, options: dict[str, int]
    ) -> GreeDataSnapshot:
        """Send a command to one indoor unit and wait for fresh state."""
        if self._controller is None:
            await self.async_connect()

        device_lock = self._device_locks.setdefault(subdevice_mac, asyncio.Lock())
        async with device_lock:
            options = {key: int(value) for key, value in options.items()}
            _LOGGER.debug(
                "Sending command to indoor unit %s at %s: %s",
                subdevice_mac,
                self._host,
                options,
            )
            response_waiter = self._create_waiter(self._response_waiters, subdevice_mac)
            try:
                await self._async_send_packed_message(
                    {
                        "opt": list(options),
                        "p": [int(value) for value in options.values()],
                        "t": "cmd",
                        "sub": subdevice_mac,
                    }
                )
                try:
                    await asyncio.wait_for(response_waiter, COMMAND_TIMEOUT)
                except TimeoutError as err:
                    raise CannotConnect(
                        f"Timed out waiting for command response from {subdevice_mac}"
                    ) from err
                _LOGGER.debug("Command acknowledged by indoor unit %s", subdevice_mac)
            except (GreeBridgeError, OSError) as err:
                _LOGGER.debug(
                    "Command to indoor unit %s failed: %s", subdevice_mac, err
                )
                raise
            finally:
                self._discard_waiter(
                    self._response_waiters, subdevice_mac, response_waiter
                )

            try:
                await self.async_refresh_subdevice(subdevice_mac)
            except (GreeBridgeError, OSError) as err:
                _LOGGER.debug(
                    "Command acknowledged but status refresh failed for %s: %s",
                    subdevice_mac,
                    err,
                )
                raise
            _LOGGER.debug(
                "Post-command status for indoor unit %s: %s",
                subdevice_mac,
                {key: self._states[subdevice_mac].options.get(key) for key in options},
            )
            return self.snapshot

    async def async_refresh_subdevice(self, subdevice_mac: str) -> None:
        """Refresh status for one indoor unit."""
        status_waiter = self._create_waiter(self._status_waiters, subdevice_mac)
        try:
            await self._async_send_packed_message(
                self._build_status_request(subdevice_mac)
            )
            try:
                await asyncio.wait_for(status_waiter, STATUS_TIMEOUT)
            except TimeoutError as err:
                self._record_status_timeout(subdevice_mac)
                raise CannotConnect(
                    f"Timed out waiting for status from {subdevice_mac}"
                ) from err
        finally:
            self._discard_waiter(self._status_waiters, subdevice_mac, status_waiter)

    async def _async_open_udp_socket(self) -> None:
        if self._udp_socket is not None:
            if self._udp_task is not None and not self._udp_task.done():
                return
            self._udp_socket.close()
            self._udp_socket = None

        udp_socket: socket.socket | None = None
        try:
            udp_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp_socket.bind(("0.0.0.0", 0))
            udp_socket.setblocking(False)
        except OSError as err:
            if udp_socket is not None:
                udp_socket.close()
            raise CannotConnect(f"Unable to open UDP socket: {err}") from err

        self._udp_socket = udp_socket
        self._udp_task = asyncio.create_task(self._async_udp_reader())
        _LOGGER.debug("UDP receiver opened for controller at %s", self._host)

    async def _async_udp_reader(self) -> None:
        assert self._udp_socket is not None
        udp_socket = self._udp_socket
        loop = asyncio.get_running_loop()

        try:
            while True:
                data, address = await loop.sock_recvfrom(udp_socket, 65535)
                host = address[0]
                await self._async_process_wire_message(
                    data.decode("utf-8", errors="ignore"), host
                )
        except asyncio.CancelledError:
            return
        except Exception:
            _LOGGER.exception(
                "UDP receiver for controller at %s stopped unexpectedly; "
                "it will reopen on the next request",
                self._host,
            )
        finally:
            udp_socket.close()
            if self._udp_socket is udp_socket:
                self._udp_socket = None

    async def _async_process_wire_message(self, payload: str, host: str) -> None:
        messages, remainder = extract_json_messages(payload)
        if remainder:
            _LOGGER.debug(
                "Discarding incomplete or invalid packet from %s (%s characters)",
                host,
                len(remainder),
            )
        for message in messages:
            await self._async_process_message(message, host)

    async def _async_process_message(self, message: str, host: str) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as err:
            _LOGGER.debug(
                "Invalid JSON from %s (%s characters, error at %s)",
                host,
                len(message),
                err.pos,
            )
            return

        if not isinstance(payload, dict):
            _LOGGER.debug("Ignoring non-object packet from %s", host)
            return
        try:
            await self._async_handle_payload(payload, host)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as err:
            # Exception text can contain values from the decrypted packet.
            _LOGGER.debug(
                "Ignoring malformed packet from %s (%s characters, %s)",
                host,
                len(message),
                type(err).__name__,
            )

    async def _async_handle_payload(self, payload: dict[str, Any], host: str) -> None:
        command = payload.get("t")
        changed = False

        if command == "pack":
            pack = payload.get("pack")
            if not isinstance(pack, str):
                return

            decrypt_error: Exception | None = None
            for key in dict.fromkeys((self._key, CIPER_KEY)):
                try:
                    inner_message = ciperDecrypt(pack, key)
                except Exception as err:
                    decrypt_error = err
                    continue
                await self._async_process_message(inner_message, host)
                return

            _LOGGER.debug(
                "Unable to decrypt packet from %s (%s)",
                host,
                type(decrypt_error).__name__,
            )
            return

        if command == "dev":
            changed = self._handle_dev_message(payload, host)
        elif command == "bindOk":
            key = payload["key"]
            if not isinstance(key, str) or len(key.encode("utf-8")) not in (16, 24, 32):
                raise ValueError("Invalid session key")
            self._key = key
            if self._bind_future is not None and not self._bind_future.done():
                self._bind_future.set_result(None)
            changed = True
        elif command == "subList":
            changed = self._handle_sublist_message(payload)
        elif command == "dat":
            changed = self._handle_status_message(payload)
            self._resolve_waiters(self._status_waiters, payload["mac"])
        elif command == "res":
            changed = self._handle_response_message(payload)
            self._resolve_waiters(self._response_waiters, payload["mac"])

        if changed:
            self._notify_listeners()

    def _handle_dev_message(self, payload: dict[str, Any], host: str) -> bool:
        mac = str(payload.get("mac", "")).lower()
        if not mac:
            return False

        if self._scan_collecting and host == self._scan_target:
            self._scan_results[host] = (host, payload)
            if self._scan_event is not None:
                self._scan_event.set()

        if self._expected_controller_mac and mac != self._expected_controller_mac:
            return False
        if self._controller is not None and mac != self._controller.mac.lower():
            return False

        controller = self._controller
        manufacturer = payload.get("brand") or DEFAULT_MANUFACTURER
        model = payload.get("model")
        model_id = payload.get("mid")
        firmware = payload.get("ver")
        catalog = payload.get("catalog")
        name = default_controller_name(mac)
        sub_count = coerce_int(payload.get("subCnt", 0))

        if controller is None:
            self._controller = GreeControllerInfo(
                mac=mac,
                host=host,
                name=name,
                sub_count=sub_count,
                manufacturer=manufacturer,
                catalog=catalog,
                model=model,
                model_id=model_id,
                firmware=firmware,
                raw=dict(payload),
            )
            self._host = host
            return True

        changed = False
        changed |= controller.host != host
        changed |= controller.name != name
        changed |= controller.sub_count != sub_count
        changed |= controller.manufacturer != manufacturer
        changed |= controller.catalog != catalog
        changed |= controller.model != model
        changed |= controller.model_id != model_id
        changed |= controller.firmware != firmware
        changed |= controller.raw != payload

        controller.host = host
        controller.name = name
        controller.sub_count = sub_count
        controller.manufacturer = manufacturer
        controller.catalog = catalog
        controller.model = model
        controller.model_id = model_id
        controller.firmware = firmware
        controller.raw = dict(payload)
        self._host = host
        return changed

    def _handle_sublist_message(self, payload: dict[str, Any]) -> bool:
        if self._controller is None:
            return False

        devices = (
            self._pending_subdevices
            if self._pending_subdevices is not None
            else self._subdevices
        )
        changed = False
        for item in payload.get("list", []):
            mac = str(item.get("mac", "")).lower()
            if not mac:
                continue

            existing = devices.get(mac)
            manufacturer = item.get("brand") or self._controller.manufacturer
            info = GreeSubDeviceInfo(
                mac=mac,
                name=default_indoor_name(mac),
                manufacturer=manufacturer,
                catalog=item.get("catalog") or self._controller.catalog,
                model=item.get("model"),
                model_id=item.get("mid"),
                firmware=item.get("ver"),
                raw=dict(item),
            )
            if existing != info:
                devices[mac] = info
                changed = True
            self._states.setdefault(mac, GreeSubDeviceState())

        if self._subdevice_event is not None:
            index = coerce_int(payload.get("i", 0))
            if (
                len(devices) < self._controller.sub_count
                and index < self._controller.sub_count
            ):
                task = self.hass.async_create_task(
                    self._async_request_subdevices(index + 1)
                )
                self._subdevice_tasks.add(task)
                task.add_done_callback(self._subdevice_tasks.discard)
            else:
                self._subdevice_event.set()

        return changed and self._pending_subdevices is None

    def _handle_status_message(self, payload: dict[str, Any]) -> bool:
        return self._handle_option_state_message(payload, "cols", "dat")

    def _handle_response_message(self, payload: dict[str, Any]) -> bool:
        return self._handle_option_state_message(payload, "opt", "val")

    def _handle_option_state_message(
        self, payload: dict[str, Any], option_key: str, value_key: str
    ) -> bool:
        mac = str(payload.get("mac", "")).lower()
        if not mac:
            return False

        option_names = payload.get(option_key)
        values = payload.get(value_key)
        if (
            not isinstance(option_names, list)
            or not isinstance(values, list)
            or len(option_names) != len(values)
            or not all(isinstance(key, str) for key in option_names)
        ):
            raise ValueError("Invalid state fields")
        # Validate the whole update before changing availability or clearing failures.
        options = {key: coerce_int(value) for key, value in zip(option_names, values)}
        state = self._states.setdefault(mac, GreeSubDeviceState())
        failures = self._status_failures.get(mac, 0)
        if not state.available and failures >= STATUS_FAILURE_THRESHOLD:
            _LOGGER.info("Indoor unit %s at %s is available again", mac, self._host)
        self._status_failures[mac] = 0
        changed = not state.available
        state.available = True

        for key, coerced in options.items():
            if state.options.get(key) != coerced:
                state.options[key] = coerced
                changed = True

        return changed

    async def _async_discover_controller(self) -> None:
        if self._configured_host is None:
            raise CannotConnect("Controller IP address is required")

        results = await self._async_scan(self._configured_host)

        if not results:
            raise CannotConnect("No Gree controller responded at the configured IP")

        host, payload = results[0]
        self._handle_dev_message(payload, host)

    async def _async_scan(self, target_host: str) -> list[tuple[str, dict[str, Any]]]:
        self._scan_collecting = True
        self._scan_target = target_host
        self._scan_results = {}
        self._scan_event = asyncio.Event()

        try:
            await self._async_send_udp({"t": "scan"}, target_host)
            await asyncio.wait_for(self._scan_event.wait(), DISCOVERY_TIMEOUT)
        except TimeoutError:
            pass
        finally:
            results = list(self._scan_results.values())
            self._scan_collecting = False
            self._scan_target = None
            self._scan_event = None
            self._scan_results = {}

        return results

    async def _async_bind_controller(self) -> None:
        if self._controller is None:
            raise CannotConnect("Controller metadata is unavailable")

        self._bind_future = asyncio.get_running_loop().create_future()
        await self._async_send_packed_message(
            {"mac": self._controller.mac, "t": "bind", "uid": 0},
            index=1,
        )
        try:
            await asyncio.wait_for(self._bind_future, BIND_TIMEOUT)
        except TimeoutError as err:
            raise CannotConnect("Timed out waiting for bindOk") from err
        finally:
            self._bind_future = None

    async def _async_load_subdevices(self) -> None:
        if self._controller is None:
            raise CannotConnect("Controller metadata is unavailable")

        pending: dict[str, GreeSubDeviceInfo] = {}
        self._pending_subdevices = pending
        self._subdevice_event = asyncio.Event()
        try:
            await self._async_request_subdevices(0)
            await asyncio.wait_for(self._subdevice_event.wait(), SUBDEVICE_TIMEOUT)
            if not pending or len(pending) < self._controller.sub_count:
                raise CannotConnect(
                    "Controller reported an incomplete indoor-unit list"
                )
        except TimeoutError as err:
            raise CannotConnect("Timed out waiting for sub-device list") from err
        finally:
            self._subdevice_event = None
            self._pending_subdevices = None

        added = pending.keys() - self._subdevices.keys()
        removed = self._subdevices.keys() - pending.keys()
        if added or removed:
            _LOGGER.debug(
                "Indoor-unit list at %s changed: added=%s, removed=%s",
                self._host,
                sorted(added),
                sorted(removed),
            )
        self._subdevices = pending
        self._last_subdevice_refresh = asyncio.get_running_loop().time()
        self._states = {
            mac: self._states.get(mac, GreeSubDeviceState()) for mac in self._subdevices
        }
        self._status_failures = {
            mac: self._status_failures.get(mac, 0) for mac in self._subdevices
        }
        self._notify_listeners()

    async def _async_request_subdevices(self, index: int) -> None:
        if self._controller is None:
            return
        await self._async_send_packed_message(
            {"t": "subDev", "mac": self._controller.mac, "i": index}
        )

    async def _async_refresh_all_once(self) -> None:
        status_waiters = {
            mac: self._create_waiter(self._status_waiters, mac)
            for mac in self._subdevices
        }

        try:
            for index, mac in enumerate(self._subdevices):
                await self._async_send_packed_message(self._build_status_request(mac))
                if index < len(self._subdevices) - 1:
                    await asyncio.sleep(REQUEST_SPACING)

            results = await asyncio.gather(
                *(
                    self._async_wait_for_status(mac, waiter)
                    for mac, waiter in status_waiters.items()
                )
            )
            responders = sum(results)
            if responders == 0:
                raise CannotConnect("No indoor unit status was received")
        finally:
            for mac, waiter in status_waiters.items():
                self._discard_waiter(self._status_waiters, mac, waiter)

    async def _async_wait_for_status(
        self, subdevice_mac: str, waiter: asyncio.Future[None]
    ) -> int:
        try:
            await asyncio.wait_for(waiter, STATUS_TIMEOUT)
        except TimeoutError:
            self._record_status_timeout(subdevice_mac)
            return 0
        finally:
            self._discard_waiter(self._status_waiters, subdevice_mac, waiter)
        return 1

    def _build_status_request(self, subdevice_mac: str) -> dict[str, Any]:
        return {
            "cols": [
                "Pow",
                "Mod",
                "SetTem",
                "WdSpd",
                "Air",
                "Blo",
                "Health",
                "SwhSlp",
                "SwingLfRig",
                "Quiet",
                "Tur",
                "SvSt",
                "Add0.1",
            ],
            "mac": subdevice_mac,
            "t": "status",
        }

    async def _async_send_packed_message(
        self, message: dict[str, Any], *, index: int = 0
    ) -> None:
        if self._controller is None:
            raise CannotConnect("Controller metadata is unavailable")

        payload = {
            "cid": "app",
            "t": "pack",
            "uid": 0,
            "i": index,
            "pack": ciperEncrypt(message, self._key),
            "tcid": self._controller.mac,
        }

        if (
            self._fake_server is not None
            and self._host is not None
            and await self._fake_server.async_send_to_device(self._host, payload)
        ):
            self._log_command_transport("TCP")
            return

        if self._host is None:
            raise CannotConnect("Controller host is unavailable")

        await self._async_send_udp(payload, self._host)
        self._log_command_transport("UDP")

    def _log_command_transport(self, transport: str) -> None:
        if transport != self._command_transport:
            _LOGGER.debug(
                "Controller at %s command transport: %s -> %s",
                self._host,
                self._command_transport or "unset",
                transport,
            )
            self._command_transport = transport

    async def _async_send_udp(self, payload: dict[str, Any], host: str) -> None:
        await self._async_open_udp_socket()
        assert self._udp_socket is not None
        try:
            await asyncio.get_running_loop().sock_sendto(
                self._udp_socket,
                json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                (host, DEFAULT_PORT),
            )
        except OSError as err:
            raise CannotConnect(f"Failed to send UDP packet to {host}: {err}") from err

    def _record_status_timeout(self, subdevice_mac: str) -> None:
        failures = self._status_failures.get(subdevice_mac, 0) + 1
        self._status_failures[subdevice_mac] = failures
        if failures <= STATUS_FAILURE_THRESHOLD:
            _LOGGER.debug(
                "Status timeout for indoor unit %s at %s: %s/%s (timeout %ss)",
                subdevice_mac,
                self._host,
                failures,
                STATUS_FAILURE_THRESHOLD,
                STATUS_TIMEOUT,
            )
        if failures == STATUS_FAILURE_THRESHOLD:
            _LOGGER.warning(
                "Indoor unit %s at %s is unavailable after %s consecutive status timeouts",
                subdevice_mac,
                self._host,
                failures,
            )
        if failures >= STATUS_FAILURE_THRESHOLD:
            self._mark_unavailable(subdevice_mac)

    def _mark_unavailable(self, subdevice_mac: str) -> None:
        state = self._states.setdefault(subdevice_mac, GreeSubDeviceState())
        if state.available:
            state.available = False
            self._notify_listeners()

    def _create_waiter(
        self,
        waiters: defaultdict[str, list[asyncio.Future[None]]],
        subdevice_mac: str,
    ) -> asyncio.Future[None]:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        waiters[subdevice_mac].append(future)
        return future

    def _resolve_waiters(
        self,
        waiters: defaultdict[str, list[asyncio.Future[None]]],
        subdevice_mac: str,
    ) -> None:
        for future in waiters.pop(subdevice_mac, []):
            if not future.done():
                future.set_result(None)

    def _discard_waiter(
        self,
        waiters: defaultdict[str, list[asyncio.Future[None]]],
        subdevice_mac: str,
        waiter: asyncio.Future[None],
    ) -> None:
        bucket = waiters.get(subdevice_mac)
        if bucket is None:
            return
        try:
            bucket.remove(waiter)
        except ValueError:
            return
        if not bucket:
            waiters.pop(subdevice_mac, None)

    @callback
    def _notify_listeners(self) -> None:
        for listener in tuple(self._listeners):
            listener()


async def async_validate_connection(hass: HomeAssistant, host: str) -> GreeDataSnapshot:
    """Run a one-shot connection check for config flow."""
    client = GreeProtocolClient(hass, host)
    try:
        return await client.async_connect()
    finally:
        await client.async_shutdown()
