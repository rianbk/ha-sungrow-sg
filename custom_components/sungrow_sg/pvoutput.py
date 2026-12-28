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

Add Batch Status: POST addbatchstatus.jsp with data = statuses separated by ";", fields
separated by "," in the order d, t, v1, v2, v3, v4, v5, v6, at
most 30 per request. The reply lists each status as "d,t,flag" separated by ";": 1 means
added, 0 means it added or updated nothing. A skipped field is left empty: PVOutput's
examples use "-1", but it stores that as a value (seen as a -1.0 C temperature on 28/12/2026).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import aiohttp

ADD_STATUS_URL = "https://pvoutput.org/service/r2/addstatus.jsp"
ADD_BATCH_STATUS_URL = "https://pvoutput.org/service/r2/addbatchstatus.jsp"
GET_SYSTEM_URL = "https://pvoutput.org/service/r2/getsystem.jsp"
MAX_BATCH = 30
BATCH_FIELDS = ("d", "t", "v1", "v2", "v3", "v4", "v5", "v6")
TIMEOUT = aiohttp.ClientTimeout(total=20)


class PVOutputError(Exception):
    """PVOutput refused the request or could not be reached."""


class PVOutputAuthError(PVOutputError):
    """The API key or system ID was rejected."""


class PVOutputRejected(PVOutputError):
    """PVOutput answered but refused the data itself (HTTP 400): retrying will not help."""


def build_status(data: dict[str, Any], when: datetime, interval_minutes: int = 5) -> dict[str, str] | None:
    """Build Add Status parameters from one coordinator reading, at local time `when`.

    Values the inverter did not report are left out. PVOutput needs at least one of v1 to v4,
    so the result is None if all of those are missing.
    """
    minute = when.minute - when.minute % interval_minutes
    values: dict[str, str] = {}
    if (generated := data["daily_yield"]) is not None:
        values["v1"] = str(round(float(generated) * 1000))
    if (power := data["active_power"]) is not None:
        values["v2"] = str(int(power))
    direct, imported = data["daily_direct_consumption"], data["daily_import"]
    if direct is not None and imported is not None:
        values["v3"] = str(round((float(direct) + float(imported)) * 1000))
    if (load := data["load_power"]) is not None:
        values["v4"] = str(max(int(load), 0))
    if not values:
        return None
    if (voltage := data["grid_voltage"]) is not None:
        values["v6"] = f"{float(voltage):.1f}"
    return {"d": when.strftime("%Y%m%d"), "t": f"{when.hour:02d}:{minute:02d}", **values}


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
        if status == 400:
            raise PVOutputRejected(f"HTTP 400: {text[:200]}")
        if status != 200:
            raise PVOutputError(f"HTTP {status}: {text[:200]}")
        return text

    async def get_system_name(self) -> str:
        """Check the credentials; return the system's name."""
        text = await self._post(GET_SYSTEM_URL)
        return text.split(",", 1)[0]

    async def add_status(self, status: dict[str, str]) -> None:
        await self._post(ADD_STATUS_URL, status)

    async def add_batch_status(self, statuses: list[dict[str, str]]) -> dict[tuple[str, str], bool]:
        """Send up to MAX_BATCH statuses; return {(d, t): added} for each one PVOutput reported."""
        if not 1 <= len(statuses) <= MAX_BATCH:
            raise ValueError(f"a batch holds 1..{MAX_BATCH} statuses, got {len(statuses)}")
        data = ";".join(",".join(status.get(field, "") for field in BATCH_FIELDS) for status in statuses)
        text = await self._post(ADD_BATCH_STATUS_URL, {"data": data})
        results: dict[tuple[str, str], bool] = {}
        for item in text.split(";"):
            parts = item.strip().split(",")
            if len(parts) >= 3:
                results[(parts[0], parts[1])] = parts[2].strip() == "1"
        return results
