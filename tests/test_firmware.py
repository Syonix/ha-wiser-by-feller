"""Tests for the firmware deployment coordinator and sensor."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.firmware import (
    DEPLOYING_INTERVAL,
    IDLE_INTERVAL,
    WiserFirmwareDeploymentCoordinator,
    estimate_deploy_minutes,
)
from custom_components.wiser_by_feller.sensor import WiserFirmwareDeploymentEntity

GATEWAY_FWID = "0x8694"

# Captured from a µGateway deploying 6.0.51-0 from the IoT Hub.
DEPLOYING_STATUS = {
    "update_in_progress": True,
    "installation_clearance": False,
    "last_result": {
        "start_time": "2026-12-25 11:48:29",
        "end_time": None,
        "status": None,
        "message": None,
        "available_updates": [
            {"fw_id": "0100", "version": "2.9.0-0"},
            {"fw_id": "0210", "version": "2.9.0-0"},
            {"fw_id": "8694", "version": "6.0.51-0"},
            {"fw_id": "9200", "version": "2.9.0-0"},
        ],
    },
}
IDLE_STATUS = {
    "update_in_progress": False,
    "installation_clearance": False,
    "last_result": {"status": "success", "available_updates": []},
}
RESTARTED_STATUS = {
    "update_in_progress": False,
    "installation_clearance": False,
    "last_result": None,
}


def _make(hass: HomeAssistant, status) -> WiserFirmwareDeploymentCoordinator:
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    api = MagicMock()
    if isinstance(status, Exception):
        api.async_get_updates_status = AsyncMock(side_effect=status)
    else:
        api.async_get_updates_status = AsyncMock(return_value=status)
    api.async_trigger_updates_check = AsyncMock()
    return WiserFirmwareDeploymentCoordinator(hass, entry, api, GATEWAY_FWID)


def test_estimate_deploy_minutes():
    """The estimate follows the µGateway web UI: 5, 80 and 35 minutes."""
    assert estimate_deploy_minutes(["0x8694", "0x9200", "0x0100"], "0x8694") == 120


async def test_deploying(hass: HomeAssistant):
    """A running deployment lists the firmware with the estimated end."""
    coordinator = _make(hass, DEPLOYING_STATUS)

    await coordinator.async_refresh()

    deployment = coordinator.data
    assert deployment.firmware == {
        "0x0100": "2.9.0-0",
        "0x0210": "2.9.0-0",
        "0x8694": "6.0.51-0",
        "0x9200": "2.9.0-0",
    }
    assert deployment.estimated_minutes == 155
    tz = dt_util.get_default_time_zone()
    assert deployment.started == datetime(2026, 12, 25, 11, 48, 29, tzinfo=tz)
    assert deployment.estimated_end == datetime(2026, 12, 25, 14, 23, 29, tzinfo=tz)
    assert coordinator.update_interval == DEPLOYING_INTERVAL
    coordinator._api.async_trigger_updates_check.assert_not_awaited()


async def test_idle(hass: HomeAssistant):
    """Without a running deployment the status is polled hourly."""
    coordinator = _make(hass, IDLE_STATUS)

    await coordinator.async_refresh()

    assert coordinator.data is None
    assert coordinator.update_interval == IDLE_INTERVAL
    coordinator._api.async_trigger_updates_check.assert_not_awaited()


async def test_triggers_check_after_restart(hass: HomeAssistant):
    """Without a check since the µGateway restarted, one is triggered."""
    coordinator = _make(hass, RESTARTED_STATUS)

    await coordinator.async_refresh()

    coordinator._api.async_trigger_updates_check.assert_awaited_once()
    assert coordinator.data is None
    assert coordinator.update_interval == DEPLOYING_INTERVAL


async def test_unsupported(hass: HomeAssistant):
    """A µGateway without the update status endpoint fails the refresh."""
    coordinator = _make(hass, UnsuccessfulRequest("404"))

    await coordinator.async_refresh()

    assert coordinator.last_update_success is False


@pytest.mark.parametrize(
    ("status", "state"),
    [(DEPLOYING_STATUS, "deploying"), (IDLE_STATUS, "idle")],
)
async def test_sensor(hass: HomeAssistant, status, state):
    """The sensor shows whether firmware is deployed, and until when."""
    deployment = _make(hass, status)
    await deployment.async_refresh()
    coordinator = MagicMock()
    coordinator.gateway.combined_serial_number = "018644_B_001366"

    entity = WiserFirmwareDeploymentEntity(coordinator, deployment)

    assert entity.unique_id == "018644_b_001366_firmware_deployment"
    assert entity.native_value == state
    attributes = entity.extra_state_attributes
    if state == "idle":
        assert attributes is None
    else:
        assert attributes["estimated_duration_minutes"] == 155
        assert attributes["firmware"]["0x8694"] == "6.0.51-0"
