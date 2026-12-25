"""Scheduled PVOutput upload, driven by the clock and fed by the coordinator's data."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .coordinator import SungrowCoordinator
from .pvoutput import PVOutputAuthError, PVOutputClient, PVOutputError, build_status

_LOGGER = logging.getLogger(__name__)

UPLOAD_INTERVAL_MINUTES = 5
MAX_DATA_AGE = timedelta(seconds=90)  # a reading older than this is not uploaded


class PVOutputUploader:
    """Uploads a status every UPLOAD_INTERVAL_MINUTES, on the clock (hh:00, hh:05, ...)."""

    def __init__(self, hass: HomeAssistant, coordinator: SungrowCoordinator, client: PVOutputClient) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.client = client
        self.last_upload: datetime | None = None
        self.last_error: str | None = None
        self._unsub: Callable[[], None] | None = None

    @callback
    def start(self) -> None:
        self._unsub = async_track_time_change(
            self.hass, self._tick, minute=list(range(0, 60, UPLOAD_INTERVAL_MINUTES)), second=20
        )

    @callback
    def stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    async def _tick(self, now: datetime) -> None:
        await self.async_upload(dt_util.as_local(now))

    async def async_upload(self, when: datetime) -> bool:
        """Upload the latest reading if it is fresh. Return True if uploaded."""
        data = self.coordinator.data
        read_at = self.coordinator.last_read
        if not self.coordinator.last_update_success or data is None or read_at is None:
            return False  # inverter unreachable (asleep at night, or offline)
        if dt_util.utcnow() - read_at > MAX_DATA_AGE:
            return False
        try:
            await self.client.add_status(build_status(data, when, UPLOAD_INTERVAL_MINUTES))
        except PVOutputAuthError as err:
            self.last_error = f"PVOutput rejected the API key or system ID: {err}"
            _LOGGER.error(self.last_error)
            return False
        except PVOutputError as err:
            self.last_error = str(err)
            _LOGGER.warning("PVOutput upload failed: %s", err)
            return False
        self.last_upload = dt_util.utcnow()
        self.last_error = None
        self.coordinator.async_update_listeners()
        return True
