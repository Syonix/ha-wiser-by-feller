"""Tests for the touch display settings."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.entity import device_identifier
from custom_components.wiser_by_feller.number import (
    TOUCH_DISPLAY_NUMBERS,
    WiserTouchDisplayNumberEntity,
)
from custom_components.wiser_by_feller.switch import WiserTouchDisplaySwitchEntity

TOUCH_ID = "00031000"
SWITCH_ID = "00004d7a"
CONFIG_ID = 4294976294

TOUCH_DISPLAY = {
    "backlight_brightness": 80,
    "backlight_timeout": 300,
    "touch_lock": False,
}


def _make_device(device_id: str, fw_id: str) -> MagicMock:
    device = MagicMock()
    device.id = device_id
    device.c = {"fw_id": fw_id}
    return device


@pytest.fixture
def api():
    """Return a mocked API with one touch display."""
    api = AsyncMock()
    api.async_get_device_config = AsyncMock(
        return_value={"id": CONFIG_ID, "touch_display": TOUCH_DISPLAY}
    )
    api.async_set_device_touch_display_config = AsyncMock(
        return_value={**TOUCH_DISPLAY, "touch_lock": True}
    )
    return api


@pytest.fixture
def coordinator(hass, api):
    """Return a WiserCoordinator with a touch display and a regular device."""
    with patch("custom_components.wiser_by_feller.coordinator.Websocket"):
        coord = WiserCoordinator(hass, api, "192.168.1.100", "token", {})
    coord._devices = {
        TOUCH_ID: _make_device(TOUCH_ID, "0x9200"),  # hw type 0x09
        SWITCH_ID: _make_device(SWITCH_ID, "0x8402"),
    }
    coord._loads = {}
    coord.async_set_updated_data = MagicMock()
    return coord


async def test_update_touch_displays(coordinator, api):
    """Only touch display fronts are read, and the config is discarded."""
    await coordinator.async_update_touch_displays()

    assert coordinator.touch_displays == {TOUCH_ID: TOUCH_DISPLAY}
    api.async_get_device_config.assert_awaited_once_with(TOUCH_ID)
    api.async_discard_device_config.assert_awaited_once_with(CONFIG_ID)


async def test_update_touch_displays_skips_failing_device(coordinator, api):
    """A device that cannot be read is skipped."""
    api.async_get_device_config.side_effect = UnsuccessfulRequest("timeout")

    await coordinator.async_update_touch_displays()

    assert coordinator.touch_displays == {}


async def test_set_touch_display(coordinator, api):
    """Changes are patched, applied and cached."""
    await coordinator.async_update_touch_displays()

    await coordinator.async_set_touch_display(TOUCH_ID, {"touch_lock": True})

    api.async_set_device_touch_display_config.assert_awaited_once_with(
        CONFIG_ID, {"touch_lock": True}
    )
    api.async_apply_device_config.assert_awaited_once_with(CONFIG_ID)
    assert coordinator.touch_displays[TOUCH_ID]["touch_lock"] is True
    coordinator.async_set_updated_data.assert_called_once()


async def test_set_touch_display_refused(coordinator, api):
    """A refused change discards the config and raises an error."""
    await coordinator.async_update_touch_displays()
    api.async_discard_device_config.reset_mock()
    api.async_set_device_touch_display_config.side_effect = UnsuccessfulRequest(
        "out of range"
    )

    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_touch_display(TOUCH_ID, {"backlight_timeout": -1})

    api.async_apply_device_config.assert_not_awaited()
    api.async_discard_device_config.assert_awaited_once_with(CONFIG_ID)
    assert coordinator.touch_displays[TOUCH_ID]["backlight_timeout"] == 300


def test_device_identifier():
    """Entities attach to the Home Assistant device representing the device."""
    coord = MagicMock(spec=WiserCoordinator)
    coord.assigned_thermostats = {}
    coord.loads = {}
    device = _make_device(TOUCH_ID, "0x9200")

    assert device_identifier(coord, device) == TOUCH_ID

    load = MagicMock(device=TOUCH_ID, channel=1)
    coord.loads = {1: load}
    assert device_identifier(coord, device) == f"{TOUCH_ID}_1"

    coord.assigned_thermostats = {TOUCH_ID: 5}
    assert device_identifier(coord, device) == f"{TOUCH_ID}_hvac_group"


async def test_touch_display_entities(coordinator, api):
    """Number and switch entities read and write their setting."""
    await coordinator.async_update_touch_displays()
    coordinator.assigned_thermostats.clear()
    device = coordinator.devices[TOUCH_ID]
    brightness = next(
        d for d in TOUCH_DISPLAY_NUMBERS if d.key == "backlight_brightness"
    )

    number = WiserTouchDisplayNumberEntity(coordinator, device, brightness)
    switch = WiserTouchDisplaySwitchEntity(coordinator, device, "touch_lock")

    assert number.unique_id == f"{TOUCH_ID}_touch_display_backlight_brightness"
    assert number.device_info["identifiers"] == {(DOMAIN, TOUCH_ID)}
    assert number.native_value == 80
    assert switch.is_on is False

    await number.async_set_native_value(40.0)
    api.async_set_device_touch_display_config.assert_awaited_with(
        CONFIG_ID, {"backlight_brightness": 40}
    )

    await switch.async_turn_on()
    assert switch.is_on is True
