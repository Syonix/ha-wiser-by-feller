"""Base entity class for Wiser by Feller integration."""

from __future__ import annotations

from typing import Any

from aiowiserbyfeller import Device, Load
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION, EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import WiserCoordinator, get_unique_id
from .util import resolve_device_name

# DeviceInfo accepts via_device_id since HA 2026.8; via_device is deprecated since 2026.9.
_SUPPORTS_VIA_DEVICE_ID = (MAJOR_VERSION, MINOR_VERSION) >= (2026, 8)
# DeviceInfo is a dataclass since HA 2026.11; dict access is deprecated since 2026.12.
_DEVICE_INFO_IS_DATACLASS = (MAJOR_VERSION, MINOR_VERSION) >= (2026, 11)


def set_via_gateway(info: DeviceInfo, coordinator: WiserCoordinator) -> None:
    """Link a device to the µGateway device, using the key the running HA version expects."""
    if coordinator.gateway is None:
        return

    if _SUPPORTS_VIA_DEVICE_ID:
        if coordinator.gateway_device_id is None:
            return
        if _DEVICE_INFO_IS_DATACLASS:
            info.via_device_id = coordinator.gateway_device_id
        else:
            info["via_device_id"] = coordinator.gateway_device_id
    else:
        info["via_device"] = (DOMAIN, str(coordinator.gateway.combined_serial_number))


class WiserEntity(CoordinatorEntity["WiserCoordinator"]):
    """Wiser by Feller base entity."""

    def __init__(
        self,
        coordinator: WiserCoordinator,
        load: Load | None,
        device: Device | None,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up base entity."""
        super().__init__(coordinator)  # TODO: Is this required?

        if device is not None:
            # Support entities without Wiser device for HVAC groups.
            self.coordinator_context = (
                device.id if load is None else load.id
            )  # TODO: Suboptimal

            self._attr_raw_unique_id = get_unique_id(device, load)
            self._attr_unique_id = self._attr_raw_unique_id
            self._device_name = resolve_device_name(device, room, load)

        self.coordinator = coordinator
        self._attr_has_entity_name = True
        self._attr_name = None
        self._device = device
        self._load = load
        self._room = room

    @property
    def raw_unique_id(self) -> str:
        """Raw unique ID based on device id and channel number (if applicable).

        This is required to identify the logical device in Home Assistant,
        as entities like the "identify" button, which do not have an own identifier,
        append their own suffix to the unique identifier for uniqueness. This would
        cause the same logical device to appear as two separate devices in HA.
        """
        return self._attr_raw_unique_id

    @property
    def device_info(self) -> DeviceInfo | None:
        """Return the device info."""

        if self._device is None:
            return None

        c_data = self._device.c if isinstance(self._device.c, dict) else {}
        a_data = self._device.a if isinstance(self._device.a, dict) else {}
        c_ref = c_data.get("comm_ref")
        a_ref = a_data.get("comm_ref")
        if c_ref and a_ref and c_ref != a_ref:
            model_id: str | None = f"{c_ref} + {a_ref}"
        else:
            model_id = a_ref or c_ref
        model = (
            self._device.a_name
            if self._device.c_name in self._device.a_name
            else f"{self._device.c_name} + {self._device.a_name}"
        )
        c_fw = c_data.get("fw_version")
        a_fw = a_data.get("fw_version")
        fw_versions = self.coordinator.firmware_versions or {}
        c_fw_id = str(c_data.get("fw_id") or "")
        a_fw_id = str(a_data.get("fw_id") or "")
        c_ver = (
            str(fw_versions.get(c_fw_id) or c_fw)
            if (c_fw_id in fw_versions or c_fw)
            else None
        )
        a_ver = (
            str(fw_versions.get(a_fw_id) or a_fw)
            if (a_fw_id in fw_versions or a_fw)
            else None
        )
        if c_ver and a_ver and c_ver != a_ver:
            firmware: str | None = f"{c_ver} (Controls) / {a_ver} (Actuator)"
        else:
            firmware = a_ver or c_ver
        area = None if self._room is None else self._room.get("name")
        info = DeviceInfo(
            identifiers={
                (
                    DOMAIN,
                    self.raw_unique_id,
                ),  # Either "<device-id> or <device-id>_<load-channel>"
            },
            name=resolve_device_name(self._device, self._room, self._load),
            manufacturer=MANUFACTURER,
            model=model,
            model_id=model_id,
            sw_version=firmware,
            serial_number=self._device.combined_serial_number,
            suggested_area=area,
        )
        set_via_gateway(info, self.coordinator)
        return info

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated entity data from the coordinator."""
        if self._load is not None and self.coordinator.load_states is not None:
            self._load.raw_state = self.coordinator.load_states.get(self._load.id)
        self.async_write_ha_state()


def device_identifier(coordinator: WiserCoordinator, device: Device) -> str:
    """Return the identifier of the Home Assistant device representing a device.

    A thermostat assigned to an HVAC group is part of the HVAC group device,
    a device with loads is represented by the device of its first load and
    other devices by a device of their own.
    """
    assert device.id is not None
    if device.id in coordinator.assigned_thermostats:
        return f"{device.id}_hvac_group"

    loads = [
        load for load in (coordinator.loads or {}).values() if load.device == device.id
    ]
    if loads:
        return get_unique_id(device, min(loads, key=lambda load: load.channel))

    return device.id


class WiserTouchDisplayEntity(CoordinatorEntity["WiserCoordinator"]):
    """Base entity for a touch display setting of a device."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: WiserCoordinator, device: Device, key: str) -> None:
        """Set up the entity."""
        super().__init__(coordinator)
        assert device.id is not None
        self._device_id: str = device.id
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{device.id}_touch_display_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_identifier(coordinator, device))}
        )

    @property
    def _value(self) -> Any:
        """Return the current value of the setting."""
        config = (self.coordinator.touch_displays or {}).get(self._device_id, {})
        return config.get(self._key)

    async def _async_set_value(self, value: Any) -> None:
        """Write the setting to the device."""
        await self.coordinator.async_set_touch_display(
            self._device_id, {self._key: value}
        )
