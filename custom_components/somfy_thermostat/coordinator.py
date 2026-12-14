"""Data update coordinator for Somfy Connected Thermostats."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import SomfyAuthError, SomfyError, ThermostatState
from .const import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class SomfyThermostatCoordinator(DataUpdateCoordinator[dict[str, ThermostatState]]):
    """Poll the thermostats and expose their normalised state."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: object,
    ) -> None:
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
        )
        self.api = api
        self.config_entry = entry

    async def _async_update_data(self) -> dict[str, ThermostatState]:
        try:
            return await self.api.async_update()  # type: ignore[attr-defined]
        except SomfyAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except SomfyError as err:
            raise UpdateFailed(str(err)) from err
