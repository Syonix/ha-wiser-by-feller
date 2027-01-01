"""Tests for optional/future API capabilities (Wave 3e)."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientResponseError
from aiowiserbyfeller import (
    Scheduler,
    SystemCondition,
    Timer,
    UnsuccessfulRequest,
    WestGroup,
)
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.wiser_by_feller import SERVICE_SET_COVER_PROTECTION, async_setup
from custom_components.wiser_by_feller.binary_sensor import (
    WiserSystemConditionEntity,
    WiserWestGroupEntity,
)
from custom_components.wiser_by_feller.button import WiserScriptButtonEntity
from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.wiser_by_feller.sensor import WiserGpsTimeStatusEntity
from custom_components.wiser_by_feller.switch import (
    WiserSchedulerSwitchEntity,
    WiserTimerSwitchEntity,
)


@pytest.fixture
def mock_api():
    """Return a minimal mock WiserByFellerAPI."""
    api = MagicMock()
    api.auth = MagicMock(host="192.168.1.100")
    return api


@pytest.fixture
def coordinator(hass, mock_api):
    """Return a WiserCoordinator configured as a Gen B gateway."""
    coord = WiserCoordinator(hass, mock_api, "192.168.1.100", "tok", {})
    coord._gateway = MagicMock(combined_serial_number="20012161")
    coord._gateway_info = {"api": "6.0", "sw": "6.0.49-0"}
    coord.async_set_updated_data = MagicMock()
    return coord


async def test_optional_features_404_fallback_and_gps_caching(coordinator, mock_api):
    """404 on gpsconfig caches _gps_supported=False so it stops re-probing."""
    not_found = ClientResponseError(MagicMock(), (), status=404)
    mock_api.async_get_time_gps_config = AsyncMock(side_effect=not_found)
    mock_api.async_get_westgroups = AsyncMock(side_effect=not_found)
    mock_api.async_get_schedulers = AsyncMock(side_effect=not_found)
    mock_api.async_get_timers = AsyncMock(side_effect=not_found)
    mock_api.async_get_system_conditions = AsyncMock(side_effect=not_found)
    mock_api.async_get_scripts = AsyncMock(side_effect=not_found)

    await coordinator._async_update_optional_features()
    assert coordinator._gps_supported is False
    assert coordinator.gps_config is None
    assert coordinator.west_groups == []
    assert coordinator.schedulers == []
    assert coordinator.timers == []
    assert coordinator.system_conditions == []
    assert coordinator.scripts == []
    assert mock_api.async_get_time_gps_config.await_count == 1

    # Second call must NOT re-probe gpsconfig or reload static lists.
    await coordinator._async_update_optional_features()
    assert mock_api.async_get_time_gps_config.await_count == 1


async def test_optional_features_errors_and_wiser_data(coordinator, mock_api):
    """Optional features populate WiserData and handle non-404 errors gracefully."""
    server_err = ClientResponseError(MagicMock(), (), status=500)
    mock_api.async_get_time_gps_config = AsyncMock(side_effect=server_err)
    mock_api.async_get_westgroups = AsyncMock(side_effect=server_err)
    mock_api.async_get_schedulers = AsyncMock(side_effect=UnsuccessfulRequest("x"))
    mock_api.async_get_timers = AsyncMock(side_effect=UnsuccessfulRequest("x"))
    mock_api.async_get_system_conditions = AsyncMock(
        side_effect=UnsuccessfulRequest("x")
    )
    mock_api.async_get_scripts = AsyncMock(side_effect=UnsuccessfulRequest("x"))

    await coordinator._async_update_optional_features()
    # Non-404 keeps _gps_supported=True for retry on next diagnostic poll.
    assert coordinator._gps_supported is True
    data = coordinator._build_wiser_data()
    assert data.west_groups == []
    assert data.west_group_states == {}
    assert data.schedulers == []
    assert data.timers == []
    assert data.system_conditions == []
    assert data.scripts == []
    assert data.gps_config is None


async def test_optional_entities_and_defaults(coordinator, mock_api):
    """Verify optional entities use typed props, placeholders, slugs, and disabled default."""
    sched_named = MagicMock(spec=Scheduler)
    sched_named.id = 1
    sched_named.name = "Morning"
    sched_named.enabled = True
    sched_named.raw_data = {"id": 1, "name": "Morning", "enabled": True}

    sched_unnamed = MagicMock(spec=Scheduler)
    sched_unnamed.id = 2
    sched_unnamed.name = None
    sched_unnamed.enabled = False
    sched_unnamed.raw_data = {"id": 2, "enabled": False}

    timer = MagicMock(spec=Timer)
    timer.id = 3
    timer.enabled = True
    timer.raw_data = {"id": 3, "enabled": True}

    cond = MagicMock(spec=SystemCondition)
    cond.id = 4
    cond.name = None
    cond.value = True
    cond.expression = "flag1 == true"
    cond.raw_data = {"id": 4, "value": True}

    wg = MagicMock(spec=WestGroup)
    wg.id = 5
    wg.loads = [10]
    wg.raw_data = {"id": 5, "loads": [10]}

    coordinator._schedulers = [sched_named, sched_unnamed]
    coordinator._timers = [timer]
    coordinator._system_conditions = [cond]
    coordinator._west_groups = [wg]
    coordinator._gps_config = {"enabled": True, "lat": 47.37, "lon": 8.54}

    mock_api.async_patch_scheduler = AsyncMock()
    mock_api.async_patch_timer = AsyncMock()
    mock_api.async_start_script = AsyncMock()
    mock_api.async_stop_script = AsyncMock()

    s1 = WiserSchedulerSwitchEntity(coordinator, sched_named)
    s2 = WiserSchedulerSwitchEntity(coordinator, sched_unnamed)
    assert s1.is_on is True
    assert s1.name == "Morning"
    assert s1.entity_registry_enabled_default is False
    assert s2.is_on is False
    assert s2.translation_key == "scheduler"
    assert s2.translation_placeholders == {"id": "2"}
    await s1.async_turn_off()
    mock_api.async_patch_scheduler.assert_awaited_once_with(1, {"enabled": False})

    t_ent = WiserTimerSwitchEntity(coordinator, timer)
    assert t_ent.is_on is True
    assert t_ent.translation_key == "timer"
    assert t_ent.translation_placeholders == {"id": "3"}
    assert t_ent.entity_registry_enabled_default is False
    await t_ent.async_turn_off()
    mock_api.async_patch_timer.assert_awaited_once_with(3, {"enabled": False})

    c_ent = WiserSystemConditionEntity(coordinator, cond)
    assert c_ent.is_on is True
    assert c_ent.translation_key == "system_condition"
    assert c_ent.translation_placeholders == {"id": "4"}
    assert c_ent.entity_registry_enabled_default is False

    wg_ent = WiserWestGroupEntity(coordinator, wg)
    # Before any WS state arrives, must return None (unknown), NOT False!
    assert wg_ent.is_on is None
    assert wg_ent.translation_key == "west_group"
    assert wg_ent.translation_placeholders == {"id": "5"}
    assert wg_ent.entity_registry_enabled_default is False

    coordinator._load_states = {}
    coordinator.ws_update_data({"westgroup": {"id": 5, "state": {"wind": True}}})
    assert wg_ent.is_on is True
    coordinator.ws_update_data({"westgroup": {"id": 5, "active": False}})
    assert wg_ent.is_on is False

    start_btn = WiserScriptButtonEntity(coordinator, "My Night Script!", "start")
    stop_btn = WiserScriptButtonEntity(coordinator, "My Night Script!", "stop")
    assert start_btn.unique_id == "20012161_script_my_night_script_start"
    assert stop_btn.unique_id == "20012161_script_my_night_script_stop"
    assert start_btn.entity_registry_enabled_default is False
    await start_btn.async_press()
    await stop_btn.async_press()
    mock_api.async_start_script.assert_awaited_once_with("My Night Script!")
    mock_api.async_stop_script.assert_awaited_once_with("My Night Script!")

    gps_ent = WiserGpsTimeStatusEntity(coordinator)
    assert gps_ent.native_value == "enabled"
    assert gps_ent.device_class == SensorDeviceClass.ENUM
    assert gps_ent.options == ["enabled", "disabled"]
    assert gps_ent.entity_registry_enabled_default is False
    coordinator._gps_config = {"enabled": False}
    assert gps_ent.native_value == "disabled"
    coordinator._gps_config = None
    assert gps_ent.native_value is None


async def test_scheduler_and_timer_error_handling(coordinator, mock_api):
    """Scheduler/timer patch failures raise HomeAssistantError."""
    mock_api.async_patch_scheduler = AsyncMock(side_effect=UnsuccessfulRequest("no"))
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_scheduler_enabled(1, True)
    mock_api.async_patch_timer = AsyncMock(side_effect=UnsuccessfulRequest("no"))
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_timer_enabled(2, False)


async def test_set_cover_protection_service_resolves_entity_id(
    hass, mock_config_entry, mock_coordinator
):
    """set_cover_protection targets entity_id and resolves load_id via coordinator."""
    await async_setup(hass, {})
    cover_load = MagicMock(id=42, device="dev_c", channel=0)
    mock_coordinator.loads = {42: cover_load}
    mock_coordinator.devices = {}
    mock_coordinator.rooms = {}
    mock_coordinator.async_set_cover_protection = AsyncMock(
        return_value={"status": "ok"}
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

    reg = er.async_get(hass)
    cover_entry = reg.async_get_or_create(
        "cover", DOMAIN, "dev_c_0", config_entry=mock_config_entry
    )
    resp = await hass.services.async_call(
        DOMAIN,
        SERVICE_SET_COVER_PROTECTION,
        {"entity_id": cover_entry.entity_id, "action": "up", "duration": 60},
        blocking=True,
        return_response=True,
    )
    assert resp == {"load_id": 42, "result": {"status": "ok"}}
    mock_coordinator.async_set_cover_protection.assert_awaited_once_with(42, "up", 60)

    # Non-Wiser / unknown entity raises translated ServiceValidationError.
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_COVER_PROTECTION,
            {"entity_id": "cover.unknown", "action": "up", "duration": 10},
            blocking=True,
        )
    assert exc.value.translation_key == "not_a_wiser_cover"


async def test_cover_protection_404_and_error(coordinator, mock_api):
    """404 raises cover_protection_unsupported; other errors raise failed."""
    mock_api.async_set_load_protection = AsyncMock(
        side_effect=ClientResponseError(MagicMock(), (), status=404)
    )
    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_set_cover_protection(1, "up", 10)
    assert exc.value.translation_key == "cover_protection_unsupported"

    mock_api.async_set_load_protection = AsyncMock(
        side_effect=UnsuccessfulRequest("boom")
    )
    with pytest.raises(ServiceValidationError) as exc2:
        await coordinator.async_set_cover_protection(1, "up", 10)
    assert exc2.value.translation_key == "cover_protection_failed"


async def test_diagnostics_includes_redacted_optional_fields(
    hass, mock_config_entry, mock_coordinator
):
    """Diagnostics exposes Wave 3e optional fields with PII redacted."""
    mock_coordinator.last_update_success = True
    mock_coordinator.last_exception = None
    mock_coordinator.update_interval = None
    mock_coordinator.last_update_success = True
    mock_coordinator.last_exception = None
    mock_coordinator.update_interval = None
    mock_coordinator.gps_config = {"enabled": True, "lat": 47.37, "lon": 8.54}
    mock_coordinator.west_groups = []
    mock_coordinator.west_group_states = {}
    mock_coordinator.schedulers = []
    mock_coordinator.timers = []
    mock_coordinator.system_conditions = []
    mock_coordinator.scripts = [{"name": "SecretScript"}]
    mock_config_entry.runtime_data = mock_coordinator
    mock_config_entry.add_to_hass(hass)

    diag = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert "47.37" not in str(diag["gps_config"])
    assert "SecretScript" not in str(diag["scripts"])
    assert diag["gps_config"]["enabled"] is True


async def test_dynamic_sync_listeners_add_and_remove_optional_entities(
    hass, mock_config_entry, mock_coordinator
):
    """Dynamic sync listeners add and remove optional entities on coordinator updates."""
    listeners: list = []

    def _add_listener(cb, context=None):
        listeners.append(cb)
        return lambda: listeners.remove(cb) if cb in listeners else None

    mock_coordinator.async_add_listener = _add_listener
    mock_coordinator.loads = {}
    mock_coordinator.load_states = {}
    mock_coordinator.devices = {}
    mock_coordinator.rooms = {}
    mock_coordinator.sensors = {}
    mock_coordinator.sensor_states = {}
    mock_coordinator.hvac_groups = {}
    mock_coordinator.hvac_states = {}
    mock_coordinator.system_flags = []
    mock_coordinator.touch_displays = {}
    mock_coordinator.device_faults = None
    mock_coordinator.standalone_jobs = {}
    mock_coordinator.system_conditions = []
    mock_coordinator.west_groups = []
    mock_coordinator.west_group_states = {}
    mock_coordinator.schedulers = []
    mock_coordinator.timers = []
    mock_coordinator.scripts = []
    mock_coordinator.gps_config = None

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

    # Dynamically populate all optional collections and fire listeners.
    cond = MagicMock(spec=SystemCondition)
    cond.id = 1
    cond.name = None
    cond.value = True
    wg = MagicMock(spec=WestGroup)
    wg.id = 2
    wg.loads = []
    sched = MagicMock(spec=Scheduler)
    sched.id = 3
    sched.name = None
    sched.enabled = True
    timer = MagicMock(spec=Timer)
    timer.id = 4
    timer.enabled = False
    mock_coordinator.system_conditions = [cond]
    mock_coordinator.west_groups = [wg]
    mock_coordinator.schedulers = [sched]
    mock_coordinator.timers = [timer]
    mock_coordinator.scripts = [{"name": "Night Mode"}]
    mock_coordinator.gps_config = {"enabled": True}

    for cb in listeners:
        cb()
    await hass.async_block_till_done()

    reg = er.async_get(hass)
    gw = "20012161"
    assert reg.async_get_entity_id("binary_sensor", DOMAIN, f"{gw}_condition_1")
    assert reg.async_get_entity_id("binary_sensor", DOMAIN, f"{gw}_westgroup_2")
    assert reg.async_get_entity_id("switch", DOMAIN, f"{gw}_scheduler_3")
    assert reg.async_get_entity_id("switch", DOMAIN, f"{gw}_timer_4")
    assert reg.async_get_entity_id("button", DOMAIN, f"{gw}_script_night_mode_start")
    assert reg.async_get_entity_id("button", DOMAIN, f"{gw}_script_night_mode_stop")
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{gw}_gps_time_status")

    # Remove all dynamic optional items and verify entity registry cleanup.
    mock_coordinator.system_conditions = []
    mock_coordinator.west_groups = []
    mock_coordinator.schedulers = []
    mock_coordinator.timers = []
    mock_coordinator.scripts = []
    for cb in listeners:
        cb()
    await hass.async_block_till_done()

    assert reg.async_get_entity_id("binary_sensor", DOMAIN, f"{gw}_condition_1") is None
    assert reg.async_get_entity_id("binary_sensor", DOMAIN, f"{gw}_westgroup_2") is None
    assert reg.async_get_entity_id("switch", DOMAIN, f"{gw}_scheduler_3") is None
    assert reg.async_get_entity_id("switch", DOMAIN, f"{gw}_timer_4") is None
    assert (
        reg.async_get_entity_id("button", DOMAIN, f"{gw}_script_night_mode_start")
        is None
    )
    assert (
        reg.async_get_entity_id("button", DOMAIN, f"{gw}_script_night_mode_stop")
        is None
    )


async def test_optional_sync_listeners_add_and_remove(
    hass, mock_config_entry, mock_coordinator
):
    """Dynamic sync listeners add and remove optional Wave 3e entities cleanly."""
    sched = MagicMock(spec=Scheduler)
    sched.id = 10
    sched.name = "Evening"
    sched.enabled = True
    timer = MagicMock(spec=Timer)
    timer.id = 11
    timer.enabled = False
    cond = MagicMock(spec=SystemCondition)
    cond.id = 12
    cond.name = None
    cond.value = False
    cond.expression = "a == b"
    wg = MagicMock(spec=WestGroup)
    wg.id = 13
    wg.loads = []

    mock_coordinator.loads = {}
    mock_coordinator.load_states = {}
    mock_coordinator.devices = {}
    mock_coordinator.rooms = {}
    mock_coordinator.sensors = {}
    mock_coordinator.hvac_groups = {}
    mock_coordinator.device_faults = None
    mock_coordinator.touch_displays = {}
    mock_coordinator.system_flags = []
    mock_coordinator.schedulers = [sched]
    mock_coordinator.timers = [timer]
    mock_coordinator.system_conditions = [cond]
    mock_coordinator.west_groups = [wg]
    mock_coordinator.west_group_states = {}
    mock_coordinator.scripts = [{"name": "Demo Script"}]
    mock_coordinator.gps_config = {"enabled": True}
    mock_coordinator.async_is_onoff_impulse_load = AsyncMock(return_value=False)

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

    reg = er.async_get(hass)
    assert reg.async_get_entity_id("switch", DOMAIN, "20012161_scheduler_10")
    assert reg.async_get_entity_id("switch", DOMAIN, "20012161_timer_11")
    assert reg.async_get_entity_id("binary_sensor", DOMAIN, "20012161_condition_12")
    assert reg.async_get_entity_id("binary_sensor", DOMAIN, "20012161_westgroup_13")
    assert reg.async_get_entity_id(
        "button", DOMAIN, "20012161_script_demo_script_start"
    )
    assert reg.async_get_entity_id("button", DOMAIN, "20012161_script_demo_script_stop")
    assert reg.async_get_entity_id("sensor", DOMAIN, "20012161_gps_time_status")
