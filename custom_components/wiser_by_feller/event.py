"""Platform for button event entities."""

from __future__ import annotations

from collections.abc import Callable
import logging
from typing import Any

from aiowiserbyfeller import Button
from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import device_identifier
from .util import gateway_identifier

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)

BUTTON_EVENT_TYPES = ["click", "press", "release", "long_press"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser managed button event entities."""
    coordinator: WiserCoordinator = entry.runtime_data
    buttons = coordinator.managed_buttons or {}
    if not buttons:
        return

    entities = [
        WiserButtonEventEntity(coordinator, button)
        for button in buttons.values()
        if button.id is not None
    ]
    if entities:
        async_add_entities(entities)


class WiserButtonEventEntity(CoordinatorEntity["WiserCoordinator"], EventEntity):
    """Event entity for a managed Wiser physical button."""

    _attr_has_entity_name = True
    _attr_device_class = EventDeviceClass.BUTTON
    _attr_event_types = BUTTON_EVENT_TYPES
    _attr_translation_key = "button_event"

    def __init__(self, coordinator: WiserCoordinator, button: Button) -> None:
        """Set up the button event entity."""
        super().__init__(coordinator)
        assert button.id is not None
        self._button_id: int = button.id
        self._unsub_event: Callable[[], None] | None = None
        gw_id = gateway_identifier(coordinator)
        self._attr_unique_id = f"{gw_id}_button_{button.id}"
        self._attr_translation_placeholders = {"channel": str(button.channel)}

        device = (
            (coordinator.devices or {}).get(button.device)
            if button.device is not None
            else None
        )
        if device is not None:
            identifier = device_identifier(coordinator, device)
        else:
            identifier = gw_id
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, identifier)})

    async def async_added_to_hass(self) -> None:
        """Subscribe to WebSocket button events when added to Home Assistant."""
        await super().async_added_to_hass()
        self._unsub_event = self.coordinator.register_button_event_listener(
            self._button_id, self._handle_button_event
        )

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from WebSocket button events when removed."""
        if self._unsub_event is not None:
            self._unsub_event()
            self._unsub_event = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_button_event(self, event_type: str, attrs: dict[str, Any]) -> None:
        """Trigger the HA event entity when a matching WS button event arrives."""
        if event_type not in self.event_types:
            _LOGGER.debug(
                "Ignoring unsupported event type %r for button %s",
                event_type,
                self._button_id,
            )
            return
        self._trigger_event(event_type, attrs)
        self.async_write_ha_state()
