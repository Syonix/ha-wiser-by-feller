"""Tests for touch display number platform entities (number.py)."""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.number import NumberDeviceClass, NumberMode
from homeassistant.const import PERCENTAGE, UnitOfTime

from custom_components.wiser_by_feller.const import DOMAIN, UNIT_PARTS_PER_MILLION
from custom_components.wiser_by_feller.number import (
    TOUCH_DISPLAY_NUMBERS,
    WiserTouchDisplayNumberEntity,
)


def _make_device(device_id: str = "dev_touch_1") -> MagicMock:
    device = MagicMock()
    device.id = device_id
    return device


async def test_number_setup_creates_entities_for_present_keys(
    hass, mock_config_entry, mock_coordinator
):
    """Setup creates one number entity per configured touch display key."""
    device = _make_device()
    mock_coordinator.devices = {device.id: device}
    mock_coordinator.loads = {}
    mock_coordinator.assigned_thermostats = {}
    mock_coordinator.touch_displays = {
        device.id: {
            "backlight_brightness": 65,
            "backlight_timeout": 30,
            "yellow_co2_warn_level": 800,
            "red_co2_warn_level": 1200,
        },
        "missing_device": {"backlight_brightness": 50},
    }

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

    number_ids = hass.states.async_entity_ids("number")
    assert len(number_ids) == 4


async def test_number_entity_value_and_set(mock_coordinator):
    """Number entities expose configured values and write integer updates."""
    device = _make_device()
    mock_coordinator.loads = {}
    mock_coordinator.assigned_thermostats = {}
    mock_coordinator.touch_displays = {device.id: {"backlight_brightness": 40}}
    mock_coordinator.async_set_touch_display = AsyncMock()

    desc = next(d for d in TOUCH_DISPLAY_NUMBERS if d.key == "backlight_brightness")
    entity = WiserTouchDisplayNumberEntity(mock_coordinator, device, desc)

    assert entity.unique_id == f"{device.id}_touch_display_backlight_brightness"
    assert entity.native_value == 40.0
    assert entity.native_unit_of_measurement == PERCENTAGE
    assert entity.mode == NumberMode.SLIDER

    await entity.async_set_native_value(75.0)
    mock_coordinator.async_set_touch_display.assert_awaited_once_with(
        device.id, {"backlight_brightness": 75}
    )

    mock_coordinator.touch_displays = {}
    assert entity.native_value is None


def test_number_descriptions_metadata():
    """Verify units and device classes of all touch display number descriptions."""
    by_key = {d.key: d for d in TOUCH_DISPLAY_NUMBERS}
    assert by_key["backlight_timeout"].native_unit_of_measurement == UnitOfTime.SECONDS
    assert by_key["backlight_timeout"].device_class == NumberDeviceClass.DURATION
    assert by_key["yellow_co2_warn_level"].native_unit_of_measurement == (
        UNIT_PARTS_PER_MILLION
    )
    assert by_key["yellow_co2_warn_level"].device_class == NumberDeviceClass.CO2
    assert by_key["red_co2_warn_level"].device_class == NumberDeviceClass.CO2
    assert DOMAIN == "wiser_by_feller"
