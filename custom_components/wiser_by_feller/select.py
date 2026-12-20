"""Platform for select integration."""

from __future__ import annotations

from datetime import timedelta
import logging

from aiohttp import ClientError
from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.components.select import SelectEntity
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

REQUEST_ERRORS = (ClientError, TimeoutError, UnsuccessfulRequest)

CHANNEL_OFFICIAL = "official"
CHANNEL_PREVIEW = "preview"

# Option -> target_name of /api/nubes/updates/channel (None is official).
CHANNELS: dict[str, str | None] = {
    CHANNEL_OFFICIAL: None,
    CHANNEL_PREVIEW: "PREVIEW",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser select entities."""
    coordinator: WiserCoordinator = entry.runtime_data

    if coordinator.gateway is None:
        return

    async_add_entities([WiserReleaseChannelEntity(coordinator)], True)


class WiserReleaseChannelEntity(SelectEntity):
    """Firmware release channel of the µGateway installation."""

    _attr_has_entity_name = True
    _attr_translation_key = "release_channel"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(CHANNELS)

    def __init__(self, coordinator: WiserCoordinator) -> None:
        """Set up the entity."""
        assert coordinator.gateway is not None
        self.coordinator = coordinator
        serial = coordinator.gateway.combined_serial_number
        self._attr_unique_id = f"{slugify(serial, separator='_')}_release_channel"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    async def async_update(self) -> None:
        """Fetch the release channel from the µGateway."""
        try:
            target = await self.coordinator.api.async_get_updates_channel()
        except REQUEST_ERRORS as err:
            if self._attr_available:
                _LOGGER.warning("Unable to fetch firmware release channel: %s", err)
            self._attr_available = False
            return

        self._attr_available = True
        self._attr_current_option = next(
            (option for option, name in CHANNELS.items() if name == target), None
        )
        if self._attr_current_option is None:
            _LOGGER.warning("Unknown firmware release channel: %s", target)

    async def async_select_option(self, option: str) -> None:
        """Change the release channel."""
        try:
            await self.coordinator.api.async_set_updates_channel(CHANNELS[option])
        except REQUEST_ERRORS as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="release_channel_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        self._attr_current_option = option
        self.async_write_ha_state()
