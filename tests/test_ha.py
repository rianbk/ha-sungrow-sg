"""Home Assistant side: config flow, setup and sensors, with the inverter mocked."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from custom_components.sungrow_sg.const import DEFAULT_SCAN_INTERVAL, DOMAIN
from custom_components.sungrow_sg.sungrow import ConnectionFailed, ModbusError
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

SERIAL = "A0000000001"
USER_INPUT = {CONF_HOST: "192.0.2.10", CONF_PORT: 502}
FLOW_IDENTITY = "custom_components.sungrow_sg.config_flow.read_identity"
READ_ALL = "custom_components.sungrow_sg.coordinator.read_all"

DATA = {
    "serial_number": SERIAL,
    "device_type_code": 0x2403,
    "device_model": "SG8K-D",
    "nominal_power": 8000,
    "output_type": 0,
    "daily_yield": 45.6,
    "total_yield": 61971.0,
    "active_power": 553,
    "dc_power": 562,
    "load_power": 1767,
    "meter_power": 1214,
    "grid_import_power": 1214,
    "grid_export_power": 0,
    "daily_export": 25.0,
    "total_export": 37296.3,
    "daily_import": 6.3,
    "total_import": 26470.2,
    "daily_direct_consumption": 20.6,
    "total_direct_consumption": 24674.7,
    "internal_temperature": 54.1,
    "grid_voltage": 235.2,
    "grid_frequency": 50.13,
    "mppt1_voltage": 365.8,
    "mppt1_current": 0.5,
    "mppt2_voltage": 303.6,
    "mppt2_current": 1.1,
    "power_factor": 1.0,
    "work_state": "run",
}


async def test_flow_creates_entry(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    with (
        patch(FLOW_IDENTITY, AsyncMock(return_value=(SERIAL, "SG8K-D"))),
        patch(READ_ALL, AsyncMock(return_value=DATA)),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Sungrow SG8K-D"
    assert result["data"] == USER_INPUT
    assert result["result"].unique_id == SERIAL


@pytest.mark.parametrize(
    ("error", "reason"),
    [(ConnectionFailed("x"), "cannot_connect"), (ModbusError(4, 2), "not_supported"), (RuntimeError(), "unknown")],
)
async def test_flow_errors_then_recovers(hass: HomeAssistant, error: Exception, reason: str) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch(FLOW_IDENTITY, AsyncMock(side_effect=error)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}
    with (
        patch(FLOW_IDENTITY, AsyncMock(return_value=(SERIAL, "SG8K-D"))),
        patch(READ_ALL, AsyncMock(return_value=DATA)),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_flow_empty_serial_not_supported(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch(FLOW_IDENTITY, AsyncMock(return_value=("", "SG8K-D"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "not_supported"}


async def test_flow_already_configured_updates_host(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={CONF_HOST: "10.0.0.1", CONF_PORT: 502})
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch(FLOW_IDENTITY, AsyncMock(return_value=(SERIAL, "SG8K-D"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "192.0.2.10"


async def _setup(hass: HomeAssistant, read: AsyncMock) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, title="Sungrow SG8K-D", data=USER_INPUT)
    entry.add_to_hass(hass)
    with patch(READ_ALL, read):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_sensors(hass: HomeAssistant, entity_registry: er.EntityRegistry) -> None:
    entry = await _setup(hass, AsyncMock(return_value=DATA))
    assert entry.state is ConfigEntryState.LOADED
    power = hass.states.get("sensor.sungrow_sg8k_d_power")
    assert power.state == "553" and power.attributes["unit_of_measurement"] == "W"
    total = hass.states.get("sensor.sungrow_sg8k_d_total_energy")
    assert total.state == "61971.0" and total.attributes["state_class"] == "total_increasing"
    assert hass.states.get("sensor.sungrow_sg8k_d_total_grid_import").state == "26470.2"
    assert hass.states.get("sensor.sungrow_sg8k_d_state").state == "run"
    # disabled by default
    assert entity_registry.async_get("sensor.sungrow_sg8k_d_meter_power").disabled_by is not None
    assert hass.states.get("sensor.sungrow_sg8k_d_meter_power") is None
    assert entity_registry.async_get("sensor.sungrow_sg8k_d_power").unique_id == f"{SERIAL}_active_power"
    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_unknown_state_code(hass: HomeAssistant) -> None:
    await _setup(hass, AsyncMock(return_value={**DATA, "work_state": "unknown_0x1234"}))
    assert hass.states.get("sensor.sungrow_sg8k_d_state").state == "unknown"


async def test_setup_retries_when_unreachable(hass: HomeAssistant) -> None:
    entry = await _setup(hass, AsyncMock(side_effect=ConnectionFailed("down")))
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unavailable_then_recovers(hass: HomeAssistant) -> None:
    read = AsyncMock(return_value=DATA)
    with patch(READ_ALL, read):
        await _setup(hass, read)
        read.side_effect = TimeoutError
        async_fire_time_changed(hass, dt_util.utcnow() + DEFAULT_SCAN_INTERVAL)
        await hass.async_block_till_done()
        assert hass.states.get("sensor.sungrow_sg8k_d_power").state == STATE_UNAVAILABLE
        read.side_effect = None
        async_fire_time_changed(hass, dt_util.utcnow() + 2 * DEFAULT_SCAN_INTERVAL)
        await hass.async_block_till_done()
        assert hass.states.get("sensor.sungrow_sg8k_d_power").state == "553"


async def test_read_identity_decodes_and_closes() -> None:
    from custom_components.sungrow_sg.config_flow import read_identity

    serial_words = [int.from_bytes(b"A0000000001\x00"[i : i + 2].ljust(2, b"\x00"), "big") for i in range(0, 20, 2)]
    client = AsyncMock()
    client.read_input.side_effect = [serial_words, [0x2403]]
    with patch("custom_components.sungrow_sg.config_flow.SungrowClient", return_value=client):
        assert await read_identity("h", 502) == (SERIAL, "SG8K-D")
    client.close.assert_awaited_once()

    client = AsyncMock()
    client.read_input.side_effect = [serial_words, [0x9999]]
    with patch("custom_components.sungrow_sg.config_flow.SungrowClient", return_value=client):
        assert await read_identity("h", 502) == (SERIAL, "Unknown (0x9999)")

    client = AsyncMock()
    client.read_input.side_effect = ConnectionFailed("down")
    with (
        patch("custom_components.sungrow_sg.config_flow.SungrowClient", return_value=client),
        pytest.raises(ConnectionFailed),
    ):
        await read_identity("h", 502)
    client.close.assert_awaited_once()
