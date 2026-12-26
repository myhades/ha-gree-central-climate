from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Awaitable, Callable

from .ciper import ciperDecrypt, ciperEncrypt
from .const import FAKE_SERVER_PORT
from .utils import extract_json_messages

_LOGGER = logging.getLogger(__name__)

MessageHandler = Callable[[str, str], Awaitable[None]]


class GreeFakeServer:
    """Local TCP server that mimics the minimal Gree cloud protocol."""

    def __init__(self, on_message: MessageHandler, ip_address: str) -> None:
        self._on_message = on_message
        self._ip_address = ip_address
        self._server: asyncio.AbstractServer | None = None
        self._start_failed = False
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._writers: dict[str, asyncio.StreamWriter] = {}
        self._connection_tasks: set[asyncio.Task[None]] = set()

    async def async_start(self) -> None:
        """Start the fake server if possible."""
        if self._server is not None:
            return

        try:
            self._server = await asyncio.start_server(
                self._async_handle_client,
                host=self._ip_address,
                port=FAKE_SERVER_PORT,
            )
        except OSError as err:
            log = _LOGGER.debug if self._start_failed else _LOGGER.warning
            log(
                "Unable to start fake Gree server on %s:%s; using UDP fallback: %s",
                self._ip_address,
                FAKE_SERVER_PORT,
                err,
            )
            self._start_failed = True
            return

        _LOGGER.info(
            "Fake Gree server %s on %s:%s",
            "recovered and listening" if self._start_failed else "listening",
            self._ip_address,
            FAKE_SERVER_PORT,
        )
        self._start_failed = False
        self._heartbeat_task = asyncio.create_task(self._async_heartbeat_loop())

    async def async_stop(self) -> None:
        """Stop the fake server and drop existing device connections."""
        heartbeat_task = self._heartbeat_task
        self._heartbeat_task = None
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)

        for task in list(self._connection_tasks):
            task.cancel()
        if self._connection_tasks:
            await asyncio.gather(*self._connection_tasks, return_exceptions=True)
        self._connection_tasks.clear()

        writers = list(self._writers.values())
        self._writers.clear()
        for writer in writers:
            writer.close()
        for writer in writers:
            await asyncio.gather(writer.wait_closed(), return_exceptions=True)

        server = self._server
        self._server = None
        if server is not None:
            server.close()
            await server.wait_closed()

    async def async_send_to_device(self, host: str, payload: dict) -> bool:
        """Send a packed request to a device through its fake-server connection."""
        writer = self._writers.get(host)
        if writer is None or writer.is_closing():
            return False

        try:
            writer.write(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
            await writer.drain()
        except OSError as err:
            _LOGGER.debug(
                "Fake-server send to %s failed (%s)", host, type(err).__name__
            )
            if self._writers.get(host) is writer:
                self._writers.pop(host, None)
            return False
        return True

    async def _async_handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._connection_tasks.add(task)

        peer = writer.get_extra_info("peername")
        host = peer[0] if peer else "unknown"
        buffer = ""

        _LOGGER.debug("Fake server accepted connection from %s", host)

        try:
            while True:
                chunk = await reader.read(65535)
                if not chunk:
                    break

                buffer += chunk.decode("utf-8", errors="ignore")
                messages, buffer = extract_json_messages(buffer)
                for message in messages:
                    await self._async_process_message(message, writer, host)
        except asyncio.CancelledError:
            raise
        except OSError as err:
            _LOGGER.debug(
                "Fake-server connection to %s failed (%s)", host, type(err).__name__
            )
        except Exception:
            _LOGGER.exception("Unexpected fake-server connection failure for %s", host)
        finally:
            _LOGGER.debug(
                "Fake-server connection to %s closed (%s buffered characters discarded)",
                host,
                len(buffer),
            )
            if self._writers.get(host) is writer:
                self._writers.pop(host, None)
            writer.close()
            await asyncio.gather(writer.wait_closed(), return_exceptions=True)
            if task is not None:
                self._connection_tasks.discard(task)

    async def _async_process_message(
        self,
        message: str,
        writer: asyncio.StreamWriter,
        host: str,
    ) -> None:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError as err:
            _LOGGER.debug(
                "Invalid fake-server JSON from %s (%s characters, error at %s)",
                host,
                len(message),
                err.pos,
            )
            return

        if not isinstance(payload, dict):
            _LOGGER.debug("Ignoring non-object fake-server packet from %s", host)
            return
        if payload.get("t") == "pack" and payload.get("tcid") == "app":
            await self._on_message(message, host)
            return
        try:
            await self._async_handle_payload(payload, writer, host)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as err:
            _LOGGER.debug(
                "Ignoring malformed fake-server packet from %s (%s characters, %s)",
                host,
                len(message),
                type(err).__name__,
            )

    async def _async_handle_payload(
        self, payload: dict, writer: asyncio.StreamWriter, host: str
    ) -> None:
        command = payload.get("t")
        if command == "dis":
            await self._async_send_json(
                writer,
                {
                    "t": "pack",
                    "i": 1,
                    "uid": 0,
                    "cid": "",
                    "tcid": payload.get("mac", ""),
                    "pack": ciperEncrypt(
                        {
                            "t": "svr",
                            "ip": self._ip_address,
                            "ip2": self._ip_address,
                            "Ip3": self._ip_address,
                            "host": "dis.gree.com",
                            "udpPort": FAKE_SERVER_PORT,
                            "tcpPort": FAKE_SERVER_PORT,
                            "protocol": "TCP",
                            "datHost": "dis.gree.com",
                            "datHostPort": FAKE_SERVER_PORT,
                        }
                    ),
                },
            )
            return

        if command == "devLogin":
            mac = payload.get("mac", "")
            norm_arr = [8, 9, 14, 15, 2, 3, 10, 11, 4, 5, 0, 1]
            cid = "".join([mac[index] for index in norm_arr if index < len(mac)])
            await self._async_send_json(
                writer,
                {
                    "t": "pack",
                    "i": 1,
                    "uid": 0,
                    "cid": "",
                    "tcid": "",
                    "pack": ciperEncrypt(
                        {"t": "loginRes", "r": 200, "cid": cid, "uid": 0}
                    ),
                },
            )
            return

        if command == "tm":
            await self._async_send_json(
                writer,
                {"t": "tm", "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
            )
            return

        if command == "hb":
            self._writers[host] = writer
            await self._async_send_json(writer, {"t": "hbok"})
            return

        if command == "pack":
            pack = payload.get("pack")
            if not isinstance(pack, str):
                return
            try:
                inner_message = ciperDecrypt(pack)
            except ValueError as err:
                _LOGGER.debug(
                    "Unable to decrypt fake-server packet from %s (%s)",
                    host,
                    type(err).__name__,
                )
                return
            await self._async_process_message(inner_message, writer, host)

    async def _async_heartbeat_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(60)
                for host, writer in list(self._writers.items()):
                    if writer.is_closing():
                        self._writers.pop(host, None)
                        continue
                    try:
                        await self._async_send_json(writer, {"t": "hb"})
                    except OSError as err:
                        _LOGGER.debug(
                            "Fake-server heartbeat to %s failed (%s)",
                            host,
                            type(err).__name__,
                        )
                        if self._writers.get(host) is writer:
                            self._writers.pop(host, None)
        except asyncio.CancelledError:
            return
        except Exception:
            _LOGGER.exception("Fake-server heartbeat task stopped unexpectedly")

    async def _async_send_json(
        self, writer: asyncio.StreamWriter, payload: dict
    ) -> None:
        writer.write(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        await writer.drain()
