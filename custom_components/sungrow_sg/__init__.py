"""The Sungrow SG integration: local polling of Sungrow SG string inverters."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_OVERFLOWEV_ENABLED,
    CONF_OVERFLOWEV_KEY,
    CONF_PVOUTPUT_API_KEY,
    CONF_PVOUTPUT_ENABLED,
    CONF_PVOUTPUT_SYSTEM_ID,
)
from .coordinator import SungrowConfigEntry, SungrowCoordinator
from .overflowev import OverflowEVClient, OverflowEVPusher
from .pvoutput import PVOutputClient
from .uploader import PVOutputUploader

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: SungrowConfigEntry) -> bool:
    """Set up an inverter from a config entry."""
    coordinator = SungrowCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    options = entry.options
    if options.get(CONF_PVOUTPUT_ENABLED) and options.get(CONF_PVOUTPUT_API_KEY):
        client = PVOutputClient(
            async_get_clientsession(hass), options[CONF_PVOUTPUT_API_KEY], options[CONF_PVOUTPUT_SYSTEM_ID]
        )
        coordinator.uploader = PVOutputUploader(hass, coordinator, client, entry.entry_id)
        await coordinator.uploader.async_load()
        coordinator.uploader.start()
        entry.async_on_unload(coordinator.uploader.stop)
    if options.get(CONF_OVERFLOWEV_ENABLED) and options.get(CONF_OVERFLOWEV_KEY):
        push_client = OverflowEVClient(async_get_clientsession(hass), options[CONF_OVERFLOWEV_KEY])
        coordinator.pusher = OverflowEVPusher(hass, entry, coordinator, push_client)
        entry.async_on_unload(coordinator.pusher.start())
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: SungrowConfigEntry) -> None:
    """Reload so changed upload settings take effect."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SungrowConfigEntry) -> bool:
    """Unload a config entry and close the inverter connection."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.client.close()
    return unloaded
