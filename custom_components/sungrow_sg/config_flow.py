"""UI setup: ask for the inverter's address, read its identity, then create the entry."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .ampee import AMPEE
from .const import (
    CONF_PVOUTPUT_API_KEY,
    CONF_PVOUTPUT_ENABLED,
    CONF_PVOUTPUT_SYSTEM_ID,
    DEFAULT_PORT,
    DOMAIN,
)
from .overflowev import OVERFLOWEV
from .push import PushAuthError, PushClient, PushError, PushService
from .pvoutput import PVOutputAuthError, PVOutputClient, PVOutputError
from .sungrow import ConnectionFailed, FrameError, ModbusError, SungrowClient
from .sungrow.registers import DEVICE_TYPES

_LOGGER = logging.getLogger(__name__)

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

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

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> SungrowOptionsFlow:
        return SungrowOptionsFlow()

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


class SungrowOptionsFlow(OptionsFlow):
    """Upload settings, one form per service. Keys are checked with the service before saving."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["pvoutput", "overflowev", "ampee"])

    async def async_step_pvoutput(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = dict(self.config_entry.options)
        if user_input is not None:
            if not user_input[CONF_PVOUTPUT_ENABLED]:
                return self.async_create_entry(data={**current, CONF_PVOUTPUT_ENABLED: False})
            api_key = user_input.get(CONF_PVOUTPUT_API_KEY) or current.get(CONF_PVOUTPUT_API_KEY)
            system_id = str(user_input.get(CONF_PVOUTPUT_SYSTEM_ID, "")).strip()
            if not api_key or not system_id.isdigit():
                errors["base"] = "pvoutput_missing"
            else:
                client = PVOutputClient(async_get_clientsession(self.hass), api_key, system_id)
                try:
                    await client.get_system_name()
                except PVOutputAuthError:
                    errors["base"] = "pvoutput_invalid_auth"
                except PVOutputError:
                    errors["base"] = "pvoutput_cannot_connect"
                else:
                    return self.async_create_entry(
                        data={
                            **current,
                            CONF_PVOUTPUT_ENABLED: True,
                            CONF_PVOUTPUT_API_KEY: api_key,
                            CONF_PVOUTPUT_SYSTEM_ID: system_id,
                        }
                    )
        schema = vol.Schema(
            {
                vol.Required(CONF_PVOUTPUT_ENABLED, default=current.get(CONF_PVOUTPUT_ENABLED, False)): bool,
                # Left blank to keep the saved key; never pre-filled, so it is not shown again.
                vol.Optional(CONF_PVOUTPUT_API_KEY): PASSWORD,
                vol.Optional(CONF_PVOUTPUT_SYSTEM_ID, default=current.get(CONF_PVOUTPUT_SYSTEM_ID, "")): str,
            }
        )
        return self.async_show_form(step_id="pvoutput", data_schema=schema, errors=errors)

    async def async_step_overflowev(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._async_step_push(OVERFLOWEV, user_input)

    async def async_step_ampee(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._async_step_push(AMPEE, user_input)

    async def _async_step_push(self, service: PushService, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        """The form for one live push service."""
        errors: dict[str, str] = {}
        current = dict(self.config_entry.options)
        if user_input is not None:
            if not user_input[service.conf_enabled]:
                return self.async_create_entry(data={**current, service.conf_enabled: False})
            key = (user_input.get(service.conf_key) or "").strip() or current.get(service.conf_key)
            if not key:
                errors["base"] = "push_missing"
            elif (payload := self._live_payload(service)) is None:
                errors["base"] = "push_no_reading"
            else:
                # There is no separate key check, so the test is a push of the current reading.
                try:
                    await PushClient(async_get_clientsession(self.hass), service, key).push(payload)
                except PushAuthError:
                    errors["base"] = "push_invalid_auth"
                except PushError as err:
                    _LOGGER.warning("%s test push failed: %s", service.name, err)
                    errors["base"] = "push_cannot_connect"
                else:
                    return self.async_create_entry(data={**current, service.conf_enabled: True, service.conf_key: key})
        schema = vol.Schema(
            {
                vol.Required(service.conf_enabled, default=current.get(service.conf_enabled, False)): bool,
                vol.Optional(service.conf_key): PASSWORD,  # never pre-filled, as above
            }
        )
        return self.async_show_form(step_id=service.id, data_schema=schema, errors=errors)

    def _live_payload(self, service: PushService) -> dict[str, Any] | None:
        """The current reading as a push body, or None without a good one."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return None
        coordinator = self.config_entry.runtime_data
        return service.build(coordinator.data) if coordinator.last_update_success else None
