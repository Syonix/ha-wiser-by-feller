"""Tests for the release channel select entity."""

from unittest.mock import AsyncMock, MagicMock

from aiowiserbyfeller import UnsuccessfulRequest
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.select import WiserReleaseChannelEntity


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
    ("target", "option"), [("PREVIEW", "preview"), (None, "official")]
)
async def test_release_channel_state(target, option):
    """The µGateway channel maps to a select option."""
    entity = WiserReleaseChannelEntity(_make_coordinator(target))

    await entity.async_update()

    assert entity.unique_id == "018634_b_000342_release_channel"
    assert entity.available is True
    assert entity.current_option == option


async def test_release_channel_unavailable_on_error():
    """Request errors mark the entity unavailable."""
    coord = _make_coordinator()
    coord.api.async_get_updates_channel.side_effect = UnsuccessfulRequest("x")
    entity = WiserReleaseChannelEntity(coord)

    await entity.async_update()

    assert entity.available is False


async def test_release_channel_select():
    """Selecting an option sets the target name on the µGateway."""
    coord = _make_coordinator()
    entity = WiserReleaseChannelEntity(coord)
    entity.async_write_ha_state = MagicMock()

    await entity.async_select_option("official")

    coord.api.async_set_updates_channel.assert_awaited_once_with(None)
    assert entity.current_option == "official"


async def test_release_channel_select_refused():
    """A refused change raises an error."""
    coord = _make_coordinator()
    coord.api.async_set_updates_channel.side_effect = UnsuccessfulRequest("no")
    entity = WiserReleaseChannelEntity(coord)

    with pytest.raises(HomeAssistantError):
        await entity.async_select_option("official")
