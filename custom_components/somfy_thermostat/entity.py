"""Shared entity helpers."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from .api import ThermostatState
from .const import CLOUD_THERMOSTAT_MODEL, DOMAIN, MANUFACTURER


def build_device_info(entry: ConfigEntry, state: ThermostatState) -> DeviceInfo:
    """Return the device registry entry for a thermostat."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{state.thermostat_id}")},
        name=state.name,
        manufacturer=MANUFACTURER,
        model=state.model or CLOUD_THERMOSTAT_MODEL,
    )
