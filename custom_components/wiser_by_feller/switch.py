"""Platform for switch integration."""

from __future__ import annotations

import logging
from typing import Any

from aiowiserbyfeller import Device, OnOff, Scheduler, SystemFlag, Timer
from aiowiserbyfeller.const import KIND_SWITCH
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import WiserEntity, WiserTouchDisplayEntity
from .util import gateway_identifier

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)

TOUCH_DISPLAY_SWITCHES = ("touch_lock", "co2_wakeup")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser switch entities."""

    coordinator: WiserCoordinator = entry.runtime_data

    assert coordinator.loads is not None
    assert coordinator.load_states is not None
    assert coordinator.devices is not None
    assert coordinator.rooms is not None

    gateway = gateway_identifier(coordinator)
    known_flag_ids: set[int] = set()

    @callback
    def _sync_system_flag_entities() -> None:
        """Add entities for new system flags and remove entities of deleted ones."""
        flags = {flag.id: flag for flag in coordinator.system_flags or []}

        new_ids = set(flags) - known_flag_ids
        if new_ids:
            known_flag_ids.update(new_ids)
            async_add_entities(
                WiserSystemFlag(coordinator, flags[flag_id]) for flag_id in new_ids
            )

        removed_ids = known_flag_ids - set(flags)
        if removed_ids:
            registry = er.async_get(hass)
            for flag_id in removed_ids:
                known_flag_ids.discard(flag_id)
                entity_id = registry.async_get_entity_id(
                    SWITCH_DOMAIN, DOMAIN, f"{gateway}_flag_{flag_id}"
                )
                if entity_id is not None:
                    registry.async_remove(entity_id)

    _sync_system_flag_entities()
    entry.async_on_unload(coordinator.async_add_listener(_sync_system_flag_entities))

    entities: list[SwitchEntity] = []

    for load in coordinator.loads.values():
        load.raw_state = coordinator.load_states[load.id]
        device = coordinator.devices[load.device]
        room = coordinator.rooms[load.room] if load.room is not None else None

        if await coordinator.async_is_onoff_impulse_load(load):
            continue  # See button.py
        if isinstance(load, OnOff) and load.kind == KIND_SWITCH:
            entities.append(WiserOnOffSwitchEntity(coordinator, load, device, room))

    for device_id, config in (coordinator.touch_displays or {}).items():
        if device_id not in coordinator.devices:
            continue
        entities.extend(
            WiserTouchDisplaySwitchEntity(
                coordinator, coordinator.devices[device_id], key
            )
            for key in TOUCH_DISPLAY_SWITCHES
            if key in config
        )

    entities.extend(
        WiserSchedulerSwitchEntity(coordinator, scheduler)
        for scheduler in (getattr(coordinator, "schedulers", None) or [])
        if scheduler.id is not None
    )
    entities.extend(
        WiserTimerSwitchEntity(coordinator, timer)
        for timer in (getattr(coordinator, "timers", None) or [])
        if timer.id is not None
    )

    if entities:
        async_add_entities(entities)


class WiserTouchDisplaySwitchEntity(WiserTouchDisplayEntity, SwitchEntity):
    """Boolean touch display setting, e.g. the touch lock."""

    @property
    def is_on(self) -> bool | None:
        """Return true if the setting is enabled."""
        val = self._value
        return bool(val) if val is not None else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the setting."""
        await self._async_set_value(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the setting."""
        await self._async_set_value(False)


class WiserOnOffSwitchEntity(WiserEntity, SwitchEntity):
    """Entity class for simple on/off switches configured as such in the Wiser ecosystem (outlets, fans, etc.)."""

    _load: OnOff

    def __init__(
        self,
        coordinator: WiserCoordinator,
        load: OnOff,
        device: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up Wiser on/off switch entity."""
        super().__init__(coordinator, load, device, room)

    @property
    def is_on(self) -> bool | None:
        """Return device state."""
        return self._load.state

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on device load."""
        await self._load.async_switch_on()

        # Prevent state showing as on - off - on due to slightly delayed websocket update
        if self._load.raw_state is not None:
            self._load.raw_state["bri"] = 10000

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off device load."""
        await self._load.async_switch_off()

        # Prevent state showing as off - on - off due to slightly delayed websocket update
        if self._load.raw_state is not None:
            self._load.raw_state["bri"] = 0


class WiserSystemFlag(CoordinatorEntity["WiserCoordinator"], SwitchEntity):
    """Entity class for system flags in the Wiser ecosystem."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: WiserCoordinator,
        flag: SystemFlag,
    ) -> None:
        """Set up the flag entity."""
        super().__init__(coordinator)

        if coordinator.gateway is None:
            _LOGGER.warning(
                "The gateway device is not recognized in the coordinator. This can happen if the "
                '"Allow missing µGateway data" option is set and leads to non-unique flag identifiers. '
                "Please fix the root cause and disable the option."
            )

        gateway = gateway_identifier(coordinator)

        self._attr_unique_id = f"{gateway}_flag_{flag.id}"
        # With no gateway name set, _attr_name stays unset and HA falls back to
        # the translation key.
        self._attr_translation_key = "unnamed_flag"
        if flag.name is not None:
            self._attr_name = flag.name
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, gateway)})
        self._flag = flag
        self._flag_id = flag.id

    @property
    def is_on(self) -> bool | None:
        """Return flag state."""
        return self._flag.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the flag id and symbol used in Wiser jobs and conditions."""
        return {"flag_id": self._flag.id, "symbol": self._flag.symbol}

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator.

        Flags are re-fetched as new objects on every poll, so re-resolve the
        one backing this entity. If it vanished, keep the last known object;
        the platform listener removes the entity in the same update pass.
        """
        flag = next(
            (f for f in self.coordinator.system_flags or [] if f.id == self._flag_id),
            None,
        )
        if flag is not None:
            self._flag = flag
            if flag.name is not None:
                self._attr_name = flag.name
            elif hasattr(self, "_attr_name"):
                # Fall back to the "Unnamed Flag" translation again.
                del self._attr_name
        super()._handle_coordinator_update()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable flag."""
        await self._flag.async_enable()  # type: ignore[no-untyped-call]
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable flag."""
        await self._flag.async_disable()  # type: ignore[no-untyped-call]
        self.async_write_ha_state()

    async def async_toggle(self, **kwargs: Any) -> None:
        """Toggle flag."""
        await self._flag.async_toggle()  # type: ignore[no-untyped-call]
        self.async_write_ha_state()


class WiserSchedulerSwitchEntity(CoordinatorEntity["WiserCoordinator"], SwitchEntity):
    """Switch entity to enable or disable a Wiser scheduler."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: WiserCoordinator, scheduler: Scheduler) -> None:
        """Set up the scheduler switch."""
        super().__init__(coordinator)
        assert scheduler.id is not None
        self._scheduler_id: int = scheduler.id
        self._scheduler = scheduler
        gw_id = gateway_identifier(coordinator)
        self._attr_unique_id = f"{gw_id}_scheduler_{scheduler.id}"
        self._attr_name = scheduler.name or f"Scheduler {scheduler.id}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, gw_id)})

    def _current(self) -> Scheduler:
        return next(
            (s for s in self.coordinator.schedulers if s.id == self._scheduler_id),
            self._scheduler,
        )

    @property
    def is_on(self) -> bool | None:
        """Return True if the scheduler is enabled."""
        val = self._current().raw_data.get("enabled")
        return bool(val) if val is not None else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the scheduler."""
        await self.coordinator.async_set_scheduler_enabled(self._scheduler_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the scheduler."""
        await self.coordinator.async_set_scheduler_enabled(self._scheduler_id, False)


class WiserTimerSwitchEntity(CoordinatorEntity["WiserCoordinator"], SwitchEntity):
    """Switch entity to enable or disable a Wiser timer."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: WiserCoordinator, timer: Timer) -> None:
        """Set up the timer switch."""
        super().__init__(coordinator)
        assert timer.id is not None
        self._timer_id: int = timer.id
        self._timer = timer
        gw_id = gateway_identifier(coordinator)
        self._attr_unique_id = f"{gw_id}_timer_{timer.id}"
        self._attr_name = f"Timer {timer.id}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, gw_id)})

    def _current(self) -> Timer:
        return next(
            (t for t in self.coordinator.timers if t.id == self._timer_id),
            self._timer,
        )

    @property
    def is_on(self) -> bool | None:
        """Return True if the timer is enabled."""
        val = self._current().raw_data.get("enabled")
        return bool(val) if val is not None else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the timer."""
        await self.coordinator.async_set_timer_enabled(self._timer_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the timer."""
        await self.coordinator.async_set_timer_enabled(self._timer_id, False)
