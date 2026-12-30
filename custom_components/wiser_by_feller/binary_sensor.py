"""Platform for binary sensor integration."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from aiowiserbyfeller import (
    Device,
    Hail,
    Hvac,
    HvacGroup,
    Load,
    Rain,
    SystemCondition,
    WestGroup,
    Window,
)
from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .climate import WiserHvacGroupDeviceEntity, resolve_room
from .const import BINARY_SENSOR_DOMAIN_BINARY, DOMAIN, OPTIONS_BINARY_SENSOR_DOMAIN
from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import WiserEntity
from .sensor import (
    WiserHailSensorEntity,
    WiserRainSensorEntity,
    WiserWindowSensorEntity,
)
from .util import gateway_identifier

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

    _register_optional_binary_sensor_sync(hass, entry, coordinator, async_add_entities)


def _register_optional_binary_sensor_sync(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    coordinator: WiserCoordinator,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Keep optional system condition and west group binary sensors in sync."""
    gateway = gateway_identifier(coordinator)
    known_condition_ids: set[int] = set()
    known_west_group_ids: set[int] = set()

    @callback
    def _sync_optional_binary_sensors() -> None:
        """Add/remove optional system condition and west group binary sensors."""
        new_entities: list[BinarySensorEntity] = []
        registry = er.async_get(hass)

        conditions = {
            c.id: c for c in coordinator.system_conditions if c.id is not None
        }
        for cond_id in sorted(set(conditions) - known_condition_ids):
            known_condition_ids.add(cond_id)
            new_entities.append(
                WiserSystemConditionEntity(coordinator, conditions[cond_id])
            )
        for cond_id in list(known_condition_ids - set(conditions)):
            known_condition_ids.discard(cond_id)
            entity_id = registry.async_get_entity_id(
                BINARY_SENSOR_DOMAIN, DOMAIN, f"{gateway}_condition_{cond_id}"
            )
            if entity_id is not None:
                registry.async_remove(entity_id)

        west_groups = {wg.id: wg for wg in coordinator.west_groups if wg.id is not None}
        for wg_id in sorted(set(west_groups) - known_west_group_ids):
            known_west_group_ids.add(wg_id)
            new_entities.append(WiserWestGroupEntity(coordinator, west_groups[wg_id]))
        for wg_id in list(known_west_group_ids - set(west_groups)):
            known_west_group_ids.discard(wg_id)
            entity_id = registry.async_get_entity_id(
                BINARY_SENSOR_DOMAIN, DOMAIN, f"{gateway}_westgroup_{wg_id}"
            )
            if entity_id is not None:
                registry.async_remove(entity_id)

        if new_entities:
            async_add_entities(new_entities)

    _sync_optional_binary_sensors()
    entry.async_on_unload(coordinator.async_add_listener(_sync_optional_binary_sensors))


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


class WiserSystemConditionEntity(
    CoordinatorEntity["WiserCoordinator"], BinarySensorEntity
):
    """Binary sensor representing a Wiser system condition."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: WiserCoordinator, condition: SystemCondition
    ) -> None:
        """Set up the system condition binary sensor."""
        super().__init__(coordinator)
        assert condition.id is not None
        self._condition_id: int = condition.id
        self._condition = condition
        gw_id = gateway_identifier(coordinator)
        self._attr_unique_id = f"{gw_id}_condition_{condition.id}"
        if condition.name:
            self._attr_name = condition.name
        else:
            self._attr_translation_key = "system_condition"
            self._attr_translation_placeholders = {"id": str(condition.id)}
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, gw_id)})

    @property
    def is_on(self) -> bool | None:
        """Return condition value."""
        cond = next(
            (
                c
                for c in self.coordinator.system_conditions
                if c.id == self._condition_id
            ),
            self._condition,
        )
        return cond.value


class WiserWestGroupEntity(CoordinatorEntity["WiserCoordinator"], BinarySensorEntity):
    """Binary sensor indicating whether a weather protection (west) group is active."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "west_group"

    def __init__(self, coordinator: WiserCoordinator, west_group: WestGroup) -> None:
        """Set up the west group binary sensor."""
        super().__init__(coordinator)
        assert west_group.id is not None
        self._wg_id: int = west_group.id
        gw_id = gateway_identifier(coordinator)
        self._attr_unique_id = f"{gw_id}_westgroup_{west_group.id}"
        self._attr_translation_placeholders = {"id": str(west_group.id)}
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, gw_id)})

    @property
    def is_on(self) -> bool | None:
        """Return True if active, False if inactive, or None before first WS state."""
        state = self.coordinator.west_group_states.get(self._wg_id)
        if state is None:
            return None
        if "active" in state:
            return bool(state["active"])
        raw_state = state.get("state")
        if isinstance(raw_state, dict):
            return any(bool(v) for v in raw_state.values())
        return None
