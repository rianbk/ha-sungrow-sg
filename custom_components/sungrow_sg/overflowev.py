"""OverflowEV home push.

API facts (overflowev.com/guides/solar/home_push, and probing on 28/12/2026):
* POST with Authorization: Bearer <ingest key>. A wrong key gets HTTP 401.
* JSON body: solar_watts, household_watts, grid_import_watts, grid_export_watts (all >= 0) and
  source. At least one watts field is needed. Battery fields exist but SG inverters have none.
* A reading is wanted every 10 to 30 seconds.
"""

from __future__ import annotations

from typing import Any

from .push import Json, PushService

FIELDS = {
    "solar_watts": "active_power",
    "household_watts": "load_power",
    "grid_import_watts": "grid_import_power",
    "grid_export_watts": "grid_export_power",
}


def build(data: dict[str, Any]) -> Json | None:
    """Build the body. Missing values are left out; None if there is no solar reading."""
    if data["active_power"] is None:
        return None
    payload: Json = {field: max(int(data[key]), 0) for field, key in FIELDS.items() if data[key] is not None}
    return {**payload, "source": "home-assistant"}


OVERFLOWEV = PushService(
    id="overflowev",
    name="OverflowEV",
    url="https://overflowev.com/api/ingest/home",
    build=build,
    sign=lambda payload, key: ({"Authorization": f"Bearer {key}"}, payload),
)
