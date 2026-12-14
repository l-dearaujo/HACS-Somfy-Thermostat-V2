"""Config flow for Somfy Connected Thermostats."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)

from .api import (
    SomfyAuthError,
    SomfyCloudApi,
    SomfyError,
    SomfyLocalApi,
    SomfyNoDevicesError,
    normalize_host,
)
from .const import (
    CONF_HOST,
    CONF_MODE,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_VENDOR_ID,
    CONF_VERIFY_SSL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    MODE_CLOUD,
    MODE_LOCAL,
)

_LOGGER = logging.getLogger(__name__)

CLOUD_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)

LOCAL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_TOKEN): str,
        vol.Optional(CONF_VERIFY_SSL, default=True): bool,
    }
)


class SomfyThermostatConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Somfy Connected Thermostats."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Let the user pick a connection mode."""
        return self.async_show_menu(
            step_id="user",
            menu_options=[MODE_CLOUD, MODE_LOCAL],
        )

    async def async_step_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Configure the cloud (mobile app) connection."""
        errors: dict[str, str] = {}
        vendor_id = getattr(self, "_cloud_vendor_id", None)
        if vendor_id is None:
            vendor_id = secrets.token_hex(8)
            self._cloud_vendor_id = vendor_id
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            api = SomfyCloudApi(
                async_get_clientsession(self.hass), username, password, vendor_id
            )
            try:
                await api.async_login()
                devices = await api.async_discover()
            except SomfyAuthError:
                errors["base"] = "invalid_auth"
            except SomfyNoDevicesError:
                errors["base"] = "no_devices"
            except SomfyError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error during cloud setup")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(f"{MODE_CLOUD}:{username.lower()}")
                self._abort_if_unique_id_configured()

                title = (
                    devices[0].name
                    if len(devices) == 1
                    else f"Somfy Thermostat ({len(devices)})"
                )
                return self.async_create_entry(
                    title=title,
                    data={
                        CONF_MODE: MODE_CLOUD,
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                        CONF_VENDOR_ID: vendor_id,
                    },
                )

        return self.async_show_form(
            step_id="cloud",
            data_schema=CLOUD_SCHEMA,
            errors=errors,
        )

    async def async_step_local(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Configure a local TaHoma / Overkiz gateway."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            token = user_input[CONF_TOKEN].strip()
            verify_ssl = user_input.get(CONF_VERIFY_SSL, True)
            session = async_create_clientsession(self.hass, verify_ssl=verify_ssl)
            try:
                normalized = normalize_host(host)
                api = SomfyLocalApi(session, normalized, token)
                devices = await api.async_discover()
            except SomfyAuthError:
                errors["base"] = "invalid_auth"
            except SomfyNoDevicesError:
                errors["base"] = "no_devices"
            except ValueError:
                errors["base"] = "invalid_host"
            except SomfyError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error during local setup")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(f"{MODE_LOCAL}:{normalized.lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=devices[0].name if len(devices) == 1 else "Somfy Thermostat",
                    data={
                        CONF_MODE: MODE_LOCAL,
                        CONF_HOST: normalized,
                        CONF_TOKEN: token,
                        CONF_VERIFY_SSL: verify_ssl,
                    },
                )
            finally:
                await session.close()

        return self.async_show_form(
            step_id="local",
            data_schema=LOCAL_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Handle a reauthentication request."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Validate new credentials or token."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is None:
            return self.async_abort(reason="unknown")

        errors: dict[str, str] = {}
        is_cloud = entry.data.get(CONF_MODE) == MODE_CLOUD
        mode = entry.data.get(CONF_MODE, MODE_CLOUD)

        if user_input is not None:
            try:
                if is_cloud:
                    username = user_input[CONF_USERNAME].strip()
                    password = user_input[CONF_PASSWORD]
                    vendor_id = (
                        entry.data.get(CONF_VENDOR_ID) or secrets.token_hex(8)
                    )
                    api = SomfyCloudApi(
                        async_get_clientsession(self.hass),
                        username,
                        password,
                        vendor_id,
                    )
                    await api.async_login()
                    await api.async_discover()
                    new_data = {
                        **entry.data,
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                        CONF_VENDOR_ID: vendor_id,
                    }
                else:
                    host = user_input.get(CONF_HOST, entry.data.get(CONF_HOST, ""))
                    token = user_input[CONF_TOKEN].strip()
                    verify_ssl = user_input.get(
                        CONF_VERIFY_SSL,
                        entry.data.get(CONF_VERIFY_SSL, True),
                    )
                    normalized = normalize_host(host)
                    session = async_create_clientsession(
                        self.hass, verify_ssl=verify_ssl
                    )
                    try:
                        api = SomfyLocalApi(session, normalized, token)
                        await api.async_discover()
                    finally:
                        await session.close()
                    new_data = {
                        **entry.data,
                        CONF_HOST: normalized,
                        CONF_TOKEN: token,
                        CONF_VERIFY_SSL: verify_ssl,
                    }
            except SomfyAuthError:
                errors["base"] = "invalid_auth"
            except SomfyNoDevicesError:
                errors["base"] = "no_devices"
            except ValueError:
                errors["base"] = "invalid_host"
            except SomfyError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error during reauthentication")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(entry, data=new_data)

        if is_cloud:
            schema = vol.Schema(
                {
                    vol.Required(
                        CONF_USERNAME,
                        default=entry.data.get(CONF_USERNAME, ""),
                    ): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            )
        else:
            schema = vol.Schema(
                {
                    vol.Required(
                        CONF_HOST, default=entry.data.get(CONF_HOST, "")
                    ): str,
                    vol.Required(CONF_TOKEN): str,
                    vol.Optional(
                        CONF_VERIFY_SSL,
                        default=entry.data.get(CONF_VERIFY_SSL, True),
                    ): bool,
                }
            )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={"mode": mode},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return SomfyThermostatOptionsFlow()


class SomfyThermostatOptionsFlow(OptionsFlow):
    """Options for Somfy Connected Thermostats."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Manage the polling interval."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        current = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL, default=current
                    ): vol.All(
                        vol.Coerce(int),
                        vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL),
                    )
                }
            ),
        )
