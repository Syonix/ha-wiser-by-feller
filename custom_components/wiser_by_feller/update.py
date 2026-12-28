"""Platform for firmware update integration.

The µGateway checks Feller's IoT Hub for new firmware and deploys downloaded
images automatically, see firmware.py. Deployed images that are not yet installed
are reported with "new": true by /api/updater/deployed. Installing them
updates the µGateway and all devices on the K+ bus that share a firmware ID.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import re
import time
from typing import Any

from aiohttp import ClientError
from aiowiserbyfeller import UnsuccessfulRequest
from awesomeversion import AwesomeVersion, AwesomeVersionException
from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import slugify

from .const import DOMAIN
from .coordinator import WiserConfigEntry, WiserCoordinator
from .util import gateway_identifier

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1
SCAN_INTERVAL = timedelta(hours=1)
INSTALL_POLL_INTERVAL = 10  # seconds
INSTALL_TIMEOUT = 30 * 60  # seconds
MAX_RELEASE_SUMMARY_LENGTH = 255

REQUEST_ERRORS = (ClientError, TimeoutError, UnsuccessfulRequest)

CHANGELOG_URL = "https://github.com/Feller-AG/wiser-api/blob/main/CHANGELOG.md"
CHANGELOG_RAW_URL = (
    "https://raw.githubusercontent.com/Feller-AG/wiser-api/main/CHANGELOG.md"
)
CHANGELOG_SECTION = re.compile(r"^## +(\d+(?:\.\d+)+)\b.*$", re.MULTILINE)
CHANGELOG_RELEASE_NAME = re.compile(r"^- Release-Name: +(?P<name>\S.*)$", re.MULTILINE)


def _base_version(version: str) -> AwesomeVersion:
    """Return a µGateway version without its build suffix (6.0.51-0 → 6.0.51)."""
    return AwesomeVersion(version.split("-", 1)[0])


def parse_changelog(changelog: str, installed: str, latest: str) -> str | None:
    """Return the changelog sections after the installed up to the latest version.

    Feller does not publish an entry for every version, so all sections in
    the range are returned, newest first, with their headings one level down.
    """
    try:
        lower = _base_version(installed)
        upper = _base_version(latest)
    except AwesomeVersionException:
        return None

    matches = list(CHANGELOG_SECTION.finditer(changelog))
    sections = []
    for index, match in enumerate(matches):
        try:
            version = AwesomeVersion(match.group(1))
            if not lower < version <= upper:
                continue
        except AwesomeVersionException:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else None
        sections.append(_format_section(changelog[match.start() : end].strip()))

    return "\n\n".join(sections) or None


def _format_section(section: str) -> str:
    """Format a changelog section for the update dialog.

    The release name is shown as an info box and the headings are moved one
    level down.
    """
    section = CHANGELOG_RELEASE_NAME.sub(
        lambda m: f"> [!NOTE]\n> Release name: {m['name']}", section, count=1
    )
    return re.sub(r"^(#+) ", r"\1# ", section, flags=re.MULTILINE)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Wiser firmware update entity."""
    coordinator: WiserCoordinator = entry.runtime_data

    if coordinator.gateway is None:
        return

    # Not updated before adding: right after the µGateway restarted reading
    # the firmware can take half a minute, and the entity would be missing
    # from the update dialog that is still open until then.
    async_add_entities([WiserFirmwareUpdateEntity(coordinator)])


class WiserFirmwareUpdateEntity(UpdateEntity):
    """Firmware update of the µGateway and its connected devices."""

    _attr_has_entity_name = True
    _attr_translation_key = "firmware"
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_entity_category = EntityCategory.CONFIG
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
    )

    def __init__(self, coordinator: WiserCoordinator) -> None:
        """Set up the entity."""
        assert coordinator.gateway is not None
        self.coordinator = coordinator
        gateway = coordinator.gateway
        serial = gateway_identifier(coordinator)
        self._attr_unique_id = f"{slugify(serial, separator='_')}_firmware"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})
        # The µGateway runs its main firmware on the C block and a K+ bus
        # firmware on the A block. Only the main firmware is the version the
        # µGateway reports, so it is the one shown as installed/latest.
        self._gateway_fw_id = gateway.c.get("fw_id")
        self._gateway_bus_fw_id = gateway.a.get("fw_id")
        self._gateway_fw_ids = {self._gateway_fw_id, self._gateway_bus_fw_id}
        self._pending: list[dict[str, Any]] = []
        self._deploying = False
        self._release_notes: str | None = None
        self._updates_status: dict[str, Any] | None = None
        self._changelog: dict[tuple[str, str], str | None] = {}
        self._attr_release_url = CHANGELOG_URL

    async def async_added_to_hass(self) -> None:
        """Read the firmware state once the entity is added."""
        await super().async_added_to_hass()
        deployment = self.coordinator.firmware_deployment
        if deployment is not None:
            self._deploying = deployment.data is not None
            self.async_on_remove(
                deployment.async_add_listener(self._handle_deployment_update)
            )
        self.async_schedule_update_ha_state(force_refresh=True)

    @callback
    def _handle_deployment_update(self) -> None:
        """Read the firmware again once a deployment has finished."""
        deployment = self.coordinator.firmware_deployment
        deploying = deployment is not None and deployment.data is not None
        if self._deploying and not deploying:
            self.async_schedule_update_ha_state(force_refresh=True)
        self._deploying = deploying

    async def async_update(self) -> None:
        """Fetch installed and deployed firmware from the µGateway."""
        if self._attr_in_progress:
            return

        try:
            installed = await self.coordinator.api.async_get_updater_installed()
            deployed = await self.coordinator.api.async_get_updater_deployed()
            _LOGGER.debug("Installed firmware: %s, deployed: %s", installed, deployed)
        except REQUEST_ERRORS as err:
            if self._attr_available:
                _LOGGER.warning("Unable to fetch firmware update status: %s", err)
            self._attr_available = False
            return

        if not self._attr_available:
            _LOGGER.info("Firmware update status is available again")
        self._attr_available = True
        installed_by_id = {fw["FWID"]: fw["version"] for fw in installed}
        self._pending = [fw for fw in deployed if fw.get("new")]
        deployment = self.coordinator.firmware_deployment
        if deployment is not None and deployment.data is not None:
            # The µGateway deploys one firmware ID after the other. Offer the
            # update once all of it is deployed, so it is installed in one go.
            self._pending = []

        gateway_installed = installed_by_id.get(self._gateway_fw_id)
        if gateway_installed is None and self.coordinator.gateway_info is not None:
            gateway_installed = self.coordinator.gateway_info["sw"]

        gateway_pending = next(
            (
                fw["version"]
                for fw in self._pending
                if fw["FWID"] == self._gateway_fw_id
            ),
            None,
        )

        self._attr_installed_version = gateway_installed
        if gateway_pending is not None:
            self._attr_latest_version = gateway_pending
        elif self._pending:
            # Only device firmware is pending. The version string is not
            # comparable, so Home Assistant falls back to an inequality check
            # and reports the update as available.
            self._attr_latest_version = f"{gateway_installed} (device updates)"
        else:
            self._attr_latest_version = gateway_installed

        self._build_release_info(
            installed_by_id,
            any(fw["FWID"] in self._gateway_fw_ids for fw in self._pending),
        )

        try:
            status = await self.coordinator.api.async_get_updates_status()
            if isinstance(status, dict):
                self._updates_status = status
        except REQUEST_ERRORS as err:
            _LOGGER.debug("Unable to fetch updates status: %s", err)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose cloud update status metadata when available."""
        if not self._updates_status:
            return {}
        attrs: dict[str, Any] = {}
        for key in ("channel_summary", "installation_clearance"):
            if key in self._updates_status:
                attrs[key] = self._updates_status[key]
        return attrs

    def _build_release_info(
        self, installed_by_id: dict[str, str], gateway_pending: bool
    ) -> None:
        """Summarize the pending firmware and list it per component."""
        if not self._pending:
            self._attr_release_summary = None
            self._release_notes = None
            return

        rows = []
        device_count = 0
        # List the µGateway first, then the devices in deployment order.
        order = [self._gateway_fw_id, self._gateway_bus_fw_id]
        for fw in sorted(
            self._pending,
            key=lambda fw: (
                order.index(fw["FWID"]) if fw["FWID"] in order else len(order)
            ),
        ):
            fw_id = fw["FWID"]
            name, count = self._describe_fw_id(fw_id)
            if fw_id not in self._gateway_fw_ids:
                device_count += count
            current = installed_by_id.get(fw_id, "–")
            devices = str(count) if count else "–"
            rows.append(f"| {name} | {devices} | {current} | {fw['version']} |")

        targets = []
        if gateway_pending:
            targets.append("the **µGateway**")
        if device_count:
            noun = "device" if device_count == 1 else "devices"
            targets.append(f"**{device_count} {noun}**")
        target = " and ".join(targets) or "connected devices"

        summary = f"New firmware is ready to install for {target}."
        if gateway_pending:
            summary += " The µGateway restarts during the installation."
        self._attr_release_summary = summary[:MAX_RELEASE_SUMMARY_LENGTH]

        self._release_notes = "\n".join(
            [
                summary,
                "",
                "| Component | Devices | Installed | New |",
                "| --- | ---: | --- | --- |",
                *rows,
                "",
                "All listed firmware is installed together. Devices can be "
                "briefly unavailable while they update.",
            ]
        )

    async def async_release_notes(self) -> str | None:
        """Return the pending firmware per component and Feller's changelog."""
        if self._release_notes is None:
            return None

        changelog = await self._async_get_changelog()
        if changelog is None:
            return self._release_notes
        return f"{self._release_notes}\n\n---\n\n{changelog}"

    async def _async_get_changelog(self) -> str | None:
        """Fetch the µGateway changelog entries of the pending update."""
        installed = self._attr_installed_version
        latest = next(
            (
                fw["version"]
                for fw in self._pending
                if fw["FWID"] == self._gateway_fw_id
            ),
            None,
        )
        if installed is None or latest is None:
            return None

        key = (installed, latest)
        if key not in self._changelog:
            try:
                session = async_get_clientsession(self.hass)
                async with asyncio.timeout(10):
                    response = await session.get(CHANGELOG_RAW_URL)
                    response.raise_for_status()
                    text = await response.text()
            except (ClientError, TimeoutError) as err:
                _LOGGER.debug("Unable to fetch the µGateway changelog: %s", err)
                return None
            self._changelog[key] = parse_changelog(text, installed, latest)

        return self._changelog[key]

    def _describe_fw_id(self, fw_id: str) -> tuple[str, int]:
        """Return a module name and the number of devices with a firmware ID."""
        if fw_id == self._gateway_fw_id:
            return "µGateway", 1
        if fw_id == self._gateway_bus_fw_id:
            return "µGateway bus module", 1

        names: list[str] = []
        for device in (self.coordinator.devices or {}).values():
            if device.c.get("fw_id") == fw_id:
                names.append(device.c_name)
            elif device.a.get("fw_id") == fw_id:
                names.append(device.a_name)

        if not names:
            return fw_id, 0
        return max(set(names), key=names.count), len(names)

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install all deployed firmware and wait until it is finished."""
        fw_ids = [fw["FWID"] for fw in self._pending]
        if not fw_ids:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_firmware_update",
            )

        _LOGGER.debug("Installing firmware for %s", fw_ids)
        # The µGateway takes several seconds to answer the install request.
        self._attr_in_progress = True
        self.async_write_ha_state()

        try:
            try:
                response = await self.coordinator.api.async_install_firmware(fw_ids)
            except REQUEST_ERRORS as err:
                _LOGGER.debug("Firmware installation request failed: %r", err)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="firmware_install_failed",
                    translation_placeholders={"error": str(err)},
                ) from err

            _LOGGER.debug("Firmware installation started: %s", response)
            await self._async_wait_for_installation()
        finally:
            self._attr_in_progress = False

        await self.async_update()
        self.async_write_ha_state()

        # The µGateway reboots with new firmware, so reload to refresh the
        # device registry and feature checks that depend on its version.
        if self.coordinator.config_entry is not None:
            self.hass.config_entries.async_schedule_reload(
                self.coordinator.config_entry.entry_id
            )

    async def _async_wait_for_installation(self) -> None:
        """Poll until no device reports an installation in progress."""
        deadline = time.monotonic() + INSTALL_TIMEOUT

        while time.monotonic() < deadline:
            await asyncio.sleep(INSTALL_POLL_INTERVAL)
            try:
                installing = await self.coordinator.api.async_get_updater_installing()
            except REQUEST_ERRORS as err:
                # Expected while the µGateway reboots into its new firmware.
                _LOGGER.debug("Waiting for µGateway during firmware update: %s", err)
                continue

            _LOGGER.debug("Firmware installation status: %s", installing)
            if not installing:
                return

        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="firmware_install_timeout",
        )
