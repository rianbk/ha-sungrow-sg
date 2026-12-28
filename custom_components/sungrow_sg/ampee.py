"""Ampee push feed ("Bring your own meter"), the same format as the former ChargeHQ push API.

API facts (api.ampee.io/guides/send-solar-data-to-ampee-push-api, read 28/12/2026):
* POST with a JSON body: apiKey, and siteMeters in kW: production_kw, consumption_kw (including
  the car) and net_import_kw (negative when exporting). Battery and energy fields are optional.
* A reading is wanted every 15 to 60 seconds, at most 20 a minute; stale after two minutes.
* Without consumption and grid flow Ampee has to guess the home's use, so a reading without them
  is skipped rather than sent in part.
"""

from __future__ import annotations

from typing import Any

from .push import Json, PushService

FIELDS = {"production_kw": "active_power", "consumption_kw": "load_power", "net_import_kw": "meter_power"}


def build(data: dict[str, Any]) -> Json | None:
    """Build the body, or None if any of the three power readings is missing."""
    if any(data[key] is None for key in FIELDS.values()):
        return None
    return {"siteMeters": {field: round(data[key] / 1000, 3) for field, key in FIELDS.items()}}


AMPEE = PushService(
    id="ampee",
    name="Ampee",
    url="https://api.ampee.io/push/solar-data",
    build=build,
    sign=lambda payload, key: ({}, {"apiKey": key, **payload}),
)
