"""Tests for the release channel select entity."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientResponseError
from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.select import (
    WiserReleaseChannelEntity,
    async_setup_entry,
)


def _make_coordinator(channel: str | None = "PREVIEW") -> MagicMock:
    coord = MagicMock(spec=WiserCoordinator)
    gateway = MagicMock()
    gateway.combined_serial_number = "018634_B_000342"
    coord.gateway = gateway
    coord.api = MagicMock()
    coord.api.async_get_updates_channel = AsyncMock(return_value=channel)
    coord.api.async_set_updates_channel = AsyncMock()
    return coord


@pytest.mark.parametrize(
    ("target", "option"),
    [("PREVIEW", "preview"), (None, "official"), ("SELL_2_3_0", "official")],
)
async def test_release_channel_state(target, option):
    """The µGateway channel maps to a select option."""
    entity = WiserReleaseChannelEntity(_make_coordinator(target))

    await entity.async_update()

    assert entity.unique_id == "018634_b_000342_release_channel"
    assert entity.available is True
    assert entity.current_option == option
    assert entity.extra_state_attributes == {"target_name": target}


async def test_release_channel_unknown_logged_on_change(caplog):
    """An unknown channel is only logged again when it changes."""
    coord = _make_coordinator("FOO")
    entity = WiserReleaseChannelEntity(coord)

    await entity.async_update()
    await entity.async_update()

    assert entity.available is True
    assert entity.current_option is None
    assert caplog.text.count("Unknown firmware release channel: FOO") == 1

    coord.api.async_get_updates_channel.return_value = "BAR"
    await entity.async_update()

    assert caplog.text.count("Unknown firmware release channel: BAR") == 1


async def test_release_channel_logs_recovery_info(caplog):
    """Transitioning from unavailable back to available logs an INFO message."""
    coord = _make_coordinator()
    coord.api.async_get_updates_channel.side_effect = UnsuccessfulRequest("down")
    entity = WiserReleaseChannelEntity(coord)

    with caplog.at_level(logging.INFO):
        await entity.async_update()
        assert entity.available is False
        coord.api.async_get_updates_channel.side_effect = None
        await entity.async_update()

    assert entity.available is True
    assert any(
        r.levelno == logging.INFO and "available again" in r.message
        for r in caplog.records
    )


async def test_release_channel_unavailable_on_error():
    """Request errors mark the entity unavailable."""
    coord = _make_coordinator()
    coord.api.async_get_updates_channel.side_effect = UnsuccessfulRequest("x")
    entity = WiserReleaseChannelEntity(coord)

    await entity.async_update()

    assert entity.available is False


async def test_hvac_operation_setup_skips_unknown_and_missing_thermostat(hass):
    """Setup creates HvacOperationEntity for valid groups and skips invalid ones."""
    coord = _make_coordinator()
    valid_group = MagicMock(id=1, thermostat_ref=MagicMock(unprefixed_address="dev1"))
    no_thermo = MagicMock(id=2, thermostat_ref=None)
    coord.hvac_groups = {1: valid_group, 2: no_thermo}
    coord.hvac_group_operations = {1: "cooling", 2: "", 3: "bogus"}
    added = []

    await async_setup_entry(
        hass,
        MagicMock(runtime_data=coord),
        lambda entities, _update=False: added.extend(entities),
    )

    assert len([e for e in added if e.unique_id == "dev1_hvac_group_operation"]) == 1


async def test_release_channel_select():
    """Selecting an option sets the target name on the µGateway."""
    coord = _make_coordinator()
    entity = WiserReleaseChannelEntity(coord)
    entity.async_write_ha_state = MagicMock()

    await entity.async_select_option("official")

    coord.api.async_set_updates_channel.assert_awaited_once_with(None)
    assert entity.current_option == "official"
    assert entity.extra_state_attributes == {"target_name": None}


@pytest.mark.parametrize(
    ("target", "option"),
    [("SELL_2_3_0", "official"), (None, "official"), ("PREVIEW", "preview")],
)
async def test_release_channel_select_active_option(target, option):
    """Selecting the active option keeps the target name on the µGateway."""
    coord = _make_coordinator(target)
    entity = WiserReleaseChannelEntity(coord)
    entity.async_write_ha_state = MagicMock()

    await entity.async_select_option(option)

    coord.api.async_set_updates_channel.assert_not_awaited()
    assert entity.current_option == option
    assert entity.extra_state_attributes == {"target_name": target}


async def test_release_channel_select_refused():
    """A refused change raises an error."""
    coord = _make_coordinator()
    coord.api.async_set_updates_channel.side_effect = UnsuccessfulRequest("no")
    entity = WiserReleaseChannelEntity(coord)

    with pytest.raises(HomeAssistantError):
        await entity.async_select_option("official")


async def test_release_channel_select_read_error():
    """Nothing is written if the active channel cannot be read."""
    coord = _make_coordinator()
    coord.api.async_get_updates_channel.side_effect = UnsuccessfulRequest("no")
    entity = WiserReleaseChannelEntity(coord)

    with pytest.raises(HomeAssistantError):
        await entity.async_select_option("official")

    coord.api.async_set_updates_channel.assert_not_awaited()


def _not_found() -> ClientResponseError:
    return ClientResponseError(MagicMock(), (), status=404)


@pytest.mark.parametrize(
    ("error", "added"),
    [(None, True), (_not_found(), False), (TimeoutError(), True)],
)
async def test_release_channel_only_if_supported(error, added):
    """Without release channels (404, Gen A µGateways), the select is left out."""
    coord = _make_coordinator()
    coord.hvac_group_operations = {}
    if error is not None:
        coord.api.async_get_updates_channel.side_effect = error
    entry = MagicMock(runtime_data=coord)
    add_entities = MagicMock()

    with patch(
        "custom_components.wiser_by_feller.select._async_remove_release_channel_entity"
    ) as remove:
        await async_setup_entry(MagicMock(), entry, add_entities)

    assert remove.called is not added

    entities = [e for call in add_entities.call_args_list for e in call.args[0]]
    assert any(isinstance(e, WiserReleaseChannelEntity) for e in entities) is added


async def test_release_channel_entity_removed(hass):
    """A select left by an earlier version is removed if unsupported."""
    coord = _make_coordinator()
    coord.hvac_group_operations = {}
    coord.api.async_get_updates_channel.side_effect = _not_found()
    registry = er.async_get(hass)
    registry.async_get_or_create("select", DOMAIN, "018634_b_000342_release_channel")

    await async_setup_entry(hass, MagicMock(runtime_data=coord), MagicMock())

    assert (
        registry.async_get_entity_id(
            "select", DOMAIN, "018634_b_000342_release_channel"
        )
        is None
    )
