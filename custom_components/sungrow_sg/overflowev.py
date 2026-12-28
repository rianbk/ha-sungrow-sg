"""OverflowEV home push: send live solar, house and grid watts after each inverter reading.

API facts (overflowev.com/guides/solar/home_push, and probing on 28/12/2026):
* POST https://overflowev.com/api/ingest/home with Authorization: Bearer <ingest key>.
* JSON body: solar_watts, household_watts, grid_import_watts, grid_export_watts (all >= 0) and
  source. At least one watts field is needed. Battery fields exist but SG inverters have none.
* A reading is wanted every 10 to 30 seconds.

Only live values are useful for charging decisions, so failed pushes are not queued.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .coordinator import SungrowConfigEntry, SungrowCoordinator

_LOGGER = logging.getLogger(__name__)

INGEST_URL = "https://overflowev.com/api/ingest/home"
TIMEOUT = aiohttp.ClientTimeout(total=10)
BACKOFF = timedelta(minutes=5)  # after a rejected key or a rate limit
FIELDS = {
    "solar_watts": "active_power",
    "household_watts": "load_power",
    "grid_import_watts": "grid_import_power",
    "grid_export_watts": "grid_export_power",
}

STATUS_WAITING = "waiting"
STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUSES = [STATUS_ERROR, STATUS_OK, STATUS_WAITING]


class OverflowEVError(Exception):
    """OverflowEV refused the reading or could not be reached."""


class OverflowEVAuthError(OverflowEVError):
    """The ingest key was rejected."""


class OverflowEVRateLimited(OverflowEVError):
    """Too many requests."""


def build_payload(data: dict[str, Any]) -> dict[str, int | str] | None:
    """Build the request body. Missing values are left out; None if there is no solar reading."""
    if data["active_power"] is None:
        return None
    payload: dict[str, int | str] = {
        field: max(int(data[key]), 0) for field, key in FIELDS.items() if data[key] is not None
    }
    payload["source"] = "home-assistant"
    return payload


class OverflowEVClient:
    """Minimal async client for the ingest endpoint."""

    def __init__(self, session: aiohttp.ClientSession, key: str) -> None:
        self._session = session
        self._headers = {"Authorization": f"Bearer {key}"}

    async def push(self, payload: dict[str, int | str]) -> None:
        try:
            async with self._session.post(INGEST_URL, json=payload, headers=self._headers, timeout=TIMEOUT) as resp:
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise OverflowEVError(f"cannot reach OverflowEV: {err!r}") from err
        if status in (401, 403):
            raise OverflowEVAuthError(f"OverflowEV rejected the ingest key (HTTP {status})")
        if status == 429:
            raise OverflowEVRateLimited("OverflowEV rate limit reached (HTTP 429)")
        if not 200 <= status < 300:
            raise OverflowEVError(f"OverflowEV answered HTTP {status}")


class OverflowEVPusher:
    """Pushes each new inverter reading; one push at a time, never a backlog."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SungrowConfigEntry,
        coordinator: SungrowCoordinator,
        client: OverflowEVClient,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.client = client
        self.status = STATUS_WAITING
        self.last_error: str | None = None
        self._pushed_read: datetime | None = None
        self._retry_at: datetime | None = None
        self._busy = False

    @callback
    def start(self) -> Callable[[], None]:
        """Follow the coordinator; return the function that stops it."""
        self._on_update()  # the first reading is already in
        return self.coordinator.async_add_listener(self._on_update)

    @callback
    def _on_update(self) -> None:
        read_at = self.coordinator.last_read
        # Listeners also run for failed polls and for status changes: push each reading once.
        if self._busy or not self.coordinator.last_update_success or read_at is None or read_at == self._pushed_read:
            return
        if self._retry_at is not None and dt_util.utcnow() < self._retry_at:
            return
        payload = build_payload(self.coordinator.data)
        self._pushed_read = read_at
        if payload is None:
            return
        self._busy = True
        self.entry.async_create_background_task(self.hass, self._push(payload), "sungrow_sg overflowev push")

    async def _push(self, payload: dict[str, int | str]) -> None:
        self._retry_at = None
        error: str | None = None
        try:
            await self.client.push(payload)
        except OverflowEVError as err:
            error = str(err)
            if isinstance(err, (OverflowEVAuthError, OverflowEVRateLimited)):
                self._retry_at = dt_util.utcnow() + BACKOFF
        finally:
            self._busy = False
        status = STATUS_OK if error is None else STATUS_ERROR
        if (status, error) == (self.status, self.last_error):
            return
        if error is not None:
            _LOGGER.warning("OverflowEV push failed: %s", error)
        elif self.status == STATUS_ERROR:
            _LOGGER.info("OverflowEV push is working again")
        self.status, self.last_error = status, error
        self.coordinator.async_update_listeners()
