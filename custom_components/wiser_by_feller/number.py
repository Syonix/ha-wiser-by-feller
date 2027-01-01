"""Platform for number integration."""

from __future__ import annotations

from dataclasses import dataclass

from aiowiserbyfeller import Device
from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import UNIT_PARTS_PER_MILLION
from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import WiserTouchDisplayEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class TouchDisplayNumberDescription(NumberEntityDescription):
    """Description of a numeric touch display setting."""


TOUCH_DISPLAY_NUMBERS: tuple[TouchDisplayNumberDescription, ...] = (
    TouchDisplayNumberDescription(
        key="backlight_brightness",
        native_min_value=0,
        native_max_value=100,
        native_step=1,
        native_unit_of_measurement=PERCENTAGE,
        mode=NumberMode.SLIDER,
    ),
    TouchDisplayNumberDescription(
        key="backlight_timeout",
        native_min_value=0,
        native_max_value=3600,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        mode=NumberMode.BOX,
    ),
    TouchDisplayNumberDescription(
        key="yellow_co2_warn_level",
        native_min_value=1,
        native_max_value=9999,
        native_step=1,
        native_unit_of_measurement=UNIT_PARTS_PER_MILLION,
        device_class=NumberDeviceClass.CO2,
        mode=NumberMode.BOX,
    ),
    TouchDisplayNumberDescription(
        key="red_co2_warn_level",
        native_min_value=1,
        native_max_value=9999,
        native_step=1,
        native_unit_of_measurement=UNIT_PARTS_PER_MILLION,
        device_class=NumberDeviceClass.CO2,
        mode=NumberMode.BOX,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser number entities."""
    coordinator: WiserCoordinator = entry.runtime_data

    assert coordinator.devices is not None
    entities: list[WiserTouchDisplayNumberEntity] = []
    for device_id, config in (coordinator.touch_displays or {}).items():
        device = coordinator.devices.get(device_id)
        if device is None:
            continue
        entities.extend(
            WiserTouchDisplayNumberEntity(coordinator, device, description)
            for description in TOUCH_DISPLAY_NUMBERS
            if description.key in config
        )

    if entities:
        async_add_entities(entities)


class WiserTouchDisplayNumberEntity(WiserTouchDisplayEntity, NumberEntity):
    """Numeric touch display setting, e.g. the backlight brightness."""

    entity_description: TouchDisplayNumberDescription

    def __init__(
        self,
        coordinator: WiserCoordinator,
        device: Device,
        description: TouchDisplayNumberDescription,
    ) -> None:
        """Set up the entity."""
        super().__init__(coordinator, device, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        """Return the current value."""
        val = self._value
        return float(val) if val is not None else None

    async def async_set_native_value(self, value: float) -> None:
        """Change the value on the device."""
        await self._async_set_value(int(value))
