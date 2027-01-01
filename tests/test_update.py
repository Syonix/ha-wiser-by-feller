"""Tests for the firmware update entity."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.update import (
    CHANGELOG_URL,
    WiserFirmwareUpdateEntity,
    parse_changelog,
)

GATEWAY_FWID = "0x8694"
GATEWAY_BUS_FWID = "0x0100"

# Captured from a µGateway running 6.0.49-0 with 6.0.51-0 deployed.
INSTALLED = [
    {"FWID": "0x0200", "FWVersion": "0x20802000", "version": "2.8.2-0"},
    {"FWID": GATEWAY_BUS_FWID, "FWVersion": "0x20802000", "version": "2.8.2-0"},
    {"FWID": GATEWAY_FWID, "FWVersion": "0x60049000", "version": "6.0.49-0"},
]
DEPLOYED = [
    {
        "new": True,
        "error_status": "deployed",
        "version": "2.9.0-0",
        "FWVersion": "0x20900000",
        "FWID": GATEWAY_BUS_FWID,
    },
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
    gateway.a = {"fw_id": GATEWAY_BUS_FWID}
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
    coord.api.async_get_updates_status = AsyncMock(return_value={})
    coord.api.async_install_firmware = AsyncMock()
    coord.api.async_get_updater_installing = AsyncMock(return_value=[])
    coord.firmware_deployment = None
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
        "New firmware is ready to install for the **µGateway** and **2 devices**."
        " The µGateway restarts during the installation."
    )
    with patch(
        "custom_components.wiser_by_feller.update.WiserFirmwareUpdateEntity._async_get_changelog",
        AsyncMock(return_value=None),
    ):
        notes = await entity.async_release_notes()
    assert entity.release_url == CHANGELOG_URL
    assert "| µGateway | 1 | 6.0.49-0 | 6.0.51-0 |" in notes
    assert "| µGateway bus module | 1 | 2.8.2-0 | 2.9.0-0 |" in notes
    assert notes.index("µGateway |") < notes.index("µGateway bus module |")
    assert "| Druckschalter | 2 | 2.8.2-0 | 2.9.0-0 |" in notes
    assert notes.index("µGateway |") < notes.index("Druckschalter |")


async def test_update_without_pending_firmware():
    """Without new deployed firmware the entity is up to date."""
    deployed = [{**fw, "new": False} for fw in DEPLOYED]
    entity = WiserFirmwareUpdateEntity(_make_coordinator(deployed=deployed))

    await entity.async_update()

    assert entity.installed_version == "6.0.49-0"
    assert entity.latest_version == "6.0.49-0"
    assert entity.release_summary is None
    assert await entity.async_release_notes() is None


async def test_update_with_device_firmware_only():
    """Pending device firmware alone still marks an update as available."""
    entity = WiserFirmwareUpdateEntity(_make_coordinator(deployed=[DEPLOYED[1]]))

    await entity.async_update()

    assert entity.release_summary == (
        "New firmware is ready to install for **2 devices**."
    )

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

    coord.api.async_install_firmware.assert_awaited_once_with(
        [GATEWAY_BUS_FWID, "0x0200", GATEWAY_FWID]
    )
    assert coord.api.async_get_updater_installing.await_count == 3
    assert entity.in_progress is False
    entity.hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


async def test_install_shows_progress_during_request():
    """The install shows as in progress while the µGateway answers the request."""
    coord = _make_coordinator()
    entity = WiserFirmwareUpdateEntity(coord)
    entity.hass = MagicMock()
    entity.async_write_ha_state = MagicMock()
    await entity.async_update()

    in_progress_during_request = None

    async def install(fw_ids):
        nonlocal in_progress_during_request
        in_progress_during_request = entity.in_progress

    coord.api.async_install_firmware.side_effect = install
    with patch("custom_components.wiser_by_feller.update.asyncio.sleep", AsyncMock()):
        await entity.async_install(None, False)

    assert in_progress_during_request is True
    assert entity.in_progress is False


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
    entity.async_write_ha_state = MagicMock()
    await entity.async_update()

    with pytest.raises(HomeAssistantError):
        await entity.async_install(None, False)

    assert entity.in_progress is False


CHANGELOG = """# Changelog

## 6.0.51 (2026-12-07)

- Release-Name:  **More Than You Know**

### Features and Enhancements

- Added `co2_wakeup`

## 6.0.50 (2026-11-23)

### Bug Fixes

- Fixed cron jobs

## 6.0.49 (2026-11-03)

- Added motor protection
"""


def test_parse_changelog_returns_versions_in_range():
    """All entries after the installed up to the latest version are returned."""
    notes = parse_changelog(CHANGELOG, "6.0.49-0", "6.0.51-0")

    assert notes.startswith("### 6.0.51 (2026-12-07)\n")
    assert "> [!NOTE]\n> Release name: **More Than You Know**" in notes
    assert "Release-Name" not in notes
    assert "#### Features and Enhancements" in notes
    assert "### 6.0.50 (2026-11-23)\n" in notes
    assert "Fixed cron jobs" in notes
    assert "6.0.49" not in notes


def test_parse_changelog_keeps_other_formats():
    """Headings and release names in another format are kept as they are."""
    changelog = (
        "## 6.0.52 - December\n\n- Release name: Other\n\n### Bug Fixes\n\n- Fix"
    )

    notes = parse_changelog(changelog, "6.0.51-0", "6.0.52-0")

    assert notes == (
        "### 6.0.52 - December\n\n- Release name: Other\n\n#### Bug Fixes\n\n- Fix"
    )


def test_parse_changelog_without_entry():
    """Versions without a changelog entry return nothing."""
    assert parse_changelog(CHANGELOG, "6.0.51-0", "6.0.52-0") is None
    assert parse_changelog(CHANGELOG, "unknown", "6.0.52-0") is None


async def test_release_notes_include_changelog(hass, aioclient_mock):
    """The changelog of the pending µGateway version is appended once."""
    aioclient_mock.get(
        "https://raw.githubusercontent.com/Feller-AG/wiser-api/main/CHANGELOG.md",
        text=CHANGELOG,
    )
    entity = WiserFirmwareUpdateEntity(_make_coordinator())
    entity.hass = hass
    await entity.async_update()

    notes = await entity.async_release_notes()
    await entity.async_release_notes()

    assert "| µGateway | 1 | 6.0.49-0 | 6.0.51-0 |" in notes
    assert "### 6.0.51 (2026-12-07)" in notes
    assert aioclient_mock.call_count == 1


async def test_release_notes_without_changelog(hass, aioclient_mock):
    """The table is still shown if the changelog cannot be fetched."""
    aioclient_mock.get(
        "https://raw.githubusercontent.com/Feller-AG/wiser-api/main/CHANGELOG.md",
        status=500,
    )
    entity = WiserFirmwareUpdateEntity(_make_coordinator())
    entity.hass = hass
    await entity.async_update()

    notes = await entity.async_release_notes()

    assert "| µGateway | 1 | 6.0.49-0 | 6.0.51-0 |" in notes
    assert "\n---\n" not in notes


async def test_added_entity_reads_firmware_in_background():
    """The firmware is read after adding, without blocking the setup."""
    entity = WiserFirmwareUpdateEntity(_make_coordinator())
    entity.hass = MagicMock()
    entity.async_schedule_update_ha_state = MagicMock()

    with patch(
        "homeassistant.components.update.UpdateEntity.async_added_to_hass",
        AsyncMock(),
    ):
        await entity.async_added_to_hass()

    entity.async_schedule_update_ha_state.assert_called_once_with(force_refresh=True)


async def test_update_reads_firmware_when_deployment_finishes():
    """When the deployment finishes, the deployed firmware is read again."""
    coord = _make_coordinator()
    deployment = MagicMock()
    deployment.data = object()
    coord.firmware_deployment = deployment
    entity = WiserFirmwareUpdateEntity(coord)
    entity.hass = MagicMock()
    entity.async_schedule_update_ha_state = MagicMock()
    entity.async_on_remove = MagicMock()

    with patch("homeassistant.components.update.UpdateEntity.async_added_to_hass"):
        await entity.async_added_to_hass()
    listener = deployment.async_add_listener.call_args.args[0]
    entity.async_schedule_update_ha_state.reset_mock()

    listener()  # still deploying
    entity.async_schedule_update_ha_state.assert_not_called()

    deployment.data = None
    listener()  # finished
    entity.async_schedule_update_ha_state.assert_called_once_with(force_refresh=True)


async def test_update_waits_for_deployment():
    """Firmware deployed while the deployment is still running is not offered."""
    coord = _make_coordinator()
    coord.firmware_deployment = MagicMock(data=object())
    entity = WiserFirmwareUpdateEntity(coord)

    await entity.async_update()

    assert entity.latest_version == entity.installed_version
    assert entity.release_summary is None


async def test_update_logs_recovery_info(caplog):
    """Transitioning from unavailable back to available logs an INFO message."""
    coord = _make_coordinator()
    coord.api.async_get_updater_installed.side_effect = TimeoutError("down")
    entity = WiserFirmwareUpdateEntity(coord)

    with caplog.at_level("INFO"):
        await entity.async_update()
        assert entity.available is False
        coord.api.async_get_updater_installed.side_effect = None
        await entity.async_update()

    assert entity.available is True
    assert any("available again" in r.message for r in caplog.records)


async def test_update_exposes_status_attributes():
    """Update entity exposes channel_summary and installation_clearance attrs."""
    coord = _make_coordinator()
    coord.api.async_get_updates_status = AsyncMock(
        return_value={
            "update_in_progress": False,
            "channel_summary": "PREVIEW",
            "installation_clearance": True,
        }
    )
    entity = WiserFirmwareUpdateEntity(coord)
    await entity.async_update()

    assert entity.extra_state_attributes == {
        "channel_summary": "PREVIEW",
        "installation_clearance": True,
    }
