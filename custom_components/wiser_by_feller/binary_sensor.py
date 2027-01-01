"""Platform for binary sensor integration."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from aiowiserbyfeller import Device, Hail, Hvac, HvacGroup, Load, Rain, Window
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .climate import WiserHvacGroupDeviceEntity, resolve_room
from .const import BINARY_SENSOR_DOMAIN_BINARY, OPTIONS_BINARY_SENSOR_DOMAIN
from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import WiserEntity
from .sensor import (
    WiserHailSensorEntity,
    WiserRainSensorEntity,
    WiserWindowSensorEntity,
)

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class HvacFlagBinarySensorDescription(BinarySensorEntityDescription):
    """Description of an HVAC group diagnostic flag binary sensor."""

    flag_key: str


HVAC_FLAG_DESCRIPTIONS: tuple[HvacFlagBinarySensorDescription, ...] = (
    HvacFlagBinarySensorDescription(
        key="window_open",
        flag_key="window_open",
        translation_key="hvac_window_open",
        device_class=BinarySensorDeviceClass.WINDOW,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HvacFlagBinarySensorDescription(
        key="sensor_error",
        flag_key="sensor_error",
        translation_key="hvac_sensor_error",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HvacFlagBinarySensorDescription(
        key="valve_error",
        flag_key="valve_error",
        translation_key="hvac_valve_error",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    HvacFlagBinarySensorDescription(
        key="excluded",
        flag_key="excluded",
        translation_key="hvac_excluded",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser binary sensor entities."""
    coordinator: WiserCoordinator = entry.runtime_data

    entities: list[BinarySensorEntity] = []
    if coordinator.device_faults is not None:
        assert coordinator.loads is not None
        assert coordinator.devices is not None
        assert coordinator.rooms is not None

        for load in coordinator.loads.values():
            if isinstance(load, Hvac):
                # Hvac loads are only supported as part of an HVAC group.
                continue
            device = coordinator.devices.get(load.device)
            if device is None:
                _LOGGER.warning(
                    "Skipping fault sensor for load %s: missing device %s",
                    load.id,
                    load.device,
                )
                continue
            room = coordinator.rooms.get(load.room) if load.room is not None else None
            entities.append(WiserFaultEntity(coordinator, load, device, room))

    if coordinator.devices is not None and coordinator.hvac_groups is not None:
        for group in coordinator.hvac_groups.values():
            if group.thermostat_ref is None:
                continue
            thermostat = coordinator.devices.get(
                group.thermostat_ref.unprefixed_address
            )
            if thermostat is None:
                continue
            if coordinator.hvac_states is not None:
                raw_state = coordinator.hvac_states.get(group.id)
                if raw_state is not None:
                    group.raw_state = raw_state
            room = resolve_room(coordinator, group)
            entities.extend(
                WiserHvacFlagEntity(coordinator, group, thermostat, room, description)
                for description in HVAC_FLAG_DESCRIPTIONS
            )

    if (
        entry.options.get(OPTIONS_BINARY_SENSOR_DOMAIN, BINARY_SENSOR_DOMAIN_BINARY)
        == BINARY_SENSOR_DOMAIN_BINARY
        and coordinator.devices is not None
        and coordinator.rooms is not None
    ):
        for sensor in coordinator.sensors.values() if coordinator.sensors else []:
            if not isinstance(sensor, Rain | Hail | Window):
                continue
            sensor_device = (
                coordinator.devices.get(sensor.device)
                if sensor.device is not None
                else None
            )
            if sensor_device is None:
                continue
            if coordinator.sensor_states is not None and sensor.id is not None:
                state = coordinator.sensor_states.get(sensor.id)
                if state is not None:
                    sensor.raw_data = state
            sensor_room = sensor.room
            if isinstance(sensor_room, int):
                s_room = coordinator.rooms.get(sensor_room)
            elif isinstance(sensor_room, str):
                s_room = {"name": sensor_room}
            else:
                s_room = None
            if isinstance(sensor, Rain):
                entities.append(
                    WiserRainSensorEntity(coordinator, sensor_device, s_room, sensor)
                )
            elif isinstance(sensor, Hail):
                entities.append(
                    WiserHailSensorEntity(coordinator, sensor_device, s_room, sensor)
                )
            elif isinstance(sensor, Window):
                entities.append(
                    WiserWindowSensorEntity(coordinator, sensor_device, s_room, sensor)
                )

    if entities:
        async_add_entities(entities)


class WiserFaultEntity(WiserEntity, BinarySensorEntity):
    """Problem sensor for the fault memory of a load's device output.

    Devices report output errors such as over-current or a short circuit. The
    µGateway keeps them until the device reports the output without the error.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "fault"

    def __init__(
        self,
        coordinator: WiserCoordinator,
        load: Load,
        device: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up the entity."""
        super().__init__(coordinator, load, device, room)
        del self._attr_name  # Use the translated entity name.
        self._attr_unique_id = f"{self.raw_unique_id}_fault"

    @property
    def _faults(self) -> list[str]:
        assert self._load is not None
        return self.coordinator.output_faults(self._load.device, self._load.channel)

    @property
    def is_on(self) -> bool:
        """Return true if the output has pending faults."""
        return bool(self._faults)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the pending fault codes."""
        return {"faults": self._faults}


class WiserHvacFlagEntity(WiserHvacGroupDeviceEntity, WiserEntity, BinarySensorEntity):
    """Diagnostic binary sensor exposing an HVAC group state flag."""

    entity_description: HvacFlagBinarySensorDescription
    _hvac_group: HvacGroup
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: WiserCoordinator,
        hvac_group: HvacGroup,
        thermostat: Device,
        room: dict[str, Any] | None,
        description: HvacFlagBinarySensorDescription,
    ) -> None:
        """Set up the HVAC flag binary sensor entity."""
        super().__init__(coordinator, None, None, room)
        self.entity_description = description
        self._hvac_group = hvac_group
        self._attr_device_unique_id = f"{thermostat.id}_hvac_group"
        self._attr_unique_id = f"{thermostat.id}_hvac_group_{description.key}"

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated entity data from the coordinator."""
        if self.coordinator.hvac_states is not None:
            raw_state = self.coordinator.hvac_states.get(self._hvac_group.id)
            if raw_state is not None:
                self._hvac_group.raw_state = raw_state
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool | None:
        """Return the flag state."""
        flag = self._hvac_group.flag(self.entity_description.flag_key)
        if flag is not None:
            return flag
        if self.entity_description.flag_key == "excluded":
            ops = self.coordinator.hvac_group_operations
            if ops is None:
                return None
            return bool(ops.get(self._hvac_group.id))
        return None
