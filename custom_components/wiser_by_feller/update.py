"""Platform for firmware update integration.

The µGateway checks Feller's IoT Hub for new firmware on its own and deploys
downloaded images automatically. Deployed images that are not yet installed
are reported with "new": true by /api/updater/deployed. Installing them
updates the µGateway and all devices on the K+ bus that share a firmware ID.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import time
from typing import Any

from aiohttp import ClientError
from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import slugify

from .const import DOMAIN
from .coordinator import WiserCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1
SCAN_INTERVAL = timedelta(hours=1)
INSTALL_POLL_INTERVAL = 10  # seconds
INSTALL_TIMEOUT = 30 * 60  # seconds
MAX_RELEASE_SUMMARY_LENGTH = 255

REQUEST_ERRORS = (ClientError, TimeoutError, UnsuccessfulRequest)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Wiser firmware update entity."""
    coordinator: WiserCoordinator = entry.runtime_data

    if coordinator.gateway is None:
        return

    async_add_entities([WiserFirmwareUpdateEntity(coordinator)], True)


class WiserFirmwareUpdateEntity(UpdateEntity):
    """Firmware update of the µGateway and its connected devices."""

    _attr_has_entity_name = True
    _attr_translation_key = "firmware"
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_entity_category = EntityCategory.CONFIG
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
    )

    def __init__(self, coordinator: WiserCoordinator) -> None:
        """Set up the entity."""
        assert coordinator.gateway is not None
        self.coordinator = coordinator
        gateway = coordinator.gateway
        serial = gateway.combined_serial_number
        self._attr_unique_id = f"{slugify(serial, separator='_')}_firmware"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})
        self._gateway_fw_ids = {gateway.c.get("fw_id"), gateway.a.get("fw_id")}
        self._pending: list[dict[str, Any]] = []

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

        self._attr_available = True
        installed_by_id = {fw["FWID"]: fw["version"] for fw in installed}
        self._pending = [fw for fw in deployed if fw.get("new")]

        gateway_installed = next(
            (v for k, v in installed_by_id.items() if k in self._gateway_fw_ids),
            None,
        )
        if gateway_installed is None and self.coordinator.gateway_info is not None:
            gateway_installed = self.coordinator.gateway_info["sw"]

        gateway_pending = next(
            (
                fw["version"]
                for fw in self._pending
                if fw["FWID"] in self._gateway_fw_ids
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

        self._attr_release_summary = self._build_release_summary(installed_by_id)

    def _build_release_summary(self, installed_by_id: dict[str, str]) -> str | None:
        """List the pending firmware per component."""
        if not self._pending:
            return None

        lines = []
        for fw in self._pending:
            fw_id = fw["FWID"]
            name, count = self._describe_fw_id(fw_id)
            label = name if count <= 1 else f"{name} ({count}×)"
            current = installed_by_id.get(fw_id, "?")
            lines.append(f"{label}: {current} → {fw['version']}")

        summary = "\n".join(lines)
        if len(summary) > MAX_RELEASE_SUMMARY_LENGTH:
            summary = summary[: MAX_RELEASE_SUMMARY_LENGTH - 1] + "…"
        return summary

    def _describe_fw_id(self, fw_id: str) -> tuple[str, int]:
        """Return a module name and the number of devices with a firmware ID."""
        if fw_id in self._gateway_fw_ids:
            return "µGateway", 1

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
        self._attr_in_progress = True
        self.async_write_ha_state()

        try:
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
