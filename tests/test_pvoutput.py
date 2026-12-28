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
    ADD_BATCH_STATUS_URL,
    ADD_STATUS_URL,
    GET_SYSTEM_URL,
    PVOutputAuthError,
    PVOutputClient,
    PVOutputError,
    PVOutputRejected,
    build_status,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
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


def test_build_status_leaves_out_missing_values() -> None:
    when = datetime(2026, 12, 25, 16, 47, 20)
    meter = {"load_power": None, "daily_import": None, "daily_direct_consumption": None}
    status = build_status({**DATA, **meter}, when)
    assert status == {"d": "20261225", "t": "16:45", "v1": "45600", "v2": "553", "v6": "235.2"}
    assert build_status({**DATA, **meter, "daily_yield": None, "active_power": None}, when) is None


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


async def _open_form(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "pvoutput"})


async def test_options_enable_validates_and_reloads(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    assert entry.runtime_data.uploader is None
    result = await _open_form(hass, entry)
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
    result = await _open_form(hass, entry)
    with patch(GET_NAME, AsyncMock(side_effect=error)):
        result = await hass.config_entries.options.async_configure(result["flow_id"], OPTIONS)
    assert result["errors"] == {"base": reason}


async def test_options_missing_values(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    result = await _open_form(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_PVOUTPUT_ENABLED: True, CONF_PVOUTPUT_SYSTEM_ID: "abc"}
    )
    assert result["errors"] == {"base": "pvoutput_missing"}


async def test_options_blank_key_keeps_saved_key_and_disable(hass: HomeAssistant) -> None:
    entry = await _entry(hass, OPTIONS)
    result = await _open_form(hass, entry)
    with patch(GET_NAME, AsyncMock(return_value="My Solar")), patch(READ_ALL, AsyncMock(return_value=DATA)):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_PVOUTPUT_ENABLED: True, CONF_PVOUTPUT_SYSTEM_ID: "54321"}
        )
        await hass.async_block_till_done()
    assert entry.options[CONF_PVOUTPUT_API_KEY] == "test-key"
    assert entry.options[CONF_PVOUTPUT_SYSTEM_ID] == "54321"

    result = await _open_form(hass, entry)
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


async def test_client_batch(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    client = PVOutputClient(async_get_clientsession(hass), "k", "12345")
    statuses = [
        {"d": "20261227", "t": "23:00", "v1": "0", "v2": "0", "v3": "500", "v4": "700", "v6": "240.1"},
        {"d": "20261227", "t": "23:05", "v1": "0", "v2": "0", "v3": "560", "v4": "710", "v6": "240.0"},
    ]
    aioclient_mock.post(ADD_BATCH_STATUS_URL, text="20261227,23:00,1;20261227,23:05,0")
    assert await client.add_batch_status(statuses) == {("20261227", "23:00"): True, ("20261227", "23:05"): False}
    assert aioclient_mock.mock_calls[-1][2] == {
        "data": "20261227,23:00,0,0,500,700,,240.1;20261227,23:05,0,0,560,710,,240.0"
    }
    with pytest.raises(ValueError):
        await client.add_batch_status([])
    with pytest.raises(ValueError):
        await client.add_batch_status(statuses * 16)

    aioclient_mock.clear_requests()
    aioclient_mock.post(ADD_BATCH_STATUS_URL, status=400, text="Bad request 400: Date is older than 14 days")
    with pytest.raises(PVOutputRejected):
        await client.add_batch_status(statuses)


def _at(minutes: int) -> datetime:
    """Local times on one day, `minutes` after 10:00."""
    return dt_util.as_local(dt_util.utcnow()).replace(hour=10, minute=0, second=20, microsecond=0) + timedelta(
        minutes=minutes
    )


async def test_store_and_forward_after_outage(hass: HomeAssistant) -> None:
    entry = await _entry(hass, OPTIONS)
    uploader = entry.runtime_data.uploader
    single = AsyncMock(side_effect=PVOutputError("cannot reach PVOutput"))
    batch = AsyncMock(side_effect=PVOutputError("cannot reach PVOutput"))
    with patch.object(uploader.client, "add_status", single), patch.object(uploader.client, "add_batch_status", batch):
        for minutes in (0, 5, 10):
            entry.runtime_data.last_read = dt_util.utcnow()
            assert await uploader.async_upload(_at(minutes)) is False
        assert [s["t"] for s in uploader.queue] == ["10:00", "10:05", "10:10"]
        await hass.async_block_till_done()
        state = hass.states.get("sensor.sungrow_sg8k_d_pvoutput_last_upload")
        assert state.attributes["queued"] == 3 and "cannot reach" in state.attributes["last_error"]

        batch.side_effect = lambda sts: {(s["d"], s["t"]): True for s in sts}
        assert await uploader.async_upload(_at(15)) is True
        assert [s["t"] for s in batch.await_args.args[0]] == ["10:00", "10:05", "10:10", "10:15"]
        assert uploader.queue == [] and uploader.last_error is None


async def test_batches_of_thirty_and_partial_replies(hass: HomeAssistant) -> None:
    entry = await _entry(hass, OPTIONS)
    uploader = entry.runtime_data.uploader
    day = _at(0).strftime("%Y%m%d")
    uploader.queue = [{"d": day, "t": f"{h:02d}:{m:02d}", "v2": "1"} for h in range(6) for m in range(0, 60, 5)][:64]
    entry.runtime_data.last_update_success = False  # no new reading this tick

    def reply(sts: list[dict[str, str]]) -> dict[tuple[str, str], bool]:
        return {(s["d"], s["t"]): True for s in sts if s["t"] != "00:05"}  # one status not reported

    batch = AsyncMock(side_effect=reply)
    with patch.object(uploader.client, "add_batch_status", batch):
        assert await uploader.async_upload(_at(0)) is True
    assert [len(c.args[0]) for c in batch.await_args_list] == [30, 30, 4]  # each status offered once
    assert [s["t"] for s in uploader.queue] == ["00:05"]  # still never reported: kept for next tick


async def test_rejected_statuses_are_dropped(hass: HomeAssistant) -> None:
    entry = await _entry(hass, OPTIONS)
    uploader = entry.runtime_data.uploader
    with patch.object(uploader.client, "add_status", AsyncMock(side_effect=PVOutputRejected("HTTP 400"))):
        assert await uploader.async_upload(_at(0)) is True
    assert uploader.queue == []

    day = _at(0).strftime("%Y%m%d")
    uploader.queue = [{"d": day, "t": "09:00"}, {"d": day, "t": "09:05"}]
    with patch.object(uploader.client, "add_batch_status", AsyncMock(side_effect=PVOutputRejected("HTTP 400"))):
        assert await uploader.async_upload(_at(0)) is True
    assert uploader.queue == []

    uploader.queue = [{"d": day, "t": "09:00"}, {"d": day, "t": "09:05"}]
    with patch.object(uploader.client, "add_batch_status", AsyncMock(return_value={})):
        assert await uploader.async_upload(_at(0)) is False
    assert "no statuses" in uploader.last_error and len(uploader.queue) == 3


async def test_expired_statuses_are_dropped(hass: HomeAssistant) -> None:
    entry = await _entry(hass, OPTIONS)
    uploader = entry.runtime_data.uploader
    entry.runtime_data.last_update_success = False
    old = (_at(0) - timedelta(days=20)).strftime("%Y%m%d")
    recent = (_at(0) - timedelta(days=2)).strftime("%Y%m%d")
    uploader.queue = [{"d": old, "t": "10:00"}, {"d": recent, "t": "10:00"}]
    single = AsyncMock()
    with patch.object(uploader.client, "add_status", single):
        assert await uploader.async_upload(_at(0)) is True
    assert single.await_args.args[0]["d"] == recent


async def test_queue_survives_restart(hass: HomeAssistant, hass_storage: dict) -> None:
    entry = await _entry(hass, OPTIONS)
    uploader = entry.runtime_data.uploader
    with patch.object(uploader.client, "add_status", AsyncMock(side_effect=PVOutputError("offline"))):
        await uploader.async_upload(_at(0))
    uploader.stop()  # the time jump must not land on a real upload slot
    with patch(READ_ALL, AsyncMock(return_value=DATA)):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))  # let the delayed save run
        await hass.async_block_till_done()
    key = f"{DOMAIN}.pvoutput_queue.{entry.entry_id}"
    assert [s["t"] for s in hass_storage[key]["data"]] == ["10:00"]

    with patch(READ_ALL, AsyncMock(return_value=DATA)):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert [s["t"] for s in entry.runtime_data.uploader.queue] == ["10:00"]
