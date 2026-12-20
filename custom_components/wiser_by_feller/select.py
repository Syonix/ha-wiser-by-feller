"""Platform for select integration."""

from __future__ import annotations

from datetime import timedelta
import logging

from aiohttp import ClientError
from aiowiserbyfeller import HvacGroup, UnsuccessfulRequest
from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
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

OPERATION_HEATING_AND_COOLING = "heating_and_cooling"
OPERATION_HEATING_ONLY = "heating_only"
OPERATION_COOLING_ONLY = "cooling_only"

# Option -> excluded operation of the HVAC group configuration.
OPERATIONS: dict[str, str] = {
    OPERATION_HEATING_AND_COOLING: "",
    OPERATION_HEATING_ONLY: "cooling",
    OPERATION_COOLING_ONLY: "heating",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser select entities."""
    coordinator: WiserCoordinator = entry.runtime_data

    if coordinator.gateway is not None:
        # Polls on its own, so fetch its state before adding it.
        async_add_entities([WiserReleaseChannelEntity(coordinator)], True)

    entities: list[WiserHvacOperationEntity] = []
    for group_id, exclude in (coordinator.hvac_group_operations or {}).items():
        group = (coordinator.hvac_groups or {}).get(group_id)
        if group is None or group.thermostat_ref is None:
            continue
        if exclude not in OPERATIONS.values():
            _LOGGER.warning(
                "Unknown operation %r of HVAC group %s, skipping", exclude, group_id
            )
            continue
        entities.append(WiserHvacOperationEntity(coordinator, group))

    if entities:
        async_add_entities(entities)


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


class WiserHvacOperationEntity(CoordinatorEntity["WiserCoordinator"], SelectEntity):
    """Allowed operation (heating and/or cooling) of a HVAC group.

    Blocking heating or cooling is typically changed with the seasons, e.g.
    to prevent heating in summer.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "hvac_operation"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(OPERATIONS)

    def __init__(self, coordinator: WiserCoordinator, group: HvacGroup) -> None:
        """Set up the entity."""
        super().__init__(coordinator)
        assert group.thermostat_ref is not None
        self._group_id = group.id
        device_id = f"{group.thermostat_ref.unprefixed_address}_hvac_group"
        self._attr_unique_id = f"{device_id}_operation"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, device_id)})

    @property
    def current_option(self) -> str | None:
        """Return the selected operation."""
        exclude = (self.coordinator.hvac_group_operations or {}).get(self._group_id)
        return next(
            (option for option, value in OPERATIONS.items() if value == exclude),
            None,
        )

    async def async_select_option(self, option: str) -> None:
        """Change the allowed operation."""
        await self.coordinator.async_set_hvac_group_operation(
            self._group_id, OPERATIONS[option]
        )
