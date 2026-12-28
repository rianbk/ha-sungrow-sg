"""Scheduled PVOutput upload with store and forward.

Every UPLOAD_INTERVAL_MINUTES (on the clock) the latest reading becomes a status and joins a
queue; the queue is then sent oldest first. Statuses that cannot be delivered (PVOutput or the
internet unreachable) stay queued and go out later, in batches, once PVOutput answers again.
The queue is saved in Home Assistant's storage, so it survives a restart. PVOutput refuses
statuses older than 14 days, so older ones are dropped.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import SungrowCoordinator
from .pvoutput import (
    MAX_BATCH,
    PVOutputAuthError,
    PVOutputClient,
    PVOutputError,
    PVOutputRejected,
    build_status,
)

_LOGGER = logging.getLogger(__name__)

UPLOAD_INTERVAL_MINUTES = 5
MAX_DATA_AGE = timedelta(seconds=90)  # a reading older than this is not uploaded
MAX_STATUS_AGE = timedelta(days=13)  # PVOutput's limit is 14 days; keep a day's margin
MAX_BATCHES_PER_TICK = 10  # at most 300 statuses (25 hours) caught up per tick
STORAGE_VERSION = 1
SAVE_DELAY = 10  # seconds


class PVOutputUploader:
    """Queues a status every UPLOAD_INTERVAL_MINUTES and forwards the queue to PVOutput."""

    def __init__(
        self, hass: HomeAssistant, coordinator: SungrowCoordinator, client: PVOutputClient, entry_id: str
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.client = client
        self.last_upload: datetime | None = None
        self.last_error: str | None = None
        self.queue: list[dict[str, str]] = []
        self._store: Store[list[dict[str, str]]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.pvoutput_queue.{entry_id}")
        self._unsub: Callable[[], None] | None = None

    async def async_load(self) -> None:
        """Restore statuses queued before a restart."""
        self.queue = list(await self._store.async_load() or [])
        if self.queue:
            _LOGGER.info("restored %d queued PVOutput statuses", len(self.queue))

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

    def _queue_current(self, when: datetime) -> None:
        data = self.coordinator.data
        read_at = self.coordinator.last_read
        if not self.coordinator.last_update_success or data is None or read_at is None:
            return  # inverter unreachable: no reading for this slot
        if dt_util.utcnow() - read_at > MAX_DATA_AGE:
            return
        status = build_status(data, when, UPLOAD_INTERVAL_MINUTES)
        if status is None:
            return
        self.queue = [s for s in self.queue if (s["d"], s["t"]) != (status["d"], status["t"])]
        self.queue.append(status)

    def _drop_expired(self, when: datetime) -> None:
        oldest = (when - MAX_STATUS_AGE).strftime("%Y%m%d")
        kept = [s for s in self.queue if s["d"] >= oldest]
        if dropped := len(self.queue) - len(kept):
            _LOGGER.warning("dropped %d queued PVOutput statuses older than PVOutput accepts", dropped)
        self.queue = kept

    async def async_upload(self, when: datetime) -> bool:
        """Queue the latest reading, then forward the queue. Return True if anything was sent."""
        before = list(self.queue)
        self._queue_current(when)
        self._drop_expired(when)
        sent = False
        try:
            sent = await self._forward()
        except PVOutputAuthError as err:
            self.last_error = f"PVOutput rejected the API key or system ID: {err}"
            _LOGGER.error(self.last_error)
        except PVOutputError as err:
            self.last_error = str(err)
            _LOGGER.warning("PVOutput upload failed, %d statuses queued: %s", len(self.queue), err)
        else:
            if sent:
                self.last_upload = dt_util.utcnow()
                self.last_error = None
        if self.queue != before:
            self._store.async_delay_save(lambda: self.queue, SAVE_DELAY)
        self.coordinator.async_update_listeners()
        return sent

    async def _forward(self) -> bool:
        """Send the queue oldest first; remove what PVOutput has processed."""
        if not self.queue:
            return False
        if len(self.queue) == 1:
            try:
                await self.client.add_status(self.queue[0])
            except PVOutputRejected as err:
                _LOGGER.warning("PVOutput refused status %s: %s", self.queue[0], err)
            self.queue = []
            return True
        # Each status is offered once per tick: one PVOutput leaves out of its reply waits
        # for the next tick instead of being resent with every following batch.
        pending = self.queue[: MAX_BATCH * MAX_BATCHES_PER_TICK]
        for start in range(0, len(pending), MAX_BATCH):
            batch = pending[start : start + MAX_BATCH]
            try:
                results = await self.client.add_batch_status(batch)
            except PVOutputRejected as err:
                _LOGGER.warning("PVOutput refused a batch of %d statuses, dropping it: %s", len(batch), err)
                results = {(s["d"], s["t"]): False for s in batch}
            if not results:
                raise PVOutputError("PVOutput's batch reply listed no statuses")
            # Everything PVOutput reported on is done with: 1 added, 0 nothing to add or update.
            if not all(results.values()):
                _LOGGER.debug("PVOutput did not add %d of %d statuses", list(results.values()).count(False), len(batch))
            self.queue = [s for s in self.queue if (s["d"], s["t"]) not in results]
        return True
