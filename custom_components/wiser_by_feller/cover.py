"""Platform for cover integration."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from aiohttp import ClientError
from aiowiserbyfeller import Device, Motor, UnsuccessfulRequest
from aiowiserbyfeller.const import KIND_AWNING, KIND_VENETIAN_BLINDS
from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import WiserEntity
from .util import (
    cover_position_to_wiser,
    cover_tilt_to_wiser,
    wiser_to_cover_position,
    wiser_to_cover_tilt,
)

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)
TRACKING_POLL_INTERVAL = 1
TRACKING_MAX_DURATION = 120
COALESCE_DELAY = 0.2

# CoverServiceArgument exists since HA 2026.11; the ATTR_* constants are
# deprecated since 2026.12.
if (MAJOR_VERSION, MINOR_VERSION) >= (2026, 11):
    from homeassistant.components.cover import CoverServiceArgument

    _POSITION: str = CoverServiceArgument.POSITION
    _TILT_POSITION: str = CoverServiceArgument.TILT_POSITION
else:
    from homeassistant.components.cover import (
        ATTR_POSITION as _POSITION,
        ATTR_TILT_POSITION as _TILT_POSITION,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser cover entities."""
    coordinator: WiserCoordinator = entry.runtime_data

    assert coordinator.loads is not None
    assert coordinator.load_states is not None
    assert coordinator.devices is not None
    assert coordinator.rooms is not None
    entities: list[WiserEntity] = []
    for load in coordinator.loads.values():
        raw_state = coordinator.load_states.get(load.id)
        if raw_state is None:
            _LOGGER.warning(
                "Skipping cover load %s: missing state in coordinator", load.id
            )
            continue
        device = coordinator.devices.get(load.device)
        if device is None:
            _LOGGER.warning(
                "Skipping cover load %s: missing device %s", load.id, load.device
            )
            continue
        load.raw_state = raw_state
        room = coordinator.rooms.get(load.room) if load.room is not None else None

        if isinstance(load, Motor) and load.sub_type == "relay":
            entities.append(WiserRelayEntity(coordinator, load, device, room))
        elif isinstance(load, Motor) and load.kind == KIND_VENETIAN_BLINDS:
            entities.append(WiserTiltableCoverEntity(coordinator, load, device, room))
        elif isinstance(load, Motor):
            entities.append(WiserCoverEntity(coordinator, load, device, room))

    if entities:
        async_add_entities(entities)


class WiserRelayEntity(WiserEntity, CoverEntity):
    """Wiser entity class for basic motor entities."""

    _load: Motor

    def __init__(
        self,
        coordinator: WiserCoordinator,
        load: Motor,
        device: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up the relay entity."""
        super().__init__(coordinator, load, device, room)

        self._attr_supported_features = (
            CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        )

        self._is_awning = load.kind == KIND_AWNING
        # There is no suitable default for "motor", so we use shade.
        self._attr_device_class = (
            CoverDeviceClass.AWNING if self._is_awning else CoverDeviceClass.SHADE
        )
        self._tracking_task: asyncio.Task[None] | None = None
        self._is_tracking = False

    async def async_will_remove_from_hass(self) -> None:
        """Cancel any active tracking task when the entity is removed."""
        await self.stop_tracking()
        await super().async_will_remove_from_hass()

    @property
    def is_closed(self) -> bool | None:
        """Return if the cover is closed or not."""
        if self._load.state is None or self._load.state.get("level") is None:
            return None
        closed_level = 0 if self._is_awning else 10000
        return bool(self._load.state["level"] == closed_level)

    @property
    def is_moving(self) -> bool:
        """Return if the cover is moving or not."""
        return (
            self._load.state is not None
            and "moving" in self._load.state
            and self._load.state["moving"] != "stop"
        )

    @property
    def is_opening(self) -> bool:
        """Return if the cover is opening or not."""
        if self._load.state is None:
            return False
        opening_direction = "down" if self._is_awning else "up"
        return self._load.state.get("moving") == opening_direction

    @property
    def is_closing(self) -> bool:
        """Return if the cover is closing or not."""
        if self._load.state is None:
            return False
        closing_direction = "up" if self._is_awning else "down"
        return self._load.state.get("moving") == closing_direction

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose motor protection and flags when reported by the gateway."""
        state = self._load.state
        if not isinstance(state, dict):
            return {}
        attrs: dict[str, Any] = {}
        for key in ("protection", "flags"):
            val = state.get(key)
            if val is not None:
                attrs[key] = val
        return attrs

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        await self.stop_tracking()
        await self._load.async_stop()

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        await self._load.async_set_level(10000 if self._is_awning else 0)
        self.start_tracking()

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close cover."""
        await self._load.async_set_level(0 if self._is_awning else 10000)
        self.start_tracking()

    def start_tracking(self) -> None:
        """Keep track of cover movement while moving.

        Note: Currently the API does not return an updated position when polled during motion, so
              This whole tracking subroutine is for nothing. However, we'll keep it for now, if a
              future firmware update changes the API behavior.
        """
        if self._tracking_task and not self._tracking_task.done():
            _LOGGER.debug(
                "Load #%s: Stopping previously active tracking task", self._load.id
            )
            self._tracking_task.cancel()

        _LOGGER.debug("Load #%s: Starting tracking task", self._load.id)
        self._tracking_task = (
            self.hass.async_create_task(
                self._track_movement_loop(),
                name=f"wiser_by_feller_cover_track_{self._load.id}",
            )
            if self.hass is not None
            else asyncio.create_task(self._track_movement_loop())
        )

    async def _track_movement_loop(self) -> None:
        """Keep updating load state while the cover is moving."""
        self._is_tracking = True
        max_iterations = max(1, int(TRACKING_MAX_DURATION / TRACKING_POLL_INTERVAL))
        try:
            async with asyncio.timeout(TRACKING_MAX_DURATION):
                for _ in range(max_iterations):
                    await asyncio.sleep(TRACKING_POLL_INTERVAL)
                    _LOGGER.debug("Load #%s: Checking current position", self._load.id)
                    await self._load.async_refresh_state()
                    if not self.is_moving:
                        return
            _LOGGER.debug(
                "Load #%s: Tracking task reached maximum duration (%ss)",
                self._load.id,
                TRACKING_MAX_DURATION,
            )
        except TimeoutError:
            _LOGGER.debug(
                "Load #%s: Tracking task timed out after %ss",
                self._load.id,
                TRACKING_MAX_DURATION,
            )
        except (ClientError, UnsuccessfulRequest) as err:
            _LOGGER.warning(
                "Load #%s: Stopping tracking task after request error: %s",
                self._load.id,
                err,
            )
        except asyncio.CancelledError as err:
            _LOGGER.debug(
                "Load #%s: Checking current position: Tracking task cancelled: %s",
                self._load.id,
                err,
            )
            raise
        finally:
            self._is_tracking = False
            if self._tracking_task is asyncio.current_task():
                self._tracking_task = None
            _LOGGER.debug("Load #%s: Tracking task stopped", self._load.id)

    async def stop_tracking(self) -> None:
        """Cancel the tracking task if running."""
        if not self._tracking_task:
            _LOGGER.debug("Load #%s: No tracking task running to stop", self._load.id)
            return

        _LOGGER.debug("Load #%s: Stopping tracking task", self._load.id)
        self._tracking_task.cancel()

        with contextlib.suppress(asyncio.CancelledError):
            await self._tracking_task

        self._tracking_task = None


class WiserCoverEntity(WiserRelayEntity, CoverEntity):
    """Wiser entity class for non-tiltable covers like shades and awnings."""

    def __init__(
        self,
        coordinator: WiserCoordinator,
        load: Motor,
        device: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up Wiser cover entity."""
        super().__init__(coordinator, load, device, room)

        self._attr_supported_features = (
            CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.STOP
            | CoverEntityFeature.SET_POSITION
        )

        self._pending_level: int | None = None
        self._pending_tilt: int | None = None
        self._coalesce_task: asyncio.Task[None] | None = None

    async def async_will_remove_from_hass(self) -> None:
        """Cancel pending coalescing and tracking tasks when removed."""
        await self._cancel_coalescing()
        await super().async_will_remove_from_hass()

    async def _cancel_coalescing(self) -> None:
        """Cancel any pending coalesced position/tilt command."""
        self._pending_level = None
        self._pending_tilt = None
        task = self._coalesce_task
        self._coalesce_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _flush_coalesced_command(self) -> None:
        """Wait briefly so concurrent position and tilt calls merge into one request."""
        try:
            while self._pending_level is not None or self._pending_tilt is not None:
                await asyncio.sleep(COALESCE_DELAY)
                level = self._pending_level
                tilt = self._pending_tilt
                self._pending_level = None
                self._pending_tilt = None
                if level is not None and tilt is not None:
                    await self._load.async_set_target_state(
                        {"level": level, "tilt": tilt}
                    )
                elif level is not None:
                    await self._load.async_set_level(level)
                elif tilt is not None:
                    await self._load.async_set_tilt(tilt)
                if level is not None:
                    self.start_tracking()
        finally:
            if self._coalesce_task is asyncio.current_task():
                self._coalesce_task = None

    async def _enqueue_coalesced(
        self, *, level: int | None = None, tilt: int | None = None
    ) -> None:
        """Record pending target level/tilt and await the shared coalesced flush."""
        if level is not None:
            self._pending_level = level
        if tilt is not None:
            self._pending_tilt = tilt
        if self._coalesce_task is None or self._coalesce_task.done():
            self._coalesce_task = (
                self.hass.async_create_task(
                    self._flush_coalesced_command(),
                    name=f"wiser_by_feller_cover_coalesce_{self._load.id}",
                )
                if self.hass is not None
                else asyncio.create_task(self._flush_coalesced_command())
            )
        task = self._coalesce_task
        await task

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        await self._cancel_coalescing()
        await super().async_open_cover(**kwargs)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close cover."""
        await self._cancel_coalescing()
        await super().async_close_cover(**kwargs)

    @property
    def current_cover_position(self) -> int | None:
        """Return current position of cover. None is unknown, 0 is closed, 100 is fully open."""
        if self._load.state is None or self._load.state.get("level") is None:
            return None

        return wiser_to_cover_position(
            self._load.state["level"], invert=not self._is_awning
        )

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position."""
        position = kwargs.get(_POSITION)
        if position is None:
            return
        await self._enqueue_coalesced(
            level=cover_position_to_wiser(int(position), invert=not self._is_awning)
        )

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        await self._cancel_coalescing()
        await self.stop_tracking()
        await self._load.async_stop()


class WiserTiltableCoverEntity(WiserCoverEntity, CoverEntity):
    """Wiser entity class for tiltable covers like venetian blinds."""

    def __init__(
        self,
        coordinator: WiserCoordinator,
        load: Motor,
        device: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up Wiser tiltable cover entity."""
        super().__init__(coordinator, load, device, room)

        self._attr_supported_features = (
            CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.STOP
            | CoverEntityFeature.SET_POSITION
            | CoverEntityFeature.OPEN_TILT
            | CoverEntityFeature.CLOSE_TILT
            | CoverEntityFeature.STOP_TILT
            | CoverEntityFeature.SET_TILT_POSITION
        )

        self._attr_device_class = CoverDeviceClass.BLIND

    @property
    def is_closed(self) -> bool | None:
        """Return if the cover is closed."""
        if (
            self.current_cover_position is None
            or self.current_cover_tilt_position is None
        ):
            return None

        return (
            self.current_cover_position == 0 and self.current_cover_tilt_position == 0
        )

    @property
    def current_cover_tilt_position(self) -> int | None:
        """Return current position of cover tilt. None is unknown, 0 is closed, 100 is fully open."""
        if self._load.state is None or self._load.state.get("tilt") is None:
            return None
        return wiser_to_cover_tilt(self._load.state["tilt"])

    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open the cover tilt."""
        await self._cancel_coalescing()
        await self._load.async_set_tilt(9)

    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close the cover tilt."""
        await self._cancel_coalescing()
        await self._load.async_set_tilt(0)

    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        """Move the cover tilt to a specific position."""
        tilt = kwargs.get(_TILT_POSITION)
        if tilt is None:
            return
        await self._enqueue_coalesced(tilt=cover_tilt_to_wiser(int(tilt)))

    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        """Stop the cover."""
        await self._cancel_coalescing()
        await self.stop_tracking()
        await self._load.async_stop()
