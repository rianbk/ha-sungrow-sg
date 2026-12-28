"""Live push (OverflowEV and Ampee): payload building, HTTP client, options flow and pushing on each reading."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from custom_components.sungrow_sg.ampee import AMPEE
from custom_components.sungrow_sg.const import DEFAULT_SCAN_INTERVAL, DOMAIN
from custom_components.sungrow_sg.overflowev import OVERFLOWEV
from custom_components.sungrow_sg.push import PushAuthError, PushClient, PushError, PushRateLimited
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from .test_ha import DATA, READ_ALL, SERIAL, USER_INPUT
from .test_pvoutput import OPTIONS as PVOUTPUT_OPTIONS

OPTIONS = {"overflowev_enabled": True, "overflowev_key": "test-key"}
AMPEE_OPTIONS = {"ampee_enabled": True, "ampee_key": "ampee-test-key"}
PUSH = "custom_components.sungrow_sg.push.PushClient.push"
STATUS = "sensor.sungrow_sg8k_d_overflowev_status"
PAYLOAD = {
    "solar_watts": 553,
    "household_watts": 1767,
    "grid_import_watts": 1214,
    "grid_export_watts": 0,
    "source": "home-assistant",
}


AMPEE_PAYLOAD = {"siteMeters": {"production_kw": 0.553, "consumption_kw": 1.767, "net_import_kw": 1.214}}


def test_ampee_payload() -> None:
    assert AMPEE.build(DATA) == AMPEE_PAYLOAD
    exporting = AMPEE.build({**DATA, "active_power": 5000, "load_power": 1000, "meter_power": -4000})
    assert exporting["siteMeters"] == {"production_kw": 5.0, "consumption_kw": 1.0, "net_import_kw": -4.0}
    for key in ("active_power", "load_power", "meter_power"):
        assert AMPEE.build({**DATA, key: None}) is None


async def test_ampee_key_goes_in_the_body(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.post(AMPEE.url)
    await PushClient(async_get_clientsession(hass), AMPEE, "ampee-test-key").push(AMPEE_PAYLOAD)
    _, _, body, headers = aioclient_mock.mock_calls[0]
    assert body == {"apiKey": "ampee-test-key", **AMPEE_PAYLOAD}
    assert "Authorization" not in (headers or {})


def test_overflowev_payload() -> None:
    assert OVERFLOWEV.build(DATA) == PAYLOAD
    assert OVERFLOWEV.build({**DATA, "load_power": -5})["household_watts"] == 0
    no_meter = {**DATA, "load_power": None, "grid_import_power": None, "grid_export_power": None}
    assert OVERFLOWEV.build(no_meter) == {"solar_watts": 553, "source": "home-assistant"}
    assert OVERFLOWEV.build({**DATA, "active_power": None}) is None


async def test_client(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    client = PushClient(async_get_clientsession(hass), OVERFLOWEV, "test-key")
    aioclient_mock.post(OVERFLOWEV.url, status=202)
    await client.push(PAYLOAD)
    _, _, body, headers = aioclient_mock.mock_calls[0]
    assert body == PAYLOAD and headers["Authorization"] == "Bearer test-key"
    cases = ((401, PushAuthError), (403, PushAuthError), (429, PushRateLimited))
    for status, error in (*cases, (422, PushError), (500, PushError)):
        aioclient_mock.clear_requests()
        aioclient_mock.post(OVERFLOWEV.url, status=status)
        with pytest.raises(error) as raised:
            await client.push(PAYLOAD)
        assert type(raised.value) is error and "test-key" not in str(raised.value)
    aioclient_mock.clear_requests()
    aioclient_mock.post(OVERFLOWEV.url, exc=TimeoutError)
    with pytest.raises(PushError):
        await client.push(PAYLOAD)


async def _entry(hass: HomeAssistant, options: dict) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, title="Sungrow SG8K-D", data=USER_INPUT, options=options)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def _configure(hass: HomeAssistant, entry: MockConfigEntry, user_input: dict, step: str = "overflowev") -> dict:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": step})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], user_input)
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def test_options_keep_other_settings(hass: HomeAssistant) -> None:
    push = AsyncMock()
    with patch(READ_ALL, AsyncMock(return_value=DATA)), patch(PUSH, push):
        entry = await _entry(hass, PVOUTPUT_OPTIONS)
        assert not entry.runtime_data.pushers
        assert (await _configure(hass, entry, OPTIONS))["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options == {**PVOUTPUT_OPTIONS, **OPTIONS}
        assert len(entry.runtime_data.pushers) == 1 and entry.runtime_data.uploader is not None
        assert hass.states.get(STATUS).state == "ok"
        await _configure(hass, entry, {"overflowev_enabled": True})  # blank keeps the saved key
        assert entry.options["overflowev_key"] == "test-key"
        await _configure(hass, entry, {"overflowev_enabled": False})
        assert not entry.runtime_data.pushers and entry.runtime_data.uploader is not None
        await hass.config_entries.async_unload(entry.entry_id)


async def test_options_errors(hass: HomeAssistant) -> None:
    push = AsyncMock()
    with patch(READ_ALL, AsyncMock(return_value=DATA)), patch(PUSH, push):
        entry = await _entry(hass, {})
        result = await _configure(hass, entry, {"overflowev_enabled": True})
        assert result["errors"] == {"base": "push_missing"}
        for error, reason in (
            (PushAuthError("x"), "push_invalid_auth"),
            (PushError("x"), "push_cannot_connect"),
        ):
            push.side_effect = error
            assert (await _configure(hass, entry, OPTIONS))["errors"] == {"base": reason}
        entry.runtime_data.last_update_success = False
        assert (await _configure(hass, entry, OPTIONS))["errors"] == {"base": "push_no_reading"}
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

        push.side_effect = PushError("HTTP 500")
        await poll()
        assert hass.states.get(STATUS).state == "error"
        assert hass.states.get(STATUS).attributes["last_error"] == "HTTP 500"
        push.side_effect = None
        await poll()
        assert push.await_count == 4 and hass.states.get(STATUS).state == "ok"

        push.side_effect = PushAuthError("rejected")  # then back off
        await poll()
        await poll()
        assert push.await_count == 5 and hass.states.get(STATUS).state == "error"
        push.side_effect = None
        coordinator.pushers[0]._retry_at = dt_util.utcnow()
        await poll()
        assert push.await_count == 6 and hass.states.get(STATUS).state == "ok"

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert push.await_count == 6


async def test_both_services_are_independent(hass: HomeAssistant) -> None:
    pushed: list[tuple[str, dict]] = []
    broken: set[str] = set()

    async def push(self: PushClient, payload: dict) -> None:
        pushed.append((self._service.id, payload))
        if self._service.id in broken:
            raise PushAuthError("rejected")

    with patch(READ_ALL, AsyncMock(return_value=DATA)), patch(PUSH, push):
        entry = await _entry(hass, OPTIONS)
        assert (await _configure(hass, entry, AMPEE_OPTIONS, "ampee"))["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options == {**OPTIONS, **AMPEE_OPTIONS}
        assert pushed[-2:] == [("overflowev", PAYLOAD), ("ampee", AMPEE_PAYLOAD)]
        ampee_status = "sensor.sungrow_sg8k_d_ampee_status"
        assert hass.states.get(STATUS).state == hass.states.get(ampee_status).state == "ok"

        broken.add("ampee")
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(STATUS).state == "ok" and hass.states.get(ampee_status).state == "error"
        pushed.clear()
        await entry.runtime_data.async_refresh()  # Ampee is backing off; OverflowEV carries on
        await hass.async_block_till_done(wait_background_tasks=True)
        assert [service for service, _ in pushed] == ["overflowev"]
        await hass.config_entries.async_unload(entry.entry_id)
