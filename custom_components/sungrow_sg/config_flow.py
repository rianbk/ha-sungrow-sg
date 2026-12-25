"""UI setup: ask for the inverter's address, read its identity, then create the entry."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT

from .const import DEFAULT_PORT, DOMAIN
from .sungrow import ConnectionFailed, FrameError, ModbusError, SungrowClient
from .sungrow.registers import DEVICE_TYPES

_LOGGER = logging.getLogger(__name__)

SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(int, vol.Range(min=1, max=65535)),
    }
)


async def read_identity(host: str, port: int) -> tuple[str, str]:
    """Return (serial number, model) or raise if the inverter cannot be read."""
    client = SungrowClient(host, port)
    try:
        serial_words = await client.read_input(4989, 10)
        (code,) = await client.read_input(4999, 1)
    finally:
        await client.close()
    serial = b"".join(w.to_bytes(2, "big") for w in serial_words).decode("ascii", "replace").strip("\x00 ")
    return serial, DEVICE_TYPES.get(code, f"Unknown ({code:#06x})")


class SungrowConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Sungrow SG."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                serial, model = await read_identity(user_input[CONF_HOST], user_input[CONF_PORT])
            except ConnectionFailed, OSError, TimeoutError:
                errors["base"] = "cannot_connect"
            except ModbusError, FrameError, ValueError:
                errors["base"] = "not_supported"
            except Exception:
                _LOGGER.exception("Unexpected error reading the inverter")
                errors["base"] = "unknown"
            else:
                if not serial:
                    errors["base"] = "not_supported"
                else:
                    await self.async_set_unique_id(serial)
                    self._abort_if_unique_id_configured(updates=user_input)
                    return self.async_create_entry(title=f"Sungrow {model}", data=user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(SCHEMA, user_input),
            errors=errors,
        )
