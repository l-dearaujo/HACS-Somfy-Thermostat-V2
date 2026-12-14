"""Diagnostics support for Somfy Connected Thermostats."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_TOKEN, CONF_VERIFY_SSL


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data

    data = dict(entry.data)
    if CONF_PASSWORD in data:
        data[CONF_PASSWORD] = "**REDACTED**"
    if CONF_TOKEN in data:
        data[CONF_TOKEN] = "**REDACTED**"
    if CONF_USERNAME in data:
        username = str(data[CONF_USERNAME])
        local, _, domain = username.partition("@")
        if domain:
            data[CONF_USERNAME] = f"{local[:2]}***@{domain}"

    states = {
        thermostat_id: asdict(state)
        for thermostat_id, state in (coordinator.data or {}).items()
    }

    return {
        "entry": {
            "title": entry.title,
            "data": data,
            "options": dict(entry.options),
            "verify_ssl": entry.data.get(CONF_VERIFY_SSL),
        },
        "thermostats": states,
        "last_update_success": coordinator.last_update_success,
    }
