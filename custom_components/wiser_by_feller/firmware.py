"""Firmware deployment from Feller's IoT Hub to the µGateway and its devices.

The µGateway checks the IoT Hub for new firmware on its own, but not right
after it restarted. New firmware is downloaded and deployed to the devices
automatically, which can take hours. It can only be installed afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

from aiohttp import ClientError
from aiowiserbyfeller import UnsuccessfulRequest, WiserByFellerAPI
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

REQUEST_ERRORS = (ClientError, TimeoutError, UnsuccessfulRequest)

IDLE_INTERVAL = timedelta(hours=1)
# Shows deployed firmware soon after the deployment finishes.
DEPLOYING_INTERVAL = timedelta(minutes=5)

# Deployment time per firmware ID in minutes, as estimated by the µGateway web UI.
DEPLOY_MINUTES_GATEWAY = 5
DEPLOY_MINUTES_DISPLAY = 80
DEPLOY_MINUTES_OTHER = 35
DISPLAY_FW_ID = "0x9200"


def estimate_deploy_minutes(fw_ids: list[str], gateway_fw_id: str | None) -> int:
    """Estimate how long the µGateway takes to deploy firmware, like its web UI does."""
    minutes = 0
    for fw_id in fw_ids:
        if fw_id == gateway_fw_id:
            minutes += DEPLOY_MINUTES_GATEWAY
        elif fw_id == DISPLAY_FW_ID:
            minutes += DEPLOY_MINUTES_DISPLAY
        else:
            minutes += DEPLOY_MINUTES_OTHER
    return minutes


@dataclass(frozen=True)
class FirmwareDeployment:
    """Firmware the µGateway is deploying."""

    firmware: dict[str, str]  # FWID → version
    started: datetime | None
    estimated_minutes: int

    @property
    def estimated_end(self) -> datetime | None:
        """Return when the deployment is expected to be finished."""
        if self.started is None:
            return None
        return self.started + timedelta(minutes=self.estimated_minutes)


class WiserFirmwareDeploymentCoordinator(
    DataUpdateCoordinator[FirmwareDeployment | None]
):
    """Track the firmware deployment of a µGateway; None while idle."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        api: WiserByFellerAPI,
        gateway_fw_id: str | None,
    ) -> None:
        """Set up the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="Wiser firmware deployment",
            update_interval=IDLE_INTERVAL,
        )
        self._api = api
        self._gateway_fw_id = gateway_fw_id

    async def _async_update_data(self) -> FirmwareDeployment | None:
        """Read the deployment status and check for firmware after a restart."""
        try:
            status = await self._api.async_get_updates_status()
            if status.get("last_result") is None and not status.get(
                "update_in_progress"
            ):
                _LOGGER.debug("Triggering firmware update check on the µGateway")
                await self._api.async_trigger_updates_check()
                # Pick up the downloaded firmware list soon.
                self.update_interval = DEPLOYING_INTERVAL
                return None
        except REQUEST_ERRORS as err:
            raise UpdateFailed(f"Unable to read firmware update status: {err}") from err

        deployment = self._parse(status)
        self.update_interval = DEPLOYING_INTERVAL if deployment else IDLE_INTERVAL
        return deployment

    def _parse(self, status: dict[str, Any]) -> FirmwareDeployment | None:
        result = status.get("last_result")
        if not status.get("update_in_progress") or not isinstance(result, dict):
            return None

        # The IoT Hub writes firmware IDs without the 0x prefix the updater uses.
        firmware = {
            f"0x{fw['fw_id']}": fw["version"]
            for fw in result.get("available_updates") or []
            if isinstance(fw, dict) and "fw_id" in fw and "version" in fw
        }
        return FirmwareDeployment(
            firmware=firmware,
            started=_parse_gateway_time(result.get("start_time")),
            estimated_minutes=estimate_deploy_minutes(
                list(firmware), self._gateway_fw_id
            ),
        )


def _parse_gateway_time(value: str | None) -> datetime | None:
    """Parse a µGateway time like "2026-12-25 11:48:29".

    The µGateway uses local time without a zone; it is assumed to be the
    time zone of Home Assistant.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt_util.get_default_time_zone())
