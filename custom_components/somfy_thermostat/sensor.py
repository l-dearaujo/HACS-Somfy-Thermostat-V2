"""Sensor platform for Somfy Connected Thermostats."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import ThermostatState
from .coordinator import SomfyThermostatCoordinator
from .entity import build_device_info


@dataclass(frozen=True, kw_only=True)
class SomfySensorDescription(SensorEntityDescription):
    """Describe a Somfy thermostat sensor."""

    value_fn: Callable[[ThermostatState], float | None]


SENSORS: tuple[SomfySensorDescription, ...] = (
    SomfySensorDescription(
        key="humidity",
        translation_key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.humidity,
    ),
    SomfySensorDescription(
        key="battery",
        translation_key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.battery,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensor entities."""
    coordinator: SomfyThermostatCoordinator = entry.runtime_data
    async_add_entities(
        SomfyThermostatSensor(coordinator, entry, thermostat_id, description)
        for thermostat_id in coordinator.data
        for description in SENSORS
    )


class SomfyThermostatSensor(
    CoordinatorEntity[SomfyThermostatCoordinator], SensorEntity
):
    """A sensor exposed by a Somfy thermostat."""

    _attr_has_entity_name = True
    entity_description: SomfySensorDescription

    def __init__(
        self,
        coordinator: SomfyThermostatCoordinator,
        entry: ConfigEntry,
        thermostat_id: str,
        description: SomfySensorDescription,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        self._entry = entry
        self._thermostat_id = thermostat_id
        self.entity_description = description
        self._attr_unique_id = (
            f"{entry.entry_id}_{thermostat_id}_{description.key}"
        )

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
    def native_value(self) -> float | None:
        """Return the sensor value."""
        state = self._state
        return self.entity_description.value_fn(state) if state else None
