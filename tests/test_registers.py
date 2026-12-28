"""Register decoding, using words shaped like a live SG8K-D reading."""

from __future__ import annotations

from sungrow.registers import BLOCKS, REGISTERS, Kind, Register, decode, interpret


def u32(value: int) -> list[int]:
    value &= 0xFFFFFFFF
    return [value & 0xFFFF, value >> 16]  # low word first


def sample(meter_power: int = 1214) -> dict[int, int]:
    words = {n: 0 for start, count in BLOCKS for n in range(start, start + count)}
    serial = b"A0000000001".ljust(20, b"\x00")
    for i in range(10):
        words[4990 + i] = int.from_bytes(serial[2 * i : 2 * i + 2], "big")
    words.update({5000: 0x2403, 5001: 80, 5003: 456, 5008: (-52) & 0xFFFF, 5019: 2352, 5035: 1000, 5038: 0})
    for number, value in {
        5017: 562,
        5031: 553,
        5083: meter_power,
        5091: 1767,
        5093: 250,
        5095: 372963,
        5144: 619710,
    }.items():
        words[number], words[number + 1] = u32(value)
    words[5148] = 5013
    return words


def test_every_register_is_inside_a_block() -> None:
    covered = {n for start, count in BLOCKS for n in range(start, start + count)}
    for reg in REGISTERS:
        assert all(reg.number + i in covered for i in range(reg.length)), reg.key


def test_block_sizes_fit_an_encrypted_read() -> None:
    assert all(count <= 123 for _, count in BLOCKS)


def test_decode_kinds() -> None:
    words = {1: 0xFFFF, 2: 0xFFFF}
    assert decode(Register("a", 1, Kind.S16), words) == -1
    assert decode(Register("a", 1, Kind.S32), words) == -1
    assert decode(Register("a", 1, Kind.U16), {1: 0xFFFE}) == 0xFFFE
    assert decode(Register("a", 1, Kind.U32), {1: 0xFFFE, 2: 0xFFFF}) == 0xFFFFFFFE
    assert decode(Register("a", 1, Kind.U16, 0.1), {1: 456}) == 45.6


def test_interpret_importing() -> None:
    data = interpret(sample())
    assert data["serial_number"] == "A0000000001"
    assert data["device_model"] == "SG8K-D"
    assert data["nominal_power"] == 8000
    assert data["daily_yield"] == 45.6
    assert data["internal_temperature"] == -5.2
    assert data["total_export"] == 37296.3
    assert data["total_yield"] == 61971.0
    assert data["grid_frequency"] == 50.13
    assert data["work_state"] == "run"
    assert (data["grid_import_power"], data["grid_export_power"]) == (1214, 0)


def test_interpret_exporting_and_unknown_state() -> None:
    words = sample(meter_power=-2500)
    words[5038] = 0x1234
    data = interpret(words)
    assert data["meter_power"] == -2500
    assert (data["grid_import_power"], data["grid_export_power"]) == (0, 2500)
    assert data["work_state"] == "unknown_0x1234"


async def test_read_all_reads_each_block() -> None:
    from unittest.mock import AsyncMock

    from sungrow.registers import read_all

    words = sample()
    client = AsyncMock()
    client.read_input.side_effect = lambda address, count: [words[address + 1 + i] for i in range(count)]
    data = await read_all(client)
    assert [c.args for c in client.read_input.call_args_list] == [(start - 1, count) for start, count in BLOCKS]
    assert data["serial_number"] == "A0000000001"


def test_no_value_markers_decode_to_none() -> None:
    assert decode(Register("a", 1, Kind.U16, 0.1), {1: 0xFFFF}) is None
    assert decode(Register("a", 1, Kind.S16, 0.1), {1: 0x7FFF}) is None
    assert decode(Register("a", 1, Kind.U32, 0.1), {1: 0xFFFF, 2: 0xFFFF}) is None
    assert decode(Register("a", 1, Kind.S32), {1: 0xFFFF, 2: 0x7FFF}) is None


def test_interpret_meter_block_without_values() -> None:
    """The glitch seen on 25 and 28/12/2026: every meter value missing for one poll."""
    words = sample()
    for number in (5083, 5091):
        words.update({number: 0xFFFF, number + 1: 0x7FFF})
    for number in range(5093, 5105):
        words[number] = 0xFFFF
    data = interpret(words)
    missing = {key for key, value in data.items() if value is None}
    assert missing == {
        "meter_power",
        "load_power",
        "grid_import_power",
        "grid_export_power",
        "daily_export",
        "total_export",
        "daily_import",
        "total_import",
        "daily_direct_consumption",
        "total_direct_consumption",
    }


def test_interpret_every_value_missing() -> None:
    markers = {Kind.U16: [0xFFFF], Kind.S16: [0x7FFF], Kind.U32: [0xFFFF, 0xFFFF], Kind.S32: [0xFFFF, 0x7FFF]}
    words = sample()
    for reg in REGISTERS:
        if reg.kind is not Kind.TEXT:
            words.update({reg.number + i: w for i, w in enumerate(markers[reg.kind])})
    assert {key for key, value in interpret(words).items() if value is not None} == {"serial_number"}
