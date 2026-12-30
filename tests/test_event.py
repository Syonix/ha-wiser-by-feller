"""Tests for button event entities (event.py)."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiowiserbyfeller import Button
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN, EventDeviceClass
from homeassistant.helpers import entity_registry as er

from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.event import (
    BUTTON_EVENT_TYPES,
    WISER_TO_HA_BUTTON_EVENT,
    WiserButtonEventEntity,
    async_setup_entry,
)


def _make_button(button_id: int = 53, device: str = "000004d7", channel: int = 0):
    button = MagicMock(spec=Button)
    button.id = button_id
    button.device = device
    button.channel = channel
    button.raw_data = {"id": button_id, "device": device, "channel": channel}
    return button


def _make_device(
    device_id: str = "000004d7",
    name: str = "Test Button",
    serial: str = "DEV_SERIAL_1",
):
    device = MagicMock()
    device.id = device_id
    device.c = {"comm_name": name, "comm_ref": "3406.A", "fw_version": "0x00500a28"}
    device.a = {"comm_name": name, "comm_ref": "3406.A", "fw_version": "0x00500a28"}
    device.c_name = name
    device.a_name = name
    device.combined_serial_number = serial
    return device


async def test_event_setup_creates_entities_for_managed_buttons(
    hass, mock_config_entry, mock_coordinator
):
    """Setup creates one EventEntity per managed button with standard HA types."""
    btn1 = _make_button(53, "000004d7", 0)
    btn2 = _make_button(54, "missing_dev", 1)
    mock_coordinator.managed_buttons = {53: btn1, 54: btn2}
    mock_coordinator.devices = {"000004d7": _make_device("000004d7")}
    mock_coordinator.loads = {}
    mock_coordinator.assigned_thermostats = {}
    mock_coordinator.gateway_device_id = None
    mock_coordinator.config_entry = mock_config_entry
    entry = MagicMock(runtime_data=mock_coordinator)
    added = []

    await async_setup_entry(hass, entry, added.extend)

    assert len(added) == 2
    assert all(isinstance(e, WiserButtonEventEntity) for e in added)
    assert added[0].device_class == EventDeviceClass.BUTTON
    assert added[0].event_types == BUTTON_EVENT_TYPES
    assert BUTTON_EVENT_TYPES == [
        "single_press",
        "long_press_start",
        "long_press_end",
    ]
    assert "long_press" not in BUTTON_EVENT_TYPES
    assert (DOMAIN, "000004d7") in added[0].device_info.identifiers
    assert added[0].device_info.name == "Test Button"
    assert added[0].device_info.manufacturer == "Feller by Schneider Electric"
    assert added[0].device_info.serial_number == "DEV_SERIAL_1"
    assert (DOMAIN, mock_coordinator.gateway.combined_serial_number) in added[
        1
    ].device_info.identifiers


async def test_event_entity_maps_standard_events_and_keeps_bus_event(
    hass, mock_config_entry
):
    """WS button events map to standard HA ButtonEventType values and keep legacy bus event."""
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

    # Coordinator poll updates are ignored (no-op).
    entity._handle_coordinator_update()
    entity.async_write_ha_state.assert_not_called()
    entity._trigger_event.assert_not_called()

    received = []
    unsub = hass.bus.async_listen(
        "wiser_by_feller_button_event", lambda ev: received.append(ev.data)
    )
    try:
        for raw_event, expected_ha_event in WISER_TO_HA_BUTTON_EVENT.items():
            entity._trigger_event.reset_mock()
            entity.async_write_ha_state.reset_mock()
            coord.ws_update_data(
                {"button": {"id": 53, "cmd": {"event": raw_event, "type": "down"}}}
            )
            await hass.async_block_till_done()
            entity._trigger_event.assert_called_once_with(
                expected_ha_event, {"button_id": 53, "type": "down"}
            )
            entity.async_write_ha_state.assert_called_once()
    finally:
        unsub()

    assert [ev["event"] for ev in received] == ["click", "press", "release"]
    assert all(ev["button_id"] == 53 for ev in received)

    # Unknown and dropped legacy event types are ignored cleanly without raising.
    entity._trigger_event.reset_mock()
    entity.async_write_ha_state.reset_mock()
    coord.ws_update_data(
        {"button": {"id": 53, "cmd": {"event": "long_press", "type": "down"}}}
    )
    coord.ws_update_data(
        {"button": {"id": 53, "cmd": {"event": "unknown_ev", "type": "down"}}}
    )
    entity._trigger_event.assert_not_called()
    entity.async_write_ha_state.assert_not_called()

    # Removing unsubscribes cleanly.
    await entity.async_will_remove_from_hass()
    assert 53 not in coord._button_event_listeners
    coord.ws_update_data(
        {"button": {"id": 53, "cmd": {"event": "press", "type": "down"}}}
    )
    entity._trigger_event.assert_not_called()


async def test_event_sync_listener_adds_and_removes_entities(hass, mock_config_entry):
    """Coordinator updates dynamically add and remove button event entities."""
    api = MagicMock()
    with patch("custom_components.wiser_by_feller.coordinator.Websocket"):
        coord = WiserCoordinator(hass, api, "192.168.1.100", "token", {})
    coord._devices = {"000004d7": _make_device("000004d7")}
    coord._loads = {}
    coord._gateway = MagicMock(combined_serial_number="20012161")
    coord._managed_buttons = {53: _make_button(53, "000004d7", 0)}
    coord.config_entry = mock_config_entry

    mock_config_entry.add_to_hass(hass)
    mock_config_entry.runtime_data = coord

    added: list[WiserButtonEventEntity] = []
    await async_setup_entry(hass, mock_config_entry, added.extend)
    assert [e._button_id for e in added] == [53]

    # Registering a new button via coordinator refreshes managed_buttons and notifies listener.
    btn54 = _make_button(54, "000004d7", 1)
    api.async_create_button = AsyncMock(return_value=[btn54])
    api.async_get_managed_buttons = AsyncMock(
        return_value=[coord._managed_buttons[53], btn54]
    )
    await coord.async_register_button("000004d7", 1)
    assert [e._button_id for e in added] == [53, 54]

    # Pre-register entity 54 in entity registry to confirm removal.
    registry = er.async_get(hass)
    reg_entry = registry.async_get_or_create(
        EVENT_DOMAIN,
        DOMAIN,
        "20012161_button_54",
        config_entry=mock_config_entry,
    )
    assert registry.async_get(reg_entry.entity_id) is not None

    # Unregistering button 54 removes its entity from the registry.
    api.async_delete_button = AsyncMock(return_value=btn54)
    api.async_get_managed_buttons = AsyncMock(return_value=[coord._managed_buttons[53]])
    await coord.async_unregister_button(54)
    assert registry.async_get(reg_entry.entity_id) is None
