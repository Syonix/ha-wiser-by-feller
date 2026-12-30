"""Tests for device faults and the fault binary sensor."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiowiserbyfeller import HvacGroup
from homeassistant.helpers import issue_registry as ir
import pytest

from custom_components.wiser_by_feller.binary_sensor import (
    HVAC_FLAG_DESCRIPTIONS,
    WiserFaultEntity,
    WiserHvacFlagEntity,
)
from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.coordinator import WiserCoordinator

DEVICE_ID = "00030999"

# Example of GET /api/devices/faults from the API spec.
FAULTS = [
    {
        "time": "2026-11-10 20:41:12",
        "topic": "devices",
        "id": DEVICE_ID,
        "faults": [{"output": 0, "code": "over_current"}],
    },
    {
        "time": "2026-11-10 20:41:13",
        "topic": "devices",
        "id": DEVICE_ID,
        "faults": [{"output": 1, "code": "timeout"}],
    },
]


def _make_device() -> MagicMock:
    device = MagicMock()
    device.id = DEVICE_ID
    device.c = {"comm_ref": "3401.C", "comm_name": "Motor", "fw_version": "0x1"}
    device.a = {"comm_ref": "3401.A", "comm_name": "Motor", "fw_version": "0x1"}
    device.c_name = "Motor"
    device.a_name = "Motor"
    device.combined_serial_number = "011110_B_000064"
    return device


def _make_load(channel: int) -> MagicMock:
    load = MagicMock()
    load.id = 10 + channel
    load.name = f"Blind {channel}"
    load.device = DEVICE_ID
    load.channel = channel
    load.room = None
    return load


@pytest.fixture
def coordinator(hass):
    """Return a WiserCoordinator with a mocked API and websocket."""
    api = AsyncMock()
    api.async_get_devices_faults = AsyncMock(return_value=FAULTS)
    with patch("custom_components.wiser_by_feller.coordinator.Websocket"):
        coord = WiserCoordinator(hass, api, "192.168.1.100", "token", {})
    coord._load_states = {}
    coord._devices = {DEVICE_ID: _make_device()}
    coord._loads = {11: _make_load(1), 10: _make_load(0)}
    coord._rooms = {}
    coord.async_set_updated_data = MagicMock()
    return coord


async def test_update_device_faults(hass, coordinator):
    """Faults are grouped per device output and create repair issues."""
    await coordinator.async_update_device_faults()

    assert coordinator.output_faults(DEVICE_ID, 0) == ["over_current"]
    assert coordinator.output_faults(DEVICE_ID, 1) == ["timeout"]
    assert coordinator.output_faults(DEVICE_ID, 2) == []

    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, f"device_fault_{DEVICE_ID}_0_over_current")
    assert issue is not None
    assert issue.translation_key == "device_fault_over_current"
    assert issue.translation_placeholders == {"name": "Blind 0"}


async def test_websocket_fault_events(hass, coordinator):
    """Websocket events add and remove faults and their repair issues."""
    await coordinator.async_update_device_faults()
    registry = ir.async_get(hass)

    coordinator.ws_update_data(
        {
            "device": {
                "id": DEVICE_ID,
                "fault": {
                    "time": "2026-11-10 21:00:00",
                    "output": 0,
                    "code": "over_temperature",
                    "active": True,
                },
            }
        }
    )
    assert coordinator.output_faults(DEVICE_ID, 0) == [
        "over_current",
        "over_temperature",
    ]

    coordinator.ws_update_data(
        {
            "device": {
                "id": DEVICE_ID,
                "fault": {
                    "time": "2026-11-10 21:05:00",
                    "output": 0,
                    "code": "over_current",
                    "active": False,
                },
            }
        }
    )
    assert coordinator.output_faults(DEVICE_ID, 0) == ["over_temperature"]
    assert (
        registry.async_get_issue(DOMAIN, f"device_fault_{DEVICE_ID}_0_over_current")
        is None
    )
    assert coordinator.async_set_updated_data.call_count == 2


async def test_websocket_fault_ignored_without_fault_memory(coordinator):
    """Fault events are ignored when the fault memory was never loaded."""
    coordinator.ws_update_data(
        {
            "device": {
                "id": DEVICE_ID,
                "fault": {
                    "time": "2026-11-10 21:00:00",
                    "output": 0,
                    "code": "over_current",
                    "active": True,
                },
            }
        }
    )

    assert coordinator.device_faults is None
    coordinator.async_set_updated_data.assert_not_called()


async def test_fault_entity_state(coordinator):
    """The fault entity reports the faults of its load's output."""
    await coordinator.async_update_device_faults()
    device = coordinator.devices[DEVICE_ID]

    faulty = WiserFaultEntity(coordinator, coordinator.loads[10], device, None)
    ok_load = _make_load(2)
    ok = WiserFaultEntity(coordinator, ok_load, device, None)

    assert faulty.unique_id == f"{DEVICE_ID}_0_fault"
    assert faulty.is_on is True
    assert faulty.extra_state_attributes == {"faults": ["over_current"]}
    assert ok.is_on is False
    assert ok.extra_state_attributes == {"faults": []}


def test_hvac_flag_binary_sensors(coordinator):
    """HVAC flag binary sensors expose window_open, errors, and excluded."""
    group = MagicMock(spec=HvacGroup)
    group.id = 7
    flags = {"window_open": True, "sensor_error": False, "valve_error": True}
    group.flag = MagicMock(side_effect=flags.get)
    coordinator._hvac_group_operations = {7: "cooling"}
    thermostat = coordinator.devices[DEVICE_ID]

    by_key = {
        desc.key: WiserHvacFlagEntity(coordinator, group, thermostat, None, desc)
        for desc in HVAC_FLAG_DESCRIPTIONS
    }
    assert by_key["window_open"].is_on is True
    assert by_key["sensor_error"].is_on is False
    assert by_key["valve_error"].is_on is True
    assert by_key["excluded"].is_on is True
    assert by_key["excluded"].entity_registry_enabled_default is False

    coordinator._hvac_group_operations = {7: ""}
    assert by_key["excluded"].is_on is False

    coordinator._hvac_group_operations = None
    assert by_key["excluded"].is_on is None

    group.flag = MagicMock(return_value=None)
    assert by_key["window_open"].is_on is None

    coordinator._hvac_states = {7: {"window_open": True}}
    by_key["window_open"].async_write_ha_state = MagicMock()
    by_key["window_open"]._handle_coordinator_update()
    assert group.raw_state == {"window_open": True}
    by_key["window_open"].async_write_ha_state.assert_called_once()


async def test_binary_sensor_setup_skips_missing_device_and_adds_hvac_flags(
    hass, mock_config_entry, mock_coordinator
):
    """Setup skips fault loads with missing devices and creates HVAC flag entities."""
    bad_load = _make_load(99)
    bad_load.device = "missing-dev"
    thermo = MagicMock()
    thermo.id = "thermo-1"
    thermo.combined_serial_number = "SN-T1"
    thermo.c = {"comm_ref": "3406", "comm_name": "T", "fw_version": "1"}
    thermo.a = {"comm_ref": "3406", "comm_name": "T", "fw_version": "1"}
    thermo.c_name = "T"
    thermo.a_name = "T"
    group = MagicMock(spec=HvacGroup)
    group.id = 5
    group.name = "Living"
    group.loads = []
    group.thermostat_ref = MagicMock(unprefixed_address="thermo-1")
    group.flag = MagicMock(return_value=False)
    group_no_thermo = MagicMock(spec=HvacGroup)
    group_no_thermo.id = 6
    group_no_thermo.thermostat_ref = None

    mock_coordinator.device_faults = {}
    mock_coordinator.loads = {99: bad_load}
    mock_coordinator.devices = {"thermo-1": thermo}
    mock_coordinator.rooms = {}
    mock_coordinator.sensors = {}
    mock_coordinator.hvac_groups = {5: group, 6: group_no_thermo}
    mock_coordinator.hvac_states = {5: {"state": "idle"}}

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

    assert len(hass.states.async_entity_ids("binary_sensor")) >= 3
