"""Platform for select integration."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
import logging

from aiohttp import ClientError, ClientResponseError
from aiowiserbyfeller import HvacGroup, UnsuccessfulRequest
from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import DOMAIN
from .coordinator import WiserConfigEntry, WiserCoordinator
from .util import gateway_identifier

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

# The Feller cloud can also assign named official channels, e.g. "SELL_2_3_0".
# The µGateway's own web interface detects them by this substring as well.
OFFICIAL_CHANNEL_MARKER = "SELL"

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
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser select entities."""
    coordinator: WiserCoordinator = entry.runtime_data

    if coordinator.gateway is not None:
        if await _async_supports_release_channel(coordinator):
            # Polls on its own, so fetch its state before adding it.
            async_add_entities([WiserReleaseChannelEntity(coordinator)], True)
        else:
            _async_remove_release_channel_entity(hass, coordinator)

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


async def _async_supports_release_channel(coordinator: WiserCoordinator) -> bool:
    """Return False if the µGateway has no release channels, like Gen A ones.

    Other errors keep the entity, which then shows as unavailable.
    """
    try:
        await coordinator.api.async_get_updates_channel()
    except ClientResponseError as err:
        if err.status == HTTPStatus.NOT_FOUND:
            _LOGGER.debug("µGateway does not support firmware release channels")
            return False
    except REQUEST_ERRORS:
        pass
    return True


def _release_channel_option(target: str | None) -> str | None:
    """Return the select option of a target name, None if it is unknown."""
    if target is not None and OFFICIAL_CHANNEL_MARKER in target:
        return CHANNEL_OFFICIAL
    return next((option for option, name in CHANNELS.items() if name == target), None)


def _release_channel_unique_id(coordinator: WiserCoordinator) -> str:
    serial = gateway_identifier(coordinator)
    return f"{slugify(serial, separator='_')}_release_channel"


def _async_remove_release_channel_entity(
    hass: HomeAssistant, coordinator: WiserCoordinator
) -> None:
    """Remove the select created by versions that did not check for support."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "select", DOMAIN, _release_channel_unique_id(coordinator)
    )
    if entity_id is not None:
        registry.async_remove(entity_id)


class WiserReleaseChannelEntity(SelectEntity):
    """Firmware release channel of the µGateway installation."""

    _attr_has_entity_name = True
    _attr_translation_key = "release_channel"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(CHANNELS)

    def __init__(self, coordinator: WiserCoordinator) -> None:
        """Set up the entity."""
        self.coordinator = coordinator
        self._unknown_target: str | None = None
        serial = gateway_identifier(coordinator)
        self._attr_unique_id = _release_channel_unique_id(coordinator)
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

        if not self._attr_available:
            _LOGGER.info("Firmware release channel is available again")
        self._attr_available = True
        self._set_target(target)

    def _set_target(self, target: str | None) -> None:
        """Set the state from a target name."""
        self._attr_current_option = _release_channel_option(target)
        # Several target names map to the official option, so expose the actual one.
        self._attr_extra_state_attributes = {"target_name": target}
        unknown_target = target if self._attr_current_option is None else None
        if unknown_target is not None and unknown_target != self._unknown_target:
            _LOGGER.warning("Unknown firmware release channel: %s", target)
        self._unknown_target = unknown_target

    async def async_select_option(self, option: str) -> None:
        """Change the release channel.

        If the option is already active, nothing is written, as this would replace
        a named official channel. The state is only polled hourly, so check first.
        """
        try:
            target = await self.coordinator.api.async_get_updates_channel()
            if _release_channel_option(target) != option:
                target = CHANNELS[option]
                await self.coordinator.api.async_set_updates_channel(target)
        except REQUEST_ERRORS as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="release_channel_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        self._set_target(target)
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
