"""Platform for button integration."""

from __future__ import annotations

import logging
from typing import Any

from aiowiserbyfeller import Device, Hvac, HvacGroup, Job, Load
from aiowiserbyfeller.const import BUTTON_ON, EVENT_CLICK
from aiowiserbyfeller.enum import BlinkPattern
from homeassistant.components.button import (
    DOMAIN as BUTTON_DOMAIN,
    ButtonDeviceClass,
    ButtonEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from slugify import slugify

from .climate import WiserHvacGroupDeviceEntity, resolve_room
from .const import DOMAIN, HA_BLUE
from .coordinator import WiserConfigEntry, WiserCoordinator
from .entity import WiserEntity
from .util import gateway_identifier

PARALLEL_UPDATES = 0
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WiserConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Wiser button entities."""
    coordinator: WiserCoordinator = entry.runtime_data

    assert coordinator.loads is not None
    assert coordinator.load_states is not None
    assert coordinator.devices is not None
    assert coordinator.rooms is not None
    entities: list[ButtonEntity] = []
    for load in coordinator.loads.values():
        raw_state = coordinator.load_states.get(load.id)
        if raw_state is None:
            _LOGGER.warning(
                "Skipping button load %s: missing state in coordinator", load.id
            )
            continue
        device = coordinator.devices.get(load.device)
        if device is None:
            _LOGGER.warning(
                "Skipping button load %s: missing device %s", load.id, load.device
            )
            continue
        load.raw_state = raw_state
        room = coordinator.rooms.get(load.room) if load.room is not None else None

        if not isinstance(load, Hvac):
            # Hvac loads are only supported as part of an HVAC group.
            entities.append(WiserPingEntity(coordinator, load, device, room))

        if await coordinator.async_is_onoff_impulse_load(load):
            entities.append(WiserImpulseEntity(coordinator, load, device, room))
        # else: see light.py

    for device in coordinator.devices.values():
        if len(device.outputs) > 0 or device.id in coordinator.assigned_thermostats:
            continue

        entities.append(WiserPingEntity(coordinator, None, device, None))

    for group in (
        coordinator.hvac_groups.values() if coordinator.hvac_groups is not None else []
    ):
        if group.thermostat_ref is None:
            continue

        thermostat = coordinator.devices.get(group.thermostat_ref.unprefixed_address)

        if thermostat is None:
            continue

        climate_room = resolve_room(coordinator, group)
        entities.append(
            WiserClimatePingEntity(coordinator, group, thermostat, climate_room)
        )

    entities.extend(
        WiserJobTriggerEntity(coordinator, job)
        for job in coordinator.standalone_jobs.values()
        if job.id is not None
    )

    if entities:
        async_add_entities(entities)

    gw_id = gateway_identifier(coordinator)
    known_script_keys: set[tuple[str, str]] = set()

    @callback
    def _sync_script_buttons() -> None:
        """Add/remove start and stop button entities for installed scripts."""
        script_names = {
            str(script["name"])
            for script in coordinator.scripts
            if isinstance(script, dict) and script.get("name")
        }
        desired = {
            (name, action) for name in script_names for action in ("start", "stop")
        }
        new_keys = desired - known_script_keys
        if new_keys:
            known_script_keys.update(new_keys)
            async_add_entities(
                WiserScriptButtonEntity(coordinator, name, action)
                for name, action in sorted(new_keys)
            )
        removed_keys = known_script_keys - desired
        if removed_keys:
            registry = er.async_get(hass)
            for name, action in removed_keys:
                known_script_keys.discard((name, action))
                slug = slugify(name, separator="_")
                entity_id = registry.async_get_entity_id(
                    BUTTON_DOMAIN, DOMAIN, f"{gw_id}_script_{slug}_{action}"
                )
                if entity_id is not None:
                    registry.async_remove(entity_id)

    _sync_script_buttons()
    entry.async_on_unload(coordinator.async_add_listener(_sync_script_buttons))


class WiserPingEntity(WiserEntity, ButtonEntity):
    """Entity class for ping button entities.

    These allow a load or device to be pinged, resulting in a flashing button
    illumination on the targeted device. This helps to identify devices.
    """

    _device: Device

    def __init__(
        self,
        coordinator: WiserCoordinator,
        load: Load | None,
        device: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up wiser ping button entity."""
        super().__init__(coordinator, load, device, room)
        del self._attr_name
        self._attr_unique_id = f"{self._attr_raw_unique_id}_identify"
        self._attr_device_class = ButtonDeviceClass.IDENTIFY
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def translation_key(self) -> str:
        """Return the translation key to translate the entity's name and states."""
        return "identify"

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""

    async def async_press(self, **kwargs: Any) -> None:
        """Ping the load or device to illuminate the button."""
        if self._load:
            await self._load.async_ping(10000, BlinkPattern.RAMP, HA_BLUE)
        else:
            assert self._device.id is not None
            await self.coordinator.async_ping_device(self._device.id)


class WiserClimatePingEntity(WiserHvacGroupDeviceEntity, WiserEntity, ButtonEntity):
    """Entity class for HVAC group ping button entities.

    These allow an HVAC group's assigned thermostat and load channels to be pinged,
    resulting in a flashing button illumination on the targeted device.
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
        self._attr_device_unique_id = f"{thermostat.id}_hvac_group"
        self._attr_unique_id = f"{thermostat.id}_hvac_group_identify"
        self._attr_device_class = ButtonDeviceClass.IDENTIFY
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def translation_key(self) -> str:
        """Return the translation key to translate the entity's name and states."""
        return "identify"

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""

    async def async_press(self, **kwargs: Any) -> None:
        """Ping the load or device to illuminate the button."""
        assert self.coordinator.loads is not None
        for load_id in self._hvac_group.loads or []:
            load = self.coordinator.loads.get(load_id)
            if load is None:
                _LOGGER.warning(
                    "Skipping ping for missing HVAC load %s in group %s",
                    load_id,
                    self._hvac_group.id,
                )
                continue
            await load.async_ping(10000, BlinkPattern.RAMP, HA_BLUE)

        assert self._thermostat.id is not None
        await self.coordinator.async_ping_device(self._thermostat.id)


class WiserImpulseEntity(WiserEntity, ButtonEntity):
    """Entity class for push button entities.

    These are OnOff loads that have been configured for impulse switching.
    """

    _load: Load

    def __init__(
        self,
        coordinator: WiserCoordinator,
        load: Load,
        device: Device,
        room: dict[str, Any] | None,
    ) -> None:
        """Set up wiser impulse button entity."""
        super().__init__(coordinator, load, device, room)

    async def async_press(self, **kwargs: Any) -> None:
        """Simulate a button press of the physical device."""
        await self._load.async_ctrl(BUTTON_ON, EVENT_CLICK)


class WiserJobTriggerEntity(CoordinatorEntity["WiserCoordinator"], ButtonEntity):
    """Button entity to trigger a standalone Wiser job (not exposed as a scene)."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: WiserCoordinator, job: Job) -> None:
        """Set up the standalone job trigger button."""
        super().__init__(coordinator)
        assert job.id is not None
        self._job = job
        gw_id = gateway_identifier(coordinator)
        self._attr_unique_id = f"{gw_id}_job_{job.id}"
        if job.name:
            self._attr_name = job.name
        else:
            self._attr_translation_key = "trigger_job"
            self._attr_translation_placeholders = {"job_id": str(job.id)}
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, gw_id)})

    async def async_press(self, **kwargs: Any) -> None:
        """Trigger the standalone Wiser job."""
        await self._job.async_trigger_all()


class WiserScriptButtonEntity(CoordinatorEntity["WiserCoordinator"], ButtonEntity):
    """Button entity to start or stop a Wiser script."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: WiserCoordinator, script_name: str, action: str
    ) -> None:
        """Set up the script action button."""
        super().__init__(coordinator)
        self._script_name = script_name
        self._action = action
        gw_id = gateway_identifier(coordinator)
        slug = slugify(script_name, separator="_")
        self._attr_unique_id = f"{gw_id}_script_{slug}_{action}"
        self._attr_translation_key = f"script_{action}"
        self._attr_translation_placeholders = {"name": script_name}
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, gw_id)})

    async def async_press(self, **kwargs: Any) -> None:
        """Start or stop the script on the µGateway."""
        if self._action == "start":
            await self.coordinator.api.async_start_script(self._script_name)
        else:
            await self.coordinator.api.async_stop_script(self._script_name)
