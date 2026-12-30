"""Tests for cover platform entities."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientError
from aiowiserbyfeller import Motor, UnsuccessfulRequest
from aiowiserbyfeller.const import KIND_AWNING, KIND_VENETIAN_BLINDS
from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntityFeature,
    CoverServiceArgument,
)
import pytest

from custom_components.wiser_by_feller import cover as cover_mod
from custom_components.wiser_by_feller.coordinator import WiserCoordinator
from custom_components.wiser_by_feller.cover import (
    WiserCoverEntity,
    WiserRelayEntity,
    WiserTiltableCoverEntity,
)
from custom_components.wiser_by_feller.util import (
    cover_position_to_wiser,
    cover_tilt_to_wiser,
    wiser_to_cover_position,
    wiser_to_cover_tilt,
)

# ── helpers ───────────────────────────────────────────────────────────────────


def _make_motor(kind=None, sub_type=None, state=None):
    load = MagicMock(spec=Motor)
    load.id = 1
    load.device = "00000679"
    load.room = None
    load.kind = kind
    load.sub_type = sub_type
    load.state = state or {"level": 0, "tilt": 0, "moving": "stop"}
    load.raw_state = load.state
    load.async_set_level = AsyncMock()
    load.async_set_tilt = AsyncMock()
    load.async_stop = AsyncMock()
    return load


def _make_device():
    device = MagicMock()
    device.id = "00000679"
    device.c = {
        "comm_ref": "926-3406.4.S.A.F",
        "comm_name": "Motorsteuerung 1K",
        "fw_version": "0x00500a28",
    }
    device.a = {
        "comm_ref": "3406.A",
        "comm_name": "Motorsteuerung 1K",
        "fw_version": "0x00500a28",
    }
    device.c_name = "Motorsteuerung 1K"
    device.a_name = "Motorsteuerung 1K"
    device.combined_serial_number = "018443_B_000050"
    device.outputs = [{}]
    return device


def _make_cover_hass():
    """Return a minimal hass stub exposing async_create_task."""
    mock_hass = MagicMock()
    mock_hass.async_create_task = lambda coro, name=None: asyncio.create_task(
        coro, name=name
    )
    return mock_hass


def _make_coordinator():
    coord = MagicMock(spec=WiserCoordinator)
    coord.gateway = MagicMock()
    coord.gateway.combined_serial_number = "20012161"
    return coord


# ── WiserRelayEntity ──────────────────────────────────────────────────────────


def test_relay_entity_supported_features():
    """Relay entity supports OPEN, CLOSE, STOP but not SET_POSITION."""
    load = _make_motor(sub_type="relay")
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    features = entity.supported_features
    assert CoverEntityFeature.OPEN in features
    assert CoverEntityFeature.CLOSE in features
    assert CoverEntityFeature.STOP in features
    assert CoverEntityFeature.SET_POSITION not in features


def test_relay_entity_no_position():
    """Relay entity does not advertise the SET_POSITION feature."""
    load = _make_motor(sub_type="relay")
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    assert CoverEntityFeature.SET_POSITION not in entity.supported_features


def test_relay_is_closed_when_level_10000():
    """Relay at Wiser level 10000 (fully closed) → is_closed is True."""
    load = _make_motor(sub_type="relay", state={"level": 10000, "moving": "stop"})
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.is_closed is True


def test_relay_is_closed_false_when_level_zero():
    """Relay at Wiser level 0 (fully open) → is_closed is False."""
    load = _make_motor(sub_type="relay", state={"level": 0, "moving": "stop"})
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.is_closed is False


def test_relay_is_opening():
    """Relay moving up → is_opening is True and is_closing is False."""
    load = _make_motor(sub_type="relay", state={"level": 5000, "moving": "up"})
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.is_opening is True
    assert entity.is_closing is False


def test_relay_is_closing():
    """Relay moving down → is_closing is True and is_opening is False."""
    load = _make_motor(sub_type="relay", state={"level": 5000, "moving": "down"})
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.is_closing is True
    assert entity.is_opening is False


async def test_relay_open_calls_set_level_zero():
    """async_open_cover sets level to 0 (fully open in Wiser coordinates)."""
    load = _make_motor(sub_type="relay", state={"level": 10000, "moving": "stop"})
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    await entity.async_open_cover()
    load.async_set_level.assert_called_once_with(0)
    await entity.stop_tracking()


async def test_relay_close_calls_set_level_10000():
    """async_close_cover sets level to 10000 (fully closed in Wiser coordinates)."""
    load = _make_motor(sub_type="relay", state={"level": 0, "moving": "stop"})
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    await entity.async_close_cover()
    load.async_set_level.assert_called_once_with(10000)
    await entity.stop_tracking()


# ── WiserCoverEntity ──────────────────────────────────────────────────────────


def test_cover_entity_has_set_position_feature():
    """Cover entity advertises the SET_POSITION feature."""
    load = _make_motor(kind=None, state={"level": 5000, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert CoverEntityFeature.SET_POSITION in entity.supported_features


def test_cover_position_converted_correctly():
    """current_cover_position is the Wiser level converted via wiser_to_cover_position."""
    load = _make_motor(state={"level": 5000, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.current_cover_position == wiser_to_cover_position(5000)


def test_cover_is_closed_at_ha_zero():
    """Wiser level 10000 maps to HA position 0 and is_closed is True."""
    # HA 0 corresponds to Wiser 10000
    load = _make_motor(state={"level": 10000, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.current_cover_position == 0
    assert entity.is_closed is True


def test_cover_awning_device_class():
    """Cover with kind KIND_AWNING has device_class AWNING."""
    load = _make_motor(kind=KIND_AWNING, state={"level": 0, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.device_class == CoverDeviceClass.AWNING


def test_cover_shade_device_class_default():
    """Cover with no kind defaults to device_class SHADE."""
    load = _make_motor(kind=None, state={"level": 0, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.device_class == CoverDeviceClass.SHADE


async def test_set_cover_position_calls_api_with_converted_value():
    """async_set_cover_position converts HA position to Wiser level and calls the API."""
    load = _make_motor(state={"level": 5000, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    await entity.async_set_cover_position(**{CoverServiceArgument.POSITION: 50})
    expected_level = cover_position_to_wiser(50)
    load.async_set_level.assert_called_once_with(expected_level)
    await entity.stop_tracking()


# ── Awning (KIND_AWNING) ──────────────────────────────────────────────────────


def test_awning_retracted_is_closed_and_position_zero():
    """Retracted awning (Wiser level 0) reports HA position 0 and is_closed True."""
    load = _make_motor(kind=KIND_AWNING, state={"level": 0, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.current_cover_position == 0
    assert entity.is_closed is True


def test_awning_extended_is_open_and_position_100():
    """Extended awning (Wiser level 10000) reports HA position 100 and is_closed False."""
    load = _make_motor(kind=KIND_AWNING, state={"level": 10000, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.current_cover_position == 100
    assert entity.is_closed is False


def test_awning_partial_position():
    """Partially extended awning (Wiser level 3000) reports HA position 30 and is_closed False."""
    load = _make_motor(kind=KIND_AWNING, state={"level": 3000, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.current_cover_position == 30
    assert entity.is_closed is False


async def test_awning_open_calls_set_level_10000():
    """async_open_cover extends an awning by setting Wiser level to 10000."""
    load = _make_motor(kind=KIND_AWNING, state={"level": 0, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    await entity.async_open_cover()
    load.async_set_level.assert_called_once_with(10000)
    await entity.stop_tracking()


async def test_awning_close_calls_set_level_zero():
    """async_close_cover retracts an awning by setting Wiser level to 0."""
    load = _make_motor(kind=KIND_AWNING, state={"level": 10000, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    await entity.async_close_cover()
    load.async_set_level.assert_called_once_with(0)
    await entity.stop_tracking()


async def test_awning_set_cover_position_not_inverted():
    """async_set_cover_position on an awning maps HA 30% to Wiser level 3000."""
    load = _make_motor(kind=KIND_AWNING, state={"level": 0, "moving": "stop"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    await entity.async_set_cover_position(**{CoverServiceArgument.POSITION: 30})
    load.async_set_level.assert_called_once_with(3000)
    await entity.stop_tracking()


def test_awning_is_opening_when_moving_down():
    """Awning extending (Wiser moving down) → is_opening True, is_closing False."""
    load = _make_motor(kind=KIND_AWNING, state={"level": 5000, "moving": "down"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.is_opening is True
    assert entity.is_closing is False


def test_awning_is_closing_when_moving_up():
    """Awning retracting (Wiser moving up) → is_closing True, is_opening False."""
    load = _make_motor(kind=KIND_AWNING, state={"level": 5000, "moving": "up"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.is_closing is True
    assert entity.is_opening is False


async def test_relay_awning_semantics():
    """Relay-mode awning uses AWNING device_class and non-inverted open/close/state."""
    load = _make_motor(
        kind=KIND_AWNING, sub_type="relay", state={"level": 0, "moving": "stop"}
    )
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.device_class == CoverDeviceClass.AWNING
    assert entity.is_closed is True
    await entity.async_open_cover()
    load.async_set_level.assert_called_with(10000)
    await entity.async_close_cover()
    load.async_set_level.assert_called_with(0)
    await entity.stop_tracking()


# ── WiserTiltableCoverEntity ──────────────────────────────────────────────────


def test_tiltable_has_tilt_features():
    """Venetian blind entity supports SET_TILT_POSITION, OPEN_TILT, CLOSE_TILT."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 0, "tilt": 5, "moving": "stop"}
    )
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert CoverEntityFeature.SET_TILT_POSITION in entity.supported_features
    assert CoverEntityFeature.OPEN_TILT in entity.supported_features
    assert CoverEntityFeature.CLOSE_TILT in entity.supported_features


def test_tiltable_device_class_is_blind():
    """Venetian blind entity has device_class BLIND."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 0, "tilt": 0, "moving": "stop"}
    )
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.device_class == CoverDeviceClass.BLIND


def test_tiltable_tilt_position_converted():
    """current_cover_tilt_position is the Wiser tilt converted via wiser_to_cover_tilt."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 0, "tilt": 5, "moving": "stop"}
    )
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.current_cover_tilt_position == wiser_to_cover_tilt(5)


async def test_set_tilt_position_calls_api():
    """async_set_cover_tilt_position converts HA tilt to Wiser and calls the API."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 0, "tilt": 0, "moving": "stop"}
    )
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    await entity.async_set_cover_tilt_position(
        **{CoverServiceArgument.TILT_POSITION: 50}
    )
    load.async_set_tilt.assert_called_once_with(cover_tilt_to_wiser(50))


def test_tiltable_is_closed_requires_both_zero():
    """Venetian blind is_closed only when both position AND tilt are at zero (HA)."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 10000, "tilt": 0, "moving": "stop"}
    )
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    # position=0 (Wiser 10000 → HA 0) AND tilt=0 → is_closed True
    assert entity.is_closed is True


def test_tiltable_not_closed_when_only_position_zero():
    """Venetian blind is_closed is False when position is 0 but tilt is non-zero."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 10000, "tilt": 5, "moving": "stop"}
    )
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.is_closed is False


# ── tracking task lifecycle & guards ──────────────────────────────────────────


def test_cover_moving_properties_handle_none_state():
    """is_moving/is_opening/is_closing return False when load.state is None."""
    load = _make_motor(sub_type="relay")
    load.state = None
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.is_moving is False
    assert entity.is_opening is False
    assert entity.is_closing is False


async def test_stop_cover_cancels_tracking_task():
    """async_stop_cover cancels any active tracking task before stopping."""
    load = _make_motor(state={"level": 5000, "moving": "up"})
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    entity.start_tracking()
    task = entity._tracking_task
    assert task is not None and not task.done()

    await entity.async_stop_cover()

    assert task.cancelled()
    assert entity._tracking_task is None
    load.async_stop.assert_awaited_once()


async def test_stop_cover_tilt_cancels_tracking_task():
    """async_stop_cover_tilt cancels any active tracking task."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 5000, "tilt": 5, "moving": "up"}
    )
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    entity.start_tracking()
    task = entity._tracking_task
    assert task is not None and not task.done()

    await entity.async_stop_cover_tilt()

    assert task.cancelled()
    assert entity._tracking_task is None
    load.async_stop.assert_awaited_once()


async def test_will_remove_from_hass_cancels_tracking_task():
    """async_will_remove_from_hass cancels any active tracking task."""
    load = _make_motor(sub_type="relay", state={"level": 5000, "moving": "up"})
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    entity.start_tracking()
    task = entity._tracking_task
    assert task is not None and not task.done()

    await entity.async_will_remove_from_hass()

    assert task.cancelled()
    assert entity._tracking_task is None


@pytest.mark.parametrize(
    "error",
    [UnsuccessfulRequest("boom"), ClientError("conn"), TimeoutError("timeout")],
)
async def test_tracking_loop_stops_on_request_error(error):
    """Tracking loop stops cleanly on transient/request errors."""
    load = _make_motor(sub_type="relay", state={"level": 5000, "moving": "up"})
    load.async_refresh_state = AsyncMock(side_effect=error)
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)

    with patch.object(cover_mod.asyncio, "sleep", AsyncMock()):
        entity.start_tracking()
        task = entity._tracking_task
        assert task is not None
        await task

    assert entity._tracking_task is None
    assert entity._is_tracking is False
    load.async_refresh_state.assert_awaited_once()


async def test_tracking_loop_stops_after_max_duration():
    """Tracking loop terminates once TRACKING_MAX_DURATION iterations complete."""
    load = _make_motor(sub_type="relay", state={"level": 5000, "moving": "up"})
    load.async_refresh_state = AsyncMock()
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)

    with (
        patch.object(cover_mod, "TRACKING_POLL_INTERVAL", 1),
        patch.object(cover_mod, "TRACKING_MAX_DURATION", 3),
        patch.object(cover_mod.asyncio, "sleep", AsyncMock()),
    ):
        entity.start_tracking()
        task = entity._tracking_task
        assert task is not None
        await task

    assert entity._tracking_task is None
    assert entity._is_tracking is False
    assert load.async_refresh_state.await_count == 3


async def test_tracking_loop_does_not_clobber_replacement_task():
    """Cancelling an old tracking task must not clear the newly started task."""
    load = _make_motor(sub_type="relay", state={"level": 5000, "moving": "up"})
    entity = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    entity.start_tracking()
    first = entity._tracking_task
    entity.start_tracking()
    second = entity._tracking_task
    assert first is not None and second is not None and first is not second

    with pytest.raises(asyncio.CancelledError):
        await first

    assert entity._tracking_task is second
    await entity.stop_tracking()


async def test_tiltable_cover_coalesces_position_and_tilt():
    """Concurrent position and tilt calls coalesce into a single API request."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 0, "tilt": 0, "moving": "stop"}
    )
    load.async_set_target_state = AsyncMock()
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    entity.hass = _make_cover_hass()

    with patch.object(cover_mod, "COALESCE_DELAY", 0.05):
        await asyncio.gather(
            entity.async_set_cover_position(**{CoverServiceArgument.POSITION: 40}),
            entity.async_set_cover_tilt_position(
                **{CoverServiceArgument.TILT_POSITION: 50}
            ),
        )

    load.async_set_target_state.assert_awaited_once_with(
        {
            "level": cover_position_to_wiser(40),
            "tilt": cover_tilt_to_wiser(50),
        }
    )
    load.async_set_level.assert_not_awaited()
    load.async_set_tilt.assert_not_awaited()
    await entity.stop_tracking()


async def test_coalescing_flushes_late_update_arriving_during_await():
    """A late tilt/level arriving during an in-flight HTTP call is not dropped."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 0, "tilt": 0, "moving": "stop"}
    )
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    calls: list[tuple[str, object]] = []

    async def _set_level(level):
        calls.append(("level", level))
        first_started.set()
        await release_first.wait()

    async def _set_tilt(tilt):
        calls.append(("tilt", tilt))

    load.async_set_level = AsyncMock(side_effect=_set_level)
    load.async_set_tilt = AsyncMock(side_effect=_set_tilt)
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    entity.hass = _make_cover_hass()

    with patch.object(cover_mod, "COALESCE_DELAY", 0.01):
        t1 = asyncio.create_task(
            entity.async_set_cover_position(**{CoverServiceArgument.POSITION: 40})
        )
        await first_started.wait()
        # Late tilt arrives while async_set_level is still in flight.
        t2 = asyncio.create_task(
            entity.async_set_cover_tilt_position(
                **{CoverServiceArgument.TILT_POSITION: 50}
            )
        )
        await asyncio.sleep(0)
        release_first.set()
        await asyncio.gather(t1, t2)

    assert calls == [
        ("level", cover_position_to_wiser(40)),
        ("tilt", cover_tilt_to_wiser(50)),
    ]
    await entity.stop_tracking()


async def test_open_close_and_tilt_cancel_pending_coalesce():
    """open/close/open_tilt/close_tilt cancel any pending coalesced command."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 0, "tilt": 0, "moving": "stop"}
    )
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    entity.hass = _make_cover_hass()

    for action in (
        entity.async_open_cover,
        entity.async_close_cover,
        entity.async_open_cover_tilt,
        entity.async_close_cover_tilt,
    ):
        task = asyncio.create_task(
            entity.async_set_cover_position(**{CoverServiceArgument.POSITION: 30})
        )
        await asyncio.sleep(0)
        await action()
        with pytest.raises(asyncio.CancelledError):
            await task
        await entity.stop_tracking()

    load.async_set_target_state.assert_not_awaited()


async def test_will_remove_from_hass_cancels_coalescing_task():
    """async_will_remove_from_hass cancels a pending coalescing command."""
    load = _make_motor(
        kind=KIND_VENETIAN_BLINDS, state={"level": 0, "tilt": 0, "moving": "stop"}
    )
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    entity.hass = _make_cover_hass()

    task = asyncio.create_task(
        entity.async_set_cover_position(**{CoverServiceArgument.POSITION: 20})
    )
    await asyncio.sleep(0)
    assert entity._coalesce_task is not None and not entity._coalesce_task.done()

    await entity.async_will_remove_from_hass()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert entity._coalesce_task is None
    load.async_set_level.assert_not_awaited()


def test_cover_exposes_protection_and_flags():
    """Cover extra_state_attributes exposes motor protection and flags."""
    load = _make_motor(
        state={
            "level": 0,
            "moving": "stop",
            "protection": {"rain": True},
            "flags": {"locked": False},
        }
    )
    entity = WiserCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.extra_state_attributes == {
        "protection": {"rain": True},
        "flags": {"locked": False},
    }


async def test_cover_edge_cases_and_tilt_actions():
    """Cover None positions, tilt open/close, and stop on relay."""
    load = _make_motor(kind=KIND_VENETIAN_BLINDS, state={"level": 0, "tilt": 0})
    load.state = None
    entity = WiserTiltableCoverEntity(_make_coordinator(), load, _make_device(), None)
    assert entity.is_closed is None
    assert entity.current_cover_position is None
    assert entity.current_cover_tilt_position is None

    await entity.async_open_cover_tilt()
    load.async_set_tilt.assert_awaited_with(9)
    await entity.async_close_cover_tilt()
    load.async_set_tilt.assert_awaited_with(0)
    await entity.async_set_cover_position()
    await entity.async_set_cover_tilt_position()

    relay = WiserRelayEntity(_make_coordinator(), load, _make_device(), None)
    relay.start_tracking()
    await relay.async_stop_cover()
    load.async_stop.assert_awaited_once()
    assert relay._tracking_task is None
