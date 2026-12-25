"""Protocol tests against a fake dongle (encrypted and plain), plus framing edge cases."""

from __future__ import annotations

import asyncio
import struct
from typing import Self

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from sungrow import FrameError, ModbusError, SungrowClient
from sungrow.client import KEY_REQUEST, MAX_STRAY_REPLIES
from sungrow.crypto import VENDOR_KEY, Envelope, is_encrypting, session_key
from sungrow.frame import READ_HOLDING, READ_INPUT, answers, parse_read_reply, read_request

# The fake dongle is a real TCP server on localhost; the HA harness blocks sockets by default.
pytestmark = pytest.mark.usefixtures("socket_enabled")

PUBLIC_KEY = bytes(range(16))
REGISTERS = {
    4999: [0x2403, 80, 0],
    **{4989 + i: [v] for i, v in enumerate(struct.unpack(">10H", b"A0000000001\x00\x00\x00\x00\x00\x00\x00\x00\x00"))},
}


def regs(address: int, count: int) -> list[int] | None:
    if address == 4999 and count == 3:
        return REGISTERS[4999]
    if 4989 <= address and address + count <= 4999:
        return [REGISTERS[a][0] for a in range(address, address + count)]
    return None


def reply_for(request: bytes) -> bytes:
    """Answer a plain Modbus TCP read request like an inverter would."""
    tid, _, _, unit = struct.unpack(">HHHB", request[:7])
    fc, address, count = struct.unpack(">BHH", request[7:12])
    values = regs(address, count)
    if values is None:
        pdu = bytes((fc | 0x80, 2))
    else:
        pdu = bytes((fc, 2 * count)) + struct.pack(f">{count}H", *values)
    return struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu


class FakeDongle:
    """A TCP server that behaves like a Sungrow dongle."""

    def __init__(
        self,
        encrypting: bool,
        close_after_reply: bool = False,
        silent: bool = False,
        forget_key_after: int = 0,
        strays: int = 0,
    ) -> None:
        self.strays = strays  # stray replies (to another read) sent before the first real reply
        self.forget_key_after = forget_key_after  # like a dongle that drops the key when idle
        self.encrypting = encrypting
        self.close_after_reply = close_after_reply  # like a dongle that drops idle sockets
        self.silent = silent  # accepts connections but never answers reads
        self.connections = 0
        self.key_requests = 0
        self.server: asyncio.Server | None = None

    async def __aenter__(self) -> Self:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.server
        self.server.close()
        await self.server.wait_closed()

    @property
    def port(self) -> int:
        assert self.server
        return self.server.sockets[0].getsockname()[1]

    def _take_strays(self, request: bytes) -> list[bytes]:
        """Replies to an earlier, different read: previous transaction id, 10 registers."""
        tid, _, _, unit = struct.unpack(">HHHB", request[:7])
        fc = request[7]
        stray = reply_for(struct.pack(">HHHB", (tid - 1) & 0xFFFF, 0, 6, unit) + struct.pack(">BHH", fc, 4989, 10))
        strays, self.strays = [stray] * self.strays, 0
        return strays

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        cipher = Cipher(algorithms.AES(session_key(PUBLIC_KEY)), modes.ECB())
        replies = 0
        try:
            while True:
                first = await reader.readexactly(4)
                if first == KEY_REQUEST[:4]:
                    await reader.readexactly(len(KEY_REQUEST) - 4)
                    self.key_requests += 1
                    key = PUBLIC_KEY if self.encrypting else b"\x00" * 16
                    writer.write(b"\x68\x68\x00\x00\x00\x13\xf7\x04\x10" + key)
                    await writer.drain()
                    continue
                if self.silent:
                    await reader.read()  # swallow the request, never answer, wait for close
                    break
                if self.encrypting:
                    length, padding = first[2], first[3]
                    body = await reader.readexactly(length + padding)
                    replies += 1
                    if self.forget_key_after and replies > self.forget_key_after:
                        writer.write(bytes.fromhex("686800000003018404"))  # plain, outside the envelope
                        await writer.drain()
                        continue
                    d = cipher.decryptor()
                    plain = (d.update(body) + d.finalize())[:length]
                    assert plain[:2] == b"\x68\x68"
                    for answer in [*self._take_strays(plain), reply_for(plain)]:
                        pad = 16 - len(answer) % 16
                        e = cipher.encryptor()
                        sealed = e.update(b"\x68\x68" + answer[2:] + b"\xff" * pad) + e.finalize()
                        writer.write(bytes((1, 0, len(answer), pad)) + sealed)
                else:
                    rest = await reader.readexactly(8)  # a read request is 12 bytes
                    for answer in [*self._take_strays(first + rest), reply_for(first + rest)]:
                        writer.write(answer)
                await writer.drain()
                if self.close_after_reply:
                    break
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()


@pytest.mark.parametrize("encrypting", [True, False])
async def test_reads_identity(encrypting: bool) -> None:
    async with FakeDongle(encrypting) as dongle:
        client = SungrowClient("127.0.0.1", dongle.port, timeout=2)
        await client.connect()
        assert client.encrypted is encrypting
        assert await client.read_input(4999, 3) == [0x2403, 80, 0]
        serial = await client.read_input(4989, 10)
        assert b"".join(r.to_bytes(2, "big") for r in serial).rstrip(b"\x00") == b"A0000000001"
        await client.close()
        # encrypted: key request on socket 1, then a fresh socket for traffic
        assert dongle.connections == (2 if encrypting else 1)


async def test_modbus_exception_keeps_session() -> None:
    async with FakeDongle(True) as dongle:
        client = SungrowClient("127.0.0.1", dongle.port, timeout=2)
        with pytest.raises(ModbusError) as err:
            await client.read_input(100, 2)
        assert err.value.code == 2
        assert client.connected
        assert await client.read_input(4999, 3) == [0x2403, 80, 0]
        assert dongle.key_requests == 1
        await client.close()


async def test_reconnect_negotiates_new_key() -> None:
    async with FakeDongle(True) as dongle:
        client = SungrowClient("127.0.0.1", dongle.port, timeout=2)
        await client.read_input(4999, 3)
        await client.close()
        await client.read_input(4999, 3)
        assert dongle.key_requests == 2
        await client.close()


def test_session_key_and_sentinels() -> None:
    assert session_key(b"\x00" * 16) == VENDOR_KEY
    assert not is_encrypting(b"\x00" * 16)
    assert not is_encrypting(b"\xff" * 16)
    assert is_encrypting(PUBLIC_KEY)
    with pytest.raises(ValueError):
        session_key(b"short")


def test_envelope_round_trip() -> None:
    env = Envelope(session_key(PUBLIC_KEY))
    request = read_request(0x1234, 1, 4, 4999, 3)
    sealed = env.seal(request)
    assert sealed[:4] == bytes((1, 0, len(request), 16 - len(request) % 16))
    assert len(sealed[4:]) % 16 == 0
    assert env.open(sealed[:4], sealed[4:], b"\x12\x34") == request


def test_request_limits() -> None:
    with pytest.raises(ValueError):
        read_request(1, 1, 4, 0, 124)
    with pytest.raises(ValueError):
        read_request(1, 1, 6, 0, 1)
    with pytest.raises(ValueError):
        read_request(1, 1, 4, 0xFFFF, 2)


def test_reply_checks() -> None:
    good = bytes.fromhex("000100000007010404") + struct.pack(">2H", 1, 2)
    good = good[:5] + bytes((len(good) - 6,)) + good[6:]
    assert parse_read_reply(good, 1, 1, 4, 2) == [1, 2]
    with pytest.raises(FrameError):
        parse_read_reply(good, 2, 1, 4, 2)  # wrong transaction
    with pytest.raises(FrameError):
        parse_read_reply(good, 1, 1, 4, 3)  # wrong count
    with pytest.raises(ModbusError):
        parse_read_reply(bytes.fromhex("000100000003018404"), 1, 1, 4, 2)


@pytest.mark.parametrize("encrypting", [True, False])
async def test_reconnects_when_dongle_closed_idle_socket(encrypting: bool) -> None:
    async with FakeDongle(encrypting, close_after_reply=True) as dongle:
        client = SungrowClient("127.0.0.1", dongle.port, timeout=2)
        for _ in range(3):  # each read after the first finds the old socket closed
            assert await client.read_input(4999, 3) == [0x2403, 80, 0]
        await client.close()
        assert dongle.key_requests == 3  # one fresh session per read


async def test_fresh_socket_closed_is_connection_failed() -> None:
    """A fresh session that the dongle closes before replying is a real failure, not retried forever."""
    from sungrow import ConnectionFailed

    async def hang_up(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if await reader.readexactly(len(KEY_REQUEST)) == KEY_REQUEST:
            writer.write(b"\x68\x68\x00\x00\x00\x13\xf7\x04\x10" + PUBLIC_KEY)
            await writer.drain()
        writer.close()  # on the traffic socket: closes as soon as the request arrives

    server = await asyncio.start_server(hang_up, "127.0.0.1", 0)
    try:
        client = SungrowClient("127.0.0.1", server.sockets[0].getsockname()[1], timeout=2)
        with pytest.raises(ConnectionFailed):
            await client.read_input(4999, 3)
        assert not client.connected
    finally:
        server.close()
        await server.wait_closed()


async def test_no_reply_times_out_as_connection_failed() -> None:
    from sungrow import ConnectionFailed

    async with FakeDongle(True, silent=True) as dongle:
        client = SungrowClient("127.0.0.1", dongle.port, timeout=0.5)
        with pytest.raises(ConnectionFailed):
            await client.read_input(4999, 3)
        assert not client.connected


async def test_reconnects_when_dongle_forgets_key() -> None:
    async with FakeDongle(True, forget_key_after=1) as dongle:
        client = SungrowClient("127.0.0.1", dongle.port, timeout=2)
        for _ in range(3):  # every read after the first on a socket gets a plain reply
            assert await client.read_input(4999, 3) == [0x2403, 80, 0]
        await client.close()
        assert dongle.key_requests == 3


@pytest.mark.parametrize("encrypting", [True, False])
async def test_discards_stray_reply(encrypting: bool) -> None:
    async with FakeDongle(encrypting, strays=1) as dongle:
        client = SungrowClient("127.0.0.1", dongle.port, timeout=2)
        try:
            assert await client.read_input(4999, 3) == [0x2403, 80, 0]
            assert await client.read_input(4999, 3) == [0x2403, 80, 0]  # stream still in step
        finally:
            await client.close()
        assert dongle.connections == (2 if encrypting else 1)  # no reconnect beyond the handshake


@pytest.mark.parametrize("encrypting", [True, False])
async def test_too_many_stray_replies_is_frame_error(encrypting: bool) -> None:
    async with FakeDongle(encrypting, strays=MAX_STRAY_REPLIES + 1) as dongle:
        client = SungrowClient("127.0.0.1", dongle.port, timeout=2)
        try:
            with pytest.raises(FrameError, match="stray"):
                await client.read_input(4999, 3)
            assert not client.connected
            assert await client.read_input(4999, 3) == [0x2403, 80, 0]  # recovers on a fresh session
        finally:
            await client.close()


def test_answers_matches_unit_function_and_length() -> None:
    request = read_request(7, 1, READ_INPUT, 4999, 3)
    reply = reply_for(request)
    assert answers(reply, 7, 1, READ_INPUT, 3)
    assert answers(reply, None, 1, READ_INPUT, 3)
    assert not answers(reply, 8, 1, READ_INPUT, 3)
    assert not answers(reply, None, 2, READ_INPUT, 3)
    assert not answers(reply, None, 1, READ_HOLDING, 3)
    assert not answers(reply, None, 1, READ_INPUT, 5)
    assert not answers(reply[:8], None, 1, READ_INPUT, 3)
    assert answers(bytes.fromhex("00070000000301840" + "2"), 7, 1, READ_INPUT, 3)  # exception reply
