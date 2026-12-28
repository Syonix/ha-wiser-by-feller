"""Tests for optional/future API capabilities (pr-3e)."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientResponseError
from aiowiserbyfeller import Scheduler, SystemCondition, Timer, WestGroup
from homeassistant.exceptions import ServiceValidationError
import pytest

from custom_components.wiser_by_feller.binary_sensor import (
    WiserSystemConditionEntity,
    WiserWestGroupEntity,
)
from custom_components.wiser_by_feller.button import WiserScriptButtonEntity
from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.sensor import WiserGpsTimeStatusEntity
from custom_components.wiser_by_feller.switch import (
    WiserSchedulerSwitchEntity,
    WiserTimerSwitchEntity,
)
from custom_components.wiser_by_feller.validation import vol


def _not_found() -> ClientResponseError:
    return ClientResponseError(MagicMock(), (), status=404)


def _make_coord(hass, mock_config_entry) -> tuple[WiserCoordinator, AsyncMock]:
    api = AsyncMock()
    with patch("custom_components.wiser_by_feller.coordinator.Websocket"):
        coord = WiserCoordinator(hass, api, "192.168.1.100", "token", {})
    coord._gateway = MagicMock(combined_serial_number="20012161")
    coord.config_entry = mock_config_entry
    return coord, api


async def test_optional_endpoints_handle_404_silently(hass, mock_config_entry):
    """404 on optional/future endpoints leaves lists empty and gps_config None."""
    coord, api = _make_coord(hass, mock_config_entry)
    api.async_get_westgroups.side_effect = _not_found()
    api.async_get_schedulers.side_effect = _not_found()
    api.async_get_timers.side_effect = _not_found()
    api.async_get_system_conditions.side_effect = _not_found()
    api.async_get_scripts.side_effect = _not_found()
    api.async_get_time_gps_config.side_effect = _not_found()

    await coord._async_update_optional_features()

    assert coord.west_groups == {}
    assert coord.schedulers == []
    assert coord.timers == []
    assert coord.system_conditions == []
    assert coord.scripts == []
    assert coord.gps_config is None


async def test_empty_optional_lists_create_zero_clutter(
    hass, setup_integration, mock_coordinator
):
    """When optional collections are empty, zero extra entities are registered."""
    assert not [
        eid
        for eid in hass.states.async_entity_ids()
        if any(
            marker in eid
            for marker in ("scheduler", "timer", "condition", "westgroup", "script")
        )
    ]


async def test_scheduler_and_timer_switches(hass, mock_config_entry):
    """Scheduler and timer switches read enabled state and patch on toggle."""
    coord, api = _make_coord(hass, mock_config_entry)
    sched = Scheduler({"id": 1, "name": "Morning", "enabled": False}, MagicMock())
    timer = Timer({"id": 2, "enabled": True, "job": 5, "when": {}}, MagicMock())
    coord._schedulers = [sched]
    coord._timers = [timer]
    api.async_patch_scheduler.return_value = Scheduler(
        {"id": 1, "name": "Morning", "enabled": True}, MagicMock()
    )
    api.async_patch_timer.return_value = {
        "id": 2,
        "enabled": False,
        "job": 5,
        "when": {},
    }

    s_ent = WiserSchedulerSwitchEntity(coord, sched)
    t_ent = WiserTimerSwitchEntity(coord, timer)
    assert s_ent.is_on is False
    assert t_ent.is_on is True

    await s_ent.async_turn_on()
    assert s_ent.is_on is True
    api.async_patch_scheduler.assert_awaited_once_with(1, {"enabled": True})

    await t_ent.async_turn_off()
    assert t_ent.is_on is False
    api.async_patch_timer.assert_awaited_once_with(2, {"enabled": False})


async def test_condition_westgroup_script_and_gps_entities(hass, mock_config_entry):
    """Condition, westgroup, script button, and GPS status entities expose expected state."""
    coord, api = _make_coord(hass, mock_config_entry)
    cond = SystemCondition(
        {"id": 3, "name": "Night", "expression": "not day", "value": True},
        MagicMock(),
    )
    wg = WestGroup({"id": 4, "loads": [1], "wind": {"max": 10}}, MagicMock())
    coord._system_conditions = [cond]
    coord._west_groups = {4: wg}
    coord._load_states = {}
    coord.ws_update_data({"westgroup": {"id": 4, "active": True}})
    coord._gps_config = {"enabled": True, "synced": True}

    c_ent = WiserSystemConditionEntity(coord, cond)
    assert c_ent.is_on is True
    assert c_ent.extra_state_attributes == {"expression": "not day"}

    w_ent = WiserWestGroupEntity(coord, wg)
    assert w_ent.is_on is True
    assert w_ent.extra_state_attributes["loads"] == [1]

    start_btn = WiserScriptButtonEntity(coord, "demo", "start")
    stop_btn = WiserScriptButtonEntity(coord, "demo", "stop")
    await start_btn.async_press()
    await stop_btn.async_press()
    api.async_start_script.assert_awaited_once_with("demo")
    api.async_stop_script.assert_awaited_once_with("demo")

    gps_ent = WiserGpsTimeStatusEntity(coord)
    assert gps_ent.native_value == "enabled"
    assert gps_ent.entity_registry_enabled_default is False
    assert gps_ent.extra_state_attributes == {"synced": True}


async def test_set_cover_protection_service_and_404(
    hass, setup_integration, mock_coordinator
):
    """set_cover_protection validates OpenAPI contract, forwards, and translates 404."""
    mock_coordinator.async_set_cover_protection = AsyncMock()
    await hass.services.async_call(
        DOMAIN,
        "set_cover_protection",
        {"load_id": 7, "action": "down and tilt and lock", "duration": 0},
        blocking=True,
    )
    mock_coordinator.async_set_cover_protection.assert_awaited_once_with(
        7, "down and tilt and lock", 0
    )

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "set_cover_protection",
            {"load_id": 7, "action": "up", "duration": 256},
            blocking=True,
        )

    coord, api = _make_coord(hass, setup_integration)
    api.async_set_load_protection.side_effect = _not_found()
    with pytest.raises(ServiceValidationError) as exc:
        await coord.async_set_cover_protection(7, "up", 30)
    assert exc.value.translation_key == "cover_protection_unsupported"
