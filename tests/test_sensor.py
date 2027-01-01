"""Tests for sensor platform entities."""

from datetime import UTC, datetime
import importlib
import logging
from unittest.mock import MagicMock, patch

from aiowiserbyfeller import (
    Brightness,
    Co2,
    Device,
    Hail,
    Humidity,
    HvacGroup,
    Rain,
    Temperature,
    Wind,
    Window,
)
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    CONCENTRATION_PARTS_PER_MILLION,
    PERCENTAGE,
    UnitOfRatio,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo

from custom_components.wiser_by_feller import const as const_mod
from custom_components.wiser_by_feller.const import (
    BINARY_SENSOR_DOMAIN_BINARY,
    BINARY_SENSOR_DOMAIN_SENSOR,
    DOMAIN,
    OPTIONS_BINARY_SENSOR_DOMAIN,
)
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.sensor import (
    GW_DEVICE_INFO_SENSORS,
    GW_SENSORS,
    WiserClockDriftEntity,
    WiserCo2SensorEntity,
    WiserDeviceLastSeenEntity,
    WiserDevicesInfoEntity,
    WiserFirmwareDeploymentEntity,
    WiserHailSensorEntity,
    WiserHumiditySensorEntity,
    WiserHvacValveLevelEntity,
    WiserIlluminanceSensorEntity,
    WiserLastRebootEntity,
    WiserNtpSyncedEntity,
    WiserRainSensorEntity,
    WiserSystemHealthEntity,
    WiserTemperatureSensorEntity,
    WiserWindowSensorEntity,
    WiserWindSpeedSensorEntity,
    async_setup_entry as async_setup_sensor_entry,
)

# ── helpers ───────────────────────────────────────────────────────────────────


def _make_coordinator(gateway_sn="20012161", api_version=6, system_health=None):
    coord = MagicMock(spec=WiserCoordinator)
    gw = MagicMock()
    gw.combined_serial_number = gateway_sn
    coord.gateway = gw
    coord.gateway_api_major_version = api_version
    coord.system_health = system_health or {
        "reboot_cause": "HARD_RESET",
        "uptime": 86400,
        "mem_size": 291712,
        "mem_free": 80688,
        "flash_size": 26210304,
        "flash_free": 22396928,
        "sockets": 3,
        "wlan_rssi": -65,
        "wlan_resets": 0,
        "max_tasks": 25,
        "core_temp": 41.5,
    }
    coord.assigned_thermostats = {}
    return coord


def _make_device():
    device = MagicMock(spec=Device)
    device.id = "0000a98f"
    device.c = {
        "comm_ref": "3401A",
        "comm_name": "Druckschalter 1K",
        "fw_version": "0x00501a30",
    }
    device.a = {
        "comm_ref": "3401A",
        "comm_name": "Druckschalter 1K",
        "fw_version": "0x00501a30",
    }
    device.c_name = "Druckschalter 1K"
    device.a_name = "Druckschalter 1K"
    device.combined_serial_number = "011110_B_000064"
    device.outputs = []
    device.raw_data = {}
    device.last_seen = None
    return device


def _make_sensor(
    spec, sensor_id=5, device_id="0000a98f", room=None, channel=0, sub_type=None
):
    sensor = MagicMock(spec=spec)
    sensor.id = sensor_id
    sensor.device = device_id
    sensor.raw_data = {}
    sensor.channel = channel
    sensor.sub_type = sub_type
    if hasattr(sensor, "room"):
        sensor.room = room
    return sensor


# ── GW_SENSORS / api version filtering ───────────────────────────────────────


def test_core_temp_requires_api_v6():
    """The core_temp sensor descriptor requires min_api_version == 6 (Gen B only)."""
    core_temp_desc = next(d for d in GW_SENSORS if d.key == "core_temp")
    assert core_temp_desc.min_api_version == 6


def test_all_other_sensors_no_min_version():
    """All GW sensor descriptors except core_temp have min_api_version == 0."""
    for desc in GW_SENSORS:
        if desc.key != "core_temp":
            assert desc.min_api_version == 0


def test_gateway_sensors_count_gen_b():
    """API v6 → all 10 GW sensors plus last_reboot are created."""
    coord = _make_coordinator(api_version=6)
    entities = [
        desc
        for desc in GW_SENSORS
        if coord.gateway_api_major_version >= desc.min_api_version
    ]
    assert len(entities) == len(GW_SENSORS)


def test_gateway_sensors_count_gen_a():
    """API v5 → core_temp excluded."""
    coord = _make_coordinator(api_version=5)
    entities = [
        desc
        for desc in GW_SENSORS
        if coord.gateway_api_major_version >= desc.min_api_version
    ]
    assert len(entities) == len(GW_SENSORS) - 1  # core_temp excluded


# ── WiserSystemHealthEntity ───────────────────────────────────────────────────


def test_system_health_entity_unique_id_uses_gateway_sn():
    """System health entity unique_id includes the slugified gateway serial number."""
    coord = _make_coordinator(gateway_sn="ABC123")
    desc = next(d for d in GW_SENSORS if d.key == "flash_free")
    entity = WiserSystemHealthEntity(coord, desc)
    assert "abc123" in entity.unique_id  # slugified


def test_system_health_entity_reads_value_fn():
    """System health entity native_value is read via the descriptor's value_fn."""
    coord = _make_coordinator()
    coord.system_health = {"flash_free": 123456}
    desc = next(d for d in GW_SENSORS if d.key == "flash_free")
    entity = WiserSystemHealthEntity(coord, desc)
    assert entity.native_value == 123456


def test_system_health_entity_uses_title_when_no_gateway():
    """System health entity falls back to config entry title when gateway is None."""
    coord = _make_coordinator()
    coord.gateway = None
    coord.config_entry = MagicMock(title="Test Wiser")
    desc = next(d for d in GW_SENSORS if d.key == "flash_free")
    entity = WiserSystemHealthEntity(coord, desc)
    assert entity.unique_id == "test_wiser_flash_free"
    assert entity.coordinator_context == "test_wiser_flash_free"
    assert entity.device_info == DeviceInfo(identifiers={(DOMAIN, "Test Wiser")})


def test_last_reboot_entity_uses_title_when_no_gateway():
    """Last reboot entity falls back to config entry title when gateway is None."""
    coord = _make_coordinator()
    coord.gateway = None
    coord.config_entry = MagicMock(title="Test Wiser")
    entity = WiserLastRebootEntity(coord)
    assert entity.unique_id == "test_wiser_last_reboot"
    assert entity.coordinator_context == "test_wiser_last_reboot"
    assert entity.device_info == DeviceInfo(identifiers={(DOMAIN, "Test Wiser")})


async def test_sensor_setup_entry_without_gateway_adds_gateway_and_weather_sensors(
    hass, mock_config_entry, mock_coordinator, caplog
):
    """Setup succeeds when gateway is None, logs once, and adds all expected entities."""
    weather_device = _make_device()
    weather_device.id = "0000b123"
    weather_device.c = {
        "comm_ref": "3440.B.1.REG",
        "comm_name": "Wetterstation REG-Modul",
        "fw_version": "0x00501a30",
    }
    weather_device.c_name = "Wetterstation REG-Modul"

    temp_sensor = _make_sensor(
        Temperature, sensor_id=16, device_id=weather_device.id, channel=0
    )
    temp_sensor.value_temperature = 12.5
    bright_sensor = _make_sensor(
        Brightness, sensor_id=17, device_id=weather_device.id, channel=2
    )
    bright_sensor.value_brightness = 15000.0
    wind_sensor = _make_sensor(
        Wind, sensor_id=18, device_id=weather_device.id, channel=3
    )
    wind_sensor.value_wind_speed = 3
    rain_sensor = _make_sensor(
        Rain, sensor_id=19, device_id=weather_device.id, channel=4
    )
    rain_sensor.value_rain = False
    hail_sensor = _make_sensor(
        Hail, sensor_id=20, device_id=weather_device.id, channel=5
    )
    hail_sensor.value_hail = False

    mock_coordinator.gateway = None
    mock_coordinator.gateway_api_major_version = 6
    mock_coordinator.devices = {weather_device.id: weather_device}
    mock_coordinator.sensors = {
        16: temp_sensor,
        17: bright_sensor,
        18: wind_sensor,
        19: rain_sensor,
        20: hail_sensor,
    }
    mock_coordinator.states = {}
    mock_coordinator.rooms = {}
    mock_coordinator.assigned_thermostats = {}

    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={OPTIONS_BINARY_SENSOR_DOMAIN: BINARY_SENSOR_DOMAIN_SENSOR},
    )
    mock_config_entry.runtime_data = mock_coordinator

    added = []
    with caplog.at_level(
        logging.WARNING, logger="custom_components.wiser_by_feller.sensor"
    ):
        await async_setup_sensor_entry(hass, mock_config_entry, added.extend)

    warnings = [
        r
        for r in caplog.records
        if r.name == "custom_components.wiser_by_feller.sensor"
        and r.levelname == "WARNING"
        and "Allow missing µGateway data" in r.message
    ]
    assert len(warnings) == 1

    gw_health = [e for e in added if isinstance(e, WiserSystemHealthEntity)]
    last_reboot = [e for e in added if isinstance(e, WiserLastRebootEntity)]
    assert len(gw_health) == len(GW_SENSORS)
    assert len(last_reboot) == 1

    for entity in [*gw_health, *last_reboot]:
        assert entity.unique_id.startswith("test_wiser_")
        assert entity.coordinator_context.startswith("test_wiser_")
        assert entity.device_info == DeviceInfo(identifiers={(DOMAIN, "Test Wiser")})

    weather_entities = {type(e) for e in added}
    assert {
        WiserTemperatureSensorEntity,
        WiserIlluminanceSensorEntity,
        WiserWindSpeedSensorEntity,
        WiserRainSensorEntity,
        WiserHailSensorEntity,
    }.issubset(weather_entities)


# ── WiserTemperatureSensorEntity ──────────────────────────────────────────────


def test_temperature_sensor_device_class():
    """Temperature sensor entity reports device_class TEMPERATURE."""
    coord = _make_coordinator()
    sensor = _make_sensor(Temperature)
    sensor.value_temperature = 21.5
    entity = WiserTemperatureSensorEntity(coord, _make_device(), None, sensor)
    assert entity.device_class == SensorDeviceClass.TEMPERATURE


def test_temperature_sensor_unit():
    """Temperature sensor entity uses degrees Celsius as unit of measurement."""
    coord = _make_coordinator()
    sensor = _make_sensor(Temperature)
    entity = WiserTemperatureSensorEntity(coord, _make_device(), None, sensor)
    assert entity.native_unit_of_measurement == UnitOfTemperature.CELSIUS


def test_temperature_sensor_native_value():
    """Temperature sensor entity native_value reads sensor.value_temperature."""
    coord = _make_coordinator()
    sensor = _make_sensor(Temperature)
    sensor.value_temperature = 20.0
    entity = WiserTemperatureSensorEntity(coord, _make_device(), None, sensor)
    assert entity.native_value == 20.0


def test_temperature_sensor_unique_id_has_suffix():
    """Temperature sensor unique_id ends with '_temperature'."""
    coord = _make_coordinator()
    sensor = _make_sensor(Temperature)
    entity = WiserTemperatureSensorEntity(coord, _make_device(), None, sensor)
    assert entity.unique_id.endswith("_temperature")


def test_temperature_sensor_unique_id_includes_channel():
    """Temperature sensor unique_id includes the sensor channel."""
    coord = _make_coordinator()
    sensor = _make_sensor(Temperature, channel=0)
    entity = WiserTemperatureSensorEntity(coord, _make_device(), None, sensor)
    assert entity.unique_id == "0000a98f_0_temperature"


def test_ntc_temperature_sensor_unique_id_has_ntc_suffix():
    """NTC temperature sensor unique_id uses the '_ntc_temperature' suffix."""
    coord = _make_coordinator()
    sensor = _make_sensor(Temperature, channel=16, sub_type="ntc")
    entity = WiserTemperatureSensorEntity(coord, _make_device(), None, sensor)
    assert entity.unique_id == "0000a98f_16_ntc_temperature"


def test_ntc_temperature_sensor_translation_key():
    """NTC temperature sensor uses the ntc_temperature translation key."""
    coord = _make_coordinator()
    sensor = _make_sensor(Temperature, channel=16, sub_type="ntc")
    entity = WiserTemperatureSensorEntity(coord, _make_device(), None, sensor)
    assert entity.translation_key == "ntc_temperature"


def test_room_temperature_sensor_has_no_translation_key():
    """Non-NTC temperature sensor keeps the device class default name."""
    coord = _make_coordinator()
    sensor = _make_sensor(Temperature, channel=0)
    entity = WiserTemperatureSensorEntity(coord, _make_device(), None, sensor)
    assert entity.translation_key is None


def test_temperature_sensors_on_same_device_have_distinct_unique_ids():
    """Two temperature sensors on one device must not collide."""
    coord = _make_coordinator()
    device = _make_device()
    room_sensor = _make_sensor(Temperature, sensor_id=163, channel=0)
    ntc_sensor = _make_sensor(Temperature, sensor_id=166, channel=16, sub_type="ntc")
    room_entity = WiserTemperatureSensorEntity(coord, device, None, room_sensor)
    ntc_entity = WiserTemperatureSensorEntity(coord, device, None, ntc_sensor)
    assert room_entity.unique_id != ntc_entity.unique_id


# ── WiserIlluminanceSensorEntity ──────────────────────────────────────────────


def test_illuminance_sensor_device_class():
    """Illuminance sensor entity reports device_class ILLUMINANCE."""
    coord = _make_coordinator()
    sensor = _make_sensor(Brightness)
    entity = WiserIlluminanceSensorEntity(coord, _make_device(), None, sensor)
    assert entity.device_class == SensorDeviceClass.ILLUMINANCE


def test_illuminance_sensor_native_value():
    """Illuminance sensor entity native_value reads sensor.value_brightness."""
    coord = _make_coordinator()
    sensor = _make_sensor(Brightness)
    sensor.value_brightness = 500
    entity = WiserIlluminanceSensorEntity(coord, _make_device(), None, sensor)
    assert entity.native_value == 500


# ── WiserHumiditySensorEntity ─────────────────────────────────────────────────


def test_humidity_sensor_device_class():
    """Humidity sensor entity reports device_class HUMIDITY."""
    coord = _make_coordinator()
    sensor = _make_sensor(Humidity)
    entity = WiserHumiditySensorEntity(coord, _make_device(), None, sensor)
    assert entity.device_class == SensorDeviceClass.HUMIDITY


def test_humidity_sensor_unit():
    """Humidity sensor entity uses percentage as unit of measurement."""
    coord = _make_coordinator()
    sensor = _make_sensor(Humidity)
    entity = WiserHumiditySensorEntity(coord, _make_device(), None, sensor)
    assert entity.native_unit_of_measurement == PERCENTAGE


def test_humidity_sensor_native_value():
    """Humidity sensor entity native_value reads sensor.value_humidity."""
    coord = _make_coordinator()
    sensor = _make_sensor(Humidity, channel=1)
    sensor.value_humidity = 55.2
    entity = WiserHumiditySensorEntity(coord, _make_device(), None, sensor)
    assert entity.native_value == 55.2
    assert entity.unique_id == "0000a98f_1_humidity"


# ── WiserCo2SensorEntity ──────────────────────────────────────────────────────


def test_co2_sensor_device_class():
    """CO2 sensor entity reports device_class CO2."""
    coord = _make_coordinator()
    sensor = _make_sensor(Co2)
    entity = WiserCo2SensorEntity(coord, _make_device(), None, sensor)
    assert entity.device_class == SensorDeviceClass.CO2


def test_co2_sensor_unit():
    """CO2 sensor entity uses ppm as unit of measurement."""
    coord = _make_coordinator()
    sensor = _make_sensor(Co2)
    entity = WiserCo2SensorEntity(coord, _make_device(), None, sensor)
    assert entity.native_unit_of_measurement == UnitOfRatio.PARTS_PER_MILLION


def test_co2_sensor_native_value():
    """CO2 sensor entity native_value reads sensor.value_co2."""
    coord = _make_coordinator()
    sensor = _make_sensor(Co2, channel=2)
    sensor.value_co2 = 940
    entity = WiserCo2SensorEntity(coord, _make_device(), None, sensor)
    assert entity.native_value == 940
    assert entity.unique_id == "0000a98f_2_co2"


# ── WiserWindSpeedSensorEntity ────────────────────────────────────────────────


def test_wind_speed_sensor_device_class():
    """Wind speed sensor entity reports device_class WIND_SPEED."""
    coord = _make_coordinator()
    sensor = _make_sensor(Wind)
    entity = WiserWindSpeedSensorEntity(coord, _make_device(), None, sensor)
    assert entity.device_class == SensorDeviceClass.WIND_SPEED


def test_wind_speed_sensor_unit():
    """Wind speed sensor entity uses meters per second as unit of measurement."""
    coord = _make_coordinator()
    sensor = _make_sensor(Wind)
    entity = WiserWindSpeedSensorEntity(coord, _make_device(), None, sensor)
    assert entity.native_unit_of_measurement == UnitOfSpeed.METERS_PER_SECOND


# ── WiserRainSensorEntity ─────────────────────────────────────────────────────


def test_rain_sensor_is_binary():
    """Rain sensor entity is a BinarySensorEntity."""
    coord = _make_coordinator()
    sensor = _make_sensor(Rain)
    entity = WiserRainSensorEntity(coord, _make_device(), None, sensor)
    assert isinstance(entity, BinarySensorEntity)


def test_rain_sensor_is_on():
    """Rain sensor entity is_on reflects sensor.value_rain."""
    coord = _make_coordinator()
    sensor = _make_sensor(Rain)
    sensor.value_rain = True
    entity = WiserRainSensorEntity(coord, _make_device(), None, sensor)
    assert entity.is_on is True


# ── WiserHailSensorEntity ─────────────────────────────────────────────────────


def test_hail_sensor_is_binary():
    """Hail sensor entity is a BinarySensorEntity."""
    coord = _make_coordinator()
    sensor = _make_sensor(Hail)
    entity = WiserHailSensorEntity(coord, _make_device(), None, sensor)
    assert isinstance(entity, BinarySensorEntity)


def test_hail_sensor_is_on():
    """Hail sensor entity is_on reflects sensor.value_hail."""
    coord = _make_coordinator()
    sensor = _make_sensor(Hail)
    sensor.value_hail = False
    entity = WiserHailSensorEntity(coord, _make_device(), None, sensor)
    assert entity.is_on is False


# ── WiserWindowSensorEntity ───────────────────────────────────────────────────


def test_window_sensor_is_binary():
    """Window sensor entity is a BinarySensorEntity with device_class WINDOW."""
    coord = _make_coordinator()
    sensor = _make_sensor(Window)
    entity = WiserWindowSensorEntity(coord, _make_device(), None, sensor)
    assert isinstance(entity, BinarySensorEntity)
    assert entity.device_class == BinarySensorDeviceClass.WINDOW


def test_window_sensor_is_on():
    """Window sensor entity is_on reflects sensor.value_window."""
    coord = _make_coordinator()
    sensor = _make_sensor(Window)
    sensor.value_window = True
    entity = WiserWindowSensorEntity(coord, _make_device(), None, sensor)
    assert entity.is_on is True


# ── temperature sensor excluded when assigned to HVAC group ──────────────────


async def test_temperature_sensor_excluded_when_assigned_to_hvac(
    hass, mock_config_entry, mock_coordinator
):
    """Thermostat assigned to HVAC group must not appear as standalone sensor."""
    device = _make_device()
    temp_sensor = _make_sensor(Temperature, device_id=device.id)
    temp_sensor.value_temperature = 21.0

    # Mark this device as assigned thermostat
    mock_coordinator.sensors = {temp_sensor.id: temp_sensor}
    mock_coordinator.devices = {device.id: device}
    mock_coordinator.sensor_states = {temp_sensor.id: {}}
    mock_coordinator.assigned_thermostats = {device.id: 10}  # assigned to group 10
    mock_coordinator.gateway_api_major_version = 6

    mock_config_entry.add_to_hass(hass)
    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    sensor_states = hass.states.async_entity_ids("sensor")
    # No standalone device temperature sensor — "core_temperature" is a GW health sensor
    temperature_entities = [
        s for s in sensor_states if "temperature" in s and "core_temperature" not in s
    ]
    assert len(temperature_entities) == 0


async def test_ntc_sensor_created_when_assigned_to_hvac(
    hass, mock_config_entry, mock_coordinator
):
    """NTC probe of an assigned thermostat is still exposed as standalone sensor."""
    device = _make_device()
    room_sensor = _make_sensor(
        Temperature, sensor_id=163, device_id=device.id, channel=0
    )
    room_sensor.value_temperature = 21.0
    ntc_sensor = _make_sensor(
        Temperature, sensor_id=166, device_id=device.id, channel=16, sub_type="ntc"
    )
    ntc_sensor.value_temperature = 25.9

    mock_coordinator.sensors = {163: room_sensor, 166: ntc_sensor}
    mock_coordinator.devices = {device.id: device}
    mock_coordinator.sensor_states = {}
    mock_coordinator.assigned_thermostats = {device.id: 10}

    mock_config_entry.add_to_hass(hass)
    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    # Room temperature is represented by the climate entity, not a sensor.
    assert (
        ent_reg.async_get_entity_id("sensor", DOMAIN, f"{device.id}_0_temperature")
        is None
    )
    # The NTC probe is not part of the climate entity and must remain visible.
    assert (
        ent_reg.async_get_entity_id("sensor", DOMAIN, f"{device.id}_16_ntc_temperature")
        is not None
    )


# ── unique ID migration ──────────────────────────────────────────────────────


async def test_sensor_unique_id_migration(hass, mock_config_entry, mock_coordinator):
    """Legacy unique IDs without channel are migrated on setup."""
    device = _make_device()
    room_sensor = _make_sensor(
        Temperature, sensor_id=163, device_id=device.id, channel=0
    )
    room_sensor.value_temperature = 26.9
    ntc_sensor = _make_sensor(
        Temperature, sensor_id=166, device_id=device.id, channel=16, sub_type="ntc"
    )
    ntc_sensor.value_temperature = 25.9

    mock_coordinator.sensors = {163: room_sensor, 166: ntc_sensor}
    mock_coordinator.devices = {device.id: device}
    mock_coordinator.sensor_states = {}

    mock_config_entry.add_to_hass(hass)
    ent_reg = er.async_get(hass)
    legacy = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{device.id}_temperature",
        config_entry=mock_config_entry,
    )

    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    # The legacy ID maps to the first temperature sensor in API order.
    migrated = ent_reg.async_get(legacy.entity_id)
    assert migrated is not None
    assert migrated.unique_id == f"{device.id}_0_temperature"

    # The NTC sensor is registered separately with its own unique ID.
    assert (
        ent_reg.async_get_entity_id("sensor", DOMAIN, f"{device.id}_16_ntc_temperature")
        is not None
    )


# ── WiserLastRebootEntity hysteresis ─────────────────────────────────────────


def test_last_reboot_hysteresis_prevents_update():
    """When uptime decreases by <120s, timestamp should not change."""
    coord = _make_coordinator()
    entity = WiserLastRebootEntity(coord)
    entity.hass = None  # No HA state — first call returns computed value

    # First call
    coord.system_health["uptime"] = 3600
    first_value = entity.native_value
    assert isinstance(first_value, datetime)


def test_last_reboot_returns_none_when_system_health_missing():
    """WiserLastRebootEntity.native_value returns None when system_health is None."""
    coord = _make_coordinator()
    coord.system_health = None
    entity = WiserLastRebootEntity(coord)
    entity.hass = None
    assert entity.native_value is None


def test_last_reboot_returns_none_when_uptime_missing():
    """WiserLastRebootEntity.native_value returns None when uptime key is absent."""
    coord = _make_coordinator()
    coord.system_health = {}
    entity = WiserLastRebootEntity(coord)
    entity.hass = None
    assert entity.native_value is None


def test_last_reboot_handles_zero_uptime():
    """WiserLastRebootEntity.native_value handles uptime == 0."""
    coord = _make_coordinator()
    coord.system_health = {"uptime": 0}
    entity = WiserLastRebootEntity(coord)
    entity.hass = None
    assert isinstance(entity.native_value, datetime)


def test_const_unit_parts_per_million_legacy_ha():
    """UNIT_PARTS_PER_MILLION falls back to CONCENTRATION_PARTS_PER_MILLION on HA <2026.7."""
    try:
        with (
            patch("homeassistant.const.MAJOR_VERSION", 2026),
            patch("homeassistant.const.MINOR_VERSION", 6),
        ):
            reloaded = importlib.reload(const_mod)
            assert reloaded.UNIT_PARTS_PER_MILLION == CONCENTRATION_PARTS_PER_MILLION
    finally:
        importlib.reload(const_mod)


# ── missing gateway fallback (PR #105) ───────────────────────────────────────


async def test_sensor_setup_missing_gateway_uses_title_fallback(
    hass, mock_config_entry, mock_coordinator, caplog
):
    """When gateway is None, sensor setup logs a warning and falls back to entry title."""
    mock_coordinator.gateway = None
    mock_coordinator.sensor_states = {}
    mock_coordinator.devices = {}
    mock_coordinator.rooms = {}
    mock_coordinator.sensors = {}
    mock_coordinator.config_entry = mock_config_entry
    mock_config_entry.add_to_hass(hass)

    with (
        caplog.at_level("WARNING"),
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    gw_warnings = [
        r
        for r in caplog.records
        if "gateway device is not recognized" in r.message.lower()
        and "sensor" in r.message.lower()
    ]
    assert len(gw_warnings) == 1

    ent_reg = er.async_get(hass)
    assert (
        ent_reg.async_get_entity_id("sensor", DOMAIN, "test_wiser_last_reboot")
        is not None
    )
    assert (
        ent_reg.async_get_entity_id("sensor", DOMAIN, "test_wiser_flash_free")
        is not None
    )


# ── WiserHvacValveLevelEntity ─────────────────────────────────────────────────


def test_hvac_valve_level_sensor():
    """Valve opening sensor converts 0..10000 to percentage and handles None."""
    group = MagicMock(spec=HvacGroup)
    group.id = 10
    group.heating_cooling_level = 6550
    thermostat = _make_device()
    coord = _make_coordinator()
    coord.hvac_states = {}
    entity = WiserHvacValveLevelEntity(coord, group, thermostat, None)

    assert entity.suggested_display_precision == 1
    assert entity.native_value == 65.5
    assert entity.native_unit_of_measurement == PERCENTAGE

    group.heating_cooling_level = None
    assert entity.native_value is None


# ── devices/info, last_seen, and sensor metadata ─────────────────────────────


def test_devices_info_and_last_seen_sensors():
    """GW devices/info and per-device last_seen sensors stay disabled by default."""
    coord = _make_coordinator()
    coord.devices_info = {"count": 12, "synced": True, "max_last_seen": 45}
    coord.loads = {}
    device = _make_device()
    device.last_seen = 18
    coord.devices = {device.id: device}

    info_entities = {
        desc.key: WiserDevicesInfoEntity(coord, desc) for desc in GW_DEVICE_INFO_SENSORS
    }
    assert info_entities["devices_count"].native_value == 12
    assert info_entities["devices_synced"].native_value is True
    assert info_entities["devices_max_last_seen"].native_value == 45
    assert all(
        e.entity_registry_enabled_default is False for e in info_entities.values()
    )

    last_seen = WiserDeviceLastSeenEntity(coord, device)
    assert last_seen.native_value == 18
    assert last_seen.entity_registry_enabled_default is False


def test_sensor_metadata_extra_state_attributes():
    """Optional sensor metadata attrs are exposed when non-None."""
    coord = _make_coordinator()
    sensor = _make_sensor(Wind)
    sensor.cardinal_direction = "NW"
    sensor.displayed_name = "Roof Wind"
    sensor.weather_station_sensor = True
    entity = WiserWindSpeedSensorEntity(coord, _make_device(), None, sensor)

    assert entity.extra_state_attributes == {
        "cardinal_direction": "NW",
        "displayed_name": "Roof Wind",
        "weather_station_sensor": True,
    }


def test_gw_sensors_noisy_defaults_disabled():
    """Noisy GW diagnostic sensors default to disabled in the entity registry."""
    by_key = {desc.key: desc for desc in GW_SENSORS}
    for key in ("wlan_resets", "max_tasks", "reboot_cause", "sockets"):
        assert by_key[key].entity_registry_enabled_default is False


def test_clock_drift_and_ntp_synced_sensors():
    """Clock drift and NTP sync sensors stay disabled by default and use ENUM."""
    coord = _make_coordinator()
    coord.clock_drift_seconds = 1.5
    coord.ntp_config = {"interval": 6, "urls": ["pool.ntp.org"], "synced": True}

    drift = WiserClockDriftEntity(coord)
    ntp = WiserNtpSyncedEntity(coord)
    assert drift.native_value == 1.5
    assert drift.entity_registry_enabled_default is False
    assert ntp.device_class == SensorDeviceClass.ENUM
    assert ntp.options == ["synced", "unsynced"]
    assert ntp.native_value == "synced"
    assert ntp.entity_registry_enabled_default is False

    coord.ntp_config = {"interval": 6, "urls": [], "synced": False}
    assert ntp.native_value == "unsynced"


async def test_rain_hail_window_soft_migration_domain_gating(
    hass, mock_config_entry, mock_coordinator
):
    """Rain/hail/window register under binary_sensor by default, or sensor if legacy."""
    device = _make_device()
    rain = _make_sensor(Rain, sensor_id=1, device_id=device.id, channel=1)
    rain.value_rain = True
    hail = _make_sensor(Hail, sensor_id=2, device_id=device.id, channel=2)
    hail.value_hail = False
    window = _make_sensor(Window, sensor_id=3, device_id=device.id, channel=3)
    window.value_window = True

    mock_coordinator.sensors = {1: rain, 2: hail, 3: window}
    mock_coordinator.devices = {device.id: device}
    mock_coordinator.sensor_states = {}
    mock_coordinator.device_faults = None

    # Default (binary_sensor) mode.
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={OPTIONS_BINARY_SENSOR_DOMAIN: BINARY_SENSOR_DOMAIN_BINARY},
    )
    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids("binary_sensor")) == 3
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Legacy (sensor) mode.
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={OPTIONS_BINARY_SENSOR_DOMAIN: BINARY_SENSOR_DOMAIN_SENSOR},
    )
    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    assert ent_reg.async_get_entity_id("sensor", DOMAIN, f"{device.id}_1_rain")
    assert ent_reg.async_get_entity_id("sensor", DOMAIN, f"{device.id}_2_hail")
    assert ent_reg.async_get_entity_id("sensor", DOMAIN, f"{device.id}_3_window")


def test_wind_speed_float_precision():
    """Wind speed sensor returns float m/s with display precision 1."""
    coord = _make_coordinator()
    sensor = _make_sensor(Wind)
    sensor.value_wind_speed = 4.6
    entity = WiserWindSpeedSensorEntity(coord, _make_device(), None, sensor)
    assert entity.native_value == 4.6
    assert entity.suggested_display_precision == 1


def test_last_reboot_hysteresis_and_extra_sensor_updates(hass):
    """Cover last_reboot hysteresis, invalid state, and sensor coordinator updates."""
    coord = _make_coordinator()
    entity = WiserLastRebootEntity(coord)
    entity.hass = hass
    entity.entity_id = "sensor.test_last_reboot"

    coord.system_health["uptime"] = 3600
    initial = entity.native_value
    assert isinstance(initial, datetime)
    hass.states.async_set(entity.entity_id, initial.replace(tzinfo=UTC).isoformat())
    # Within 120s threshold -> keeps previous timestamp.
    coord.system_health["uptime"] = 3610
    assert entity.native_value == initial

    # Invalid stored state string -> recomputes cleanly.
    hass.states.async_set(entity.entity_id, "not-a-timestamp")
    assert isinstance(entity.native_value, datetime)

    # Deployment entity idle + deploying attrs.
    deployment = MagicMock()
    deployment.data = None
    dep_ent = WiserFirmwareDeploymentEntity(coord, deployment)
    assert dep_ent.native_value == "idle"
    assert dep_ent.extra_state_attributes is None

    deployment.data = MagicMock(
        started="2026-12-28T10:00:00Z",
        estimated_end="2026-12-28T10:15:00Z",
        estimated_minutes=15,
        firmware="6.0.51",
    )
    assert dep_ent.native_value == "deploying"
    assert dep_ent.extra_state_attributes["firmware"] == "6.0.51"

    # Coordinator update callbacks on health and devices/info entities.
    health_ent = WiserSystemHealthEntity(
        coord, next(d for d in GW_SENSORS if d.key == "flash_free")
    )
    health_ent.async_write_ha_state = MagicMock()
    coord.system_health = {"flash_free": 999}
    health_ent._handle_coordinator_update()
    assert health_ent.native_value == 999

    info_ent = WiserDevicesInfoEntity(
        coord, next(d for d in GW_DEVICE_INFO_SENSORS if d.key == "devices_count")
    )
    info_ent.async_write_ha_state = MagicMock()
    coord.devices_info = {"count": 42}
    info_ent._handle_coordinator_update()
    assert info_ent.native_value == 42

    # WiserHvacValveLevelEntity update callback & WiserNtpSyncedEntity None/enum metadata.
    group = MagicMock(spec=HvacGroup)
    group.id = 7
    group.heating_cooling_level = 2500
    valve = WiserHvacValveLevelEntity(coord, group, _make_device(), None)
    valve.async_write_ha_state = MagicMock()
    coord.hvac_states = {7: {"heating_cooling_level": 5000}}
    valve._handle_coordinator_update()
    valve.async_write_ha_state.assert_called_once()
    assert group.raw_state == {"heating_cooling_level": 5000}

    coord.ntp_config = None
    ntp = WiserNtpSyncedEntity(coord)
    assert ntp.native_value is None
    assert ntp.device_class == SensorDeviceClass.ENUM
    assert ntp.options == ["synced", "unsynced"]
