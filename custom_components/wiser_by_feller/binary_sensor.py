"""Platform for binary sensor integration."""

from __future__ import annotations

import logging
from typing import Any

from aiowiserbyfeller import Device, Hvac, Load
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import WiserEntity

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser binary sensor entities."""
    coordinator: WiserCoordinator = entry.runtime_data

    if coordinator.device_faults is None:
        return  # µGateway firmware without fault memory.

    assert coordinator.loads is not None
    assert coordinator.devices is not None
    assert coordinator.rooms is not None

    entities: list[WiserFaultEntity] = []
    for load in coordinator.loads.values():
        if isinstance(load, Hvac):
            # Hvac loads are only supported as part of an HVAC group.
            continue
        device = coordinator.devices.get(load.device)
        if device is None:
            _LOGGER.warning(
                "Skipping fault sensor for load %s: missing device %s",
                load.id,
                load.device,
            )
            continue
        room = coordinator.rooms.get(load.room) if load.room is not None else None
        entities.append(WiserFaultEntity(coordinator, load, device, room))

    if entities:
        async_add_entities(entities)


class WiserFaultEntity(WiserEntity, BinarySensorEntity):
    """Problem sensor for the fault memory of a load's device output.

    Devices report output errors such as over-current or a short circuit. The
    µGateway keeps them until the device reports the output without the error.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "fault"

    def __init__(
        self,
        coordinator: WiserCoordinator,
        load: Load,
        device: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up the entity."""
        super().__init__(coordinator, load, device, room)
        del self._attr_name  # Use the translated entity name.
        self._attr_unique_id = f"{self.raw_unique_id}_fault"

    @property
    def _faults(self) -> list[str]:
        assert self._load is not None
        return self.coordinator.output_faults(self._load.device, self._load.channel)

    @property
    def is_on(self) -> bool:
        """Return true if the output has pending faults."""
        return bool(self._faults)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the pending fault codes."""
        return {"faults": self._faults}
