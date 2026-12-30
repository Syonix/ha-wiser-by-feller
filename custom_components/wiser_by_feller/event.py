"""Platform for button event entities."""

from __future__ import annotations

from collections.abc import Callable
import logging
from typing import Any

from aiowiserbyfeller import Button
from homeassistant.components.event import (
    DOMAIN as EVENT_DOMAIN,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import device_identifier, set_via_gateway
from .util import gateway_identifier, resolve_device_name

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)

# ButtonEventType exists since HA 2026.12.
if (MAJOR_VERSION, MINOR_VERSION) >= (2026, 12):
    from homeassistant.components.event import ButtonEventType

    EVENT_SINGLE_PRESS = ButtonEventType.SINGLE_PRESS.value
    EVENT_LONG_PRESS_START = ButtonEventType.LONG_PRESS_START.value
    EVENT_LONG_PRESS_END = ButtonEventType.LONG_PRESS_END.value
else:
    EVENT_SINGLE_PRESS = "single_press"
    EVENT_LONG_PRESS_START = "long_press_start"
    EVENT_LONG_PRESS_END = "long_press_end"

WISER_TO_HA_BUTTON_EVENT: dict[str, str] = {
    "click": EVENT_SINGLE_PRESS,
    "press": EVENT_LONG_PRESS_START,
    "release": EVENT_LONG_PRESS_END,
}
BUTTON_EVENT_TYPES: list[str] = list(WISER_TO_HA_BUTTON_EVENT.values())


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser managed button event entities."""
    coordinator: WiserCoordinator = entry.runtime_data
    gateway = gateway_identifier(coordinator)
    known_button_ids: set[int] = set()

    @callback
    def _sync_button_event_entities() -> None:
        """Add entities for new managed buttons and remove deleted ones."""
        buttons = {
            btn_id: button
            for btn_id, button in (coordinator.managed_buttons or {}).items()
            if button.id is not None
        }

        new_ids = set(buttons) - known_button_ids
        if new_ids:
            known_button_ids.update(new_ids)
            async_add_entities(
                WiserButtonEventEntity(coordinator, buttons[btn_id])
                for btn_id in sorted(new_ids)
            )

        removed_ids = known_button_ids - set(buttons)
        if removed_ids:
            registry = er.async_get(hass)
            for btn_id in removed_ids:
                known_button_ids.discard(btn_id)
                entity_id = registry.async_get_entity_id(
                    EVENT_DOMAIN, DOMAIN, f"{gateway}_button_{btn_id}"
                )
                if entity_id is not None:
                    registry.async_remove(entity_id)

    _sync_button_event_entities()
    entry.async_on_unload(coordinator.async_add_listener(_sync_button_event_entities))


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
            if device.id is not None and device.id in coordinator.assigned_thermostats:
                hvac_group = (coordinator.hvac_groups or {}).get(
                    coordinator.assigned_thermostats[device.id]
                )
                device_name = (
                    hvac_group.name
                    if hvac_group is not None
                    else resolve_device_name(device, None, None)
                )
            else:
                loads = [
                    load
                    for load in (coordinator.loads or {}).values()
                    if load.device == device.id
                ]
                primary_load = (
                    min(loads, key=lambda load: load.channel) if loads else None
                )
                room_id = primary_load.room if primary_load is not None else None
                room = (
                    (coordinator.rooms or {}).get(room_id)
                    if room_id is not None
                    else None
                )
                device_name = resolve_device_name(device, room, primary_load)
            info = DeviceInfo(
                identifiers={(DOMAIN, identifier)},
                name=device_name,
                manufacturer=MANUFACTURER,
                serial_number=device.combined_serial_number,
            )
            set_via_gateway(info, coordinator)
            self._attr_device_info = info
        else:
            self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, gw_id)})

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
    def _handle_coordinator_update(self) -> None:
        """Ignore coordinator polls; button events are pushed via WS listener."""

    @callback
    def _handle_button_event(self, event_type: str, attrs: dict[str, Any]) -> None:
        """Trigger the HA event entity when a matching WS button event arrives."""
        mapped_event = WISER_TO_HA_BUTTON_EVENT.get(event_type)
        if mapped_event is None:
            _LOGGER.debug(
                "Ignoring unsupported event type %r for button %s",
                event_type,
                self._button_id,
            )
            return
        self._trigger_event(mapped_event, attrs)
        self.async_write_ha_state()
