"""Tests for the heating/cooling operation of HVAC groups."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.select import WiserHvacOperationEntity

GROUP_ID = 7
CONFIG_ID = 1234
THERMOSTAT_ID = "0003a091"


def _make_group(group_id: int = GROUP_ID, thermostat: str | None = THERMOSTAT_ID):
    group = MagicMock()
    group.id = group_id
    if thermostat is None:
        group.thermostat_ref = None
    else:
        group.thermostat_ref = MagicMock(unprefixed_address=thermostat)
    return group


@pytest.fixture
def api():
    """Return a mocked API with a HVAC group configuration."""
    api = AsyncMock()
    api.async_create_hvac_group_config = AsyncMock(
        return_value={"id": CONFIG_ID, "exclude": "heating", "pi": True}
    )
    return api


@pytest.fixture
def coordinator(hass, api):
    """Return a WiserCoordinator with one HVAC group with and one without thermostat."""
    with patch("custom_components.wiser_by_feller.coordinator.Websocket"):
        coord = WiserCoordinator(hass, api, "192.168.1.100", "token", {})
    coord._hvac_groups = {
        GROUP_ID: _make_group(),
        8: _make_group(8, thermostat=None),
    }
    coord.async_set_updated_data = MagicMock()
    return coord


async def test_update_hvac_group_operations(coordinator, api):
    """Only groups with a thermostat are read, and the config is discarded."""
    await coordinator.async_update_hvac_group_operations()

    assert coordinator.hvac_group_operations == {GROUP_ID: "heating"}
    api.async_create_hvac_group_config.assert_awaited_once_with(GROUP_ID)
    api.async_discard_hvac_group_config.assert_awaited_once_with(CONFIG_ID)


async def test_update_hvac_group_operations_without_exclude(coordinator, api):
    """Groups whose configuration has no exclude property are left out."""
    api.async_create_hvac_group_config.return_value = {"id": CONFIG_ID}

    await coordinator.async_update_hvac_group_operations()

    assert coordinator.hvac_group_operations == {}


async def test_update_hvac_group_operations_skips_failing_group(coordinator, api):
    """A group that cannot be read is skipped."""
    api.async_create_hvac_group_config.side_effect = UnsuccessfulRequest("busy")

    await coordinator.async_update_hvac_group_operations()

    assert coordinator.hvac_group_operations == {}


async def test_set_hvac_group_operation(coordinator, api):
    """Changes are patched, applied and cached."""
    await coordinator.async_update_hvac_group_operations()

    await coordinator.async_set_hvac_group_operation(GROUP_ID, "")

    api.async_update_hvac_group_config.assert_awaited_once_with(
        CONFIG_ID, {"exclude": ""}
    )
    api.async_apply_hvac_group_config.assert_awaited_once_with(CONFIG_ID)
    assert coordinator.hvac_group_operations[GROUP_ID] == ""
    coordinator.async_set_updated_data.assert_called_once()


async def test_set_hvac_group_operation_refused(coordinator, api):
    """A refused change discards the config and raises an error."""
    await coordinator.async_update_hvac_group_operations()
    api.async_discard_hvac_group_config.reset_mock()
    api.async_update_hvac_group_config.side_effect = UnsuccessfulRequest("invalid")

    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_hvac_group_operation(GROUP_ID, "cooling")

    api.async_apply_hvac_group_config.assert_not_awaited()
    api.async_discard_hvac_group_config.assert_awaited_once_with(CONFIG_ID)
    assert coordinator.hvac_group_operations[GROUP_ID] == "heating"


@pytest.mark.parametrize(
    ("exclude", "option"),
    [
        ("", "heating_and_cooling"),
        ("cooling", "heating_only"),
        ("heating", "cooling_only"),
    ],
)
async def test_operation_entity_state(coordinator, exclude, option):
    """The excluded operation maps to a select option."""
    coordinator._hvac_group_operations = {GROUP_ID: exclude}

    entity = WiserHvacOperationEntity(coordinator, coordinator.hvac_groups[GROUP_ID])

    assert entity.unique_id == f"{THERMOSTAT_ID}_hvac_group_operation"
    assert entity.device_info["identifiers"] == {
        (DOMAIN, f"{THERMOSTAT_ID}_hvac_group")
    }
    assert entity.current_option == option


async def test_operation_entity_select(coordinator, api):
    """Selecting an option writes the matching excluded operation."""
    await coordinator.async_update_hvac_group_operations()
    entity = WiserHvacOperationEntity(coordinator, coordinator.hvac_groups[GROUP_ID])

    await entity.async_select_option("heating_only")

    api.async_update_hvac_group_config.assert_awaited_once_with(
        CONFIG_ID, {"exclude": "cooling"}
    )
    assert entity.current_option == "heating_only"
