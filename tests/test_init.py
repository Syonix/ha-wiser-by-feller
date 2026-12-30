"""Tests for integration setup/teardown (__init__.py)."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.wiser_by_feller import (
    _device_config_entry_ids,
    async_remove_config_entry_device,
    async_remove_legacy_issues,
    async_remove_stale_devices,
    async_setup_gateway,
)
from custom_components.wiser_by_feller.const import (
    CONF_IMPORTUSER,
    DOMAIN,
    IMPORT_USER_UNKNOWN,
    LED_CONTROL_DOCS_URL,
    MIN_FIRMWARE_MANAGED_BUTTONS,
)
from custom_components.wiser_by_feller.validation import vol

# ── setup ────────────────────────────────────────────────────────────────────


async def test_setup_entry_sets_runtime_data(hass, setup_integration, mock_coordinator):
    """async_setup_entry stores the coordinator in entry.runtime_data."""
    entry = setup_integration
    assert entry.runtime_data is mock_coordinator


async def test_setup_entry_backfills_unknown_import_user(hass, setup_integration):
    """Legacy entries without an import user are marked unknown, not guessed."""
    entry = setup_integration
    assert entry.data[CONF_IMPORTUSER] == IMPORT_USER_UNKNOWN


async def test_setup_entry_keeps_existing_import_user(
    hass, mock_config_entry, mock_coordinator
):
    """A stored import user is preserved and never overwritten on setup."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_IMPORTUSER: "installer"},
    )
    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.data[CONF_IMPORTUSER] == "installer"


async def test_setup_entry_calls_ws_init(hass, setup_integration, mock_coordinator):
    """async_setup_entry calls ws_init() to start the WebSocket connection."""
    mock_coordinator.ws_init.assert_called_once()


async def test_setup_entry_calls_first_refresh(
    hass, setup_integration, mock_coordinator
):
    """async_setup_entry triggers an initial coordinator refresh."""
    mock_coordinator.async_config_entry_first_refresh.assert_called_once()


async def test_setup_entry_passes_clientsession_to_coordinator(
    hass, mock_config_entry, mock_coordinator
):
    """async_setup_entry passes HA's shared ClientSession into WiserCoordinator."""
    mock_session = MagicMock()
    mock_config_entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.wiser_by_feller.async_get_clientsession",
            return_value=mock_session,
        ),
        patch("custom_components.wiser_by_feller.Auth") as mock_auth_cls,
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ) as mock_coord_cls,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_auth_cls.call_args.kwargs["max_concurrency"] == 2
    assert mock_coord_cls.call_args.kwargs["session"] is mock_session
    assert mock_coord_cls.call_args.kwargs["config_entry"] is mock_config_entry


async def test_setup_entry_calls_ws_init_after_first_refresh(
    hass, mock_config_entry, mock_coordinator
):
    """ws_init() must only run after a successful first refresh."""
    events: list[str] = []

    async def _first_refresh():
        events.append("first_refresh")

    mock_coordinator.async_config_entry_first_refresh = AsyncMock(
        side_effect=_first_refresh
    )
    mock_coordinator.ws_init = MagicMock(side_effect=lambda: events.append("ws_init"))

    mock_config_entry.add_to_hass(hass)
    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert events == ["first_refresh", "ws_init"]


async def test_setup_entry_does_not_call_ws_init_when_first_refresh_fails(
    hass, mock_config_entry, mock_coordinator
):
    """A failed first refresh must not start the background WebSocket task."""
    mock_coordinator.async_config_entry_first_refresh = AsyncMock(
        side_effect=ConfigEntryNotReady("unreachable")
    )

    mock_config_entry.add_to_hass(hass)
    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    mock_coordinator.ws_init.assert_not_called()


async def test_setup_entry_forwards_all_platforms(
    hass, setup_integration, mock_config_entry
):
    """All platforms are forwarded and the config entry is in LOADED state."""
    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry is not None
    assert entry.state == ConfigEntryState.LOADED


async def test_setup_entry_registers_status_light_service(hass, setup_integration):
    """async_setup registers the 'status_light' service under the domain."""
    assert hass.services.has_service(DOMAIN, "status_light")


# ── status_light firmware gate ───────────────────────────────────────────────


def _status_light_data(hass, entry, **overrides):
    """Build status_light call data targeting the gateway device."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "20012161"), entry.entry_id
    )
    assert device is not None
    data = {
        "device": device.id,
        "channel": "0",
        "color": [26, 188, 242],
        "brightness_on": 100,
    }
    data.update(overrides)
    return data


async def test_status_light_color_off_requires_firmware(
    hass, setup_integration, mock_coordinator
):
    """color_off needs µGateway firmware 6.0.41+ (foreground/background color)."""
    mock_coordinator.supports_feature = MagicMock(return_value=False)

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "status_light",
            _status_light_data(hass, setup_integration, color_off=[0, 0, 0]),
            blocking=True,
        )

    assert exc.value.translation_key == "firmware_too_old"
    mock_coordinator.async_set_status_light.assert_not_awaited()


async def test_status_light_without_color_off_ignores_firmware(
    hass, setup_integration, mock_coordinator
):
    """A single color works on any firmware; the gate only covers color_off."""
    mock_coordinator.supports_feature = MagicMock(return_value=False)

    await hass.services.async_call(
        DOMAIN,
        "status_light",
        _status_light_data(hass, setup_integration),
        blocking=True,
    )

    mock_coordinator.async_set_status_light.assert_awaited_once()


async def test_status_light_color_off_passes_on_supported_firmware(
    hass, setup_integration, mock_coordinator
):
    """color_off is forwarded to the coordinator on firmware 6.0.41+."""
    mock_coordinator.supports_feature = MagicMock(return_value=True)

    await hass.services.async_call(
        DOMAIN,
        "status_light",
        _status_light_data(hass, setup_integration, color_off=[0, 0, 0]),
        blocking=True,
    )

    mock_coordinator.async_set_status_light.assert_awaited_once()


async def test_status_light_schema_rejects_invalid_inputs(
    hass, setup_integration, mock_coordinator
):
    """STATUS_LIGHT_SCHEMA validates channel, color, brightness bounds, and required device."""
    # Invalid channel
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "status_light",
            _status_light_data(hass, setup_integration, channel="9"),
            blocking=True,
        )

    # Brightness out of range
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "status_light",
            _status_light_data(hass, setup_integration, brightness_on=101),
            blocking=True,
        )

    # Optional brightness_off out of range
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "status_light",
            _status_light_data(hass, setup_integration, brightness_off=-1),
            blocking=True,
        )

    # Invalid RGB color
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "status_light",
            _status_light_data(hass, setup_integration, color=[256, 0, 0]),
            blocking=True,
        )

    # Invalid optional color_off
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "status_light",
            _status_light_data(hass, setup_integration, color_off=[0, 0]),
            blocking=True,
        )

    # Missing required device
    data = _status_light_data(hass, setup_integration)
    del data["device"]
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "status_light",
            data,
            blocking=True,
        )

    mock_coordinator.async_set_status_light.assert_not_awaited()


async def test_status_light_schema_coerces_int_channel_and_optional_defaults(
    hass, setup_integration, mock_coordinator
):
    """STATUS_LIGHT_SCHEMA accepts integer channel and applies schema defaults."""
    data = _status_light_data(hass, setup_integration)
    data["channel"] = 2
    del data["color"]
    del data["brightness_on"]

    await hass.services.async_call(DOMAIN, "status_light", data, blocking=True)

    call = mock_coordinator.async_set_status_light.await_args.args[0]
    assert call.data["channel"] == "2"
    assert call.data["color"] == (26, 188, 242)
    assert call.data["brightness_on"] == 100


# ── gateway registration ──────────────────────────────────────────────────────


async def test_setup_gateway_registers_device(
    hass, mock_config_entry, mock_coordinator, mock_gateway
):
    """async_setup_gateway creates a device registry entry for the µGateway."""
    mock_config_entry.add_to_hass(hass)
    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
        patch(
            "custom_components.wiser_by_feller.parse_wiser_device_ref_c",
            return_value={"generation": "Gen B"},
        ),
    ):
        await async_setup_gateway(hass, mock_config_entry, mock_coordinator)

    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier(
        (DOMAIN, mock_gateway.combined_serial_number), mock_config_entry.entry_id
    )
    assert device is not None


async def test_setup_gateway_missing_uses_fallback(
    hass, mock_config_entry, mock_coordinator
):
    """When gateway is None, device is registered with title as identifier and 'Unknown µGateway' name."""
    mock_coordinator.gateway = None
    mock_config_entry.add_to_hass(hass)

    await async_setup_gateway(hass, mock_config_entry, mock_coordinator)

    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.title), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "Unknown µGateway"


# ── stale device cleanup ──────────────────────────────────────────────────────


async def test_remove_stale_devices_removes_orphan(
    hass, mock_config_entry, mock_coordinator
):
    """Devices in the registry whose identifier is no longer in the coordinator are removed."""
    mock_config_entry.add_to_hass(hass)
    registry = dr.async_get(hass)

    stale = registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "stale_device_001")},
    )

    mock_coordinator.loads = {}
    mock_coordinator.devices = {}
    mock_coordinator.hvac_groups = {}

    await async_remove_stale_devices(hass, mock_config_entry, mock_coordinator)

    assert registry.async_get(stale.id) is None


async def test_remove_stale_devices_keeps_gateway(
    hass, mock_config_entry, mock_coordinator
):
    """The gateway device entry is preserved when the gateway is still present."""
    mock_config_entry.add_to_hass(hass)
    registry = dr.async_get(hass)

    gateway_device = registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, mock_coordinator.gateway.combined_serial_number)},
    )

    await async_remove_stale_devices(hass, mock_config_entry, mock_coordinator)

    assert registry.async_get(gateway_device.id) is not None


async def test_remove_stale_devices_keeps_known_load(
    hass, mock_config_entry, mock_coordinator
):
    """A device whose identifier matches an active load is not removed."""
    mock_config_entry.add_to_hass(hass)
    registry = dr.async_get(hass)

    load = MagicMock()
    load.device = "00000679"
    load.channel = 0
    mock_coordinator.loads = {1: load}

    known = registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "00000679_0")},
    )

    await async_remove_stale_devices(hass, mock_config_entry, mock_coordinator)

    assert registry.async_get(known.id) is not None


async def test_remove_config_entry_device_checks_active_identifiers(
    hass, mock_config_entry, mock_coordinator
):
    """Manual device removal is allowed only for stale devices when data is complete."""
    mock_config_entry.add_to_hass(hass)
    mock_config_entry.runtime_data = mock_coordinator
    registry = dr.async_get(hass)

    load = MagicMock()
    load.device = "00000679"
    load.channel = 0
    mock_coordinator.loads = {1: load}
    mock_coordinator.devices = {}
    mock_coordinator.hvac_groups = {}

    active = registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "00000679_0")},
    )
    stale = registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "stale_999")},
    )

    assert (
        await async_remove_config_entry_device(hass, mock_config_entry, active) is False
    )
    assert (
        await async_remove_config_entry_device(hass, mock_config_entry, stale) is True
    )

    mock_coordinator.loads = None
    assert (
        await async_remove_config_entry_device(hass, mock_config_entry, stale) is False
    )


# ── unload ────────────────────────────────────────────────────────────────────


async def test_unload_entry_calls_ws_close(hass, setup_integration, mock_coordinator):
    """async_unload_entry unloads platforms before calling coordinator.ws_close()."""
    entry = setup_integration
    order: list[str] = []
    original_unload = hass.config_entries.async_unload_platforms

    async def _tracked_unload(*args, **kwargs):
        order.append("unload_platforms")
        return await original_unload(*args, **kwargs)

    async def _tracked_ws_close():
        order.append("ws_close")

    mock_coordinator.ws_close = AsyncMock(side_effect=_tracked_ws_close)
    with patch.object(
        hass.config_entries, "async_unload_platforms", side_effect=_tracked_unload
    ):
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    assert order == ["unload_platforms", "ws_close"]
    mock_coordinator.ws_close.assert_awaited_once()


async def test_unload_entry_skips_ws_close_when_platform_unload_fails(
    hass, setup_integration, mock_coordinator
):
    """When platform unloading fails, the WebSocket remains open."""
    entry = setup_integration
    with patch.object(
        hass.config_entries, "async_unload_platforms", AsyncMock(return_value=False)
    ):
        result = await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    assert result is False
    mock_coordinator.ws_close.assert_not_awaited()


async def test_unload_entry_keeps_services(hass, setup_integration):
    """async_unload_entry does not remove any service.

    All services are registered once in async_setup (not per config entry) so
    they persist as long as the integration is loaded, regardless of how many
    entries are active.
    """
    entry = setup_integration
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.services.has_service(DOMAIN, "status_light")
    assert hass.services.has_service(DOMAIN, "set_button_led_override")
    assert hass.services.has_service(DOMAIN, "clear_button_led_override")
    assert hass.services.has_service(DOMAIN, "find_button")
    assert hass.services.has_service(DOMAIN, "register_button")
    assert hass.services.has_service(DOMAIN, "unregister_button")
    assert hass.services.has_service(DOMAIN, "create_system_flag")
    assert hass.services.has_service(DOMAIN, "update_system_flag")
    assert hass.services.has_service(DOMAIN, "delete_system_flag")
    assert hass.services.has_service(DOMAIN, "assign_scene_flag")
    assert hass.services.has_service(DOMAIN, "unassign_scene_flag")


# ── find_button service ───────────────────────────────────────────────────────

_MANAGED_FIELDS = {
    "room_name": "Living Room",
    "device_name": "Dimmer Plus",
    "scene_name": None,
    "channel_type": "scene",
    "channel_position": "top_right",
}
_EMPTY_FIELDS = {
    "room_name": None,
    "device_name": None,
    "scene_name": None,
    "channel_type": None,
    "channel_position": None,
}


async def test_find_button_service_is_registered(hass, setup_integration):
    """find_button service is registered after setup."""
    assert hass.services.has_service(DOMAIN, "find_button")


async def test_find_button_managed_button_returns_fields(
    hass, setup_integration, mock_coordinator
):
    """Managed button: response contains button_id, device, channel, and resolved fields."""
    mock_coordinator.async_find_button = AsyncMock(
        return_value={"button_id": 123, "device": "00019edc", "channel": 0}
    )
    mock_coordinator.resolve_managed_button_fields.return_value = _MANAGED_FIELDS
    response = await hass.services.async_call(
        DOMAIN, "find_button", {}, blocking=True, return_response=True
    )

    assert response["button_id"] == 123
    assert response["device"] == "00019edc"
    assert response["channel"] == 0
    assert response["room_name"] == "Living Room"
    assert response["device_name"] == "Dimmer Plus"
    assert response["scene_name"] is None
    assert "note" not in response


async def test_find_button_managed_button_returns_no_note(
    hass, setup_integration, mock_coordinator
):
    """Managed button responses never carry a note field."""
    mock_coordinator.async_find_button = AsyncMock(
        return_value={"button_id": 5, "device": "aabbccdd", "channel": 0}
    )
    mock_coordinator.resolve_managed_button_fields.return_value = _EMPTY_FIELDS
    response = await hass.services.async_call(
        DOMAIN, "find_button", {}, blocking=True, return_response=True
    )

    assert "note" not in response


async def test_find_button_unmanaged_button_raises(
    hass, setup_integration, mock_coordinator
):
    """Unmanaged button raises a validation error naming device and channel."""
    mock_coordinator.async_find_button = AsyncMock(
        return_value={"button_id": None, "device": "00019edc", "channel": 0}
    )
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN, "find_button", {}, blocking=True, return_response=True
        )

    assert exc.value.translation_key == "unmanaged_button"
    assert exc.value.translation_placeholders == {
        "device": "00019edc",
        "channel": "0",
        "led_docs_url": LED_CONTROL_DOCS_URL,
    }


async def test_find_button_register_unmanaged_registers_and_resolves(
    hass, setup_integration, mock_coordinator
):
    """With register_unmanaged, an unmanaged press registers the button in one flow."""
    mock_coordinator.async_find_button = AsyncMock(
        return_value={"button_id": None, "device": "00019edc", "channel": 0}
    )
    mock_coordinator.async_register_button = AsyncMock(
        return_value=MagicMock(id=42, device="00019edc", channel=0)
    )
    mock_coordinator.resolve_managed_button_fields.return_value = _MANAGED_FIELDS

    response = await hass.services.async_call(
        DOMAIN,
        "find_button",
        {"register_unmanaged": True},
        blocking=True,
        return_response=True,
    )

    mock_coordinator.async_register_button.assert_awaited_once_with("00019edc", 0)
    assert response["button_id"] == 42
    assert response["device"] == "00019edc"
    assert response["channel"] == 0
    assert response["room_name"] == "Living Room"


async def test_find_button_register_unmanaged_firmware_checked_upfront(
    hass, setup_integration, mock_coordinator
):
    """The managed-buttons firmware gate fails before find-me mode is started."""
    mock_coordinator.supports_feature = MagicMock(
        side_effect=lambda fw: fw != MIN_FIRMWARE_MANAGED_BUTTONS
    )
    mock_coordinator.async_find_button = AsyncMock()

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "find_button",
            {"register_unmanaged": True},
            blocking=True,
            return_response=True,
        )

    assert exc.value.translation_key == "firmware_too_old"
    mock_coordinator.async_find_button.assert_not_awaited()


async def test_find_button_managed_button_ignores_register_flag(
    hass, setup_integration, mock_coordinator
):
    """A managed press with register_unmanaged set never triggers a registration."""
    mock_coordinator.async_find_button = AsyncMock(
        return_value={"button_id": 123, "device": "00019edc", "channel": 0}
    )
    mock_coordinator.async_register_button = AsyncMock()
    mock_coordinator.resolve_managed_button_fields.return_value = _MANAGED_FIELDS

    response = await hass.services.async_call(
        DOMAIN,
        "find_button",
        {"register_unmanaged": True},
        blocking=True,
        return_response=True,
    )

    assert response["button_id"] == 123
    mock_coordinator.async_register_button.assert_not_awaited()


# ── register_button / unregister_button services ─────────────────────────────


async def test_register_button_service_is_registered(hass, setup_integration):
    """register_button service is registered after setup."""
    assert hass.services.has_service(DOMAIN, "register_button")


async def test_unregister_button_service_is_registered(hass, setup_integration):
    """unregister_button service is registered after setup."""
    assert hass.services.has_service(DOMAIN, "unregister_button")


async def test_register_button_returns_resolved_fields(
    hass, setup_integration, mock_coordinator
):
    """register_button returns the new button id plus resolved display fields."""
    mock_coordinator.async_register_button = AsyncMock(
        return_value=MagicMock(id=7, device="00019edc", channel=1)
    )
    mock_coordinator.resolve_managed_button_fields.return_value = _MANAGED_FIELDS

    response = await hass.services.async_call(
        DOMAIN,
        "register_button",
        {"device": "00019edc", "channel": 1},
        blocking=True,
        return_response=True,
    )

    mock_coordinator.async_register_button.assert_awaited_once_with("00019edc", 1)
    assert response == {
        "button_id": 7,
        "device": "00019edc",
        "channel": 1,
        "channel_type": "scene",
        "channel_position": "top_right",
        "room_name": "Living Room",
        "device_name": "Dimmer Plus",
        "scene_name": None,
    }


async def test_register_button_invalid_device_rejected(hass, setup_integration):
    """A device reference that is not a hex string is rejected by the schema."""
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "register_button",
            {"device": "not hex!", "channel": 0},
            blocking=True,
        )


async def test_register_button_firmware_too_old(
    hass, setup_integration, mock_coordinator
):
    """register_button fails fast with a translated error on old firmware."""
    mock_coordinator.supports_feature = MagicMock(return_value=False)
    mock_coordinator.async_register_button = AsyncMock()

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "register_button",
            {"device": "00019edc", "channel": 0},
            blocking=True,
        )

    assert exc.value.translation_key == "firmware_too_old"
    mock_coordinator.async_register_button.assert_not_awaited()


async def test_unregister_button_returns_deleted_button(
    hass, setup_integration, mock_coordinator
):
    """unregister_button returns the id, device, and channel of the deleted button."""
    mock_coordinator.async_unregister_button = AsyncMock(
        return_value=MagicMock(id=7, device="00019edc", channel=1)
    )

    response = await hass.services.async_call(
        DOMAIN,
        "unregister_button",
        {"button_id": 7},
        blocking=True,
        return_response=True,
    )

    mock_coordinator.async_unregister_button.assert_awaited_once_with(7)
    assert response == {"button_id": 7, "device": "00019edc", "channel": 1}


async def test_unregister_button_firmware_too_old(
    hass, setup_integration, mock_coordinator
):
    """unregister_button fails fast with a translated error on old firmware."""
    mock_coordinator.supports_feature = MagicMock(return_value=False)
    mock_coordinator.async_unregister_button = AsyncMock()

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "unregister_button",
            {"button_id": 7},
            blocking=True,
        )

    assert exc.value.translation_key == "firmware_too_old"
    mock_coordinator.async_unregister_button.assert_not_awaited()


# ── set_button_led_override / clear_button_led_override error handling ────────


async def test_set_button_led_override_raises_service_error_on_api_failure(
    hass, setup_integration, mock_coordinator
):
    """set_button_led_override raises ServiceValidationError when the API returns an error."""
    mock_coordinator.api.async_set_button_led = AsyncMock(
        side_effect=UnsuccessfulRequest("SmartButton 43 not found")
    )
    with pytest.raises(ServiceValidationError, match="SmartButton 43 not found"):
        await hass.services.async_call(
            DOMAIN,
            "set_button_led_override",
            {"button_id": 43, "led_index": "0", "rgb_color": [255, 0, 0]},
            blocking=True,
        )


async def test_clear_button_led_override_raises_service_error_on_api_failure(
    hass, setup_integration, mock_coordinator
):
    """clear_button_led_override raises ServiceValidationError when the API returns an error."""
    mock_coordinator.api.async_set_button_led = AsyncMock(
        side_effect=UnsuccessfulRequest("SmartButton 43 not found")
    )
    with pytest.raises(ServiceValidationError, match="SmartButton 43 not found"):
        await hass.services.async_call(
            DOMAIN,
            "clear_button_led_override",
            {"button_id": 43, "led_index": "0"},
            blocking=True,
        )


async def test_set_button_led_override_device_firmware_too_old(
    hass, setup_integration, mock_coordinator
):
    """A gateway 'device FW-Version too old' error maps to a clear translated message."""
    mock_coordinator.api.async_set_button_led = AsyncMock(
        side_effect=UnsuccessfulRequest("device FW-Version too old")
    )
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "set_button_led_override",
            {"button_id": 43, "led_index": "0", "rgb_color": [255, 0, 0]},
            blocking=True,
        )
    assert exc_info.value.translation_key == "device_firmware_too_old"


async def test_clear_button_led_override_device_firmware_too_old(
    hass, setup_integration, mock_coordinator
):
    """clear_button_led_override maps the device firmware error to a clear message."""
    mock_coordinator.api.async_set_button_led = AsyncMock(
        side_effect=UnsuccessfulRequest("device FW-Version too old")
    )
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "clear_button_led_override",
            {"button_id": 43, "led_index": "0"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "device_firmware_too_old"


# ── gateway selection for button services ─────────────────────────────────────


async def test_button_service_uses_explicit_gateway(
    hass, setup_integration, mock_coordinator
):
    """An explicit config_entry_id routes the call to that gateway's coordinator."""
    entry = setup_integration
    mock_coordinator.api.async_set_button_led = AsyncMock()

    await hass.services.async_call(
        DOMAIN,
        "set_button_led_override",
        {
            "config_entry_id": entry.entry_id,
            "button_id": 7,
            "led_index": "0",
            "rgb_color": [1, 2, 3],
        },
        blocking=True,
    )

    mock_coordinator.api.async_set_button_led.assert_awaited_once()


async def test_button_service_unknown_gateway_raises(hass, setup_integration):
    """An unknown config_entry_id raises a validation error."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "set_button_led_override",
            {
                "config_entry_id": "does-not-exist",
                "button_id": 7,
                "led_index": "0",
                "rgb_color": [1, 2, 3],
            },
            blocking=True,
        )


async def test_button_service_requires_gateway_when_multiple(
    hass, setup_integration, mock_coordinator
):
    """With several µGateways loaded and no selection, the service errors clearly."""
    # A first gateway is already loaded via setup_integration; add a second.
    second = MockConfigEntry(
        domain=DOMAIN,
        title="Second Wiser",
        data={"host": "192.168.1.101", "token": "t"},
        unique_id="SECOND_SN",
    )
    second.add_to_hass(hass)
    with (
        patch("custom_components.wiser_by_feller.Auth"),
        patch("custom_components.wiser_by_feller.WiserByFellerAPI"),
        patch(
            "custom_components.wiser_by_feller.WiserCoordinator",
            return_value=mock_coordinator,
        ),
    ):
        await hass.config_entries.async_setup(second.entry_id)
        await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError, match="Multiple"):
        await hass.services.async_call(
            DOMAIN,
            "set_button_led_override",
            {"button_id": 1, "led_index": "0", "rgb_color": [255, 0, 0]},
            blocking=True,
        )


# ── system flag services ──────────────────────────────────────────────────────

_SN = "20012161"  # matches conftest MOCK_SN / mock_gateway serial


def _make_flag_result(flag_id=3, symbol="holiday", value=False, flag_name="Holiday"):
    flag = MagicMock()
    flag.id = flag_id
    flag.symbol = symbol
    flag.value = value
    flag.name = flag_name
    return flag


def _seed_entity(hass, entry, domain, unique_id):
    """Create an entity registry entry bound to the config entry."""
    registry = er.async_get(hass)
    return registry.async_get_or_create(
        domain, DOMAIN, unique_id, config_entry=entry
    ).entity_id


async def test_create_system_flag_returns_flag_fields(
    hass, setup_integration, mock_coordinator
):
    """create_system_flag delegates to the coordinator and returns the flag."""
    mock_coordinator.async_create_system_flag = AsyncMock(
        return_value=_make_flag_result()
    )

    response = await hass.services.async_call(
        DOMAIN,
        "create_system_flag",
        {"symbol": "holiday", "name": "Holiday"},
        blocking=True,
        return_response=True,
    )

    mock_coordinator.async_create_system_flag.assert_awaited_once_with(
        "holiday", value=False, name="Holiday"
    )
    assert response == {
        "id": 3,
        "symbol": "holiday",
        "value": False,
        "name": "Holiday",
    }


async def test_create_system_flag_invalid_symbol_rejected(hass, setup_integration):
    """Symbols with characters outside A-Za-z0-9_ are rejected by the schema."""
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "create_system_flag",
            {"symbol": "not valid!"},
            blocking=True,
        )


async def test_update_system_flag_resolves_entity(
    hass, setup_integration, mock_coordinator
):
    """update_system_flag resolves the switch entity to its flag id."""
    entity_id = _seed_entity(hass, setup_integration, "switch", f"{_SN}_flag_3")
    mock_coordinator.async_update_system_flag = AsyncMock(
        return_value=_make_flag_result()
    )

    response = await hass.services.async_call(
        DOMAIN,
        "update_system_flag",
        {"entity_id": entity_id, "name": "Holiday"},
        blocking=True,
        return_response=True,
    )

    mock_coordinator.async_update_system_flag.assert_awaited_once_with(
        3, symbol=None, name="Holiday"
    )
    assert response["id"] == 3


async def test_update_system_flag_requires_symbol_or_name(hass, setup_integration):
    """update_system_flag without symbol and name is rejected by the schema."""
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "update_system_flag",
            {"entity_id": "switch.some_flag"},
            blocking=True,
        )


async def test_update_system_flag_rejects_non_flag_entity(
    hass, setup_integration, mock_coordinator
):
    """A switch entity of this integration that is not a flag raises a clear error."""
    entity_id = _seed_entity(hass, setup_integration, "switch", "0002244a_1")

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "update_system_flag",
            {"entity_id": entity_id, "name": "Holiday"},
            blocking=True,
        )

    assert exc.value.translation_key == "not_a_system_flag"


async def test_update_system_flag_rejects_unknown_entity(hass, setup_integration):
    """An entity id that is not in the registry raises a clear error."""
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "update_system_flag",
            {"entity_id": "switch.does_not_exist", "name": "Holiday"},
            blocking=True,
        )

    assert exc.value.translation_key == "not_a_system_flag"


async def test_delete_system_flag_resolves_entity(
    hass, setup_integration, mock_coordinator
):
    """delete_system_flag resolves the switch entity and returns the deleted flag."""
    entity_id = _seed_entity(hass, setup_integration, "switch", f"{_SN}_flag_7")
    mock_coordinator.async_delete_system_flag = AsyncMock(
        return_value=_make_flag_result(flag_id=7)
    )

    response = await hass.services.async_call(
        DOMAIN,
        "delete_system_flag",
        {"entity_id": entity_id},
        blocking=True,
        return_response=True,
    )

    mock_coordinator.async_delete_system_flag.assert_awaited_once_with(7)
    assert response["id"] == 7


# ── scene flag services ───────────────────────────────────────────────────────


async def test_assign_scene_flag_resolves_scene_and_flag(
    hass, setup_integration, mock_coordinator
):
    """assign_scene_flag resolves both entities and delegates with the job id."""
    scene_entity_id = _seed_entity(hass, setup_integration, "scene", f"{_SN}_scene_5")
    flag_entity_id = _seed_entity(hass, setup_integration, "switch", f"{_SN}_flag_3")
    mock_coordinator.scenes = {5: MagicMock(job=100)}
    mock_coordinator.async_assign_scene_flag = AsyncMock(
        return_value=[{"flag": 3, "value": True}]
    )

    response = await hass.services.async_call(
        DOMAIN,
        "assign_scene_flag",
        {"scene_entity_id": scene_entity_id, "flag_entity_id": flag_entity_id},
        blocking=True,
        return_response=True,
    )

    mock_coordinator.async_assign_scene_flag.assert_awaited_once_with(100, 3, True)
    assert response == {"job_id": 100, "flag_values": [{"flag": 3, "value": True}]}


async def test_assign_scene_flag_passes_value(
    hass, setup_integration, mock_coordinator
):
    """An explicit value False is passed through to the coordinator."""
    scene_entity_id = _seed_entity(hass, setup_integration, "scene", f"{_SN}_scene_5")
    flag_entity_id = _seed_entity(hass, setup_integration, "switch", f"{_SN}_flag_3")
    mock_coordinator.scenes = {5: MagicMock(job=100)}
    mock_coordinator.async_assign_scene_flag = AsyncMock(return_value=[])

    await hass.services.async_call(
        DOMAIN,
        "assign_scene_flag",
        {
            "scene_entity_id": scene_entity_id,
            "flag_entity_id": flag_entity_id,
            "value": False,
        },
        blocking=True,
    )

    mock_coordinator.async_assign_scene_flag.assert_awaited_once_with(100, 3, False)


async def test_assign_scene_flag_rejects_non_scene_entity(
    hass, setup_integration, mock_coordinator
):
    """A non-scene entity in the scene field raises a clear error."""
    scene_entity_id = _seed_entity(hass, setup_integration, "switch", f"{_SN}_flag_9")
    flag_entity_id = _seed_entity(hass, setup_integration, "switch", f"{_SN}_flag_3")

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "assign_scene_flag",
            {"scene_entity_id": scene_entity_id, "flag_entity_id": flag_entity_id},
            blocking=True,
        )

    assert exc.value.translation_key == "not_a_wiser_scene"


async def test_assign_scene_flag_rejects_unknown_scene(
    hass, setup_integration, mock_coordinator
):
    """A scene entity whose scene is missing from the coordinator raises."""
    scene_entity_id = _seed_entity(hass, setup_integration, "scene", f"{_SN}_scene_5")
    flag_entity_id = _seed_entity(hass, setup_integration, "switch", f"{_SN}_flag_3")
    mock_coordinator.scenes = {}

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            "assign_scene_flag",
            {"scene_entity_id": scene_entity_id, "flag_entity_id": flag_entity_id},
            blocking=True,
        )

    assert exc.value.translation_key == "not_a_wiser_scene"


async def test_unassign_scene_flag_delegates(hass, setup_integration, mock_coordinator):
    """unassign_scene_flag resolves both entities and delegates with the job id."""
    scene_entity_id = _seed_entity(hass, setup_integration, "scene", f"{_SN}_scene_5")
    flag_entity_id = _seed_entity(hass, setup_integration, "switch", f"{_SN}_flag_3")
    mock_coordinator.scenes = {5: MagicMock(job=100)}
    mock_coordinator.async_unassign_scene_flag = AsyncMock(return_value=[])

    response = await hass.services.async_call(
        DOMAIN,
        "unassign_scene_flag",
        {"scene_entity_id": scene_entity_id, "flag_entity_id": flag_entity_id},
        blocking=True,
        return_response=True,
    )

    mock_coordinator.async_unassign_scene_flag.assert_awaited_once_with(100, 3)
    assert response == {"job_id": 100, "flag_values": []}


def test_device_config_entry_ids_of_device():
    """A device belongs to its single config entry."""
    device = MagicMock(config_entry_id="entry", is_composite_device=False)

    assert _device_config_entry_ids(device) == {"entry"}


def test_device_config_entry_ids_of_composite_device():
    """A composite device restored from a pre-2026.8 device id spans several entries."""
    device = MagicMock(
        config_entry_id=None, is_composite_device=True, config_entries={"a", "b"}
    )

    assert _device_config_entry_ids(device) == {"a", "b"}


async def test_remove_legacy_issues(hass):
    """Issues with the old, unprefixed ids are removed; new ones stay."""
    for issue_id in (
        "missing_device_data_d1",
        "device_fault_1_0_2",
        "unknown_load_type_5",
        "ENTRY_unknown_load_type_5",
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="x",
        )

    async_remove_legacy_issues(hass)

    assert [i for d, i in ir.async_get(hass).issues if d == DOMAIN] == [
        "ENTRY_unknown_load_type_5"
    ]
