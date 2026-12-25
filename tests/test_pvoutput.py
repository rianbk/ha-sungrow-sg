"""PVOutput: status building, HTTP client, options flow and the upload schedule."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from custom_components.sungrow_sg.const import (
    CONF_PVOUTPUT_API_KEY,
    CONF_PVOUTPUT_ENABLED,
    CONF_PVOUTPUT_SYSTEM_ID,
    DOMAIN,
)
from custom_components.sungrow_sg.pvoutput import (
    ADD_STATUS_URL,
    GET_SYSTEM_URL,
    PVOutputAuthError,
    PVOutputClient,
    PVOutputError,
    build_status,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from .test_ha import DATA, READ_ALL, SERIAL, USER_INPUT

OPTIONS = {CONF_PVOUTPUT_ENABLED: True, CONF_PVOUTPUT_API_KEY: "test-key", CONF_PVOUTPUT_SYSTEM_ID: "12345"}
GET_NAME = "custom_components.sungrow_sg.config_flow.PVOutputClient.get_system_name"


def test_build_status() -> None:
    status = build_status(DATA, datetime(2026, 12, 25, 16, 47, 20), 5)
    assert status == {
        "d": "20261225",
        "t": "16:45",
        "v1": "45600",
        "v2": "553",
        "v3": "26900",  # (20.6 self-consumption + 6.3 import) kWh
        "v4": "1767",
        "v6": "235.2",
    }


async def test_client(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    client = PVOutputClient(async_get_clientsession(hass), "k", "12345")
    aioclient_mock.post(GET_SYSTEM_URL, text="My Solar,8000,4000;...")
    assert await client.get_system_name() == "My Solar"
    headers = aioclient_mock.mock_calls[-1][3]
    assert headers["X-Pvoutput-Apikey"] == "k" and headers["X-Pvoutput-SystemId"] == "12345"

    aioclient_mock.clear_requests()
    aioclient_mock.post(ADD_STATUS_URL, text="OK 200: Added Status")
    await client.add_status({"d": "20261225", "t": "16:45", "v2": "553"})
    assert aioclient_mock.mock_calls[-1][2] == {"d": "20261225", "t": "16:45", "v2": "553"}

    aioclient_mock.clear_requests()
    aioclient_mock.post(ADD_STATUS_URL, status=401, text="Unauthorized 401: Invalid API Key")
    with pytest.raises(PVOutputAuthError):
        await client.add_status({"v2": "1"})

    aioclient_mock.clear_requests()
    aioclient_mock.post(ADD_STATUS_URL, status=403, text="Forbidden 403: Exceeded number requests per hour")
    with pytest.raises(PVOutputError, match="403"):
        await client.add_status({"v2": "1"})

    aioclient_mock.clear_requests()
    aioclient_mock.post(ADD_STATUS_URL, exc=TimeoutError)
    with pytest.raises(PVOutputError):
        await client.add_status({"v2": "1"})


async def _entry(hass: HomeAssistant, options: dict | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=SERIAL, title="Sungrow SG8K-D", data=USER_INPUT, options=options or {}
    )
    entry.add_to_hass(hass)
    with patch(READ_ALL, AsyncMock(return_value=DATA)):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_options_enable_validates_and_reloads(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    assert entry.runtime_data.uploader is None
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    with patch(GET_NAME, AsyncMock(return_value="My Solar")), patch(READ_ALL, AsyncMock(return_value=DATA)):
        result = await hass.config_entries.options.async_configure(result["flow_id"], OPTIONS)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == OPTIONS
    assert entry.runtime_data.uploader is not None
    assert hass.states.get("sensor.sungrow_sg8k_d_pvoutput_last_upload").state == "unknown"


@pytest.mark.parametrize(
    ("error", "reason"),
    [(PVOutputAuthError("x"), "pvoutput_invalid_auth"), (PVOutputError("x"), "pvoutput_cannot_connect")],
)
async def test_options_errors(hass: HomeAssistant, error: Exception, reason: str) -> None:
    entry = await _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch(GET_NAME, AsyncMock(side_effect=error)):
        result = await hass.config_entries.options.async_configure(result["flow_id"], OPTIONS)
    assert result["errors"] == {"base": reason}


async def test_options_missing_values(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_PVOUTPUT_ENABLED: True, CONF_PVOUTPUT_SYSTEM_ID: "abc"}
    )
    assert result["errors"] == {"base": "pvoutput_missing"}


async def test_options_blank_key_keeps_saved_key_and_disable(hass: HomeAssistant) -> None:
    entry = await _entry(hass, OPTIONS)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch(GET_NAME, AsyncMock(return_value="My Solar")), patch(READ_ALL, AsyncMock(return_value=DATA)):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_PVOUTPUT_ENABLED: True, CONF_PVOUTPUT_SYSTEM_ID: "54321"}
        )
        await hass.async_block_till_done()
    assert entry.options[CONF_PVOUTPUT_API_KEY] == "test-key"
    assert entry.options[CONF_PVOUTPUT_SYSTEM_ID] == "54321"

    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch(READ_ALL, AsyncMock(return_value=DATA)):
        result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_PVOUTPUT_ENABLED: False})
        await hass.async_block_till_done()
    assert entry.options[CONF_PVOUTPUT_ENABLED] is False
    assert entry.runtime_data.uploader is None


async def test_upload_decisions(hass: HomeAssistant) -> None:
    entry = await _entry(hass, OPTIONS)
    uploader = entry.runtime_data.uploader
    coordinator = entry.runtime_data
    when = dt_util.as_local(dt_util.utcnow())
    add = AsyncMock()
    with patch.object(uploader.client, "add_status", add):
        assert await uploader.async_upload(when) is True
        assert add.await_args.args[0]["v2"] == "553"
        assert uploader.last_upload is not None and uploader.last_error is None
        await hass.async_block_till_done()
        assert hass.states.get("sensor.sungrow_sg8k_d_pvoutput_last_upload").state != "unknown"

        coordinator.last_read = dt_util.utcnow() - timedelta(minutes=5)  # stale reading
        assert await uploader.async_upload(when) is False
        coordinator.last_read = dt_util.utcnow()

        coordinator.last_update_success = False  # inverter asleep
        assert await uploader.async_upload(when) is False
        coordinator.last_update_success = True

        add.side_effect = PVOutputAuthError("Invalid API Key")
        assert await uploader.async_upload(when) is False
        assert "rejected" in uploader.last_error
        add.side_effect = PVOutputError("HTTP 403")
        assert await uploader.async_upload(when) is False
        assert uploader.last_error == "HTTP 403"
    assert add.await_count == 3


async def test_upload_runs_on_the_clock(hass: HomeAssistant) -> None:
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    entry = await _entry(hass, OPTIONS)
    uploader = entry.runtime_data.uploader
    add = AsyncMock()
    with patch.object(uploader.client, "add_status", add):
        now = dt_util.utcnow()
        target = now.replace(second=20, microsecond=0) + timedelta(minutes=5 - now.minute % 5)
        entry.runtime_data.last_read = target
        with (
            patch("custom_components.sungrow_sg.uploader.dt_util.utcnow", return_value=target),
            patch(READ_ALL, AsyncMock(return_value=DATA)),
        ):
            async_fire_time_changed(hass, target)
            await hass.async_block_till_done()
    assert add.await_count == 1
