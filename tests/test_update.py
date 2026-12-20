"""Tests for the firmware update entity."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.update import WiserFirmwareUpdateEntity

GATEWAY_FWID = "0x8694"

# Captured from a µGateway running 6.0.49-0 with 6.0.51-0 deployed.
INSTALLED = [
    {"FWID": "0x0200", "FWVersion": "0x20802000", "version": "2.8.2-0"},
    {"FWID": GATEWAY_FWID, "FWVersion": "0x60049000", "version": "6.0.49-0"},
]
DEPLOYED = [
    {
        "new": True,
        "error_status": "deployed",
        "version": "2.9.0-0",
        "FWVersion": "0x20900000",
        "FWID": "0x0200",
    },
    {
        "new": True,
        "error_status": "deployed",
        "version": "6.0.51-0",
        "FWVersion": "0x60051000",
        "FWID": GATEWAY_FWID,
    },
]


def _make_device(fw_id: str, name: str) -> MagicMock:
    device = MagicMock()
    device.c = {"fw_id": fw_id}
    device.a = {"fw_id": "0x0000"}
    device.c_name = name
    device.a_name = "Actuator"
    return device


def _make_coordinator(installed=INSTALLED, deployed=DEPLOYED) -> MagicMock:
    coord = MagicMock(spec=WiserCoordinator)
    gateway = MagicMock()
    gateway.combined_serial_number = "018634_B_000342"
    gateway.c = {"fw_id": GATEWAY_FWID}
    gateway.a = {"fw_id": "0x0000"}
    coord.gateway = gateway
    coord.gateway_info = {"sw": "6.0.49-0"}
    coord.devices = {
        "1": _make_device("0x0200", "Druckschalter"),
        "2": _make_device("0x0200", "Druckschalter"),
    }
    coord.config_entry = MagicMock(entry_id="entry")
    coord.api = MagicMock()
    coord.api.async_get_updater_installed = AsyncMock(return_value=installed)
    coord.api.async_get_updater_deployed = AsyncMock(return_value=deployed)
    coord.api.async_install_firmware = AsyncMock()
    coord.api.async_get_updater_installing = AsyncMock(return_value=[])
    return coord


async def test_update_reports_pending_gateway_firmware():
    """Pending gateway firmware is reported as the latest version."""
    entity = WiserFirmwareUpdateEntity(_make_coordinator())

    await entity.async_update()

    assert entity.unique_id == "018634_b_000342_firmware"
    assert entity.available is True
    assert entity.installed_version == "6.0.49-0"
    assert entity.latest_version == "6.0.51-0"
    assert entity.release_summary == (
        "Druckschalter (2×): 2.8.2-0 → 2.9.0-0\nµGateway: 6.0.49-0 → 6.0.51-0"
    )


async def test_update_without_pending_firmware():
    """Without new deployed firmware the entity is up to date."""
    deployed = [{**fw, "new": False} for fw in DEPLOYED]
    entity = WiserFirmwareUpdateEntity(_make_coordinator(deployed=deployed))

    await entity.async_update()

    assert entity.installed_version == "6.0.49-0"
    assert entity.latest_version == "6.0.49-0"
    assert entity.release_summary is None


async def test_update_with_device_firmware_only():
    """Pending device firmware alone still marks an update as available."""
    entity = WiserFirmwareUpdateEntity(_make_coordinator(deployed=DEPLOYED[:1]))

    await entity.async_update()

    assert entity.installed_version == "6.0.49-0"
    assert entity.latest_version == "6.0.49-0 (device updates)"


async def test_update_unavailable_on_error():
    """Request errors mark the entity unavailable."""
    coord = _make_coordinator()
    coord.api.async_get_updater_installed.side_effect = UnsuccessfulRequest("x")
    entity = WiserFirmwareUpdateEntity(coord)

    await entity.async_update()

    assert entity.available is False


async def test_install_installs_pending_fw_ids():
    """Install triggers all pending FWIDs and waits for completion."""
    coord = _make_coordinator()
    coord.api.async_get_updater_installing.side_effect = [
        UnsuccessfulRequest("rebooting"),
        [{"FWID": "0x0200"}],
        [],
    ]
    entity = WiserFirmwareUpdateEntity(coord)
    entity.hass = MagicMock()
    entity.async_write_ha_state = MagicMock()
    await entity.async_update()

    with patch("custom_components.wiser_by_feller.update.asyncio.sleep", AsyncMock()):
        await entity.async_install(None, False)

    coord.api.async_install_firmware.assert_awaited_once_with(["0x0200", GATEWAY_FWID])
    assert coord.api.async_get_updater_installing.await_count == 3
    assert entity.in_progress is False
    entity.hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


async def test_install_without_pending_raises():
    """Installing with nothing deployed raises an error."""
    entity = WiserFirmwareUpdateEntity(_make_coordinator(deployed=[]))
    await entity.async_update()

    with pytest.raises(HomeAssistantError):
        await entity.async_install(None, False)


async def test_install_refused_raises():
    """A refused install request raises an error."""
    coord = _make_coordinator()
    coord.api.async_install_firmware.side_effect = UnsuccessfulRequest("denied")
    entity = WiserFirmwareUpdateEntity(coord)
    await entity.async_update()

    with pytest.raises(HomeAssistantError):
        await entity.async_install(None, False)

    assert entity.in_progress is False
