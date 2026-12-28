"""Register map for Sungrow SG-D string inverters (verified on an SG8K-D).

Register numbers follow Sungrow's documentation (1-based); the Modbus address is the
register number minus one. 32-bit values are sent low word first. Every value here was
checked against a live SG8K-D, including these cross-checks:

* daily yield = daily export + daily direct consumption
* total yield = total export + total direct consumption
* load power = active power + meter power (meter power is positive when importing)

The inverter marks a value it does not have with the largest number of its type. The whole
meter block does this for a single poll now and then (seen on 25 and 28/12/2026).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .client import SungrowClient


class Kind(StrEnum):
    U16 = "u16"
    S16 = "s16"
    U32 = "u32"
    S32 = "s32"
    TEXT = "text"


@dataclass(frozen=True, slots=True)
class Register:
    key: str
    number: int  # Sungrow register number (1-based)
    kind: Kind
    scale: float = 1.0
    words: int = 0  # only for TEXT

    @property
    def length(self) -> int:
        if self.kind is Kind.TEXT:
            return self.words
        return 2 if self.kind in (Kind.U32, Kind.S32) else 1


# Read in three blocks to keep requests few and small.
BLOCKS: tuple[tuple[int, int], ...] = ((4990, 60), (5081, 33), (5144, 5))

REGISTERS: tuple[Register, ...] = (
    Register("serial_number", 4990, Kind.TEXT, words=10),
    Register("device_type_code", 5000, Kind.U16),
    Register("nominal_power", 5001, Kind.U16, 100),  # 0.1 kW -> W
    Register("output_type", 5002, Kind.U16),
    Register("daily_yield", 5003, Kind.U16, 0.1),  # kWh
    Register("internal_temperature", 5008, Kind.S16, 0.1),  # °C
    Register("mppt1_voltage", 5011, Kind.U16, 0.1),
    Register("mppt1_current", 5012, Kind.U16, 0.1),
    Register("mppt2_voltage", 5013, Kind.U16, 0.1),
    Register("mppt2_current", 5014, Kind.U16, 0.1),
    Register("dc_power", 5017, Kind.U32),  # W
    Register("grid_voltage", 5019, Kind.U16, 0.1),  # phase A, V
    Register("active_power", 5031, Kind.U32),  # W
    Register("power_factor", 5035, Kind.S16, 0.001),
    Register("work_state", 5038, Kind.U16),
    Register("meter_power", 5083, Kind.S32),  # W, + import / - export
    Register("load_power", 5091, Kind.S32),  # W
    Register("daily_export", 5093, Kind.U32, 0.1),  # kWh
    Register("total_export", 5095, Kind.U32, 0.1),
    Register("daily_import", 5097, Kind.U32, 0.1),
    Register("total_import", 5099, Kind.U32, 0.1),
    Register("daily_direct_consumption", 5101, Kind.U32, 0.1),
    Register("total_direct_consumption", 5103, Kind.U32, 0.1),
    Register("total_yield", 5144, Kind.U32, 0.1),  # kWh (5004 has whole kWh only)
    Register("grid_frequency", 5148, Kind.U16, 0.01),  # Hz
)

WORK_STATES = {
    0x0000: "run",
    0x8000: "stop",
    0x1300: "key_stop",
    0x1500: "emergency_stop",
    0x1400: "standby",
    0x1200: "initial_standby",
    0x1600: "starting",
    0x9100: "alarm_run",
    0x8100: "derating_run",
    0x8200: "dispatch_run",
    0x5500: "fault",
    0x2500: "communication_fault",
}

# Raw words meaning "no value", by type.
NO_VALUE = {Kind.U16: 0xFFFF, Kind.S16: 0x7FFF, Kind.U32: 0xFFFFFFFF, Kind.S32: 0x7FFFFFFF}

DEVICE_TYPES = {0x0122: "SG3K-D", 0x0126: "SG5K-D", 0x2403: "SG8K-D"}


def decode(reg: Register, words: dict[int, int]) -> int | float | str | None:
    """Decode one register from a {register number: word} map; None if the inverter has no value."""
    w = [words[reg.number + i] for i in range(reg.length)]
    if reg.kind is Kind.TEXT:
        return b"".join(x.to_bytes(2, "big") for x in w).decode("ascii", "replace").strip("\x00 ")
    raw = w[0] if reg.length == 1 else w[0] | (w[1] << 16)
    if raw == NO_VALUE[reg.kind]:
        return None
    if reg.kind is Kind.S16:
        raw = (raw ^ 0x8000) - 0x8000
    elif reg.kind is Kind.S32:
        raw = (raw ^ 0x80000000) - 0x80000000
    if reg.scale == 1:
        return raw
    return round(raw * reg.scale, 3)


def interpret(words: dict[int, int]) -> dict[str, int | float | str | None]:
    """Turn raw words into named values, with derived grid import/export power."""
    data: dict[str, int | float | str | None] = {r.key: decode(r, words) for r in REGISTERS}
    data["device_model"] = DEVICE_TYPES.get(data["device_type_code"])
    if (state := data["work_state"]) is not None:
        data["work_state"] = WORK_STATES.get(state, f"unknown_{state:#06x}")
    meter = data["meter_power"]
    data["grid_import_power"] = None if meter is None else max(meter, 0)
    data["grid_export_power"] = None if meter is None else max(-meter, 0)
    return data


async def read_all(client: SungrowClient) -> dict[str, int | float | str | None]:
    """Read every block and return interpreted values."""
    words: dict[int, int] = {}
    for start, count in BLOCKS:
        values = await client.read_input(start - 1, count)
        words.update({start + i: v for i, v in enumerate(values)})
    return interpret(words)
