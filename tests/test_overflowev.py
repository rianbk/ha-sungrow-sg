"""OverflowEV: payload building, HTTP client, options flow and pushing on each reading."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from custom_components.sungrow_sg.const import (
    CONF_OVERFLOWEV_ENABLED,
    CONF_OVERFLOWEV_KEY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from custom_components.sungrow_sg.overflowev import (
    INGEST_URL,
    OverflowEVAuthError,
    OverflowEVClient,
    OverflowEVError,
    OverflowEVRateLimited,
    build_payload,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from .test_ha import DATA, READ_ALL, SERIAL, USER_INPUT
from .test_pvoutput import OPTIONS as PVOUTPUT_OPTIONS

OPTIONS = {CONF_OVERFLOWEV_ENABLED: True, CONF_OVERFLOWEV_KEY: "test-key"}
PUSH = "custom_components.sungrow_sg.overflowev.OverflowEVClient.push"
STATUS = "sensor.sungrow_sg8k_d_overflowev_status"
PAYLOAD = {
    "solar_watts": 553,
    "household_watts": 1767,
    "grid_import_watts": 1214,
    "grid_export_watts": 0,
    "source": "home-assistant",
}


def test_build_payload() -> None:
    assert build_payload(DATA) == PAYLOAD
    assert build_payload({**DATA, "load_power": -5})["household_watts"] == 0
    no_meter = {**DATA, "load_power": None, "grid_import_power": None, "grid_export_power": None}
    assert build_payload(no_meter) == {"solar_watts": 553, "source": "home-assistant"}
    assert build_payload({**DATA, "active_power": None}) is None


async def test_client(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    client = OverflowEVClient(async_get_clientsession(hass), "test-key")
    aioclient_mock.post(INGEST_URL, status=202)
    await client.push(PAYLOAD)
    _, _, body, headers = aioclient_mock.mock_calls[0]
    assert body == PAYLOAD and headers["Authorization"] == "Bearer test-key"
    cases = ((401, OverflowEVAuthError), (403, OverflowEVAuthError), (429, OverflowEVRateLimited))
    for status, error in (*cases, (422, OverflowEVError), (500, OverflowEVError)):
        aioclient_mock.clear_requests()
        aioclient_mock.post(INGEST_URL, status=status)
        with pytest.raises(error) as raised:
            await client.push(PAYLOAD)
        assert type(raised.value) is error and "test-key" not in str(raised.value)
    aioclient_mock.clear_requests()
    aioclient_mock.post(INGEST_URL, exc=TimeoutError)
    with pytest.raises(OverflowEVError):
        await client.push(PAYLOAD)


async def _entry(hass: HomeAssistant, options: dict) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, title="Sungrow SG8K-D", data=USER_INPUT, options=options)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def _configure(hass: HomeAssistant, entry: MockConfigEntry, user_input: dict) -> dict:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "overflowev"})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], user_input)
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def test_options_keep_other_settings(hass: HomeAssistant) -> None:
    push = AsyncMock()
    with patch(READ_ALL, AsyncMock(return_value=DATA)), patch(PUSH, push):
        entry = await _entry(hass, PVOUTPUT_OPTIONS)
        assert entry.runtime_data.pusher is None
        assert (await _configure(hass, entry, OPTIONS))["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options == {**PVOUTPUT_OPTIONS, **OPTIONS}
        assert entry.runtime_data.pusher is not None and entry.runtime_data.uploader is not None
        assert hass.states.get(STATUS).state == "ok"
        await _configure(hass, entry, {CONF_OVERFLOWEV_ENABLED: True})  # blank keeps the saved key
        assert entry.options[CONF_OVERFLOWEV_KEY] == "test-key"
        await _configure(hass, entry, {CONF_OVERFLOWEV_ENABLED: False})
        assert entry.runtime_data.pusher is None and entry.runtime_data.uploader is not None
        await hass.config_entries.async_unload(entry.entry_id)


async def test_options_errors(hass: HomeAssistant) -> None:
    push = AsyncMock()
    with patch(READ_ALL, AsyncMock(return_value=DATA)), patch(PUSH, push):
        entry = await _entry(hass, {})
        result = await _configure(hass, entry, {CONF_OVERFLOWEV_ENABLED: True})
        assert result["errors"] == {"base": "overflowev_missing"}
        for error, reason in (
            (OverflowEVAuthError("x"), "overflowev_invalid_auth"),
            (OverflowEVError("x"), "overflowev_cannot_connect"),
        ):
            push.side_effect = error
            assert (await _configure(hass, entry, OPTIONS))["errors"] == {"base": reason}
        entry.runtime_data.last_update_success = False
        assert (await _configure(hass, entry, OPTIONS))["errors"] == {"base": "overflowev_no_reading"}
        assert entry.options == {}
        await hass.config_entries.async_unload(entry.entry_id)


async def test_pushes_each_reading_once_and_recovers(hass: HomeAssistant) -> None:
    push, read = AsyncMock(), AsyncMock(return_value=DATA)
    with patch(READ_ALL, read), patch(PUSH, push):
        entry = await _entry(hass, OPTIONS)
        coordinator = entry.runtime_data
        assert push.await_count == 1 and push.await_args.args == (PAYLOAD,)

        async def poll() -> None:
            await coordinator.async_refresh()
            await hass.async_block_till_done(wait_background_tasks=True)

        coordinator.async_update_listeners()  # not a new reading
        await hass.async_block_till_done(wait_background_tasks=True)
        assert push.await_count == 1

        async_fire_time_changed(hass, dt_util.utcnow() + DEFAULT_SCAN_INTERVAL + timedelta(seconds=1))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert push.await_count == 2

        read.side_effect = TimeoutError  # inverter did not answer
        await poll()
        assert push.await_count == 2
        read.side_effect = None

        push.side_effect = OverflowEVError("HTTP 500")
        await poll()
        assert hass.states.get(STATUS).state == "error"
        assert hass.states.get(STATUS).attributes["last_error"] == "HTTP 500"
        push.side_effect = None
        await poll()
        assert push.await_count == 4 and hass.states.get(STATUS).state == "ok"

        push.side_effect = OverflowEVAuthError("rejected")  # then back off
        await poll()
        await poll()
        assert push.await_count == 5 and hass.states.get(STATUS).state == "error"
        push.side_effect = None
        coordinator.pusher._retry_at = dt_util.utcnow()
        await poll()
        assert push.await_count == 6 and hass.states.get(STATUS).state == "ok"

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert push.await_count == 6
