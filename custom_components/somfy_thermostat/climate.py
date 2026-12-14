"""Climate platform for Somfy Connected Thermostats."""

from __future__ import annotations

from typing import Any, ClassVar

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate.const import ATTR_TEMPERATURE
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import SomfyError, ThermostatState
from .const import (
    MAX_TEMP,
    MIN_TEMP,
    PRESET_MODES,
    TEMP_STEP,
)
from .coordinator import SomfyThermostatCoordinator
from .entity import build_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the climate entities."""
    coordinator: SomfyThermostatCoordinator = entry.runtime_data
    async_add_entities(
        SomfyThermostatClimate(coordinator, entry, thermostat_id)
        for thermostat_id in coordinator.data
    )


class SomfyThermostatClimate(
    CoordinatorEntity[SomfyThermostatCoordinator], ClimateEntity
):
    """Representation of a Somfy Connected Thermostat."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP
    _attr_target_temperature_step = TEMP_STEP
    _attr_hvac_modes: ClassVar[list[HVACMode]] = [HVACMode.HEAT, HVACMode.OFF]
    _attr_preset_modes: ClassVar[list[str]] = list(PRESET_MODES)
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE
    )

    def __init__(
        self,
        coordinator: SomfyThermostatCoordinator,
        entry: ConfigEntry,
        thermostat_id: str,
    ) -> None:
        """Initialise the climate entity."""
        super().__init__(coordinator)
        self._entry = entry
        self._thermostat_id = thermostat_id
        self._attr_unique_id = f"{entry.entry_id}_{thermostat_id}"

    @property
    def _state(self) -> ThermostatState | None:
        return self.coordinator.data.get(self._thermostat_id)

    @property
    def available(self) -> bool:
        """Return True when the last poll succeeded and the device is online."""
        state = self._state
        return (
            self.coordinator.last_update_success
            and state is not None
            and state.available
        )

    @property
    def device_info(self):
        """Return the device registry information."""
        state = self._state
        return build_device_info(self._entry, state) if state else None

    @property
    def native_current_temperature(self) -> float | None:
        """Return the measured temperature."""
        state = self._state
        return state.current_temperature if state else None

    @property
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        state = self._state
        return state.target_temperature if state else None

    @property
    def hvac_mode(self) -> HVACMode:
        """Return the current HVAC mode."""
        state = self._state
        if state is None or state.hvac_mode == "off":
            return HVACMode.OFF
        return HVACMode.HEAT

    @property
    def hvac_action(self) -> HVACAction | None:
        """Return the current heating action."""
        state = self._state
        if state is None or self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        current = state.current_temperature
        target = state.target_temperature
        if current is None or target is None:
            return None
        return HVACAction.HEATING if current < target else HVACAction.IDLE

    @property
    def preset_mode(self) -> str | None:
        """Return the current preset mode."""
        state = self._state
        if state is None or state.preset_mode not in PRESET_MODES:
            return None
        return state.preset_mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return integration-specific attributes."""
        state = self._state
        return dict(state.attributes) if state else {}

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set a new target temperature."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        try:
            await self.coordinator.api.async_set_temperature(  # type: ignore[attr-defined]
                self._thermostat_id, float(temperature)
            )
        except SomfyError as err:
            raise HomeAssistantError(f"Unable to set temperature: {err}") from err
        await self.coordinator.async_request_refresh()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Turn the thermostat on (heat) or off (frost protection)."""
        state = self._state
        target = state.target_temperature if state else None
        try:
            if hvac_mode == HVACMode.OFF:
                await self.coordinator.api.async_set_hvac_mode(  # type: ignore[attr-defined]
                    self._thermostat_id, "off"
                )
            else:
                if target is None or target <= MIN_TEMP:
                    target = 19.0
                await self.coordinator.api.async_set_hvac_mode(  # type: ignore[attr-defined]
                    self._thermostat_id, "heat", target
                )
        except SomfyError as err:
            raise HomeAssistantError(f"Unable to set HVAC mode: {err}") from err
        await self.coordinator.async_request_refresh()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Apply a preset mode."""
        if preset_mode not in PRESET_MODES:
            raise HomeAssistantError(f"Unsupported preset mode: {preset_mode}")
        state = self._state
        target = state.target_temperature if state else None
        try:
            await self.coordinator.api.async_set_preset_mode(  # type: ignore[attr-defined]
                self._thermostat_id, preset_mode, target
            )
        except SomfyError as err:
            raise HomeAssistantError(f"Unable to set preset: {err}") from err
        await self.coordinator.async_request_refresh()
