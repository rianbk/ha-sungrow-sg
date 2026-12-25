"""Async read-only client for Sungrow inverters over Modbus TCP, plain or encrypted.

The client only ever reads. It negotiates Sungrow's AES envelope when the dongle asks
for it: on connect it sends the key request; a 16-byte public key that is not all 0x00
or all 0xFF means the dongle encrypts. The dongle wants a fresh socket after handing
out a key, so the client reconnects before its first encrypted request. A key belongs
to one socket: every reconnect negotiates again.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from dataclasses import dataclass

from . import frame
from .crypto import ENVELOPE_HEADER_LEN, Envelope, is_encrypting, session_key

ENVELOPE_MAGIC = b"\x01\x00"  # first two bytes of every encrypted frame

_LOGGER = logging.getLogger(__name__)

# Plain key request: transaction 0x6868, unit 0xF7, read input registers 0x0AE7 x 8.
KEY_REQUEST = b"\x68\x68\x00\x00\x00\x06\xf7\x04\x0a\xe7\x00\x08"
KEY_REPLY_LEN = 25  # 9-byte reply header + 16-byte public key
MAX_STRAY_REPLIES = 3  # replies to discard while waiting for the one that answers a read


class ConnectionFailed(Exception):
    """The inverter could not be reached, stopped answering, or closed the connection."""


class _StaleSocket(Exception):
    """The peer closed the socket; internal, triggers one reconnect for reused sockets."""


@dataclass(slots=True)
class _Session:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    envelope: Envelope | None


class SungrowClient:
    """Read input and holding registers from one inverter."""

    def __init__(self, host: str, port: int = 502, unit: int = 1, timeout: float = 10.0) -> None:
        self.host = host
        self.port = port
        self.unit = unit
        self.timeout = timeout
        self._session: _Session | None = None
        self._lock = asyncio.Lock()
        self._tids = itertools.cycle(range(1, 0x10000))
        self.encrypted: bool | None = None  # known after the first connect

    @property
    def connected(self) -> bool:
        return self._session is not None and not self._session.writer.is_closing()

    async def connect(self) -> None:
        async with self._lock:
            await self._connect()

    async def close(self) -> None:
        async with self._lock:
            await self._drop()

    async def read_input(self, address: int, count: int) -> list[int]:
        """Read input registers (function 4) by zero-based address."""
        return await self._read(frame.READ_INPUT, address, count)

    async def read_holding(self, address: int, count: int) -> list[int]:
        """Read holding registers (function 3) by zero-based address."""
        return await self._read(frame.READ_HOLDING, address, count)

    async def _read(self, function: int, address: int, count: int) -> list[int]:
        async with self._lock:
            reused = self.connected
            if not reused:
                await self._connect()
            try:
                return await self._read_once(function, address, count)
            except _StaleSocket as err:
                # WiNet dongles close idle sockets, so a reused socket may already be dead.
                # Retry once on a fresh connection; a fresh socket failing is a real error.
                await self._drop()
                if not reused:
                    raise ConnectionFailed(f"{self.host}:{self.port} closed the connection: {err}") from err
                _LOGGER.debug("reused socket to %s was closed (%s); reconnecting", self.host, err)
                await self._connect()
                try:
                    return await self._read_once(function, address, count)
                except _StaleSocket as err2:
                    await self._drop()
                    raise ConnectionFailed(f"{self.host}:{self.port} closed the connection: {err2}") from err2

    async def _read_once(self, function: int, address: int, count: int) -> list[int]:
        tid = next(self._tids)
        request = frame.read_request(tid, self.unit, function, address, count)
        try:
            reply = await asyncio.wait_for(self._exchange(request, tid, function, count), self.timeout)
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError) as err:
            raise _StaleSocket(repr(err)) from err
        except (OSError, TimeoutError) as err:
            await self._drop()
            raise ConnectionFailed(f"no reply from {self.host}:{self.port}: {err!r}") from err
        except frame.FrameError, ValueError:
            await self._drop()  # the stream may be out of step: start clean next time
            raise
        try:
            return frame.parse_read_reply(reply, tid, self.unit, function, count)
        except frame.ModbusError:
            raise  # the session is fine; the device refused this read
        except frame.FrameError:
            await self._drop()
            raise

    async def _exchange(self, request: bytes, tid: int, function: int, count: int) -> bytes:
        """Send a request and return the frame that answers it.

        A live SG8K-D dongle occasionally sends a reply that belongs to an earlier
        request (seen as a 33-register reply to a 5-register read). Such frames are
        discarded. Encrypted replies carry no transaction id, so they are matched on
        unit, function and length; plain replies are also matched on transaction id.
        """
        assert self._session is not None
        s = self._session
        s.writer.write(request if s.envelope is None else s.envelope.seal(request))
        await s.writer.drain()
        expected_tid = tid if s.envelope is None else None
        for _ in range(MAX_STRAY_REPLIES + 1):
            reply = await self._receive(tid)
            if frame.answers(reply, expected_tid, self.unit, function, count):
                return reply
            _LOGGER.debug("discarding a reply from %s that does not answer this read: %s", self.host, reply.hex())
        raise frame.FrameError(f"no reply answered the read after {MAX_STRAY_REPLIES} stray replies")

    async def _receive(self, tid: int) -> bytes:
        """Read one complete reply frame from the session."""
        assert self._session is not None
        s = self._session
        if s.envelope is None:
            mbap = await s.reader.readexactly(frame.MBAP_LEN)
            return mbap + await s.reader.readexactly(frame.pdu_length(mbap))
        header = await s.reader.readexactly(ENVELOPE_HEADER_LEN)
        if header[:2] != ENVELOPE_MAGIC:
            # Seen on a live SG8K-D: after ~30 s idle the dongle forgets the session key and
            # answers in plain Modbus (header 6868 0000). The session is dead; reconnect.
            raise _StaleSocket(f"dongle replied outside the envelope (header {header.hex()})")
        body = await s.reader.readexactly(Envelope.body_length(header))
        return s.envelope.open(header, body, tid.to_bytes(2, "big"))

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            return await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
        except (OSError, TimeoutError) as err:
            raise ConnectionFailed(f"cannot connect to {self.host}:{self.port}: {err!r}") from err

    async def _connect(self) -> None:
        await self._drop()
        reader, writer = await self._open()
        try:
            writer.write(KEY_REQUEST)
            await writer.drain()
            reply = await asyncio.wait_for(reader.readexactly(KEY_REPLY_LEN), self.timeout)
        except (OSError, TimeoutError, asyncio.IncompleteReadError) as err:
            writer.close()
            # No usable key reply. Plain dongles may ignore the request entirely.
            _LOGGER.debug("no key reply from %s (%r); using plain Modbus", self.host, err)
            reader, writer = await self._open()
            self._session = _Session(reader, writer, None)
            self.encrypted = False
            return
        public_key = reply[9:]
        if not is_encrypting(public_key):
            self._session = _Session(reader, writer, None)
            self.encrypted = False
            return
        writer.close()
        reader, writer = await self._open()
        self._session = _Session(reader, writer, Envelope(session_key(public_key)))
        self.encrypted = True

    async def _drop(self) -> None:
        if self._session is None:
            return
        writer = self._session.writer
        self._session = None
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
