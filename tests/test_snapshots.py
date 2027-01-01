"""Snapshot tests for representative Wiser by Feller entities."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiowiserbyfeller import (
    Button,
    Dim,
    Hail,
    HvacGroup,
    Motor,
    Rain,
    Temperature,
    Wind,
    Window,
)
from aiowiserbyfeller.const import KIND_LIGHT, KIND_VENETIAN_BLINDS
from aiowiserbyfeller.hvac import HvacChannelState
from homeassistant.helpers import entity_registry as er

from custom_components.wiser_by_feller.const import (
    BINARY_SENSOR_DOMAIN_BINARY,
    OPTIONS_BINARY_SENSOR_DOMAIN,
)


def _synth_device(device_id: str, name: str, serial: str, fw_id: str = "0x0100"):
    device = MagicMock()
    device.id = device_id
    device.c = {
        "comm_ref": "3406.A",
        "comm_name": name,
        "fw_version": "0x00500a28",
        "fw_id": fw_id,
    }
    device.a = {
        "comm_ref": "3406.A",
        "comm_name": name,
        "fw_version": "0x00500a28",
        "fw_id": fw_id,
    }
    device.c_name = name
    device.a_name = name
    device.combined_serial_number = serial
    device.outputs = []
    device.raw_data = {}
    return device


async def test_representative_entities_snapshot(
    hass, mock_config_entry, mock_coordinator, snapshot
):
    """Snapshot entity registry entries and states for representative Wiser devices."""
    light_dev = _synth_device("dev_light", "Synth Dimmer", "SYNTH_L1")
    cover_dev = _synth_device("dev_cover", "Synth Blind", "SYNTH_C1")
    weather_dev = _synth_device("dev_weather", "Synth Weather", "SYNTH_W1")
    thermo_dev = _synth_device("dev_thermo", "Synth Thermostat", "SYNTH_T1")
    btn_dev = _synth_device("dev_btn", "Synth Button", "SYNTH_B1")

    dim_load = MagicMock(spec=Dim)
    dim_load.id = 1
    dim_load.name = "Living Dimmer"
    dim_load.device = light_dev.id
    dim_load.channel = 0
    dim_load.room = None
    dim_load.kind = KIND_LIGHT
    dim_load.type = "dim"
    dim_load.sub_type = ""
    dim_load.raw_state = {"bri": 5000}

    cover_load = MagicMock(spec=Motor)
    cover_load.id = 2
    cover_load.name = "Office Blind"
    cover_load.device = cover_dev.id
    cover_load.channel = 0
    cover_load.room = None
    cover_load.kind = KIND_VENETIAN_BLINDS
    cover_load.type = "motor"
    cover_load.sub_type = ""
    cover_load.state = {"level": 5000, "tilt": 5, "moving": "stop"}
    cover_load.raw_state = cover_load.state

    temp_sensor = MagicMock(spec=Temperature)
    temp_sensor.id = 10
    temp_sensor.device = weather_dev.id
    temp_sensor.channel = 0
    temp_sensor.room = None
    temp_sensor.sub_type = None
    temp_sensor.value_temperature = 18.5
    temp_sensor.raw_data = {}

    wind_sensor = MagicMock(spec=Wind)
    wind_sensor.id = 11
    wind_sensor.device = weather_dev.id
    wind_sensor.channel = 1
    wind_sensor.room = None
    wind_sensor.sub_type = None
    wind_sensor.value_wind_speed = 4.2
    wind_sensor.raw_data = {}

    rain_sensor = MagicMock(spec=Rain)
    rain_sensor.id = 12
    rain_sensor.device = weather_dev.id
    rain_sensor.channel = 2
    rain_sensor.room = None
    rain_sensor.sub_type = None
    rain_sensor.value_rain = True
    rain_sensor.raw_data = {}

    hail_sensor = MagicMock(spec=Hail)
    hail_sensor.id = 13
    hail_sensor.device = weather_dev.id
    hail_sensor.channel = 3
    hail_sensor.room = None
    hail_sensor.sub_type = None
    hail_sensor.value_hail = False
    hail_sensor.raw_data = {}

    window_sensor = MagicMock(spec=Window)
    window_sensor.id = 14
    window_sensor.device = weather_dev.id
    window_sensor.channel = 4
    window_sensor.room = None
    window_sensor.sub_type = None
    window_sensor.value_window = False
    window_sensor.raw_data = {}

    thermo_ref = MagicMock(unprefixed_address=thermo_dev.id)
    hvac_group = MagicMock(spec=HvacGroup)
    hvac_group.id = 20
    hvac_group.name = "Synth Climate"
    hvac_group.loads = []
    hvac_group.thermostat_ref = thermo_ref
    hvac_group.is_on = True
    hvac_group.state = HvacChannelState.HEATING
    hvac_group.ambient_temperature = 21.0
    hvac_group.target_temperature = 22.0
    hvac_group.min_temperature = 5.0
    hvac_group.max_temperature = 30.0
    hvac_group.boost_temperature = 0.0
    hvac_group.offset_temperature = 0.0
    hvac_group.heating_cooling_level = 5000
    hvac_group.flag = MagicMock(return_value=False)
    hvac_group.raw_state = {}

    button = MagicMock(spec=Button)
    button.id = 30
    button.device = btn_dev.id
    button.channel = 0

    mock_coordinator.devices = {
        d.id: d for d in (light_dev, cover_dev, weather_dev, thermo_dev, btn_dev)
    }
    mock_coordinator.loads = {1: dim_load, 2: cover_load}
    mock_coordinator.load_states = {
        1: {"bri": 5000},
        2: {"level": 5000, "tilt": 5, "moving": "stop"},
    }
    mock_coordinator.sensors = {
        10: temp_sensor,
        11: wind_sensor,
        12: rain_sensor,
        13: hail_sensor,
        14: window_sensor,
    }
    mock_coordinator.sensor_states = {}
    mock_coordinator.hvac_groups = {20: hvac_group}
    mock_coordinator.hvac_states = {20: {}}
    mock_coordinator.assigned_thermostats = {thermo_dev.id: 20}
    mock_coordinator.managed_buttons = {30: button}
    mock_coordinator.device_faults = None
    mock_coordinator.async_is_onoff_impulse_load = AsyncMock(return_value=False)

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

    registry = er.async_get(hass)
    entries = sorted(
        (
            {
                "entity_id": e.entity_id,
                "unique_id": e.unique_id,
                "domain": e.domain,
                "original_device_class": e.original_device_class,
                "state": (
                    hass.states.get(e.entity_id).state
                    if hass.states.get(e.entity_id) is not None
                    else None
                ),
            }
            for e in er.async_entries_for_config_entry(
                registry, mock_config_entry.entry_id
            )
            if e.domain
            in ("light", "cover", "climate", "sensor", "binary_sensor", "event")
            and "last_reboot" not in e.unique_id
            and not e.disabled_by
        ),
        key=lambda item: item["entity_id"],
    )
    assert entries == snapshot
