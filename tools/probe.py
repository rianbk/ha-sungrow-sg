"""Read-only probe: connect to the inverter and read its identity registers.

Usage: uv run tools/probe.py [host]  (or set SUNGROW_HOST) [port]
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "custom_components" / "sungrow_sg"))

from sungrow import ModbusError, SungrowClient


def ascii_regs(regs: list[int]) -> str:
    return b"".join(r.to_bytes(2, "big") for r in regs).decode("ascii", "replace").strip("\x00 ")


async def main(host: str, port: int) -> None:
    client = SungrowClient(host, port)
    await client.connect()
    print(f"connected, encrypted={client.encrypted}")
    try:
        serial = await client.read_input(4989, 10)  # registers 4990-4999
        print("serial:", ascii_regs(serial))
        code, nominal, output = await client.read_input(4999, 3)  # registers 5000-5002
        print(f"device type code: {code:#06x}; nominal power: {nominal / 10} kW; output type: {output}")
    except ModbusError as err:
        print("device refused:", err)
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(
        main(
            sys.argv[1] if len(sys.argv) > 1 else os.environ["SUNGROW_HOST"],
            int(sys.argv[2]) if len(sys.argv) > 2 else 502,
        )
    )
