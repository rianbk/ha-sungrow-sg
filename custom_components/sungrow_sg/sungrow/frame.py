"""Minimal Modbus TCP framing: read requests and their replies, nothing else."""

from __future__ import annotations

import struct

READ_HOLDING = 0x03
READ_INPUT = 0x04
MBAP_LEN = 7  # transaction id, protocol id, length, unit id
MAX_READ_COUNT = 123  # an encrypted reply (9 + 2 * count) must fit in 255 bytes

EXCEPTION_NAMES = {
    1: "illegal function",
    2: "illegal data address",
    3: "illegal data value",
    4: "server device failure",
    6: "server device busy",
    11: "gateway target device failed to respond",
}


class ModbusError(Exception):
    """The device answered with a Modbus exception."""

    def __init__(self, function: int, code: int) -> None:
        self.function = function
        self.code = code
        super().__init__(f"function {function:#04x}: exception {code} ({EXCEPTION_NAMES.get(code, 'unknown')})")


class FrameError(Exception):
    """A reply that is not a well-formed answer to the request."""


def read_request(transaction_id: int, unit: int, function: int, address: int, count: int) -> bytes:
    """Build a read holding/input registers request."""
    if function not in (READ_HOLDING, READ_INPUT):
        raise ValueError(f"unsupported function {function:#04x}")
    if not 1 <= count <= MAX_READ_COUNT:
        raise ValueError(f"count must be 1..{MAX_READ_COUNT}, got {count}")
    if not 0 <= address <= 0xFFFF or not 0 <= address + count - 1 <= 0xFFFF:
        raise ValueError(f"address range {address}+{count} out of bounds")
    pdu = struct.pack(">BHH", function, address, count)
    return struct.pack(">HHHB", transaction_id & 0xFFFF, 0, len(pdu) + 1, unit) + pdu


def pdu_length(mbap: bytes) -> int:
    """Return how many bytes follow a 7-byte MBAP header."""
    if len(mbap) != MBAP_LEN:
        raise FrameError("MBAP header must be 7 bytes")
    _tid, protocol, length, _unit = struct.unpack(">HHHB", mbap)
    if protocol != 0 or length < 2:
        raise FrameError(f"bad MBAP header {mbap.hex()}")
    return length - 1


def answers(frame: bytes, transaction_id: int | None, unit: int, function: int, count: int) -> bool:
    """Whether a complete frame is the reply to this read (data or Modbus exception).

    Pass transaction_id None when the transport does not carry one (Sungrow's envelope
    replaces it), so only unit, function and data length can tell replies apart. A
    Modbus exception carries no length, so in that case any exception for this function
    is taken as the answer.
    """
    if len(frame) < MBAP_LEN + 2:
        return False
    tid, _protocol, _length, reply_unit = struct.unpack(">HHHB", frame[:MBAP_LEN])
    if transaction_id is not None and tid != transaction_id & 0xFFFF:
        return False
    if reply_unit != unit:
        return False
    fc = frame[MBAP_LEN]
    if fc == function | 0x80:
        return len(frame) == MBAP_LEN + 2
    return fc == function and frame[MBAP_LEN + 1] == 2 * count and len(frame) == MBAP_LEN + 2 + 2 * count


def parse_read_reply(frame: bytes, transaction_id: int, unit: int, function: int, count: int) -> list[int]:
    """Check a complete reply frame and return its register values."""
    if len(frame) < MBAP_LEN + 2:
        raise FrameError(f"reply too short: {frame.hex()}")
    tid, _protocol, _length, reply_unit = struct.unpack(">HHHB", frame[:MBAP_LEN])
    if tid != transaction_id & 0xFFFF:
        raise FrameError(f"transaction id {tid} does not match {transaction_id & 0xFFFF}")
    if reply_unit != unit:
        raise FrameError(f"unit {reply_unit} does not match {unit}")
    fc = frame[MBAP_LEN]
    if fc == function | 0x80:
        raise ModbusError(function, frame[MBAP_LEN + 1])
    if fc != function:
        raise FrameError(f"function {fc:#04x} does not match {function:#04x}")
    byte_count = frame[MBAP_LEN + 1]
    data = frame[MBAP_LEN + 2 :]
    if byte_count != 2 * count or len(data) != byte_count:
        raise FrameError(f"expected {2 * count} data bytes, got count={byte_count} len={len(data)}")
    return list(struct.unpack(f">{count}H", data))
