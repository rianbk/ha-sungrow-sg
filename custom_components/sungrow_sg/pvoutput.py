"""PVOutput status upload: build the status from inverter data and post it.

API facts (pvoutput.org/help/api_specification.html, Add Status service):
* POST https://pvoutput.org/service/r2/addstatus.jsp, headers X-Pvoutput-Apikey and
  X-Pvoutput-SystemId.
* d = yyyymmdd and t = hh:mm in the system's local time; t is rounded to the system's
  status interval (5 to 15 minutes); a date older than 14 days is rejected.
* v1 energy generation (Wh), v2 power generation (W), v3 energy consumption (Wh),
  v4 power consumption (W), v5 temperature (°C), v6 voltage (V). Without c1, v1 and v3
  are today's energy, not lifetime totals.
* 60 requests per hour (300 with a donation account). Success: "OK 200: Added Status".
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import aiohttp

ADD_STATUS_URL = "https://pvoutput.org/service/r2/addstatus.jsp"
GET_SYSTEM_URL = "https://pvoutput.org/service/r2/getsystem.jsp"
TIMEOUT = aiohttp.ClientTimeout(total=20)


class PVOutputError(Exception):
    """PVOutput refused the request or could not be reached."""


class PVOutputAuthError(PVOutputError):
    """The API key or system ID was rejected."""


def build_status(data: dict[str, Any], when: datetime, interval_minutes: int = 5) -> dict[str, str]:
    """Build Add Status parameters from one coordinator reading, at local time `when`."""
    minute = when.minute - when.minute % interval_minutes
    status = {
        "d": when.strftime("%Y%m%d"),
        "t": f"{when.hour:02d}:{minute:02d}",
        "v1": str(round(float(data["daily_yield"]) * 1000)),
        "v2": str(int(data["active_power"])),
        "v4": str(max(int(data["load_power"]), 0)),
        "v6": f"{float(data['grid_voltage']):.1f}",
    }
    consumption = float(data["daily_direct_consumption"]) + float(data["daily_import"])
    status["v3"] = str(round(consumption * 1000))
    return status


class PVOutputClient:
    """Minimal async client for the two PVOutput calls this integration needs."""

    def __init__(self, session: aiohttp.ClientSession, api_key: str, system_id: str) -> None:
        self._session = session
        self._headers = {"X-Pvoutput-Apikey": api_key, "X-Pvoutput-SystemId": str(system_id)}

    async def _post(self, url: str, data: dict[str, str] | None = None) -> str:
        try:
            async with self._session.post(url, data=data or {}, headers=self._headers, timeout=TIMEOUT) as resp:
                text = (await resp.text()).strip()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PVOutputError(f"cannot reach PVOutput: {err!r}") from err
        if status == 401:
            raise PVOutputAuthError(text or "unauthorised")
        if status != 200:
            raise PVOutputError(f"HTTP {status}: {text[:200]}")
        return text

    async def get_system_name(self) -> str:
        """Check the credentials; return the system's name."""
        text = await self._post(GET_SYSTEM_URL)
        return text.split(",", 1)[0]

    async def add_status(self, status: dict[str, str]) -> None:
        await self._post(ADD_STATUS_URL, status)
