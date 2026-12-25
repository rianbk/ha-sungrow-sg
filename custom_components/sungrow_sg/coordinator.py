"""Polling coordinator: one read of every register block per interval."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DEFAULT_SCAN_INTERVAL, DOMAIN
from .sungrow import ConnectionFailed, FrameError, ModbusError, SungrowClient
from .sungrow.registers import read_all

_LOGGER = logging.getLogger(__name__)

type SungrowConfigEntry = ConfigEntry[SungrowCoordinator]


class SungrowCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Reads the inverter on a fixed interval."""

    config_entry: SungrowConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SungrowConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self.client = SungrowClient(entry.data[CONF_HOST], entry.data[CONF_PORT])

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await read_all(self.client)
        except (ConnectionFailed, ModbusError, FrameError, OSError, TimeoutError, EOFError, ValueError) as err:
            raise UpdateFailed(f"Error reading inverter: {err}") from err

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self.client.close()
