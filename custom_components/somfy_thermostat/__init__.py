"""Somfy Connected Thermostat integration for Home Assistant."""

from __future__ import annotations

import hashlib
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)

from .api import SomfyCloudApi, SomfyLocalApi
from .const import (
    CONF_HOST,
    CONF_MODE,
    CONF_TOKEN,
    CONF_VENDOR_ID,
    CONF_VERIFY_SSL,
    DOMAIN,
    MODE_CLOUD,
)
from .coordinator import SomfyThermostatCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.CLIMATE, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a Somfy thermostat from a config entry."""
    if entry.data[CONF_MODE] == MODE_CLOUD:
        vendor_id = entry.data.get(CONF_VENDOR_ID)
        if not vendor_id:
            # Stable identifier for entries created before vendor ids were
            # stored in the config entry.
            vendor_id = hashlib.sha256(
                f"{entry.entry_id}:{entry.data.get(CONF_USERNAME, '')}".encode()
            ).hexdigest()[:16]
        api = SomfyCloudApi(
            async_get_clientsession(hass),
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            vendor_id,
        )
    else:
        # A dedicated session is needed so that the user can disable certificate
        # verification for gateways using the self-signed Overkiz certificate.
        session = async_create_clientsession(
            hass, verify_ssl=entry.data.get(CONF_VERIFY_SSL, True)
        )
        entry.async_on_unload(session.close)
        api = SomfyLocalApi(
            session,
            entry.data[CONF_HOST],
            entry.data[CONF_TOKEN],
        )

    coordinator = SomfyThermostatCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)


__all__ = ["DOMAIN", "async_setup_entry", "async_unload_entry"]
