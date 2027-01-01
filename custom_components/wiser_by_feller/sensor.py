"""Platform for sensor integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

from aiowiserbyfeller import (
    Brightness,
    Co2,
    Device,
    Hail,
    Humidity,
    HvacGroup,
    Rain,
    Sensor,
    Temperature,
    Wind,
    Window,
)
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    LIGHT_LUX,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    STATE_UNAVAILABLE,
    EntityCategory,
    UnitOfInformation,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util
from slugify import slugify

from .climate import WiserHvacGroupDeviceEntity, resolve_room
from .const import (
    BINARY_SENSOR_DOMAIN_BINARY,
    BINARY_SENSOR_DOMAIN_SENSOR,
    DOMAIN,
    OPTIONS_BINARY_SENSOR_DOMAIN,
    UNIT_PARTS_PER_MILLION,
)
from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import WiserEntity, device_identifier
from .firmware import WiserFirmwareDeploymentCoordinator
from .util import gateway_identifier

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)
RESTART_DELTA_THRESHOLD = 120


@dataclass(frozen=True, kw_only=True)
class GatewaySensorEntityDescription(SensorEntityDescription):
    """Describes a Wiser µGateway system health sensor entity."""

    value_fn: Callable[[dict[str, Any]], datetime | StateType]
    min_api_version: int = 0


GW_SENSORS: tuple[GatewaySensorEntityDescription, ...] = (
    GatewaySensorEntityDescription(
        key="flash_free",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.KIBIBYTES,
        suggested_display_precision=0,
        value_fn=lambda data: data.get("flash_free"),
    ),
    GatewaySensorEntityDescription(
        key="flash_size",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.KIBIBYTES,
        suggested_display_precision=0,
        value_fn=lambda data: data.get("flash_size"),
    ),
    GatewaySensorEntityDescription(
        key="mem_size",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.KIBIBYTES,
        suggested_display_precision=0,
        value_fn=lambda data: data.get("mem_size"),
    ),
    GatewaySensorEntityDescription(
        key="mem_free",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.KIBIBYTES,
        suggested_display_precision=0,
        value_fn=lambda data: data.get("mem_free"),
    ),
    GatewaySensorEntityDescription(
        key="core_temp",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=lambda data: data.get("core_temp"),
        min_api_version=6,
    ),
    GatewaySensorEntityDescription(
        key="wlan_resets",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda data: data.get("wlan_resets"),
    ),
    GatewaySensorEntityDescription(
        key="max_tasks",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda data: data.get("max_tasks"),
    ),
    GatewaySensorEntityDescription(
        key="wlan_rssi",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        value_fn=lambda data: data.get("wlan_rssi"),
    ),
    GatewaySensorEntityDescription(
        key="reboot_cause",
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.get("reboot_cause"),
    ),
    GatewaySensorEntityDescription(
        key="sockets",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda data: data.get("sockets"),
    ),
)


GW_DEVICE_INFO_SENSORS: tuple[GatewaySensorEntityDescription, ...] = (
    GatewaySensorEntityDescription(
        key="devices_count",
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get("count"),
    ),
    GatewaySensorEntityDescription(
        key="devices_synced",
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.get("synced"),
    ),
    GatewaySensorEntityDescription(
        key="devices_max_last_seen",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        value_fn=lambda data: data.get("max_last_seen"),
    ),
)


def get_sensor_unique_id_suffix(sensor: Sensor) -> str | None:
    """Return the unique ID suffix for a supported sensor."""
    if isinstance(sensor, Temperature):
        prefix = "ntc_" if sensor.sub_type == "ntc" else ""
        return f"{prefix}temperature"
    if isinstance(sensor, Brightness):
        return "illuminance"
    if isinstance(sensor, Humidity):
        return "humidity"
    if isinstance(sensor, Co2):
        return "co2"
    if isinstance(sensor, Wind):
        return "wind_speed"
    if isinstance(sensor, Rain):
        return "rain"
    if isinstance(sensor, Hail):
        return "hail"
    if isinstance(sensor, Window):
        return "window"
    return None


def get_sensor_unique_id(sensor: Sensor) -> str | None:
    """Return the channel-aware unique ID for a supported sensor."""
    suffix = get_sensor_unique_id_suffix(sensor)
    if suffix is None:
        return None
    return f"{sensor.device}_{sensor.channel}_{suffix}"


async def _async_migrate_sensor_unique_ids(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    coordinator: WiserCoordinator,
) -> None:
    """Migrate sensor unique IDs from the legacy format without channel.

    Older versions used ``<device>_<suffix>`` (e.g. ``0003a091_temperature``),
    which collides when a device has multiple sensors of the same type. The new
    format includes the channel (e.g. ``0003a091_0_temperature``) and an
    ``ntc_`` prefix for NTC thermostat inputs. Each legacy ID is mapped to the
    first matching sensor in API order, which is the sensor that won the entity
    registration under the colliding ID.
    """
    migration_map: dict[str, str] = {}
    for sensor in coordinator.sensors.values() if coordinator.sensors else []:
        new_unique_id = get_sensor_unique_id(sensor)
        if new_unique_id is None:
            continue
        # NTC temperature sensors used the plain temperature suffix.
        legacy_suffix = (
            "temperature"
            if isinstance(sensor, Temperature)
            else get_sensor_unique_id_suffix(sensor)
        )
        migration_map.setdefault(f"{sensor.device}_{legacy_suffix}", new_unique_id)

    if not migration_map:
        return

    ent_reg = er.async_get(hass)

    @callback
    def _migrate(entity_entry: er.RegistryEntry) -> dict[str, str] | None:
        new_unique_id = migration_map.get(entity_entry.unique_id)
        if new_unique_id is None or ent_reg.async_get_entity_id(
            entity_entry.domain, DOMAIN, new_unique_id
        ):
            return None
        _LOGGER.debug(
            "Migrating unique ID of %s from %s to %s",
            entity_entry.entity_id,
            entity_entry.unique_id,
            new_unique_id,
        )
        return {"new_unique_id": new_unique_id}

    await er.async_migrate_entries(hass, entry.entry_id, _migrate)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser sensor entities."""

    coordinator: WiserCoordinator = entry.runtime_data

    await _async_migrate_sensor_unique_ids(hass, entry, coordinator)

    assert coordinator.devices is not None
    assert coordinator.sensor_states is not None
    assert coordinator.rooms is not None

    if coordinator.gateway is None:
        _LOGGER.warning(
            "The gateway device is not recognized in the coordinator. This can happen if the "
            '"Allow missing µGateway data" option is set and leads to non-unique gateway '
            "sensor identifiers. Please fix the root cause and disable the option."
        )

    entities: list[SensorEntity | BinarySensorEntity] = [
        WiserSystemHealthEntity(coordinator, description)
        for description in GW_SENSORS
        if (coordinator.gateway_api_major_version or 0) >= description.min_api_version
    ]

    entities.append(WiserLastRebootEntity(coordinator))

    if coordinator.devices_info is not None:
        entities.extend(
            WiserDevicesInfoEntity(coordinator, description)
            for description in GW_DEVICE_INFO_SENSORS
        )

    if coordinator.clock_drift_seconds is not None:
        entities.append(WiserClockDriftEntity(coordinator))

    if coordinator.ntp_config is not None:
        entities.append(WiserNtpSyncedEntity(coordinator))

    if coordinator.gps_config is not None:
        entities.append(WiserGpsTimeStatusEntity(coordinator))

    entities.extend(
        WiserDeviceLastSeenEntity(coordinator, device)
        for device in coordinator.devices.values()
        if device.id is not None and device.last_seen is not None
    )

    if coordinator.firmware_deployment is not None:
        entities.append(
            WiserFirmwareDeploymentEntity(coordinator, coordinator.firmware_deployment)
        )

    use_sensor_domain = (
        entry.options.get(OPTIONS_BINARY_SENSOR_DOMAIN, BINARY_SENSOR_DOMAIN_BINARY)
        == BINARY_SENSOR_DOMAIN_SENSOR
    )
    for sensor in coordinator.sensors.values() if coordinator.sensors else []:
        device = (
            coordinator.devices.get(sensor.device)
            if sensor.device is not None
            else None
        )
        if device is None:
            _LOGGER.warning(
                "Sensor %s references unknown device %s, skipping",
                sensor.id,
                sensor.device,
            )
            continue
        state = (
            coordinator.sensor_states.get(sensor.id) if sensor.id is not None else None
        )
        if state is not None:
            sensor.raw_data = state

        # Use sensor.room directly when present; tolerate missing room ids cleanly.
        sensor_room = sensor.room
        if isinstance(sensor_room, int):
            room = coordinator.rooms.get(sensor_room)
        elif isinstance(sensor_room, str):
            room = {"name": sensor_room}
        else:
            room = None

        if isinstance(sensor, Temperature):
            if (
                sensor.device in coordinator.assigned_thermostats
                and sensor.sub_type != "ntc"
            ):
                # The room temperature of a thermostat assigned to an HVAC group
                # is already exposed via the climate entity. See climate.py.
                # NTC probes measure a separate temperature (e.g. floor) and are
                # always exposed as standalone sensors.
                continue
            entities.append(
                WiserTemperatureSensorEntity(coordinator, device, room, sensor)
            )
        elif isinstance(sensor, Brightness):
            entities.append(
                WiserIlluminanceSensorEntity(coordinator, device, room, sensor)
            )
        elif isinstance(sensor, Humidity):
            entities.append(
                WiserHumiditySensorEntity(coordinator, device, room, sensor)
            )
        elif isinstance(sensor, Co2):
            entities.append(WiserCo2SensorEntity(coordinator, device, room, sensor))
        elif isinstance(sensor, Wind):
            entities.append(
                WiserWindSpeedSensorEntity(coordinator, device, room, sensor)
            )
        elif use_sensor_domain and isinstance(sensor, Rain):
            entities.append(WiserRainSensorEntity(coordinator, device, room, sensor))
        elif use_sensor_domain and isinstance(sensor, Hail):
            entities.append(WiserHailSensorEntity(coordinator, device, room, sensor))
        elif use_sensor_domain and isinstance(sensor, Window):
            entities.append(WiserWindowSensorEntity(coordinator, device, room, sensor))

    entities.extend(_build_hvac_valve_entities(coordinator))

    if entities:
        async_add_entities(entities)

    _register_gps_time_sensor_sync(entry, coordinator, async_add_entities)


def _register_gps_time_sensor_sync(
    entry: WiserConfigEntry,
    coordinator: WiserCoordinator,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Register WiserGpsTimeStatusEntity dynamically once gps_config arrives."""
    gps_added = False

    @callback
    def _sync_gps_time_sensor() -> None:
        nonlocal gps_added
        if not gps_added and coordinator.gps_config is not None:
            gps_added = True
            async_add_entities([WiserGpsTimeStatusEntity(coordinator)])

    _sync_gps_time_sensor()
    entry.async_on_unload(coordinator.async_add_listener(_sync_gps_time_sensor))


def _build_hvac_valve_entities(
    coordinator: WiserCoordinator,
) -> list[WiserHvacValveLevelEntity]:
    """Build HVAC valve opening sensors for groups with a known thermostat."""
    assert coordinator.devices is not None
    result: list[WiserHvacValveLevelEntity] = []
    for group in (
        coordinator.hvac_groups.values() if coordinator.hvac_groups is not None else []
    ):
        if group.thermostat_ref is None:
            continue
        thermostat = coordinator.devices.get(group.thermostat_ref.unprefixed_address)
        if thermostat is None:
            continue
        if coordinator.hvac_states is not None:
            raw_state = coordinator.hvac_states.get(group.id)
            if raw_state is not None:
                group.raw_state = raw_state
        room = resolve_room(coordinator, group)
        result.append(WiserHvacValveLevelEntity(coordinator, group, thermostat, room))
    return result


# TODO: Is this compatible with iot_class local_push?
class WiserSystemHealthEntity(CoordinatorEntity["WiserCoordinator"], SensorEntity):
    """A Wiser µGateway system health sensor entity."""

    entity_description: GatewaySensorEntityDescription
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: WiserCoordinator,
        entity_description: GatewaySensorEntityDescription,
    ) -> None:
        """Set up the entity."""
        super().__init__(coordinator, entity_description)
        self.gateway = gateway_identifier(coordinator)
        slugify_gateway = slugify(f"{self.gateway}", separator="_")
        self.entity_description = entity_description
        self._attr_translation_key = entity_description.key
        self._attr_unique_id = f"{slugify_gateway}_{entity_description.key}"

        self.coordinator_context = f"{slugify_gateway}_{entity_description.key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, self.gateway)})
        self._attr_native_value = self.entity_description.value_fn(
            self.coordinator.system_health or {}
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        super()._handle_coordinator_update()
        self._attr_native_value = self.entity_description.value_fn(
            self.coordinator.system_health or {}
        )


class WiserDevicesInfoEntity(CoordinatorEntity["WiserCoordinator"], SensorEntity):
    """A Wiser µGateway /api/devices/info diagnostic sensor entity."""

    entity_description: GatewaySensorEntityDescription
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: WiserCoordinator,
        entity_description: GatewaySensorEntityDescription,
    ) -> None:
        """Set up the entity."""
        super().__init__(coordinator, entity_description)
        serial = gateway_identifier(coordinator)
        slugify_gateway = slugify(serial, separator="_")
        self.entity_description = entity_description
        self._attr_translation_key = entity_description.key
        self._attr_unique_id = f"{slugify_gateway}_{entity_description.key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})
        self._attr_native_value = entity_description.value_fn(
            coordinator.devices_info or {}
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        super()._handle_coordinator_update()
        self._attr_native_value = self.entity_description.value_fn(
            self.coordinator.devices_info or {}
        )


class WiserDeviceLastSeenEntity(CoordinatorEntity["WiserCoordinator"], SensorEntity):
    """Diagnostic sensor exposing seconds since a device was last seen."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_entity_registry_enabled_default = False
    _attr_has_entity_name = True
    _attr_translation_key = "last_seen"

    def __init__(self, coordinator: WiserCoordinator, device: Device) -> None:
        """Set up the per-device last_seen sensor."""
        super().__init__(coordinator)
        assert device.id is not None
        self._device_id: str = device.id
        self._device = device
        self._attr_unique_id = f"{device.id}_last_seen"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_identifier(coordinator, device))}
        )

    @property
    def native_value(self) -> int | None:
        """Return seconds since the device was last seen."""
        device = (self.coordinator.devices or {}).get(self._device_id, self._device)
        val = device.last_seen
        return int(val) if val is not None else None


class WiserClockDriftEntity(CoordinatorEntity["WiserCoordinator"], SensorEntity):
    """Diagnostic sensor reporting gateway vs Home Assistant clock drift in seconds."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_entity_registry_enabled_default = False
    _attr_has_entity_name = True
    _attr_translation_key = "clock_drift"

    def __init__(self, coordinator: WiserCoordinator) -> None:
        """Set up the clock drift sensor."""
        super().__init__(coordinator)
        serial = gateway_identifier(coordinator)
        self._attr_unique_id = f"{slugify(serial, separator='_')}_clock_drift"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    def native_value(self) -> float | None:
        """Return clock drift in seconds."""
        return self.coordinator.clock_drift_seconds


class WiserNtpSyncedEntity(CoordinatorEntity["WiserCoordinator"], SensorEntity):
    """Diagnostic sensor reporting whether NTP has synced the gateway clock."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["synced", "unsynced"]
    _attr_entity_registry_enabled_default = False
    _attr_has_entity_name = True
    _attr_translation_key = "ntp_synced"

    def __init__(self, coordinator: WiserCoordinator) -> None:
        """Set up the NTP synced sensor."""
        super().__init__(coordinator)
        serial = gateway_identifier(coordinator)
        self._attr_unique_id = f"{slugify(serial, separator='_')}_ntp_synced"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    def native_value(self) -> str | None:
        """Return 'synced', 'unsynced', or None if unknown."""
        ntp = self.coordinator.ntp_config
        if ntp is None or ntp.get("synced") is None:
            return None
        return "synced" if ntp["synced"] else "unsynced"


class WiserGpsTimeStatusEntity(CoordinatorEntity["WiserCoordinator"], SensorEntity):
    """Diagnostic sensor reporting GPS time synchronization config status."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["enabled", "disabled"]
    _attr_entity_registry_enabled_default = False
    _attr_has_entity_name = True
    _attr_translation_key = "gps_time_status"

    def __init__(self, coordinator: WiserCoordinator) -> None:
        """Set up the GPS time status sensor."""
        super().__init__(coordinator)
        serial = gateway_identifier(coordinator)
        self._attr_unique_id = f"{slugify(serial, separator='_')}_gps_time_status"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    def native_value(self) -> str | None:
        """Return 'enabled', 'disabled', or None if unknown."""
        gps = self.coordinator.gps_config
        if gps is None or gps.get("enabled") is None:
            return None
        return "enabled" if gps["enabled"] else "disabled"


class WiserLastRebootEntity(CoordinatorEntity["WiserCoordinator"], SensorEntity):
    """A Wiser µGateway system health sensor entity to return the last reboot."""

    def __init__(self, coordinator: WiserCoordinator) -> None:
        """Set up the entity."""
        super().__init__(coordinator)
        self.gateway = gateway_identifier(coordinator)
        slugify_gateway = slugify(f"{self.gateway}", separator="_")
        self._attr_translation_key = "last_reboot"
        self._attr_unique_id = self.coordinator_context = (
            f"{slugify_gateway}_last_reboot"
        )
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, self.gateway)})
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_device_class = SensorDeviceClass.TIMESTAMP
        self._attr_has_entity_name = True

    @property
    def native_value(self) -> datetime | None:
        """Return the value reported by the sensor.

        The API returns seconds since reboot. If we ingest that in HA, we have a state change each second,
        which is not ideal. Therefore, we calculate the timestamp of the last reboot. We return the new value only,
        if it differs more than the configured threshold.
        """
        if self.coordinator.system_health is None:
            return None
        uptime = self.coordinator.system_health.get("uptime")
        if uptime is None:
            return None
        new_value = dt_util.utcnow() - timedelta(seconds=uptime)

        if self.hass:
            current = self.hass.states.get(self.entity_id)
            if current and current.state not in (None, STATE_UNAVAILABLE):
                try:
                    current_value = datetime.fromisoformat(current.state)
                    if (
                        abs((current_value - new_value).total_seconds())
                        < RESTART_DELTA_THRESHOLD
                    ):
                        return current_value
                except (ValueError, TypeError):
                    pass

        return new_value

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        super()._handle_coordinator_update()


class WiserFirmwareDeploymentEntity(
    CoordinatorEntity["WiserFirmwareDeploymentCoordinator"], SensorEntity
):
    """Whether the µGateway is deploying new firmware, and until when."""

    _attr_has_entity_name = True
    _attr_translation_key = "firmware_deployment"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["idle", "deploying"]

    def __init__(
        self,
        coordinator: WiserCoordinator,
        deployment: WiserFirmwareDeploymentCoordinator,
    ) -> None:
        """Set up the entity."""
        super().__init__(deployment)
        serial = gateway_identifier(coordinator)
        self._attr_unique_id = f"{slugify(serial, separator='_')}_firmware_deployment"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    def native_value(self) -> str:
        """Return whether firmware is being deployed."""
        return "idle" if self.coordinator.data is None else "deploying"

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the start, the estimated end and the deployed firmware."""
        deployment = self.coordinator.data
        if deployment is None:
            return None
        return {
            "started": deployment.started,
            "estimated_end": deployment.estimated_end,
            "estimated_duration_minutes": deployment.estimated_minutes,
            "firmware": deployment.firmware,
        }


class WiserSensorEntity(WiserEntity):
    """A Wiser sensor entity."""

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        room: dict[str, Any] | None,
        sensor: Sensor,
    ) -> None:
        """Set up the sensor entity."""
        super().__init__(coordinator, None, device, room)
        del self._attr_name
        self._sensor = sensor
        self._attr_unique_id = get_sensor_unique_id(sensor)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose optional sensor metadata from aiowiserbyfeller."""
        attrs: dict[str, Any] = {}
        for attr in ("cardinal_direction", "displayed_name", "weather_station_sensor"):
            val = getattr(self._sensor, attr, None)
            if val is not None:
                attrs[attr] = val
        return attrs

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if self.coordinator.sensor_states is not None and self._sensor.id is not None:
            state = self.coordinator.sensor_states.get(self._sensor.id)
            if state is not None:
                self._sensor.raw_data = state
        self.async_write_ha_state()


class WiserTemperatureSensorEntity(WiserSensorEntity, SensorEntity):
    """A Wiser room temperature sensor entity."""

    _sensor: Temperature

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        room: dict[str, Any] | None,
        sensor: Temperature,
    ) -> None:
        """Set up the temperature sensor entity."""
        super().__init__(coordinator, device, room, sensor)
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        if sensor.sub_type == "ntc":
            self._attr_translation_key = "ntc_temperature"

    @property
    def native_value(self) -> float | None:
        """Return the current temperature."""
        val = self._sensor.value_temperature
        return float(val) if val is not None else None

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of temperature."""
        return UnitOfTemperature.CELSIUS


class WiserIlluminanceSensorEntity(WiserSensorEntity, SensorEntity):
    """A Wiser illuminance sensor entity."""

    _sensor: Brightness

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        room: dict[str, Any] | None,
        sensor: Brightness,
    ) -> None:
        """Set up the illuminance sensor entity."""
        super().__init__(coordinator, device, room, sensor)
        self._attr_device_class = SensorDeviceClass.ILLUMINANCE
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 0

    @property
    def native_value(self) -> float | None:
        """Return the current illuminance."""
        val = self._sensor.value_brightness
        return float(val) if val is not None else None

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of illuminance."""
        return LIGHT_LUX


class WiserHumiditySensorEntity(WiserSensorEntity, SensorEntity):
    """A Wiser humidity sensor entity."""

    _sensor: Humidity

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        room: dict[str, Any] | None,
        sensor: Humidity,
    ) -> None:
        """Set up the humidity sensor entity."""
        super().__init__(coordinator, device, room, sensor)
        self._attr_device_class = SensorDeviceClass.HUMIDITY
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 0

    @property
    def native_value(self) -> float | None:
        """Return the current relative humidity."""
        val = self._sensor.value_humidity
        return float(val) if val is not None else None

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of relative humidity."""
        return PERCENTAGE


class WiserCo2SensorEntity(WiserSensorEntity, SensorEntity):
    """A Wiser CO2 sensor entity."""

    _sensor: Co2

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        room: dict[str, Any] | None,
        sensor: Co2,
    ) -> None:
        """Set up the CO2 sensor entity."""
        super().__init__(coordinator, device, room, sensor)
        self._attr_device_class = SensorDeviceClass.CO2
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 0

    @property
    def native_value(self) -> float | None:
        """Return the current CO2 concentration."""
        val = self._sensor.value_co2
        return float(val) if val is not None else None

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of CO2 concentration."""
        return UNIT_PARTS_PER_MILLION


class WiserWindSpeedSensorEntity(WiserSensorEntity, SensorEntity):
    """A Wiser wind speed sensor entity."""

    _sensor: Wind

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        room: dict[str, Any] | None,
        sensor: Wind,
    ) -> None:
        """Set up the wind speed sensor entity."""
        super().__init__(coordinator, device, room, sensor)
        self._attr_device_class = SensorDeviceClass.WIND_SPEED
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1

    @property
    def native_value(self) -> float | None:
        """Return the current wind speed."""
        val = self._sensor.value_wind_speed
        return float(val) if val is not None else None

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of wind speed."""
        return UnitOfSpeed.METERS_PER_SECOND


class WiserRainSensorEntity(WiserSensorEntity, BinarySensorEntity):
    """A Wiser rain sensor entity."""

    _sensor: Rain

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        room: dict[str, Any] | None,
        sensor: Rain,
    ) -> None:
        """Set up the rain sensor entity."""
        super().__init__(coordinator, device, room, sensor)
        self._attr_translation_key = "rain"

    @property
    def is_on(self) -> bool | None:
        """Return the current rain state."""
        val = self._sensor.value_rain
        return bool(val) if val is not None else None


class WiserHailSensorEntity(WiserSensorEntity, BinarySensorEntity):
    """A Wiser hail sensor entity."""

    _sensor: Hail

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        room: dict[str, Any] | None,
        sensor: Hail,
    ) -> None:
        """Set up the hail sensor entity."""
        super().__init__(coordinator, device, room, sensor)
        self._attr_translation_key = "hail"

    @property
    def is_on(self) -> bool | None:
        """Return the current hail state."""
        val = self._sensor.value_hail
        return bool(val) if val is not None else None


class WiserWindowSensorEntity(WiserSensorEntity, BinarySensorEntity):
    """A Wiser window sensor entity."""

    _sensor: Window

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        room: dict[str, Any] | None,
        sensor: Window,
    ) -> None:
        """Set up the window sensor entity."""
        super().__init__(coordinator, device, room, sensor)
        self._attr_device_class = BinarySensorDeviceClass.WINDOW

    @property
    def is_on(self) -> bool | None:
        """Return True if the window is open."""
        val = self._sensor.value_window
        return bool(val) if val is not None else None


class WiserHvacValveLevelEntity(WiserHvacGroupDeviceEntity, WiserEntity, SensorEntity):
    """Diagnostic sensor reporting the valve opening percentage of an HVAC group."""

    _hvac_group: HvacGroup
    _attr_has_entity_name = True
    _attr_translation_key = "valve_opening"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_suggested_display_precision = 1

    def __init__(
        self,
        coordinator: WiserCoordinator,
        hvac_group: HvacGroup,
        thermostat: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up the HVAC valve opening sensor entity."""
        super().__init__(coordinator, None, None, room)
        self._hvac_group = hvac_group
        self._attr_device_unique_id = f"{thermostat.id}_hvac_group"
        self._attr_unique_id = f"{thermostat.id}_hvac_group_valve_opening"

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated entity data from the coordinator."""
        if self.coordinator.hvac_states is not None:
            raw_state = self.coordinator.hvac_states.get(self._hvac_group.id)
            if raw_state is not None:
                self._hvac_group.raw_state = raw_state
        self.async_write_ha_state()

    @property
    def native_value(self) -> float | None:
        """Return valve opening percentage (0..100) from Wiser level (0..10000)."""
        level = self._hvac_group.heating_cooling_level
        if level is None:
            return None
        return round(level / 100, 1)
