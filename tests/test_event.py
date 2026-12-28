"""Tests for button event entities (event.py)."""

from unittest.mock import MagicMock, patch

from aiowiserbyfeller import Button
from homeassistant.components.event import EventDeviceClass

from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.event import (
    BUTTON_EVENT_TYPES,
    WiserButtonEventEntity,
    async_setup_entry,
)


def _make_button(button_id: int = 53, device: str = "000004d7", channel: int = 0):
    button = MagicMock(spec=Button)
    button.id = button_id
    button.device = device
    button.channel = channel
    return button


def _make_device(device_id: str = "000004d7"):
    device = MagicMock()
    device.id = device_id
    return device


async def test_event_setup_creates_entities_for_managed_buttons(
    hass, mock_config_entry, mock_coordinator
):
    """Setup creates one EventEntity per managed button."""
    btn1 = _make_button(53, "000004d7", 0)
    btn2 = _make_button(54, "missing_dev", 1)
    mock_coordinator.managed_buttons = {53: btn1, 54: btn2}
    mock_coordinator.devices = {"000004d7": _make_device("000004d7")}
    mock_coordinator.loads = {}
    mock_coordinator.assigned_thermostats = {}
    mock_coordinator.config_entry = mock_config_entry
    entry = MagicMock(runtime_data=mock_coordinator)
    added = []

    await async_setup_entry(hass, entry, added.extend)

    assert len(added) == 2
    assert all(isinstance(e, WiserButtonEventEntity) for e in added)
    assert added[0].device_class == EventDeviceClass.BUTTON
    assert added[0].event_types == BUTTON_EVENT_TYPES
    assert (DOMAIN, "000004d7") in added[0].device_info.identifiers
    assert (DOMAIN, mock_coordinator.gateway.combined_serial_number) in added[
        1
    ].device_info.identifiers


async def test_event_entity_triggers_and_unsubscribes(hass, mock_config_entry):
    """WS button events fire both the event entity and the legacy bus event."""
    api = MagicMock()
    with patch("custom_components.wiser_by_feller.coordinator.Websocket"):
        coord = WiserCoordinator(hass, api, "192.168.1.100", "token", {})
    coord._load_states = {}
    coord._devices = {"000004d7": _make_device("000004d7")}
    coord._loads = {}
    coord._gateway = MagicMock(combined_serial_number="20012161")
    coord.config_entry = mock_config_entry

    entity = WiserButtonEventEntity(coord, _make_button(53, "000004d7", 0))
    entity.hass = hass
    entity.entity_id = "event.test_button_0"
    entity.async_write_ha_state = MagicMock()
    entity._trigger_event = MagicMock()

    with patch("homeassistant.components.event.EventEntity.async_added_to_hass"):
        await entity.async_added_to_hass()

    # Valid event fires entity + bus event.
    received = []
    unsub = hass.bus.async_listen(
        "wiser_by_feller_button_event", lambda ev: received.append(ev.data)
    )
    try:
        coord.ws_update_data(
            {"button": {"id": 53, "cmd": {"event": "click", "type": "down"}}}
        )
        await hass.async_block_till_done()
    finally:
        unsub()
    entity._trigger_event.assert_called_once_with(
        "click", {"button_id": 53, "type": "down"}
    )
    assert len(received) == 1
    assert received[0]["button_id"] == 53
    assert received[0]["event"] == "click"

    # Unknown event type is ignored cleanly without raising.
    entity._trigger_event.reset_mock()
    coord.ws_update_data(
        {"button": {"id": 53, "cmd": {"event": "unknown_ev", "type": "down"}}}
    )
    entity._trigger_event.assert_not_called()

    # Removing unsubscribes cleanly.
    await entity.async_will_remove_from_hass()
    assert 53 not in coord._button_event_listeners
    coord.ws_update_data(
        {"button": {"id": 53, "cmd": {"event": "press", "type": "down"}}}
    )
    entity._trigger_event.assert_not_called()
