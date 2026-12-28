"""Live push: send each new inverter reading to services that steer EV charging.

Each service is a PushService (see overflowev.py and ampee.py). Only live values are useful for
charging decisions, so failed pushes are not queued.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .coordinator import SungrowConfigEntry, SungrowCoordinator

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=10)
BACKOFF = timedelta(minutes=5)  # after a rejected key or a rate limit

STATUS_WAITING = "waiting"
STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUSES = [STATUS_ERROR, STATUS_OK, STATUS_WAITING]

type Json = dict[str, Any]


class PushError(Exception):
    """The service refused the reading or could not be reached."""


class PushAuthError(PushError):
    """The key was rejected."""


class PushRateLimited(PushError):
    """Too many requests."""


@dataclass(frozen=True, kw_only=True)
class PushService:
    """What differs between services."""

    id: str  # used in option names, entity IDs and translations
    name: str
    url: str
    # Request body without the key, from one reading; None if the reading is not usable.
    build: Callable[[dict[str, Any]], Json | None]
    # (headers, body) with the key added.
    sign: Callable[[Json, str], tuple[dict[str, str], Json]]

    @property
    def conf_enabled(self) -> str:
        return f"{self.id}_enabled"

    @property
    def conf_key(self) -> str:
        return f"{self.id}_key"


class PushClient:
    """Posts one reading to a service."""

    def __init__(self, session: aiohttp.ClientSession, service: PushService, key: str) -> None:
        self._session = session
        self._service = service
        self._key = key

    async def push(self, payload: Json) -> None:
        name = self._service.name
        headers, body = self._service.sign(payload, self._key)
        try:
            async with self._session.post(self._service.url, json=body, headers=headers, timeout=TIMEOUT) as resp:
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PushError(f"cannot reach {name}: {err!r}") from err
        if status in (401, 403):
            raise PushAuthError(f"{name} rejected the key (HTTP {status})")
        if status == 429:
            raise PushRateLimited(f"{name} rate limit reached (HTTP 429)")
        if not 200 <= status < 300:
            raise PushError(f"{name} answered HTTP {status}")


class LivePusher:
    """Pushes each new inverter reading to one service; one push at a time, never a backlog."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SungrowConfigEntry,
        coordinator: SungrowCoordinator,
        service: PushService,
        client: PushClient,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.service = service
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
        payload = self.service.build(self.coordinator.data)
        self._pushed_read = read_at
        if payload is None:
            return
        self._busy = True
        self.entry.async_create_background_task(self.hass, self._push(payload), f"sungrow_sg {self.service.id} push")

    async def _push(self, payload: Json) -> None:
        self._retry_at = None
        error: str | None = None
        try:
            await self.client.push(payload)
        except PushError as err:
            error = str(err)
            if isinstance(err, (PushAuthError, PushRateLimited)):
                self._retry_at = dt_util.utcnow() + BACKOFF
        finally:
            self._busy = False
        status = STATUS_OK if error is None else STATUS_ERROR
        if (status, error) == (self.status, self.last_error):
            return
        if error is not None:
            _LOGGER.warning("%s push failed: %s", self.service.name, error)
        elif self.status == STATUS_ERROR:
            _LOGGER.info("%s push is working again", self.service.name)
        self.status, self.last_error = status, error
        self.coordinator.async_update_listeners()
