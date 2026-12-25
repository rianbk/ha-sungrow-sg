"""Read-only: print every mapped value from the inverter.

Usage: uv run tools/read_all.py [host]  (or set SUNGROW_HOST)
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "custom_components" / "sungrow_sg"))

from sungrow import SungrowClient
from sungrow.registers import read_all


async def main(host: str) -> None:
    client = SungrowClient(host)
    try:
        for key, value in (await read_all(client)).items():
            print(f"{key:28} {value}")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else os.environ["SUNGROW_HOST"]))
