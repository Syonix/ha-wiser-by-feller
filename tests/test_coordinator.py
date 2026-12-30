"""Tests for WiserCoordinator."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientError
from aiowiserbyfeller import (
    AuthorizationFailed,
    Button,
    Job,
    Load,
    Sensor,
    SystemFlag,
    UnauthorizedUser,
    UnsuccessfulRequest,
)
from aiowiserbyfeller.const import LOAD_SUBTYPE_ONOFF_DTO, LOAD_TYPE_ONOFF
import aiowiserbyfeller.errors
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ServiceValidationError,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    UpdateFailed,
    UpdateFailedUnreachable,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.wiser_by_feller.const import (
    DOMAIN,
    OPTIONS_ALLOW_MISSING_GATEWAY_DATA,
)
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.exceptions import UnexpectedGatewayResult

MOCK_HOST = "192.168.1.100"
MOCK_TOKEN = "61b096f3-9f20-46db-932c-c8bbf7f6011d"
# /api/info/debug response shapes — hw is a hardware version number, not a label
MOCK_GATEWAY_INFO = {
    "product": "9020.001.002",
    "instance_id": 1800,
    "sn": "20012161",
    "api": "6.0",
    "sw": "2.1.3",
    "boot": "1.3.0",
    "hw": "3",
}
MOCK_GATEWAY_INFO_GEN_A = {
    "product": "9020.001.001",
    "instance_id": 1200,
    "sn": "17210151",
    "api": "5.0",
    "sw": "1.8.2",
    "boot": "1.2.0",
    "hw": "2",
}

# ── helpers ───────────────────────────────────────────────────────────────────


def _make_bare_load(
    load_id=99, name="Mystery Load", load_type="unknown_xyz", sub_type=None
):
    """Create a genuine Load instance for _sync_unknown_type_issues tests.

    The coordinator checks `type(item) is Load` to detect base-class (unknown-type) loads.
    Load.id is a read-only property backed by raw_data, so we must use the real constructor.
    """
    return Load(
        {"id": load_id, "name": name, "type": load_type, "sub_type": sub_type},
        MagicMock(),
    )


# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def mock_api():
    """Return a fully mocked WiserByFellerAPI."""
    api = AsyncMock()
    api.auth = MagicMock()
    api.auth.host = MOCK_HOST

    api.async_get_info_debug = AsyncMock(return_value=MOCK_GATEWAY_INFO)
    api.async_get_used_loads = AsyncMock(return_value=[])
    api.async_get_rooms = AsyncMock(return_value=[])
    api.async_get_devices_detail = AsyncMock(return_value=[])
    api.async_get_jobs = AsyncMock(return_value=[])
    api.async_get_scenes = AsyncMock(return_value=[])
    api.async_get_system_flags = AsyncMock(return_value=[])
    api.async_get_sensors = AsyncMock(return_value=[])
    api.async_get_hvac_groups = AsyncMock(return_value=[])
    api.async_get_hvac_group_states = AsyncMock(return_value=[])
    api.async_get_loads_state = AsyncMock(return_value=[])
    api.async_get_system_health = AsyncMock(return_value=MOCK_GATEWAY_INFO)
    api.async_ping_device = AsyncMock(return_value=True)
    return api


@pytest.fixture
def coordinator(hass, mock_api):
    """Return a WiserCoordinator with a mocked websocket (is_idle=False)."""
    mock_ws = MagicMock()
    mock_ws.is_idle.return_value = False
    mock_ws.async_close = AsyncMock()

    with patch(
        "custom_components.wiser_by_feller.coordinator.Websocket",
        return_value=mock_ws,
    ):
        return WiserCoordinator(hass, mock_api, MOCK_HOST, MOCK_TOKEN, {})


# ── gateway version ──────────────────────────────────────────────────────────


def test_is_gen_b_true(coordinator):
    """Gateway api '6.0' → is_gen_b is True."""
    coordinator._gateway_info = MOCK_GATEWAY_INFO  # api: "6.0"
    assert coordinator.is_gen_b is True


def test_is_gen_b_false(coordinator):
    """Gateway api '5.0' → is_gen_b is False."""
    coordinator._gateway_info = MOCK_GATEWAY_INFO_GEN_A  # api: "5.0"
    assert coordinator.is_gen_b is False


def test_is_gen_b_false_when_no_gateway_info(coordinator):
    """gateway_info=None → is_gen_b is False."""
    coordinator._gateway_info = None
    assert coordinator.is_gen_b is False


def test_gateway_api_major_version_parsed(coordinator):
    """gateway_api_major_version parses the major integer from api '6.0'."""
    coordinator._gateway_info = MOCK_GATEWAY_INFO
    assert coordinator.gateway_api_major_version == 6


def test_gateway_supports_sensors_gen_b(coordinator):
    """Gen B gateway (api >= 6) → gateway_supports_sensors is True."""
    coordinator._gateway_info = MOCK_GATEWAY_INFO
    assert coordinator.gateway_supports_sensors is True


def test_gateway_supports_sensors_gen_a(coordinator):
    """Gen A gateway (api < 6) → gateway_supports_sensors is False."""
    coordinator._gateway_info = MOCK_GATEWAY_INFO_GEN_A
    assert coordinator.gateway_supports_sensors is False


# ── _async_update_data error handling ────────────────────────────────────────


async def test_timeout_raises_update_failed(coordinator, mock_api):
    """A timeout means the µGateway is unreachable."""
    mock_api.async_get_info_debug.side_effect = asyncio.TimeoutError
    with pytest.raises(UpdateFailedUnreachable, match="Timeout"):
        await coordinator._async_update_data()


async def test_authorization_failed_raises_config_entry_auth_failed(
    coordinator, mock_api
):
    """AuthorizationFailed from the API is converted to ConfigEntryAuthFailed."""
    mock_api.async_get_info_debug.side_effect = AuthorizationFailed
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_unauthorized_user_raises_config_entry_auth_failed(coordinator, mock_api):
    """UnauthorizedUser from the API is converted to ConfigEntryAuthFailed."""
    mock_api.async_get_info_debug.side_effect = UnauthorizedUser
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_unsuccessful_request_raises_update_failed(coordinator, mock_api):
    """UnsuccessfulRequest from the API is converted to UpdateFailed."""
    mock_api.async_get_info_debug.side_effect = UnsuccessfulRequest("boom")
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


# ── lazy loading ──────────────────────────────────────────────────────────────


async def test_loads_fetched_only_once(coordinator, mock_api):
    """`_loads` is None on first call → fetched. Non-None on second call → skipped."""
    await coordinator._async_update_data()
    assert mock_api.async_get_used_loads.call_count == 1

    await coordinator._async_update_data()
    assert mock_api.async_get_used_loads.call_count == 1


async def test_devices_fetched_only_once(coordinator, mock_api):
    """Devices are fetched on the first update and skipped on subsequent updates."""
    await coordinator._async_update_data()
    assert mock_api.async_get_devices_detail.call_count == 1

    await coordinator._async_update_data()
    assert mock_api.async_get_devices_detail.call_count == 1


# ── unknown type issues ───────────────────────────────────────────────────────


def test_sync_unknown_type_issues_creates_issue_for_base_load(coordinator, hass):
    """Items of exact type Load (not a subclass) → ir.async_create_issue called."""
    unknown_load = _make_bare_load()
    assert type(unknown_load) is Load  # guard: ensure the helper worked

    with (
        patch(
            "custom_components.wiser_by_feller.coordinator.ir.async_create_issue"
        ) as mock_create,
        patch("custom_components.wiser_by_feller.coordinator.ir.async_delete_issue"),
    ):
        coordinator._sync_unknown_type_issues([unknown_load], "load")
        mock_create.assert_called_once()
        # issue_id is the 3rd positional argument to ir.async_create_issue
        assert mock_create.call_args.args[2] == "unknown_load_type_99"


def _make_bare_sensor(
    sensor_id=77, name="Mystery Sensor", sensor_type="unknown_sensor_xyz"
):
    """Create a genuine Sensor instance for _sync_unknown_type_issues tests."""
    return Sensor(
        {"id": sensor_id, "name": name, "type": sensor_type},
        MagicMock(),
    )


def test_sync_unknown_type_issues_creates_issue_for_base_sensor(coordinator, hass):
    """Items of exact type Sensor when kind='sensor' → ir.async_create_issue called."""
    unknown_sensor = _make_bare_sensor()
    assert type(unknown_sensor) is Sensor

    with (
        patch(
            "custom_components.wiser_by_feller.coordinator.ir.async_create_issue"
        ) as mock_create,
        patch("custom_components.wiser_by_feller.coordinator.ir.async_delete_issue"),
    ):
        coordinator._sync_unknown_type_issues([unknown_sensor], "sensor")
        mock_create.assert_called_once()
        assert mock_create.call_args.args[1] == DOMAIN
        assert mock_create.call_args.args[2] == "unknown_sensor_type_77"
        assert mock_create.call_args.kwargs["translation_key"] == "unknown_sensor_type"


def test_sync_unknown_type_issues_deletes_issue_for_sensor_subclass(coordinator):
    """Subclasses of Sensor when kind='sensor' → ir.async_delete_issue called."""

    class KnownSensor(Sensor):
        pass

    known_sensor = KnownSensor({"id": 78, "name": "Known", "type": "temp"}, MagicMock())

    with (
        patch(
            "custom_components.wiser_by_feller.coordinator.ir.async_create_issue"
        ) as mock_create,
        patch(
            "custom_components.wiser_by_feller.coordinator.ir.async_delete_issue"
        ) as mock_delete,
    ):
        coordinator._sync_unknown_type_issues([known_sensor], "sensor")
        mock_create.assert_not_called()
        mock_delete.assert_called_once()
        assert mock_delete.call_args.args[2] == "unknown_sensor_type_78"


def test_sync_unknown_type_issues_deletes_issue_for_known_type(coordinator):
    """Items that are NOT base Load (subclass or other type) → ir.async_delete_issue called."""
    # MagicMock(spec=Sensor): type(item) is not Load → goes to else branch
    known_sensor = MagicMock(spec=Sensor)
    known_sensor.id = 10

    with patch(
        "custom_components.wiser_by_feller.coordinator.ir.async_delete_issue"
    ) as mock_delete:
        coordinator._sync_unknown_type_issues([known_sensor], "sensor")
        mock_delete.assert_called_once()
        # issue_id passed as third positional argument
        assert mock_delete.call_args.args[2] == "unknown_sensor_type_10"


def test_sync_unknown_type_issues_passes_domain(coordinator):
    """Issue is registered under the WISER domain."""
    unknown_load = _make_bare_load(load_id=5)
    assert type(unknown_load) is Load

    with patch(
        "custom_components.wiser_by_feller.coordinator.ir.async_create_issue"
    ) as mock_create:
        coordinator._sync_unknown_type_issues([unknown_load], "load")
        call_args = mock_create.call_args
        assert call_args.args[1] == DOMAIN  # second positional arg is domain


def test_sync_unknown_type_issues_links_config_entry(
    coordinator, hass, mock_config_entry
):
    """The issue belongs to the config entry, so it goes away with it."""
    mock_config_entry.add_to_hass(hass)
    coordinator.config_entry = mock_config_entry

    coordinator._sync_unknown_type_issues([_make_bare_load(load_id=5)], "load")

    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"{mock_config_entry.entry_id}_unknown_load_type_5"
    )
    assert issue is not None
    assert issue.config_entry_id == mock_config_entry.entry_id


def test_issue_ids_are_unique_per_gateway(hass, mock_api):
    """Two µGateways with the same load id get separate issues."""
    entries = []
    for host in ("10.0.0.1", "10.0.0.2"):
        entry = MockConfigEntry(domain=DOMAIN, data={"host": host, "token": "t"})
        entry.add_to_hass(hass)
        coord = WiserCoordinator(hass, mock_api, host, "t", {})
        coord.config_entry = entry
        coord._sync_unknown_type_issues([_make_bare_load(load_id=5)], "load")
        entries.append(entry)

    issues = ir.async_get(hass).issues
    for entry in entries:
        issue = issues[(DOMAIN, f"{entry.entry_id}_unknown_load_type_5")]
        assert issue.config_entry_id == entry.entry_id


def test_device_fault_cleanup_keeps_other_gateways(
    coordinator, hass, mock_config_entry
):
    """Clearing faults of one µGateway leaves the other's fault issues alone."""
    mock_config_entry.add_to_hass(hass)
    coordinator.config_entry = mock_config_entry
    ir.async_create_issue(
        hass,
        DOMAIN,
        "OTHER_device_fault_1_0_2",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="device_fault_2",
    )
    coordinator._device_faults = {}

    coordinator._sync_device_fault_issues()

    assert ir.async_get(hass).async_get_issue(DOMAIN, "OTHER_device_fault_1_0_2")


# ── async_is_onoff_impulse_load ───────────────────────────────────────────────


async def test_async_is_onoff_impulse_load_true(coordinator, mock_api):
    """OnOff DTO load with delay_ms < 10000 is identified as an impulse load."""
    load = MagicMock()
    load.type = LOAD_TYPE_ONOFF
    load.sub_type = LOAD_SUBTYPE_ONOFF_DTO
    load.device = "DEV001"
    load.channel = 0

    mock_api.async_get_device_config.return_value = {
        "id": "cfg-1",
        "outputs": [{"delay_ms": 500}],
    }

    result = await coordinator.async_is_onoff_impulse_load(load)
    assert result is True
    mock_api.async_discard_device_config.assert_awaited_once_with("cfg-1")


async def test_async_is_onoff_impulse_load_false_long_delay(coordinator, mock_api):
    """OnOff DTO load with delay_ms >= 10000 is a Minuterie, not an impulse load."""
    load = MagicMock()
    load.type = LOAD_TYPE_ONOFF
    load.sub_type = LOAD_SUBTYPE_ONOFF_DTO
    load.device = "DEV001"
    load.channel = 0

    # delay >= 10000 ms → Minuterie, not impulse
    mock_api.async_get_device_config.return_value = {
        "id": "cfg-2",
        "outputs": [{"delay_ms": 30000}],
    }

    result = await coordinator.async_is_onoff_impulse_load(load)
    assert result is False
    mock_api.async_discard_device_config.assert_awaited_once_with("cfg-2")


async def test_async_is_onoff_impulse_load_false_wrong_type(coordinator):
    """Non-OnOff load type is never an impulse load."""
    load = MagicMock()
    load.type = "dim"
    load.sub_type = None

    result = await coordinator.async_is_onoff_impulse_load(load)
    assert result is False


# ── ws_update_data ────────────────────────────────────────────────────────────


def test_ws_update_data_load_updates_states(coordinator):
    """WebSocket 'load' event updates coordinator._load_states for that load ID."""
    coordinator._load_states = {1: {"bri": 0}}
    new_state = {"bri": 10000}

    with patch.object(coordinator, "async_set_updated_data"):
        coordinator.ws_update_data({"load": {"id": 1, "state": new_state}})

    assert coordinator._load_states[1] == new_state


def test_ws_update_data_sensor_updates_states(coordinator):
    """WebSocket 'sensor' event updates coordinator._sensor_states for that sensor ID."""
    coordinator._sensor_states = {5: {}}
    sensor_data = {"id": 5, "temperature": 21.5}

    with patch.object(coordinator, "async_set_updated_data"):
        coordinator.ws_update_data({"sensor": sensor_data})

    assert coordinator._sensor_states[5] == sensor_data


def test_ws_update_data_hvacgroup_updates_states(coordinator):
    """WebSocket 'hvacgroup' event updates coordinator._hvac_states for that group ID."""
    coordinator._hvac_states = {10: {}}
    hvac_state = {"mode": "heat", "temp": 22.0}

    with patch.object(coordinator, "async_set_updated_data"):
        coordinator.ws_update_data({"hvacgroup": {"id": 10, "state": hvac_state}})

    assert coordinator._hvac_states[10] == hvac_state


def test_ws_partitioned_ids_do_not_collide(coordinator):
    """Identical numeric IDs across loads, sensors, and HVAC groups stay partitioned."""
    coordinator._load_states = {}
    coordinator._sensor_states = {}
    coordinator._hvac_states = {}

    with patch.object(coordinator, "async_set_updated_data"):
        coordinator.ws_update_data({"load": {"id": 1, "state": {"bri": 5000}}})
        coordinator.ws_update_data({"sensor": {"id": 1, "value": 21.5}})
        coordinator.ws_update_data({"hvacgroup": {"id": 1, "state": {"mode": "heat"}}})

    assert coordinator.load_states == {1: {"bri": 5000}}
    assert coordinator.sensor_states == {1: {"id": 1, "value": 21.5}}
    assert coordinator.hvac_states == {1: {"mode": "heat"}}


def test_ws_update_data_flag_updates_existing_flag(coordinator):
    """WebSocket 'flag' event updates the cached flag object and notifies."""
    flag = SystemFlag(
        {"id": 152, "symbol": "warning", "value": False, "name": "Warnung"},
        MagicMock(),
    )
    coordinator._load_states = {}
    coordinator._system_flags = [flag]

    with patch.object(coordinator, "async_set_updated_data") as mock_update:
        coordinator.ws_update_data(
            {"flag": {"id": 152, "symbol": "warning", "value": True, "name": "Warnung"}}
        )

    assert flag.value is True
    mock_update.assert_called_once()


def test_ws_update_data_flag_adds_unknown_flag(coordinator):
    """WebSocket 'flag' event for an unknown flag adds it to the cache."""
    coordinator._load_states = {}
    coordinator._system_flags = []

    with patch.object(coordinator, "async_set_updated_data") as mock_update:
        coordinator.ws_update_data({"flag": {"id": 5, "symbol": "new", "value": True}})

    assert len(coordinator._system_flags) == 1
    assert coordinator._system_flags[0].id == 5
    mock_update.assert_called_once()


def test_ws_update_data_button_fires_bus_event(coordinator):
    """WebSocket 'button' event is fired on the bus and does not touch state."""
    coordinator._load_states = {}
    coordinator.config_entry = MagicMock(entry_id="abc123")
    coordinator.hass = MagicMock()

    with patch.object(coordinator, "async_set_updated_data") as mock_update:
        coordinator.ws_update_data(
            {"button": {"id": 53, "cmd": {"event": "press", "type": "down"}}}
        )

    mock_update.assert_not_called()  # button events don't refresh entity state
    coordinator.hass.bus.async_fire.assert_called_once_with(
        "wiser_by_feller_button_event",
        {
            "config_entry_id": "abc123",
            "button_id": 53,
            "event": "press",
            "type": "down",
        },
    )


def test_ws_update_data_noop_when_states_none(coordinator):
    """ws_update_data returns early when all partitioned states are None."""
    coordinator._load_states = None
    coordinator._sensor_states = None
    coordinator._hvac_states = None

    with patch.object(coordinator, "async_set_updated_data") as mock_update:
        coordinator.ws_update_data({"load": {"id": 1, "state": {}}})

    mock_update.assert_not_called()
    assert coordinator._load_states is None


async def test_ws_receives_hass_clientsession(hass, mock_api):
    """WiserCoordinator injects the provided ClientSession, heartbeat, and max_errors."""
    mock_session = MagicMock()
    with patch(
        "custom_components.wiser_by_feller.coordinator.Websocket"
    ) as mock_ws_cls:
        WiserCoordinator(
            hass, mock_api, MOCK_HOST, MOCK_TOKEN, {}, session=mock_session
        )

    assert mock_ws_cls.call_args.kwargs["session"] is mock_session
    assert mock_ws_cls.call_args.kwargs["heartbeat"] == 60.0
    assert mock_ws_cls.call_args.kwargs["max_errors"] is None


def test_ws_connected_property(coordinator):
    """ws_connected reflects WebSocket idle state and handles errors."""
    coordinator._ws.is_idle.return_value = False
    assert coordinator.ws_connected is True

    coordinator._ws.is_idle.return_value = True
    assert coordinator.ws_connected is False

    coordinator._ws.is_idle.side_effect = RuntimeError("boom")
    assert coordinator.ws_connected is None


async def test_ws_database_hash_triggers_debounced_refresh(coordinator, mock_api):
    """database_hash WS event atomically swaps topology caches and ignores duplicates."""
    old_load = MagicMock(id=1)
    new_load = MagicMock(id=2, type="dim", sub_type=None, device="d1", channel=0)
    mock_api.async_get_used_loads = AsyncMock(return_value=[new_load])
    mock_api.async_get_devices_detail = AsyncMock(return_value=[])
    mock_api.async_get_loads_state = AsyncMock(
        return_value=[{"id": 2, "state": {"bri": 1000}}]
    )
    coordinator._gateway_info = MOCK_GATEWAY_INFO
    coordinator._loads = {1: old_load}
    coordinator._devices = {"old_dev": MagicMock()}
    coordinator._load_states = {1: {"bri": 0}}
    coordinator.async_set_updated_data = MagicMock()

    with patch(
        "custom_components.wiser_by_feller.coordinator.TOPOLOGY_REFRESH_DEBOUNCE_SECONDS",
        0,
    ):
        coordinator.ws_update_data({"database_hash": "hash_1"})
        assert coordinator._topology_refresh_task is not None
        # Same hash should not re-schedule.
        first_task = coordinator._topology_refresh_task
        coordinator.ws_update_data({"database_hash": "hash_1"})
        assert coordinator._topology_refresh_task is first_task
        await first_task

    assert coordinator._loads == {2: new_load}
    assert coordinator._devices == {}
    assert coordinator._load_states == {2: {"bri": 1000}}
    coordinator.async_set_updated_data.assert_called_once()


async def test_ws_database_hash_preserves_cache_on_failure(coordinator, mock_api):
    """A failed topology refresh never wipes existing coordinator caches."""
    old_load = MagicMock(id=1)
    old_dev = MagicMock()
    coordinator._loads = {1: old_load}
    coordinator._devices = {"dev1": old_dev}
    coordinator._load_states = {1: {"bri": 500}}
    mock_api.async_get_used_loads = AsyncMock(side_effect=UnsuccessfulRequest("boom"))

    with patch(
        "custom_components.wiser_by_feller.coordinator.TOPOLOGY_REFRESH_DEBOUNCE_SECONDS",
        0,
    ):
        coordinator.ws_update_data({"database_hash": "hash_2"})
        await coordinator._topology_refresh_task

    assert coordinator._loads == {1: old_load}
    assert coordinator._devices == {"dev1": old_dev}
    assert coordinator._load_states == {1: {"bri": 500}}


async def test_ws_reconnect_does_not_cancel_topology_refresh(coordinator):
    """ws_reconnect leaves an active topology refresh task running."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow_task():
        started.set()
        await release.wait()

    task = asyncio.create_task(_slow_task())
    coordinator._topology_refresh_task = task
    await started.wait()

    await coordinator.ws_reconnect()

    assert not task.cancelled()
    assert not task.done()
    coordinator._ws.async_close.assert_awaited_once()
    coordinator._ws.reset_error_count.assert_called_once()
    coordinator._ws.init.assert_called_once()

    release.set()
    await task


async def test_ws_close_cancels_topology_refresh(coordinator):
    """ws_close cancels any pending topology refresh task."""
    started = asyncio.Event()

    async def _slow_task():
        started.set()
        await asyncio.sleep(60)

    task = asyncio.create_task(_slow_task())
    coordinator._topology_refresh_task = task
    await started.wait()

    await coordinator.ws_close()

    assert task.cancelled()
    assert coordinator._topology_refresh_task is None
    coordinator._ws.async_close.assert_awaited_once()


def test_ws_unknown_event_does_not_notify(coordinator):
    """Unknown WS payloads return early without waking all entities."""
    coordinator._load_states = {1: {"bri": 0}}
    with patch.object(coordinator, "async_set_updated_data") as mock_update:
        coordinator.ws_update_data({"something_unknown": {"foo": "bar"}})
    mock_update.assert_not_called()


def test_ws_malformed_payloads_ignored(coordinator):
    """Incomplete or malformed WS payloads do not crash or wake entities."""
    coordinator._load_states = {1: {"bri": 0}}
    coordinator._sensor_states = {}
    coordinator._hvac_states = {}
    coordinator._device_faults = {}
    with patch.object(coordinator, "async_set_updated_data") as mock_update:
        coordinator.ws_update_data({"load": {"id": 1}})
        coordinator.ws_update_data({"load": "bad"})
        coordinator.ws_update_data({"sensor": {"value": 21.5}})
        coordinator.ws_update_data({"hvacgroup": {"id": 3}})
        coordinator.ws_update_data({"flag": {"symbol": "missing_id"}})
        coordinator.ws_update_data({"device": {"id": "d1", "fault": {"output": 0}}})
    mock_update.assert_not_called()


async def test_first_refresh_fetches_sensors_once(coordinator, mock_api):
    """First refresh reuses fetched sensors for sensor_states instead of fetching twice."""
    sensor = MagicMock(id=7, raw_data={"id": 7, "value": 22.0})
    mock_api.async_get_sensors = AsyncMock(return_value=[sensor])

    await coordinator._async_update_data()

    assert mock_api.async_get_sensors.call_count == 1
    assert coordinator.sensor_states == {7: {"id": 7, "value": 22.0}}


async def test_diagnostic_poll_interval_skips_frequent_polls(coordinator, mock_api):
    """system_health is only polled once per DIAGNOSTIC_POLL_INTERVAL."""
    await coordinator._async_update_data()
    assert mock_api.async_get_system_health.call_count == 1

    # Immediate second poll skips diagnostic refresh.
    await coordinator._async_update_data()
    assert mock_api.async_get_system_health.call_count == 1

    # Once DIAGNOSTIC_POLL_INTERVAL has elapsed, diagnostics are refreshed again.
    coordinator._last_diagnostic_poll -= 601.0
    await coordinator._async_update_data()
    assert mock_api.async_get_system_health.call_count == 2


async def test_find_button_cleanup_ignores_request_errors(coordinator, mock_api):
    """Cleanup error in async_find_button finally does not mask the button result."""
    mock_api.async_find_buttons = AsyncMock(
        side_effect=[None, ClientError("disconnect")]
    )
    coordinator._managed_buttons = {}

    async def _set_result():
        await asyncio.sleep(0)
        coordinator._findme_button_future.set_result({"device": "0001", "channel": 1})

    task = asyncio.create_task(_set_result())
    result = await coordinator.async_find_button()
    await task

    assert result == {"button_id": None, "device": "0001", "channel": 1}


async def test_device_config_lock_serializes_transactions(coordinator, mock_api):
    """Concurrent device config transactions on the same device do not overlap."""
    active = 0
    max_active = 0

    async def _get_cfg(device_id):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        return {"id": f"cfg-{device_id}"}

    async def _discard_cfg(cfg_id):
        nonlocal active
        await asyncio.sleep(0.01)
        active -= 1

    mock_api.async_get_device_config = AsyncMock(side_effect=_get_cfg)
    mock_api.async_set_device_touch_display_config = AsyncMock(
        return_value={"touch_lock": True}
    )
    mock_api.async_apply_device_config = AsyncMock(side_effect=_discard_cfg)
    coordinator._touch_displays = {}

    await asyncio.gather(
        coordinator.async_set_touch_display("dev1", {"touch_lock": True}),
        coordinator.async_set_touch_display("dev1", {"touch_lock": False}),
    )

    assert max_active == 1


async def test_hvac_config_lock_serializes_transactions(coordinator, mock_api):
    """Concurrent HVAC config transactions on the same group do not overlap."""
    active = 0
    max_active = 0

    async def _create_cfg(group_id):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        return {"id": f"hcfg-{group_id}"}

    async def _apply_cfg(cfg_id):
        nonlocal active
        await asyncio.sleep(0.01)
        active -= 1

    mock_api.async_create_hvac_group_config = AsyncMock(side_effect=_create_cfg)
    mock_api.async_update_hvac_group_config = AsyncMock()
    mock_api.async_apply_hvac_group_config = AsyncMock(side_effect=_apply_cfg)
    coordinator._hvac_group_operations = {}

    await asyncio.gather(
        coordinator.async_set_hvac_group_operation(1, "cooling"),
        coordinator.async_set_hvac_group_operation(1, "heating"),
    )

    assert max_active == 1


async def test_ws_updater_event_stores_state_and_refreshes_deployment(coordinator):
    """Updater WS event records last_updater_event and refreshes firmware deployment."""
    deployment = MagicMock()
    deployment.async_request_refresh = AsyncMock()
    coordinator.firmware_deployment = deployment

    coordinator.ws_update_data({"updater": {"state": "downloading", "progress": 50}})
    await coordinator.hass.async_block_till_done()

    assert coordinator.last_updater_event == {"state": "downloading", "progress": 50}
    deployment.async_request_refresh.assert_awaited_once()


async def test_async_is_onoff_impulse_load_caches_and_discards_config(
    coordinator, mock_api
):
    """Impulse load check discards device config in finally and caches result."""
    load = MagicMock()
    load.id = 42
    load.type = "onoff"
    load.sub_type = "dto"
    load.device = "000004d7"
    load.channel = 0
    mock_api.async_get_device_config = AsyncMock(
        return_value={"id": "cfg-1", "outputs": [{"delay_ms": 500}]}
    )
    mock_api.async_discard_device_config = AsyncMock()

    assert await coordinator.async_is_onoff_impulse_load(load) is True
    assert await coordinator.async_is_onoff_impulse_load(load) is True

    mock_api.async_get_device_config.assert_awaited_once_with("000004d7")
    mock_api.async_discard_device_config.assert_awaited_once_with("cfg-1")


# ── resolve_managed_button_fields ─────────────────────────────────────────────


def _make_button(button_id=1, device_id="00019edc", channel=0, job_id=None):
    button = MagicMock()
    button.id = button_id
    button.device = device_id
    button.channel = channel
    raw = {"id": button_id, "device": device_id, "channel": channel}
    if job_id is not None:
        raw["job"] = job_id
    button.raw_data = raw
    return button


def _make_device_for_coord(
    comm_name_c="Dimmer Plus", comm_name_a="Dimmer", outputs=None, inputs=None
):
    device = MagicMock()
    device.c = {"comm_name": comm_name_c, "comm_ref": "ABC", "fw_version": "1.0"}
    device.a = {"comm_name": comm_name_a, "comm_ref": "ABC", "fw_version": "1.0"}
    device.outputs = outputs or []
    device.inputs = inputs or []
    return device


def _make_scene_for_coord(scene_id=1, name="Movie Night", job_id=100):
    scene = MagicMock()
    scene.id = scene_id
    scene.name = name
    scene.job = job_id
    return scene


def test_resolve_button_fields_empty_when_managed_buttons_none(coordinator):
    """Returns all-None when managed_buttons has not been loaded yet."""
    coordinator._managed_buttons = None
    coordinator._devices = {}
    assert coordinator.resolve_managed_button_fields(1) == {
        "room_name": None,
        "device_name": None,
        "scene_name": None,
        "channel_type": None,
        "channel_position": None,
    }


def test_resolve_button_fields_empty_when_devices_none(coordinator):
    """Returns all-None when the device list has not been loaded yet."""
    coordinator._managed_buttons = {1: _make_button(button_id=1)}
    coordinator._devices = None
    assert coordinator.resolve_managed_button_fields(1) == {
        "room_name": None,
        "device_name": None,
        "scene_name": None,
        "channel_type": None,
        "channel_position": None,
    }


def test_resolve_button_fields_empty_when_button_not_found(coordinator):
    """Returns all-None when the button ID is not in managed_buttons."""
    coordinator._managed_buttons = {}
    coordinator._devices = {}
    assert coordinator.resolve_managed_button_fields(99) == {
        "room_name": None,
        "device_name": None,
        "scene_name": None,
        "channel_type": None,
        "channel_position": None,
    }


def test_resolve_button_fields_empty_when_device_not_found(coordinator):
    """Returns all-None when the button's device ID is not in the devices dict."""
    coordinator._managed_buttons = {1: _make_button(button_id=1, device_id="missing")}
    coordinator._devices = {}
    assert coordinator.resolve_managed_button_fields(1) == {
        "room_name": None,
        "device_name": None,
        "scene_name": None,
        "channel_type": None,
        "channel_position": None,
    }


def test_resolve_button_fields_returns_device_name_without_room(coordinator):
    """Returns device_name and None room when the device has no linked load or room."""
    coordinator._managed_buttons = {1: _make_button(button_id=1, device_id="dev1")}
    coordinator._devices = {"dev1": _make_device_for_coord()}
    coordinator._loads = {}
    coordinator._rooms = {}
    coordinator._scenes = {}
    result = coordinator.resolve_managed_button_fields(1)
    assert result["device_name"] is not None
    assert result["room_name"] is None
    assert result["scene_name"] is None


def test_resolve_button_fields_returns_room_from_load(coordinator):
    """Returns room name resolved via the device output → load → room chain."""
    load = MagicMock()
    load.room = 42
    device = _make_device_for_coord(outputs=[{"load": 7}])
    coordinator._managed_buttons = {1: _make_button(button_id=1, device_id="dev1")}
    coordinator._devices = {"dev1": device}
    coordinator._loads = {7: load}
    coordinator._rooms = {42: {"name": "Living Room"}}
    coordinator._scenes = {}
    result = coordinator.resolve_managed_button_fields(1)
    assert result["room_name"] == "Living Room"


def test_resolve_button_fields_returns_scene_from_matching_job(coordinator):
    """Returns scene name when the button's job ID matches a scene's job ID."""
    coordinator._managed_buttons = {
        1: _make_button(button_id=1, device_id="dev1", job_id=100)
    }
    coordinator._devices = {"dev1": _make_device_for_coord()}
    coordinator._loads = {}
    coordinator._rooms = {}
    coordinator._scenes = {1: _make_scene_for_coord(job_id=100, name="Movie Night")}
    result = coordinator.resolve_managed_button_fields(1)
    assert result["scene_name"] == "Movie Night"


def test_resolve_button_fields_scene_none_when_no_matching_job(coordinator):
    """Returns scene=None when no scene has a job that matches the button's job."""
    coordinator._managed_buttons = {
        1: _make_button(button_id=1, device_id="dev1", job_id=999)
    }
    coordinator._devices = {"dev1": _make_device_for_coord()}
    coordinator._loads = {}
    coordinator._rooms = {}
    coordinator._scenes = {1: _make_scene_for_coord(job_id=100)}
    assert coordinator.resolve_managed_button_fields(1)["scene_name"] is None


def test_resolve_button_fields_scene_none_when_button_has_no_job(coordinator):
    """Returns scene=None when the button has no job in its raw_data."""
    coordinator._managed_buttons = {1: _make_button(button_id=1, device_id="dev1")}
    coordinator._devices = {"dev1": _make_device_for_coord()}
    coordinator._loads = {}
    coordinator._rooms = {}
    coordinator._scenes = {1: _make_scene_for_coord(job_id=100)}
    assert coordinator.resolve_managed_button_fields(1)["scene_name"] is None


# ── async_register_button / async_unregister_button ──────────────────────────


async def test_register_button_calls_api_and_refreshes_cache(coordinator, mock_api):
    """Registering a button posts to the API and refreshes the managed cache."""
    button = _make_button(button_id=7, device_id="00019edc", channel=1)
    mock_api.async_create_button = AsyncMock(return_value=[button])
    mock_api.async_get_managed_buttons = AsyncMock(return_value=[button])

    result = await coordinator.async_register_button("00019edc", 1)

    mock_api.async_create_button.assert_awaited_once_with("00019edc", 1)
    mock_api.async_get_managed_buttons.assert_awaited_once()
    assert result is button
    assert coordinator._managed_buttons == {7: button}


async def test_register_button_survives_single_object_response(coordinator, mock_api):
    """A single-object POST response (observed firmware behavior) is handled gracefully.

    The µGateway has been observed returning the created button as one JSON
    object instead of the list the API spec declares (reported upstream). The
    library then iterates the dict keys, producing Button instances whose
    raw_data is a string. The coordinator must skip those and resolve the
    button from the refreshed managed cache.
    """
    # What aiowiserbyfeller produces when the gateway returns a single object:
    garbage = [Button(key, MagicMock()) for key in ("id", "device", "channel")]
    created = _make_button(button_id=9, device_id="00019edc", channel=1)
    mock_api.async_create_button = AsyncMock(return_value=garbage)
    mock_api.async_get_managed_buttons = AsyncMock(return_value=[created])

    result = await coordinator.async_register_button("00019edc", 1)

    assert result is created


async def test_register_button_falls_back_to_managed_cache(coordinator, mock_api):
    """When the POST response lacks the button, it is found in the refreshed cache."""
    other = _make_button(button_id=1, device_id="aabbccdd", channel=0)
    created = _make_button(button_id=8, device_id="00019edc", channel=2)
    mock_api.async_create_button = AsyncMock(return_value=[other])
    mock_api.async_get_managed_buttons = AsyncMock(return_value=[other, created])

    result = await coordinator.async_register_button("00019edc", 2)

    assert result is created


async def test_register_button_missing_result_raises(coordinator, mock_api):
    """When neither the response nor the cache has the button, a clear error is raised."""
    mock_api.async_create_button = AsyncMock(return_value=[])
    mock_api.async_get_managed_buttons = AsyncMock(return_value=[])

    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_register_button("00019edc", 0)

    assert exc.value.translation_key == "button_register_failed"


async def test_register_button_api_error_raises_translated(coordinator, mock_api):
    """An API error during registration maps to a translated validation error."""
    mock_api.async_create_button = AsyncMock(
        side_effect=UnsuccessfulRequest("input already assigned")
    )
    mock_api.async_get_managed_buttons = AsyncMock(return_value=[])

    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_register_button("00019edc", 0)

    assert exc.value.translation_key == "button_register_failed"
    assert exc.value.translation_placeholders == {"error": "input already assigned"}
    mock_api.async_get_managed_buttons.assert_not_awaited()


async def test_unregister_button_calls_api_and_refreshes_cache(coordinator, mock_api):
    """Unregistering a button deletes it via the API and refreshes the cache."""
    button = _make_button(button_id=7, device_id="00019edc", channel=1)
    mock_api.async_delete_button = AsyncMock(return_value=button)
    mock_api.async_get_managed_buttons = AsyncMock(return_value=[])

    result = await coordinator.async_unregister_button(7)

    mock_api.async_delete_button.assert_awaited_once_with(7)
    mock_api.async_get_managed_buttons.assert_awaited_once()
    assert result is button
    assert coordinator._managed_buttons == {}


async def test_unregister_button_api_error_raises_translated(coordinator, mock_api):
    """An API error during unregistration maps to a translated validation error."""
    mock_api.async_delete_button = AsyncMock(
        side_effect=UnsuccessfulRequest("api not found")
    )
    mock_api.async_get_managed_buttons = AsyncMock(return_value=[])

    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_unregister_button(7)

    assert exc.value.translation_key == "button_unregister_failed"
    assert exc.value.translation_placeholders == {"error": "api not found"}
    mock_api.async_get_managed_buttons.assert_not_awaited()


# ── system flag mutations ─────────────────────────────────────────────────────


def _make_system_flag(flag_id=3, symbol="holiday", value=False, name=None):
    raw = {"id": flag_id, "symbol": symbol, "value": value}
    if name is not None:
        raw["name"] = name
    return SystemFlag(raw, MagicMock())


async def test_create_system_flag_posts_payload_and_refreshes(coordinator, mock_api):
    """Creating a flag posts the payload, refreshes the cache and notifies."""
    created = _make_system_flag(flag_id=5, symbol="holiday")
    mock_api.async_create_system_flag = AsyncMock(return_value=created)
    mock_api.async_get_system_flags = AsyncMock(return_value=[created])

    with patch.object(coordinator, "async_set_updated_data") as mock_notify:
        result = await coordinator.async_create_system_flag("holiday")

    payload = mock_api.async_create_system_flag.await_args.args[0]
    assert payload.raw_data == {"symbol": "holiday", "value": False}
    mock_api.async_get_system_flags.assert_awaited_once()
    mock_notify.assert_called_once()
    assert result is created


async def test_create_system_flag_includes_optional_name(coordinator, mock_api):
    """A provided name and initial value are included in the POST payload."""
    created = _make_system_flag(flag_id=5, symbol="holiday", value=True, name="Holiday")
    mock_api.async_create_system_flag = AsyncMock(return_value=created)
    mock_api.async_get_system_flags = AsyncMock(return_value=[created])

    with patch.object(coordinator, "async_set_updated_data"):
        await coordinator.async_create_system_flag(
            "holiday", value=True, name="Holiday"
        )

    payload = mock_api.async_create_system_flag.await_args.args[0]
    assert payload.raw_data == {"symbol": "holiday", "value": True, "name": "Holiday"}


async def test_create_system_flag_api_error_raises_translated(coordinator, mock_api):
    """An API error during creation maps to a translated validation error."""
    mock_api.async_create_system_flag = AsyncMock(
        side_effect=UnsuccessfulRequest("symbol already exists")
    )

    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_create_system_flag("holiday")

    assert exc.value.translation_key == "system_flag_create_failed"
    assert exc.value.translation_placeholders == {"error": "symbol already exists"}
    mock_api.async_get_system_flags.assert_not_awaited()


async def test_update_system_flag_sends_partial_patch(coordinator, mock_api):
    """Only the provided keys are patched; the PATCH response is returned."""
    raw = {"id": 3, "symbol": "holiday", "value": False, "name": "Holiday"}
    mock_api.async_patch_system_flag = AsyncMock(return_value=raw)
    mock_api.async_get_system_flags = AsyncMock(return_value=[])

    with patch.object(coordinator, "async_set_updated_data") as mock_notify:
        result = await coordinator.async_update_system_flag(3, name="Holiday")

    mock_api.async_patch_system_flag.assert_awaited_once_with(3, {"name": "Holiday"})
    mock_notify.assert_called_once()
    assert result.raw_data == raw


async def test_update_system_flag_api_error_raises_translated(coordinator, mock_api):
    """An API error during update maps to a translated validation error."""
    mock_api.async_patch_system_flag = AsyncMock(
        side_effect=UnsuccessfulRequest("api not found")
    )

    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_update_system_flag(3, name="x")

    assert exc.value.translation_key == "system_flag_update_failed"


async def test_delete_system_flag_calls_api_and_refreshes(coordinator, mock_api):
    """Deleting a flag calls the API, refreshes the cache and notifies."""
    deleted = _make_system_flag(flag_id=3)
    mock_api.async_delete_system_flag = AsyncMock(return_value=deleted)
    mock_api.async_get_system_flags = AsyncMock(return_value=[])

    with patch.object(coordinator, "async_set_updated_data") as mock_notify:
        result = await coordinator.async_delete_system_flag(3)

    mock_api.async_delete_system_flag.assert_awaited_once_with(3)
    mock_api.async_get_system_flags.assert_awaited_once()
    mock_notify.assert_called_once()
    assert result is deleted


async def test_delete_system_flag_api_error_raises_translated(coordinator, mock_api):
    """An API error during deletion maps to a translated validation error."""
    mock_api.async_delete_system_flag = AsyncMock(
        side_effect=UnsuccessfulRequest("api not found")
    )

    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_delete_system_flag(3)

    assert exc.value.translation_key == "system_flag_delete_failed"


# ── scene flag assignment ─────────────────────────────────────────────────────


def _mock_job_api(mock_api, job_id=100, flag_values=None):
    """Wire job get/update mocks; return the dict capturing the PUT payload."""
    job = Job({"id": job_id, "flag_values": flag_values or []}, MagicMock())
    mock_api.async_get_job = AsyncMock(return_value=job)
    put_payload = {}

    async def _update_job(updated):
        put_payload.update(updated.raw_data)
        return updated

    mock_api.async_update_job = AsyncMock(side_effect=_update_job)
    return put_payload


async def test_assign_scene_flag_adds_flag_value(coordinator, mock_api):
    """Assigning adds the flag value to the job and refreshes the job cache."""
    put_payload = _mock_job_api(mock_api, flag_values=[{"flag": 1, "value": False}])

    result = await coordinator.async_assign_scene_flag(100, 2, True)

    assert put_payload["flag_values"] == [
        {"flag": 1, "value": False},
        {"flag": 2, "value": True},
    ]
    mock_api.async_get_jobs.assert_awaited_once()
    assert {"flag": 2, "value": True} in result


async def test_assign_scene_flag_replaces_existing_value(coordinator, mock_api):
    """Re-assigning an already assigned flag replaces its value instead of duplicating."""
    put_payload = _mock_job_api(mock_api, flag_values=[{"flag": 2, "value": True}])

    await coordinator.async_assign_scene_flag(100, 2, False)

    assert put_payload["flag_values"] == [{"flag": 2, "value": False}]


async def test_assign_scene_flag_api_error_raises_translated(coordinator, mock_api):
    """An API error during assignment maps to a translated validation error."""
    mock_api.async_get_job = AsyncMock(side_effect=UnsuccessfulRequest("api not found"))

    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_assign_scene_flag(100, 2, True)

    assert exc.value.translation_key == "scene_flag_assign_failed"


async def test_unassign_scene_flag_removes_flag_value(coordinator, mock_api):
    """Unassigning removes the flag value from the job."""
    put_payload = _mock_job_api(
        mock_api,
        flag_values=[{"flag": 1, "value": False}, {"flag": 2, "value": True}],
    )

    result = await coordinator.async_unassign_scene_flag(100, 2)

    assert put_payload["flag_values"] == [{"flag": 1, "value": False}]
    assert result == [{"flag": 1, "value": False}]


async def test_unassign_scene_flag_not_assigned_raises(coordinator, mock_api):
    """Unassigning a flag that is not assigned raises a clear error."""
    _mock_job_api(mock_api, flag_values=[{"flag": 1, "value": False}])

    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_unassign_scene_flag(100, 2)

    assert exc.value.translation_key == "scene_flag_not_assigned"
    mock_api.async_update_job.assert_not_awaited()


async def test_ws_not_reconnected_before_ws_init(coordinator, mock_api, caplog):
    """_async_update_data must not start the WebSocket before ws_init() is called."""
    coordinator._ws.is_idle.return_value = True

    with caplog.at_level(logging.WARNING):
        await coordinator._async_update_data()

    coordinator._ws.init.assert_not_called()
    assert coordinator._ws_was_idle is False
    assert not [r for r in caplog.records if "idle" in r.message.lower()]


async def test_ws_idle_logs_warning_once(coordinator, mock_api, caplog):
    """WebSocket idle triggers a warning only on the first detection, not every poll."""
    coordinator._ws_initialized = True
    coordinator._ws.is_idle.return_value = True

    with caplog.at_level(logging.WARNING):
        await coordinator._async_update_data()
        await coordinator._async_update_data()

    warnings = [r for r in caplog.records if "idle" in r.message.lower()]
    assert len(warnings) == 1
    assert coordinator._ws_was_idle is True


async def test_ws_idle_recovery_logs_info(coordinator, mock_api, caplog):
    """After being idle, a successful reconnect logs an info recovery message."""
    coordinator._ws_initialized = True
    coordinator._ws_was_idle = True
    coordinator._ws.is_idle.return_value = False

    with caplog.at_level(logging.INFO):
        await coordinator._async_update_data()

    assert coordinator._ws_was_idle is False
    assert any("re-established" in r.message.lower() for r in caplog.records)


# ── status light ──────────────────────────────────────────────────────────────


def _status_light_call(**overrides):
    """Build a ServiceCall-like stub for async_set_status_light."""
    data = {
        "device": "000004d7",
        "channel": "0",
        "color": [26, 188, 242],
        "brightness_on": 100,
    }
    data.update(overrides)
    call = MagicMock()
    call.data = data
    return call


def _prepare_status_light(coordinator, mock_api, inputs=None):
    """Wire up the device lookups async_set_status_light needs."""
    device = MagicMock()
    device.serial_number = "20012161"
    if inputs is None:
        inputs = [{"type": "button", "sub_type": "scene"} for _ in range(4)]
    coordinator._device_ids_by_serial = {"20012161": "wiser-device-1"}
    coordinator._devices = {"wiser-device-1": MagicMock(inputs=inputs)}
    mock_api.async_get_device_config = AsyncMock(return_value={"id": "config-7"})
    mock_api.async_set_device_input_config = AsyncMock()
    mock_api.async_apply_device_config = AsyncMock()
    return device


async def test_set_status_light_without_color_off_omits_color_keys(
    coordinator, mock_api
):
    """Without color_off, only `color` is sent (no foreground/background color)."""
    device = _prepare_status_light(coordinator, mock_api)

    with patch("custom_components.wiser_by_feller.coordinator.dr.async_get") as mock_dr:
        mock_dr.return_value.async_get.return_value = device
        await coordinator.async_set_status_light(_status_light_call())

    _, _, data = mock_api.async_set_device_input_config.call_args.args
    assert data["color"] == "#1abcf2"
    assert "foreground_color" not in data
    assert "background_color" not in data


async def test_set_status_light_with_color_off_omits_single_color(
    coordinator, mock_api
):
    """With color_off, only the foreground/background pair is sent.

    The µGateway web UI patches either "color" or the color pair, never both:
    sending "color" alongside makes the device use it for both states.
    """
    device = _prepare_status_light(coordinator, mock_api)

    with patch("custom_components.wiser_by_feller.coordinator.dr.async_get") as mock_dr:
        mock_dr.return_value.async_get.return_value = device
        await coordinator.async_set_status_light(
            _status_light_call(color_off=[0, 0, 0])
        )

    _, _, data = mock_api.async_set_device_input_config.call_args.args
    assert "color" not in data
    assert data["foreground_color"] == "#1abcf2"
    assert data["background_color"] == "#000000"


# ── validate_device_data / missing data repair issues ────────────────────────


def _make_device_with_id(device_id="00254a0"):
    """Create a minimal Device mock with a given id."""
    device = MagicMock()
    device.id = device_id
    device.combined_serial_number = f"SN-{device_id}"
    return device


def test_validate_device_data_creates_issue_on_validation_failure(coordinator, hass):
    """When Device.validate_data() raises, a fixable HA issue is created."""
    device = _make_device_with_id("00254a0")
    device.validate_data.side_effect = (
        aiowiserbyfeller.errors.UnexpectedGatewayResponse("serial_nr missing")
    )

    with patch(
        "custom_components.wiser_by_feller.coordinator.ir.async_create_issue"
    ) as mock_create:
        with pytest.raises(UnexpectedGatewayResult):
            coordinator.validate_device_data(device)

        mock_create.assert_called_once()
        kwargs = mock_create.call_args.kwargs
        assert kwargs["is_fixable"] is True
        assert mock_create.call_args.args[2] == "missing_device_data_00254a0"
        assert kwargs["data"]["device_id"] == "00254a0"


@pytest.mark.parametrize(
    ("sw", "expected"),
    [("6.0.41", True), ("6.0.40", True), ("6.0.39", False), ("5.1.31-0", False)],
)
def test_validate_device_data_issue_can_auto_fix_by_firmware(
    coordinator, hass, sw, expected
):
    """can_auto_fix in the issue data reflects the 6.0.40 firmware gate."""
    coordinator._gateway_info = {"api": "6.0", "sw": sw}
    device = _make_device_with_id("00254a0")
    device.validate_data.side_effect = (
        aiowiserbyfeller.errors.UnexpectedGatewayResponse("missing")
    )

    with patch(
        "custom_components.wiser_by_feller.coordinator.ir.async_create_issue"
    ) as mock_create:
        with pytest.raises(UnexpectedGatewayResult):
            coordinator.validate_device_data(device)

        assert mock_create.call_args.kwargs["data"]["can_auto_fix"] is expected


def test_validate_device_data_issue_contains_correct_domain(coordinator, hass):
    """The repair issue is filed under the DOMAIN constant."""
    device = _make_device_with_id("abc")
    device.validate_data.side_effect = (
        aiowiserbyfeller.errors.UnexpectedGatewayResponse("missing")
    )

    with patch(
        "custom_components.wiser_by_feller.coordinator.ir.async_create_issue"
    ) as mock_create:
        with pytest.raises(UnexpectedGatewayResult):
            coordinator.validate_device_data(device)

        assert mock_create.call_args.args[1] == DOMAIN


def test_validate_device_data_no_issue_on_success(coordinator, hass):
    """No issue is created when Device.validate_data() passes."""
    device = _make_device_with_id()
    device.validate_data.return_value = None  # no exception

    with patch(
        "custom_components.wiser_by_feller.coordinator.ir.async_create_issue"
    ) as mock_create:
        coordinator.validate_device_data(device)
        mock_create.assert_not_called()


def test_validate_device_data_skipped_when_option_enabled(coordinator, hass):
    """validate_device_data is a no-op when allow_missing_gateway_data is True."""
    coordinator._options = {OPTIONS_ALLOW_MISSING_GATEWAY_DATA: True}
    device = _make_device_with_id()
    device.validate_data.side_effect = (
        aiowiserbyfeller.errors.UnexpectedGatewayResponse("missing")
    )

    with patch(
        "custom_components.wiser_by_feller.coordinator.ir.async_create_issue"
    ) as mock_create:
        coordinator.validate_device_data(device)  # must not raise
        mock_create.assert_not_called()


async def test_update_data_raises_config_entry_error_on_missing_device_data(
    coordinator, mock_api, hass
):
    """UnexpectedGatewayResult from device validation is converted to ConfigEntryError."""
    bad_device = _make_device_with_id("bad1")
    bad_device.validate_data.side_effect = (
        aiowiserbyfeller.errors.UnexpectedGatewayResponse("serial_nr missing")
    )
    mock_api.async_get_devices_detail.return_value = [bad_device]

    with (
        patch("custom_components.wiser_by_feller.coordinator.ir.async_create_issue"),
        patch("custom_components.wiser_by_feller.coordinator.ir.async_delete_issue"),
        pytest.raises(ConfigEntryError),
    ):
        await coordinator._async_update_data()


async def test_update_devices_collects_all_issues_before_raising(
    coordinator, mock_api, hass
):
    """All devices are processed before raising; issues are created for every failing one."""
    bad1 = _make_device_with_id("bad1")
    bad1.validate_data.side_effect = aiowiserbyfeller.errors.UnexpectedGatewayResponse(
        "missing"
    )
    bad2 = _make_device_with_id("bad2")
    bad2.validate_data.side_effect = aiowiserbyfeller.errors.UnexpectedGatewayResponse(
        "missing"
    )
    mock_api.async_get_devices_detail.return_value = [bad1, bad2]

    created_ids = []
    with (
        patch(
            "custom_components.wiser_by_feller.coordinator.ir.async_create_issue",
            side_effect=lambda hass, domain, issue_id, **kw: created_ids.append(
                issue_id
            ),
        ),
        patch("custom_components.wiser_by_feller.coordinator.ir.async_delete_issue"),
        pytest.raises(UnexpectedGatewayResult),
    ):
        await coordinator.async_update_devices()

    assert "missing_device_data_bad1" in created_ids
    assert "missing_device_data_bad2" in created_ids


async def test_update_devices_deletes_issue_for_valid_device(
    coordinator, mock_api, hass
):
    """On reload after a fix, valid devices clean up their stale repair issues."""
    good = _make_device_with_id("good1")
    good.validate_data.return_value = None
    good.c = {"comm_ref": "ABC"}
    mock_api.async_get_devices_detail.return_value = [good]

    with (
        patch(
            "custom_components.wiser_by_feller.coordinator.parse_wiser_device_ref_c",
            return_value={"wlan": False},
        ),
        patch(
            "custom_components.wiser_by_feller.coordinator.ir.async_delete_issue"
        ) as mock_delete,
        patch("custom_components.wiser_by_feller.coordinator.ir.async_create_issue"),
    ):
        await coordinator.async_update_devices()

    deleted_ids = [call.args[2] for call in mock_delete.call_args_list]
    assert "missing_device_data_good1" in deleted_ids


async def test_set_status_light_rejects_non_button_channel(coordinator, mock_api):
    """A sensor input is not a valid status light channel.

    Room sensors and weather stations report their sensor values as inputs, so
    the raw input count is not a usable channel range.
    """
    device = _prepare_status_light(
        coordinator,
        mock_api,
        inputs=[
            {"type": "button", "sub_type": "touch_display"},
            {"type": "temperature", "sub_type": ""},
            {"type": "humidity", "sub_type": ""},
        ],
    )

    with patch("custom_components.wiser_by_feller.coordinator.dr.async_get") as mock_dr:
        mock_dr.return_value.async_get.return_value = device
        with pytest.raises(ServiceValidationError) as exc:
            await coordinator.async_set_status_light(_status_light_call(channel="1"))

    assert exc.value.translation_key == "invalid_channel"
    assert exc.value.translation_placeholders == {
        "channel": "1",
        "channels": "0 (touch_display)",
    }
    mock_api.async_set_device_input_config.assert_not_awaited()


async def test_set_status_light_lists_available_channels(coordinator, mock_api):
    """An out-of-range channel names the channels the device actually has."""
    device = _prepare_status_light(
        coordinator,
        mock_api,
        inputs=[
            {"type": "button", "sub_type": "up down"},
            {"type": "button", "sub_type": "scene", "button": 70},
        ],
    )

    with patch("custom_components.wiser_by_feller.coordinator.dr.async_get") as mock_dr:
        mock_dr.return_value.async_get.return_value = device
        with pytest.raises(ServiceValidationError) as exc:
            await coordinator.async_set_status_light(_status_light_call(channel="3"))

    assert exc.value.translation_placeholders["channels"] == "0 (up down), 1 (scene)"


def test_resolve_button_fields_includes_channel_description(coordinator):
    """Managed button fields describe which physical button the channel is."""
    coordinator._managed_buttons = {
        1: _make_button(button_id=1, device_id="dev1", channel=1)
    }
    coordinator._devices = {
        "dev1": _make_device_for_coord(
            inputs=[
                {"type": "button", "sub_type": "up down"},
                {"type": "button", "sub_type": "scene", "button": 70},
                {"type": "button", "sub_type": "scene", "button": 74},
            ]
        )
    }
    coordinator._loads = {}
    coordinator._rooms = {}
    coordinator._scenes = {}

    result = coordinator.resolve_managed_button_fields(1)

    assert result["channel_type"] == "scene"
    assert result["channel_position"] == "top_right"


async def test_set_status_light_rejects_child_device(coordinator, mock_api):
    """A child device has no serial number and is not a Wiser device."""
    _prepare_status_light(coordinator, mock_api)
    child = MagicMock(spec=["id", "parent_device_id"])

    with patch("custom_components.wiser_by_feller.coordinator.dr.async_get") as mock_dr:
        mock_dr.return_value.async_get.return_value = child
        with pytest.raises(ServiceValidationError) as exc:
            await coordinator.async_set_status_light(_status_light_call())

    assert exc.value.translation_key == "device_not_found"
    mock_api.async_set_device_input_config.assert_not_awaited()


async def test_set_status_light_discards_config_on_set_error(coordinator, mock_api):
    """A failed input config write discards the open device config."""
    device = _prepare_status_light(coordinator, mock_api)
    mock_api.async_set_device_input_config.side_effect = UnsuccessfulRequest(
        "write failed"
    )
    mock_api.async_discard_device_config = AsyncMock()

    with patch("custom_components.wiser_by_feller.coordinator.dr.async_get") as mock_dr:
        mock_dr.return_value.async_get.return_value = device
        with pytest.raises(ServiceValidationError) as exc:
            await coordinator.async_set_status_light(_status_light_call())

    assert exc.value.translation_key == "status_light_failed"
    mock_api.async_apply_device_config.assert_not_awaited()
    mock_api.async_discard_device_config.assert_awaited_once_with("config-7")


async def test_set_status_light_discards_config_on_apply_error(coordinator, mock_api):
    """A failed apply discards the open device config."""
    device = _prepare_status_light(coordinator, mock_api)
    mock_api.async_apply_device_config.side_effect = UnsuccessfulRequest("apply failed")
    mock_api.async_discard_device_config = AsyncMock()

    with patch("custom_components.wiser_by_feller.coordinator.dr.async_get") as mock_dr:
        mock_dr.return_value.async_get.return_value = device
        with pytest.raises(ServiceValidationError) as exc:
            await coordinator.async_set_status_light(_status_light_call())

    assert exc.value.translation_key == "status_light_failed"
    mock_api.async_discard_device_config.assert_awaited_once_with("config-7")


async def test_set_status_light_does_not_discard_on_get_error(coordinator, mock_api):
    """If opening the device config fails, discard is not called."""
    device = _prepare_status_light(coordinator, mock_api)
    mock_api.async_get_device_config.side_effect = UnsuccessfulRequest("busy")
    mock_api.async_discard_device_config = AsyncMock()

    with patch("custom_components.wiser_by_feller.coordinator.dr.async_get") as mock_dr:
        mock_dr.return_value.async_get.return_value = device
        with pytest.raises(ServiceValidationError) as exc:
            await coordinator.async_set_status_light(_status_light_call())

    assert exc.value.translation_key == "status_light_failed"
    mock_api.async_discard_device_config.assert_not_awaited()


async def test_medium_diagnostics_strips_secrets_and_filters_standalone_jobs(
    coordinator, mock_api
):
    """Medium diagnostics strip sensitive net_state keys and filter scene jobs."""
    scene = MagicMock()
    scene.job = 1
    job_scene = MagicMock(id=1)
    job_standalone = MagicMock(id=2)
    coordinator._scenes = {1: scene}
    coordinator._jobs = {1: job_scene, 2: job_standalone}
    coordinator._managed_buttons = {10: MagicMock()}
    coordinator._gateway_info = MOCK_GATEWAY_INFO

    mock_api.async_get_group_ctrls = AsyncMock(return_value=[])
    mock_api.async_get_buttons = AsyncMock(return_value=[MagicMock(), MagicMock()])
    mock_api.async_get_time_now = AsyncMock(return_value={"utc": "2026-12-28T12:00:00"})
    ntp_obj = MagicMock(interval=6, urls=["pool.ntp.org"], synced=True)
    mock_api.async_get_time_ntp_config = AsyncMock(return_value=ntp_obj)
    mock_api.async_get_net_state = AsyncMock(
        return_value={"mode": "sta", "password": "secret", "psk": "hidden"}
    )

    await coordinator._async_update_medium_diagnostics()

    assert list(coordinator.standalone_jobs) == [2]
    assert coordinator.all_buttons_summary == {
        "total": 2,
        "managed": 1,
        "unmanaged": 1,
    }
    assert coordinator.clock_drift_seconds is not None
    assert coordinator.ntp_config == {
        "interval": 6,
        "urls": ["pool.ntp.org"],
        "synced": True,
    }
    assert coordinator.net_state == {"mode": "sta"}

    data = coordinator._build_wiser_data()
    assert data.all_buttons_summary == coordinator.all_buttons_summary
    assert data.clock_drift_seconds == coordinator.clock_drift_seconds
    assert data.ntp_config == coordinator.ntp_config
    assert data.net_state == {"mode": "sta"}
    assert data.group_ctrls == []


async def test_update_devices_last_seen_refreshes_cached_devices(coordinator, mock_api):
    """Per-device last_seen is refreshed on the diagnostic cadence without overwriting raw_data."""
    cached_dev = MagicMock()
    cached_dev.id = "dev1"
    cached_dev.raw_data = {"id": "dev1", "last_seen": 100}
    coordinator._devices = {"dev1": cached_dev}

    fresh_dev = MagicMock()
    fresh_dev.id = "dev1"
    fresh_dev.last_seen = 5
    mock_api.async_get_devices = AsyncMock(return_value=[fresh_dev])

    await coordinator._async_update_devices_last_seen()

    assert cached_dev.raw_data["last_seen"] == 5
    assert cached_dev.raw_data["id"] == "dev1"


async def test_find_button_in_progress_timeout_and_success(coordinator, mock_api):
    """Cover find_button already-running error, timeout error, and dict/int result."""
    mock_api.async_find_buttons = AsyncMock()
    coordinator._managed_buttons = {5: MagicMock(device="d1", channel=2)}

    # Already in progress.
    fut = asyncio.get_running_loop().create_future()
    coordinator._findme_button_future = fut
    with pytest.raises(ServiceValidationError) as exc:
        await coordinator.async_find_button()
    assert exc.value.translation_key == "find_button_in_progress"
    coordinator._findme_button_future = None

    # Timeout.
    with (
        patch(
            "custom_components.wiser_by_feller.coordinator.asyncio.wait_for",
            AsyncMock(side_effect=asyncio.TimeoutError),
        ),
        pytest.raises(ServiceValidationError) as exc_to,
    ):
        await coordinator.async_find_button()
    assert exc_to.value.translation_key == "find_button_timeout"

    # Managed button int result.
    with patch(
        "custom_components.wiser_by_feller.coordinator.asyncio.wait_for",
        AsyncMock(return_value=5),
    ):
        res = await coordinator.async_find_button()
    assert res == {"button_id": 5, "device": "d1", "channel": 2}

    # Unmanaged button dict result.
    with patch(
        "custom_components.wiser_by_feller.coordinator.asyncio.wait_for",
        AsyncMock(return_value={"device": "d2", "channel": 1}),
    ):
        res = await coordinator.async_find_button()
    assert res == {"button_id": None, "device": "d2", "channel": 1}


async def test_real_websocket_session_lifecycle_no_network(hass, mock_api):
    """Verify coordinator injects aiohttp session into real aiowiserbyfeller Websocket."""
    session = async_get_clientsession(hass)
    coord = WiserCoordinator(hass, mock_api, MOCK_HOST, MOCK_TOKEN, {}, session=session)
    assert coord.ws_connected is False
    assert coord._ws._session is session
    await coord.ws_close()
    assert session.closed is False


async def test_coordinator_extra_coverage_paths(coordinator, mock_api):
    """Cover remaining coordinator properties, WS helpers, and error handlers."""
    coordinator._load_states = None
    coordinator._sensor_states = None
    coordinator._hvac_states = None
    assert coordinator.states is None

    coordinator.ws_init()
    coordinator._ws.subscribe.assert_called_once_with(coordinator.ws_update_data)
    coordinator._ws.init.assert_called_once()

    pending = asyncio.create_task(asyncio.sleep(10))
    coordinator._topology_refresh_task = pending
    await coordinator.ws_close()
    assert pending.cancelled()

    dto_load = MagicMock(id=77, type="onoff", sub_type="dto", device="d1", channel=0)
    coordinator._loads = {77: dto_load}
    mock_api.async_get_device_config = AsyncMock(
        side_effect=UnsuccessfulRequest("fail")
    )
    await coordinator._async_cache_impulse_loads()

    coordinator._sensor_states = {2: {"id": 2, "value": 10}}
    coordinator.ws_update_data({"sensor": {"id": 2, "temp": 20.5}})
    assert coordinator.sensor_states[2] == {"id": 2, "value": 10, "temp": 20.5}
    coordinator.ws_update_data({"button": {"id": 1, "cmd": {}}})
    coordinator.ws_update_data({"unknown_key": 123})

    coordinator._firmware_versions_loaded = False
    mock_api.async_get_updater_installed = AsyncMock(
        return_value=[{"FWID": "0x01", "version": "1.2.3"}]
    )
    mock_api.async_get_devices_info = AsyncMock(return_value={"count": 5})
    await coordinator._async_load_firmware_versions()
    await coordinator._async_update_devices_info()
    assert coordinator.firmware_versions == {"0x01": "1.2.3"}
    assert coordinator.devices_info == {"count": 5}

    mock_api.async_get_updater_installed = AsyncMock(
        side_effect=UnsuccessfulRequest("err")
    )
    mock_api.async_get_devices_info = AsyncMock(side_effect=UnsuccessfulRequest("err"))
    await coordinator._async_load_firmware_versions()
    await coordinator._async_update_devices_info()

    coordinator._group_ctrls = None
    coordinator._all_buttons_summary = None
    for name in (
        "async_get_group_ctrls",
        "async_get_buttons",
        "async_get_time_now",
        "async_get_time_ntp_config",
        "async_get_net_state",
    ):
        setattr(mock_api, name, AsyncMock(side_effect=UnsuccessfulRequest("down")))
    await coordinator._async_update_medium_diagnostics()
    assert coordinator.group_ctrls == []


def test_ws_handlers_ignore_malformed_and_incomplete_events(coordinator):
    """Malformed or incomplete WS frames are ignored cleanly without mutating state."""
    assert coordinator._ws_handle_load("bad") is False
    assert coordinator._ws_handle_load({"id": 1}) is False
    assert coordinator._ws_handle_sensor("bad") is False
    assert coordinator._ws_handle_sensor({}) is False
    assert coordinator._ws_handle_hvacgroup("bad") is False
    assert coordinator._ws_handle_hvacgroup({"id": 1}) is False
    assert coordinator._ws_handle_flag("bad") is False
    assert coordinator._ws_handle_flag({}) is False

    coordinator._load_states = None
    assert coordinator._ws_handle_load({"id": 1, "state": {"bri": 100}}) is True
    coordinator._sensor_states = None
    assert coordinator._ws_handle_sensor({"id": 2, "value": 1}) is True
    coordinator._hvac_states = None
    assert coordinator._ws_handle_hvacgroup({"id": 3, "state": {"on": True}}) is True

    # Property accessors
    assert coordinator.devices_info == {"count": 5} or coordinator.devices_info is None
    assert coordinator.group_ctrls is None
    assert coordinator.all_buttons_summary is None
    assert coordinator.clock_drift_seconds is None
    assert coordinator.ntp_config is None
    assert coordinator.net_state is None


async def test_coordinator_properties_and_malformed_ws_events(coordinator, mock_api):
    """Cover remaining coordinator properties and defensive WS event branches."""
    coordinator._load_states = {1: {"bri": 0}}
    coordinator._sensor_states = {}
    coordinator._hvac_states = {}
    coordinator._system_flags = []
    coordinator._system_health = {"uptime": 1}
    coordinator._devices_info = {"count": 1}
    coordinator._clock_drift_seconds = 0.5
    coordinator._ntp_config = {"synced": True}
    coordinator._net_state = {"mode": "sta"}
    coordinator._hvac_group_operations = {}

    assert coordinator.load_states == {1: {"bri": 0}}
    assert coordinator.sensor_states == {}
    assert coordinator.hvac_states == {}
    assert coordinator.system_flags == []
    assert coordinator.system_health == {"uptime": 1}
    assert coordinator.all_buttons_summary is None
    assert coordinator.clock_drift_seconds == 0.5
    assert coordinator.ntp_config == {"synced": True}
    assert coordinator.net_state == {"mode": "sta"}
    assert coordinator.hvac_group_operations == {}
    assert coordinator.api is mock_api
    assert coordinator.api_host == MOCK_HOST

    # Defensive WS event branches ignore malformed payloads cleanly.
    coordinator.ws_update_data("not-a-dict")
    coordinator.ws_update_data({"load": "bad"})
    coordinator.ws_update_data({"load": {"id": 1}})
    coordinator.ws_update_data({"sensor": "bad"})
    coordinator.ws_update_data({"sensor": {}})
    coordinator.ws_update_data({"hvacgroup": "bad"})
    coordinator.ws_update_data({"hvacgroup": {"id": 1}})
    coordinator.ws_update_data({"flag": "bad"})
    coordinator.ws_update_data({"flag": {}})
    coordinator.ws_update_data({"button": "bad"})
    coordinator.ws_update_data({"westgroup": {"id": 1}})

    # Updater event without firmware_deployment records last_updater_event.
    coordinator.firmware_deployment = None
    coordinator.ws_update_data({"updater": {"state": "downloading"}})
    assert coordinator.last_updater_event == {"state": "downloading"}

    # _async_update_devices_last_seen handles empty devices and request error.
    coordinator._devices = {}
    await coordinator._async_update_devices_last_seen()
    coordinator._devices = {"d1": MagicMock(id="d1", raw_data={})}
    mock_api.async_get_devices = AsyncMock(side_effect=UnsuccessfulRequest("fail"))
    await coordinator._async_update_devices_last_seen()
