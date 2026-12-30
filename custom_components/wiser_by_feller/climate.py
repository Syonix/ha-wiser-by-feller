"""Platform for climate integration."""

from __future__ import annotations

import logging
from typing import Any

from aiowiserbyfeller import Device, HvacGroup
from aiowiserbyfeller.const import UNIT_TEMPERATURE_CELSIUS
from aiowiserbyfeller.hvac import HvacChannelState
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, MANUFACTURER
from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import WiserEntity, set_via_gateway

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)

# ClimateEntity reads native_* temperature properties since HA 2026.11.
_SUPPORTS_NATIVE_TEMPERATURE = (MAJOR_VERSION, MINOR_VERSION) >= (2026, 11)


def resolve_room(
    coordinator: WiserCoordinator, group: HvacGroup
) -> dict[str, Any] | None:
    """Return an HVAC group's room.

    If all loads share the same room, return that. Otherwise, return None.
    Unfortunately, the API does not return the sensor's room currently,
    so we can't use that instead.
    """
    if coordinator.loads is None or coordinator.rooms is None:
        return None
    rooms = list(
        {
            coordinator.loads[loadid].room
            for loadid in (group.loads or [])
            if loadid in coordinator.loads
        }
    )
    rid = rooms[0] if len(rooms) == 1 else None

    return coordinator.rooms.get(rid) if rid is not None else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser climate entities."""
    coordinator: WiserCoordinator = entry.runtime_data

    assert coordinator.devices is not None
    assert coordinator.hvac_states is not None
    entities: list[ClimateEntity] = []
    for hvac_group in (
        coordinator.hvac_groups.values() if coordinator.hvac_groups is not None else []
    ):
        if hvac_group.thermostat_ref is None:
            continue

        thermostat = coordinator.devices.get(
            hvac_group.thermostat_ref.unprefixed_address
        )

        if thermostat is None:
            continue

        raw_state = coordinator.hvac_states.get(hvac_group.id)
        if raw_state is None:
            _LOGGER.warning(
                "Skipping HVAC group %s: missing state in coordinator", hvac_group.id
            )
            continue
        hvac_group.raw_state = raw_state
        room = resolve_room(coordinator, hvac_group)
        entities.append(WiserHvacGroupEntity(coordinator, hvac_group, thermostat, room))

    if entities:
        async_add_entities(entities)


class WiserHvacGroupDeviceEntity:
    """Abstract base class for HVAC group entities."""

    coordinator: WiserCoordinator
    _hvac_group: HvacGroup | None
    _room: dict[str, Any] | None
    _attr_device_unique_id: str

    @property
    def device_info(self) -> DeviceInfo | None:
        """Return the device info."""

        if self._hvac_group is None:
            return None

        area = None if self._room is None else self._room.get("name")

        info = DeviceInfo(
            identifiers={
                (
                    DOMAIN,
                    self._attr_device_unique_id,
                ),
            },
            name=self._hvac_group.name,
            manufacturer=MANUFACTURER,
            model="HVAC Group",
            suggested_area=area,
        )
        set_via_gateway(info, self.coordinator)
        return info


class WiserHvacGroupEntity(WiserHvacGroupDeviceEntity, WiserEntity, ClimateEntity):
    """Entity class for HVAC group entities.

    These represent a combination of a temperature sensor and one or multiple
    heating valve controllers.
    """

    _hvac_group: HvacGroup

    def __init__(
        self,
        coordinator: WiserCoordinator,
        hvac_group: HvacGroup,
        thermostat: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up wiser ping button entity."""
        super().__init__(coordinator, None, None, room)

        self._hvac_group = hvac_group
        self._thermostat = thermostat
        self._attr_unique_id = f"{thermostat.id}_hvac_group"  # A temperature sensor can only be bound to one group
        self._attr_device_unique_id = self._attr_unique_id
        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated entity data from the coordinator."""
        if self.coordinator.hvac_states is not None:
            raw_state = self.coordinator.hvac_states.get(self._hvac_group.id)
            if raw_state is not None:
                self._hvac_group.raw_state = raw_state
        self.async_write_ha_state()

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Return the list of available hvac operation modes."""
        return [
            HVACMode.OFF,
            HVACMode.COOL if self._hvac_group.flag("cooling") else HVACMode.HEAT,
        ]

    @property
    def hvac_mode(self) -> HVACMode:
        """Return hvac operation i.e. heat, cool mode."""
        if not self._hvac_group.is_on:
            return HVACMode.OFF
        if self._hvac_group.flag("cooling"):
            return HVACMode.COOL

        return HVACMode.HEAT

    @property
    def hvac_action(self) -> HVACAction | None:
        """Return the current running hvac operation."""
        match self._hvac_group.state:
            case HvacChannelState.COOLING:
                return HVACAction.COOLING
            case HvacChannelState.HEATING:
                return HVACAction.HEATING
            case HvacChannelState.OFF:
                return HVACAction.OFF
            case HvacChannelState.IDLE:
                return HVACAction.IDLE

        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return diagnostic HVAC attributes."""
        attrs: dict[str, Any] = {
            "boost_temperature": self._hvac_group.boost_temperature,
            "offset_temperature": self._hvac_group.offset_temperature,
            "noise": self._hvac_group.flag("noise"),
            "remote_controlled": self._hvac_group.flag("remote_controlled"),
            "output_on": self._hvac_group.flag("output_on"),
        }
        return {k: v for k, v in attrs.items() if v is not None}

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        val = self._hvac_group.ambient_temperature
        return float(val) if val is not None else None

    @property
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        val = self._hvac_group.target_temperature
        return float(val) if val is not None else None

    @property
    def target_temperature_step(self) -> float:
        """Return the supported step of target temperature."""
        return 0.5

    @property
    def min_temp(self) -> float:
        """Return the minimum temperature."""
        return float(self._hvac_group.min_temperature)

    @property
    def max_temp(self) -> float:
        """Return the maximum temperature."""
        return float(self._hvac_group.max_temperature)

    @property
    def native_temperature_unit(self) -> str:
        """Return the unit of measurement used by the platform."""
        return str(UNIT_TEMPERATURE_CELSIUS)

    if not _SUPPORTS_NATIVE_TEMPERATURE:
        # Only runs before HA 2026.11; these properties are Final since then.
        current_temperature = native_current_temperature  # type: ignore[misc]
        target_temperature = native_target_temperature  # type: ignore[misc]
        temperature_unit = native_temperature_unit  # type: ignore[misc]

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        _LOGGER.debug(
            "Turning mode to %s for HVAC group #%s.", hvac_mode, self._hvac_group.id
        )
        if hvac_mode == HVACMode.OFF:
            await self.async_turn_off()
        else:  # HEAT or COOL
            await self.async_turn_on()

    async def async_turn_on(self) -> None:
        """Turn the entity on."""
        _LOGGER.debug("Turning on HVAC group #%s.", self._hvac_group.id)
        await self._hvac_group.async_enable()

    async def async_turn_off(self) -> None:
        """Turn the entity off."""
        _LOGGER.debug("Turning off HVAC group #%s.", self._hvac_group.id)
        await self._hvac_group.async_disable()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""

        temp = kwargs.get("temperature")
        if temp is None:
            return

        target = round(float(temp), 1)
        _LOGGER.debug(
            "Setting target temperature for HVAC group #%s to %s °C.",
            self._hvac_group.id,
            target,
        )
        await self._hvac_group.async_set_target_temperature(target)
