"""Coordinator for Wiser by Feller integration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import time
from types import MappingProxyType
from typing import Any

from aiohttp import ClientError, ClientResponseError, ClientSession
from aiowiserbyfeller import (
    AuthorizationFailed,
    Button,
    Device,
    GroupCtrl,
    HvacGroup,
    Job,
    Load,
    Scene,
    Scheduler,
    Sensor,
    SystemCondition,
    SystemFlag,
    Timer,
    UnauthorizedUser,
    UnsuccessfulRequest,
    Websocket,
    WestGroup,
    WiserByFellerAPI,
)
from aiowiserbyfeller.const import LOAD_SUBTYPE_ONOFF_DTO, LOAD_TYPE_ONOFF
from aiowiserbyfeller.enum import BlinkPattern
import aiowiserbyfeller.errors
from aiowiserbyfeller.util import parse_wiser_device_ref_c
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    EVENT_BUTTON,
    HA_BLUE,
    LED_OFF_COLOR,
    MIN_FIRMWARE_DEVICE_FAULTS,
    MIN_FIRMWARE_MANAGED_BUTTONS,
    MIN_FIRMWARE_REFRESH_PROPERTIES,
    OPTIONS_ALLOW_MISSING_GATEWAY_DATA,
    entry_issue_id,
)
from .exceptions import UnexpectedGatewayResult
from .firmware import WiserFirmwareDeploymentCoordinator
from .util import (
    format_button_inputs,
    is_self_describing_front,
    resolve_button_inputs,
    resolve_device_name,
    rgb_tuple_to_hex,
)

_LOGGER = logging.getLogger(__name__)

# UpdateFailedUnreachable exists since HA 2026.12 and logs at info level.
if (MAJOR_VERSION, MINOR_VERSION) >= (2026, 12):
    from homeassistant.helpers.update_coordinator import UpdateFailedUnreachable
else:
    UpdateFailedUnreachable = UpdateFailed  # type: ignore[misc,assignment]

# Repair issues can be linked to a config entry since HA 2026.11. Linked issues
# are hidden while the entry is disabled and removed with the entry.
_SUPPORTS_ISSUE_CONFIG_ENTRY = (MAJOR_VERSION, MINOR_VERSION) >= (2026, 11)


TOPOLOGY_REFRESH_DEBOUNCE_SECONDS = 5.0
DIAGNOSTIC_POLL_INTERVAL = timedelta(minutes=10)
WS_HEARTBEAT_SECONDS = 60.0

type WiserConfigEntry = ConfigEntry[WiserCoordinator]


@dataclass(slots=True)
class WiserData:
    """Snapshot of coordinator-managed Wiser data with partitioned state dicts."""

    loads: dict[int, Load] = field(default_factory=dict)
    load_states: dict[int, dict[str, Any]] = field(default_factory=dict)
    sensors: dict[int, Sensor] = field(default_factory=dict)
    sensor_states: dict[int, dict[str, Any]] = field(default_factory=dict)
    hvac_groups: dict[int, HvacGroup] = field(default_factory=dict)
    hvac_states: dict[int, dict[str, Any]] = field(default_factory=dict)
    devices: dict[str, Device] = field(default_factory=dict)
    rooms: dict[int, dict[str, Any]] = field(default_factory=dict)
    scenes: dict[int, Scene] = field(default_factory=dict)
    jobs: dict[int, Job] = field(default_factory=dict)
    system_flags: list[SystemFlag] = field(default_factory=list)
    managed_buttons: dict[int, Button] = field(default_factory=dict)
    system_health: dict[str, Any] = field(default_factory=dict)
    devices_info: dict[str, Any] | None = None
    group_ctrls: list[GroupCtrl] = field(default_factory=list)
    all_buttons_summary: dict[str, Any] | None = None
    clock_drift_seconds: float | None = None
    ntp_config: dict[str, Any] | None = None
    net_state: dict[str, Any] | None = None
    west_groups: list[WestGroup] = field(default_factory=list)
    west_group_states: dict[int, dict[str, Any]] = field(default_factory=dict)
    schedulers: list[Scheduler] = field(default_factory=list)
    timers: list[Timer] = field(default_factory=list)
    system_conditions: list[SystemCondition] = field(default_factory=list)
    scripts: list[dict[str, Any]] = field(default_factory=list)
    gps_config: dict[str, Any] | None = None
    device_faults: dict[str, dict[tuple[int, str], str]] | None = None


def get_unique_id(device: Device, load: Load | None) -> str:
    """Return a unique id for a given device / load combination."""
    if load is not None:
        return f"{load.device}_{load.channel}"
    assert device.id is not None
    return device.id


class WiserCoordinator(DataUpdateCoordinator[WiserData]):
    """Class for coordinating all Wiser devices / entities."""

    # Set up after the first refresh if the µGateway reports deployments.
    firmware_deployment: WiserFirmwareDeploymentCoordinator | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        api: WiserByFellerAPI,
        host: str,
        token: str,
        options: MappingProxyType[str, Any],
        session: ClientSession | None = None,
        config_entry: WiserConfigEntry | None = None,
    ) -> None:
        """Initialize global data updater."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="WiserCoordinator",
            update_interval=timedelta(seconds=30),
        )
        self._hass = hass
        self._api = api
        self._options = options
        self._loads: dict[int, Any] | None = None
        self._load_states: dict[int, dict[str, Any]] | None = None
        self._sensor_states: dict[int, dict[str, Any]] | None = None
        self._hvac_states: dict[int, dict[str, Any]] | None = None
        self._devices: dict[str, Any] | None = None
        self._device_ids_by_serial: dict[str, str] | None = None
        self._scenes: dict[int, Any] | None = None
        self._sensors: dict[int, Any] | None = None
        self._system_flags: list[Any] | None = None
        self._system_health: dict[str, Any] | None = None
        self._devices_info: dict[str, Any] | None = None
        self._firmware_versions: dict[str, str] = {}
        self._firmware_versions_loaded = False
        self._hvac_groups: dict[int, Any] | None = None
        self._assigned_thermostats: dict[str, int] = {}
        self._jobs: dict[int, Any] | None = None
        self._rooms: dict[int, Any] | None = None
        self._gateway: Any = None
        self._gateway_info: dict[str, Any] | None = None
        self.gateway_device_id: str | None = None
        self._managed_buttons: dict[int, Any] | None = None
        self._group_ctrls: list[GroupCtrl] | None = None
        self._all_buttons_summary: dict[str, Any] | None = None
        self._clock_drift_seconds: float | None = None
        self._ntp_config: dict[str, Any] | None = None
        self._net_state: dict[str, Any] | None = None
        self._west_groups: list[WestGroup] = []
        self._west_group_states: dict[int, dict[str, Any]] = {}
        self._schedulers: list[Scheduler] = []
        self._timers: list[Timer] = []
        self._system_conditions: list[SystemCondition] = []
        self._scripts: list[dict[str, Any]] = []
        self._gps_config: dict[str, Any] | None = None
        self._gps_supported: bool = True
        self._future_caps_loaded = False
        self._device_faults: dict[str, dict[tuple[int, str], str]] | None = None
        self._touch_displays: dict[str, dict[str, Any]] | None = None
        self._hvac_group_operations: dict[int, str] | None = None
        self._impulse_loads: dict[int, bool] = {}
        self._device_config_locks: dict[str, asyncio.Lock] = {}
        self._hvac_config_locks: dict[int, asyncio.Lock] = {}
        self._last_diagnostic_poll: float | None = None
        self._findme_button_future: asyncio.Future[Any] | None = None
        self._button_event_listeners: dict[
            int, list[Callable[[str, dict[str, Any]], None]]
        ] = {}
        self._database_hash: str | None = None
        self._last_updater_event: dict[str, Any] | None = None
        self._topology_refresh_task: asyncio.Task[None] | None = None
        self._ws = Websocket(
            host,
            token,
            _LOGGER,
            session=session,
            heartbeat=WS_HEARTBEAT_SECONDS,
            max_errors=None,
        )
        self._ws_initialized = False
        self._ws_was_idle = False

    def _get_device_config_lock(self, device_id: str) -> asyncio.Lock:
        """Return the per-device lock serializing config mode transactions."""
        return self._device_config_locks.setdefault(device_id, asyncio.Lock())

    def _get_hvac_config_lock(self, group_id: int) -> asyncio.Lock:
        """Return the per-HVAC-group lock serializing config mode transactions."""
        return self._hvac_config_locks.setdefault(group_id, asyncio.Lock())

    def _build_wiser_data(self) -> WiserData:
        """Build a typed WiserData snapshot with partitioned state dicts."""
        return WiserData(
            loads=dict(self._loads or {}),
            load_states=dict(self._load_states or {}),
            sensors=dict(self._sensors or {}),
            sensor_states=dict(self._sensor_states or {}),
            hvac_groups=dict(self._hvac_groups or {}),
            hvac_states=dict(self._hvac_states or {}),
            devices=dict(self._devices or {}),
            rooms=dict(self._rooms or {}),
            scenes=dict(self._scenes or {}),
            jobs=dict(self._jobs or {}),
            system_flags=list(self._system_flags or []),
            managed_buttons=dict(self._managed_buttons or {}),
            system_health=dict(self._system_health or {}),
            devices_info=self._devices_info,
            group_ctrls=list(self._group_ctrls or []),
            all_buttons_summary=self._all_buttons_summary,
            clock_drift_seconds=self._clock_drift_seconds,
            ntp_config=self._ntp_config,
            net_state=self._net_state,
            west_groups=list(self._west_groups),
            west_group_states=dict(self._west_group_states),
            schedulers=list(self._schedulers),
            timers=list(self._timers),
            system_conditions=list(self._system_conditions),
            scripts=list(self._scripts),
            gps_config=self._gps_config,
            device_faults=self._device_faults,
        )

    @property
    def loads(self) -> dict[int, Load] | None:
        """A list of loads of devices configured in the Wiser by Feller ecosystem (Wiser eSetup app or Wiser Home app)."""
        return self._loads

    @property
    def load_states(self) -> dict[int, dict[str, Any]] | None:
        """The current load states partitioned by load id."""
        return self._load_states

    @property
    def sensor_states(self) -> dict[int, dict[str, Any]] | None:
        """The current sensor states partitioned by sensor id."""
        return self._sensor_states

    @property
    def hvac_states(self) -> dict[int, dict[str, Any]] | None:
        """The current HVAC group states partitioned by HVAC group id."""
        return self._hvac_states

    @property
    def states(self) -> dict[int, dict[str, Any]] | None:
        """Combined read-only view of partitioned states for backwards compatibility."""
        if (
            self._load_states is None
            and self._sensor_states is None
            and self._hvac_states is None
        ):
            return None
        return (
            (self._load_states or {})
            | (self._sensor_states or {})
            | (self._hvac_states or {})
        )

    @property
    def ws_connected(self) -> bool | None:
        """Return True if the WebSocket connection is active, False if idle."""
        try:
            return not self._ws.is_idle()
        except Exception:  # noqa: BLE001
            return None

    @property
    def last_updater_event(self) -> dict[str, Any] | None:
        """Return the last updater event payload received over WebSocket."""
        return self._last_updater_event

    @property
    def devices(self) -> dict[str, Device] | None:
        """A list of devices configured in the Wiser by Feller ecosystem (Wiser eSetup app or Wiser Home app)."""
        return self._devices

    @property
    def scenes(self) -> dict[int, Scene] | None:
        """A list of scenes configured in the Wiser by Feller ecosystem (Wiser eSetup app or Wiser Home app)."""
        return self._scenes

    @property
    def sensors(self) -> dict[int, Sensor] | None:
        """A list of sensors configured in the Wiser by Feller ecosystem (Wiser eSetup app or Wiser Home app)."""
        return self._sensors

    @property
    def hvac_groups(self) -> dict[int, HvacGroup] | None:
        """A list of HVAC groups configured in the Wiser by Feller ecosystem (Wiser eSetup app or Wiser Home app)."""
        return self._hvac_groups

    @property
    def assigned_thermostats(self) -> dict[str, int]:
        """A lookup of HVAC groups by assigned thermostat device id."""
        return self._assigned_thermostats

    @property
    def jobs(self) -> dict[int, Job] | None:
        """A list of jobs configured in the Wiser by Feller ecosystem (Wiser eSetup app or Wiser Home app)."""
        return self._jobs

    @property
    def gateway(self) -> Device | None:
        """The Wiser device that acts as µGateway in the connected network.

        This should be the only device having WLAN functionality within the same K+ network.
        """
        gw: Device | None = self._gateway
        return gw

    @property
    def gateway_info(self) -> dict[str, Any] | None:
        """A dict debug information of the Wiser device that acts as µGateway in the connected network."""
        return self._gateway_info

    @property
    def rooms(self) -> dict[int, dict[str, Any]] | None:
        """A list of rooms configured in the Wiser by Feller ecosystem (Wiser eSetup app or Wiser Home app)."""
        return self._rooms

    @property
    def system_health(self) -> dict[str, Any] | None:
        """A dict containing system health information of the connected µGateway."""
        return self._system_health

    @property
    def system_flags(self) -> list[SystemFlag] | None:
        """A list of system flags of the connected µGateway."""
        return self._system_flags

    @property
    def managed_buttons(self) -> dict[int, Button] | None:
        """A dict of managed (registered) buttons, keyed by button ID."""
        return self._managed_buttons

    @property
    def devices_info(self) -> dict[str, Any] | None:
        """Summary info from /api/devices/info (count, synced, max_last_seen)."""
        return self._devices_info

    @property
    def firmware_versions(self) -> dict[str, str]:
        """Map of firmware ID (FWID) -> human-readable version string."""
        return self._firmware_versions

    @property
    def group_ctrls(self) -> list[GroupCtrl] | None:
        """List of Wiser group controls, if supported by the gateway."""
        return self._group_ctrls

    @property
    def standalone_jobs(self) -> dict[int, Job]:
        """Jobs not already exposed via a Wiser scene."""
        scene_job_ids = {
            scene.job
            for scene in (self._scenes or {}).values()
            if scene.job is not None
        }
        return {
            job_id: job
            for job_id, job in (self._jobs or {}).items()
            if job_id not in scene_job_ids
        }

    @property
    def all_buttons_summary(self) -> dict[str, Any] | None:
        """Read-only summary of all buttons (including unmanaged)."""
        return self._all_buttons_summary

    @property
    def clock_drift_seconds(self) -> float | None:
        """Difference in seconds between gateway time and Home Assistant UTC time."""
        return self._clock_drift_seconds

    @property
    def ntp_config(self) -> dict[str, Any] | None:
        """Non-sensitive NTP config metadata (interval, urls, synced)."""
        return self._ntp_config

    @property
    def net_state(self) -> dict[str, Any] | None:
        """Redacted network state summary."""
        return self._net_state

    @property
    def west_groups(self) -> list[WestGroup]:
        """Weather protection groups (empty when unsupported or unconfigured)."""
        return self._west_groups

    @property
    def west_group_states(self) -> dict[int, dict[str, Any]]:
        """Live WebSocket state payloads for weather protection groups."""
        return self._west_group_states

    @property
    def schedulers(self) -> list[Scheduler]:
        """Gateway schedulers (empty when unsupported or unconfigured)."""
        return self._schedulers

    @property
    def timers(self) -> list[Timer]:
        """Gateway timers (empty when unsupported or unconfigured)."""
        return self._timers

    @property
    def system_conditions(self) -> list[SystemCondition]:
        """Gateway system conditions (empty when unsupported or unconfigured)."""
        return self._system_conditions

    @property
    def scripts(self) -> list[dict[str, Any]]:
        """Gateway Lua/automation scripts (empty when unsupported or unconfigured)."""
        return self._scripts

    @property
    def gps_config(self) -> dict[str, Any] | None:
        """GPS time config from /api/time/gpsconfig (firmware >= 6.0.49)."""
        return self._gps_config

    async def async_set_scheduler_enabled(
        self, scheduler_id: int, enabled: bool
    ) -> None:
        """Enable or disable a gateway scheduler."""
        try:
            async with asyncio.timeout(10):
                await self._api.async_patch_scheduler(
                    scheduler_id, {"enabled": enabled}
                )
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="scheduler_update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        for sched in self._schedulers:
            if sched.id == scheduler_id:
                sched.raw_data["enabled"] = enabled
                break
        self.async_set_updated_data(self._build_wiser_data())

    async def async_set_timer_enabled(self, timer_id: int, enabled: bool) -> None:
        """Enable or disable a gateway timer."""
        try:
            async with asyncio.timeout(10):
                await self._api.async_patch_timer(timer_id, {"enabled": enabled})
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="timer_update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        for timer in self._timers:
            if timer.id == timer_id:
                timer.raw_data["enabled"] = enabled
                break
        self.async_set_updated_data(self._build_wiser_data())

    async def async_set_cover_protection(
        self, load_id: int, action: str | int, duration: int
    ) -> dict[str, Any]:
        """Apply motor load protection action via /api/loads/{id}/ctrl/protection."""
        try:
            async with asyncio.timeout(10):
                return await self._api.async_set_load_protection(
                    load_id, action, duration
                )
        except ClientResponseError as err:
            if err.status == 404:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="cover_protection_unsupported",
                ) from err
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="cover_protection_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="cover_protection_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    @property
    def device_faults(self) -> dict[str, dict[tuple[int, str], str]] | None:
        """Pending device faults: device id -> (output, code) -> detection time.

        None if the µGateway does not support the fault memory.
        """
        return self._device_faults

    def output_faults(self, device_id: str, output: int) -> list[str]:
        """Return the pending fault codes of one device output."""
        faults = (self._device_faults or {}).get(device_id, {})
        return sorted(code for (out, code) in faults if out == output)

    @property
    def touch_displays(self) -> dict[str, dict[str, Any]] | None:
        """Touch display configuration by device id."""
        return self._touch_displays

    @property
    def hvac_group_operations(self) -> dict[int, str] | None:
        """Excluded operation ("", "heating" or "cooling") by HVAC group id."""
        return self._hvac_group_operations

    @property
    def api_host(self) -> str:
        """The API host (IP address)."""
        return self._api.auth.host

    @property
    def gateway_api_major_version(self) -> int | None:
        """Gateway major version (e.g. 5 for generation A devices)."""
        return (
            int(self.gateway_info["api"][:1]) if self.gateway_info is not None else None
        )

    @property
    def gateway_firmware_version(self) -> tuple[int, ...] | None:
        """Parsed firmware version tuple, e.g. (6, 0, 41).

        Firmware strings may carry a build suffix, e.g. "6.0.42-0"; the suffix is
        stripped before parsing so only the dotted version components remain.
        """
        if self.gateway_info is None:
            return None
        try:
            version = self.gateway_info["sw"].split("-", 1)[0]
            return tuple(int(x) for x in version.split("."))
        except (KeyError, ValueError):
            return None

    def supports_feature(self, min_firmware: tuple[int, ...]) -> bool:
        """Return True if gateway firmware meets the minimum version requirement."""
        v = self.gateway_firmware_version
        return v is not None and v >= min_firmware

    @property
    def is_gen_b(self) -> bool:
        """State if the µGateway is a generation B device (Starting from API version 6)."""
        version = self.gateway_api_major_version

        return version is not None and version >= 6

    @property
    def gateway_supports_sensors(self) -> bool:
        """State if the µGateway supports sensor devices (Gen B)."""
        return self.is_gen_b

    @property
    def gateway_supports_hvac_groups(self) -> bool:
        """State if the µGateway supports HVAC groups (Gen B)."""
        return self.is_gen_b

    @property
    def api(self) -> WiserByFellerAPI:
        """Wiser by Feller API."""
        return self._api

    async def async_set_status_light(self, call: ServiceCall) -> None:
        """Set the button illumination for a channel of a specific device."""
        channel = int(call.data["channel"])
        device_id = call.data["device"]
        registry = dr.async_get(self.hass)
        device = registry.async_get(device_id)
        if (
            device is None
            or self._device_ids_by_serial is None
            or self._devices is None
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_not_found",
                translation_placeholders={"device_id": device_id},
            )
        # Child devices (HA 2026.9+) have no serial number and are not ours.
        sn = getattr(device, "serial_number", None)

        if sn not in self._device_ids_by_serial:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_not_found",
                translation_placeholders={"device_id": device_id},
            )

        wdevice = self._device_ids_by_serial[sn]

        # Inputs also cover non-button entries (e.g. the sensor values of a
        # room sensor or weather station), which have no status light.
        buttons = resolve_button_inputs(self._devices[wdevice])
        if channel not in buttons:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_channel",
                translation_placeholders={
                    "channel": str(channel),
                    "channels": format_button_inputs(buttons) or "none",
                },
            )

        data: dict[str, Any] = {
            "foreground_bri": call.data["brightness_on"],
            "background_bri": (
                call.data["brightness_off"]
                if "brightness_off" in call.data
                else call.data["brightness_on"]
            ),
        }

        # A single color and the foreground/background color pair are mutually
        # exclusive: sending "color" alongside the pair makes the device use it
        # for both states and silently discards the off color.
        if "color_off" in call.data:
            data["foreground_color"] = rgb_tuple_to_hex(tuple(call.data["color"]))
            data["background_color"] = rgb_tuple_to_hex(tuple(call.data["color_off"]))
        else:
            data["color"] = rgb_tuple_to_hex(tuple(call.data["color"]))

        try:
            async with self._get_device_config_lock(wdevice):
                config = await self._api.async_get_device_config(wdevice)
                try:
                    await self._api.async_set_device_input_config(
                        config["id"], channel, data
                    )
                    await self._api.async_apply_device_config(config["id"])
                except Exception:
                    await self._api.async_discard_device_config(config["id"])
                    raise
        except UnsuccessfulRequest as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="status_light_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    async def async_ping_device(self, device_id: str) -> bool:
        """Device will light up the yellow LEDs of all buttons for a short time."""
        return await self._api.async_ping_device(device_id)

    async def async_update_managed_buttons(self) -> None:
        """Update managed buttons from µGateway."""
        _LOGGER.debug("Attempting to update managed buttons from µGateway...")
        buttons = await self._api.async_get_managed_buttons()
        self._managed_buttons = {btn.id: btn for btn in buttons if btn.id is not None}

    async def async_find_button(self) -> dict[str, Any]:
        """Activate find-me mode and wait for a physical button press."""
        if (
            self._findme_button_future is not None
            and not self._findme_button_future.done()
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="find_button_in_progress",
            )

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self._findme_button_future = future

        try:
            await self._api.async_find_buttons(
                on=True,
                time=2,
                blink_pattern=BlinkPattern.RAMP,
                color=HA_BLUE,
            )
            result = await asyncio.wait_for(future, timeout=120)
        except asyncio.TimeoutError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="find_button_timeout",
            ) from err
        finally:
            self._findme_button_future = None
            try:
                await self._api.async_find_buttons(
                    on=False,
                    time=0,
                    blink_pattern=BlinkPattern.RAMP,
                    color=LED_OFF_COLOR,
                )
            except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
                _LOGGER.warning("Failed to stop find-me mode on µGateway: %s", err)

        if isinstance(result, int):
            button = (
                self._managed_buttons.get(result) if self._managed_buttons else None
            )
            return {
                "button_id": result,
                "device": button.device if button else None,
                "channel": button.channel if button else None,
            }

        if isinstance(result, dict):
            return {
                "button_id": None,
                "device": result.get("device"),
                "channel": result.get("channel"),
            }

        return {"button_id": None, "device": None, "channel": None}

    async def async_register_button(self, device: str, channel: int) -> Button:
        """Register an available (sleeping) button on the µGateway."""
        try:
            created = await self._api.async_create_button(device, channel)
        except UnsuccessfulRequest as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="button_register_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        await self.async_update_managed_buttons()
        self.async_set_updated_data(self._build_wiser_data())

        # The µGateway has been observed returning the created button as a
        # single object although the API spec declares a list (reported
        # upstream). aiowiserbyfeller then wraps each dict key in a Button
        # whose raw_data is a string, so guard the shape here and fall back
        # to the refreshed cache below.
        button = next(
            (
                b
                for b in created
                if isinstance(b.raw_data, dict)
                and b.device == device
                and b.channel == channel
                and b.id is not None
            ),
            None,
        )
        if button is None and self._managed_buttons:
            button = next(
                (
                    b
                    for b in self._managed_buttons.values()
                    if b.device == device and b.channel == channel
                ),
                None,
            )
        if button is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="button_register_failed",
                translation_placeholders={
                    "error": (
                        "µGateway did not return the created button for "
                        f"{device}/{channel}"
                    )
                },
            )
        return button

    async def async_unregister_button(self, button_id: int) -> Button:
        """Unregister (delete) a managed button from the µGateway."""
        try:
            button = await self._api.async_delete_button(button_id)
        except UnsuccessfulRequest as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="button_unregister_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await self.async_update_managed_buttons()
        self.async_set_updated_data(self._build_wiser_data())
        return button

    async def async_create_system_flag(
        self, symbol: str, value: bool = False, name: str | None = None
    ) -> SystemFlag:
        """Create a new system flag on the µGateway."""
        data: dict[str, Any] = {"symbol": symbol, "value": value}
        if name is not None:
            data["name"] = name

        try:
            created = await self._api.async_create_system_flag(
                SystemFlag(data, self._api.auth)
            )
        except UnsuccessfulRequest as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="system_flag_create_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        await self.async_update_system_flags()
        self.async_set_updated_data(self._build_wiser_data())
        return created

    async def async_update_system_flag(
        self, flag_id: int, symbol: str | None = None, name: str | None = None
    ) -> SystemFlag:
        """Update metadata of an existing system flag on the µGateway.

        Not to be confused with async_update_system_flags, which refreshes the
        flag cache from the µGateway.
        """
        patch: dict[str, Any] = {}
        if symbol is not None:
            patch["symbol"] = symbol
        if name is not None:
            patch["name"] = name

        try:
            returned = await self._api.async_patch_system_flag(flag_id, patch)
        except UnsuccessfulRequest as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="system_flag_update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        await self.async_update_system_flags()
        self.async_set_updated_data(self._build_wiser_data())
        return SystemFlag(returned, self._api.auth)

    async def async_assign_scene_flag(
        self, job_id: int, flag_id: int, value: bool
    ) -> list[dict[str, Any]]:
        """Assign a system flag value to a scene job on the µGateway.

        Smart buttons triggering the job light their frontset LED with the
        "on" configuration while the flag matches the assigned value, and
        running the job sets the flag to that value.
        """
        try:
            job = await self._api.async_get_job(job_id)
            flag_values = [fv for fv in job.flag_values if fv.get("flag") != flag_id]
            flag_values.append({"flag": flag_id, "value": value})
            updated = await self._api.async_update_job(
                Job({"id": job_id, "flag_values": flag_values}, self._api.auth)
            )
        except UnsuccessfulRequest as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="scene_flag_assign_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        await self.async_update_jobs()
        return updated.flag_values

    async def async_unassign_scene_flag(
        self, job_id: int, flag_id: int
    ) -> list[dict[str, Any]]:
        """Remove a system flag assignment from a scene job on the µGateway."""
        try:
            job = await self._api.async_get_job(job_id)
            flag_values = [fv for fv in job.flag_values if fv.get("flag") != flag_id]
            if len(flag_values) == len(job.flag_values):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="scene_flag_not_assigned",
                )
            updated = await self._api.async_update_job(
                Job({"id": job_id, "flag_values": flag_values}, self._api.auth)
            )
        except UnsuccessfulRequest as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="scene_flag_unassign_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        await self.async_update_jobs()
        return updated.flag_values

    async def async_delete_system_flag(self, flag_id: int) -> SystemFlag:
        """Delete an existing system flag from the µGateway."""
        try:
            deleted = await self._api.async_delete_system_flag(flag_id)
        except UnsuccessfulRequest as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="system_flag_delete_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        await self.async_update_system_flags()
        self.async_set_updated_data(self._build_wiser_data())
        return deleted

    def resolve_managed_button_fields(self, button_id: int) -> dict[str, Any]:
        """Return structured display fields for a managed button."""
        empty: dict[str, Any] = {
            "room_name": None,
            "device_name": None,
            "scene_name": None,
            "channel_type": None,
            "channel_position": None,
        }

        if self._managed_buttons is None or self._devices is None:
            return empty

        button = self._managed_buttons.get(button_id)
        if button is None:
            return empty

        device = self._devices.get(button.device)
        if device is None:
            return empty

        room_name = None
        for output in device.outputs:
            load_id = output.get("load")
            if load_id is None or self._loads is None:
                continue
            load = self._loads.get(load_id)
            if load is None:
                continue
            if (
                load.room is not None
                and self._rooms is not None
                and load.room in self._rooms
            ):
                room_name = self._rooms[load.room]["name"]
                break

        device_name = resolve_device_name(device, None, None)

        scene_name = None
        job_id = button.raw_data.get("job")
        if job_id is not None and self._scenes is not None:
            for scene in self._scenes.values():
                if scene.job == job_id:
                    scene_name = scene.name
                    break

        # Which physical button on the front the channel refers to, so callers
        # don't have to guess from the channel number alone.
        channel_info = resolve_button_inputs(device).get(button.channel, {})

        return {
            "room_name": room_name,
            "device_name": device_name,
            "scene_name": scene_name,
            "channel_type": channel_info.get("sub_type") or None,
            "channel_position": channel_info.get("position"),
        }

    async def _async_update_data(self) -> WiserData:
        """Fetch data from API endpoint.

        This is the place to pre-process the data to lookup tables
        so entities can quickly look up their data.
        """
        try:
            _LOGGER.debug("Attempting to update data from µGateway...")
            # Note: asyncio.TimeoutError and aiohttp.ClientError are already
            # handled by the data update coordinator.
            async with asyncio.timeout(10):
                await self.async_update_gateway_info()

            if self._loads is None:
                async with asyncio.timeout(10):
                    await self.async_update_loads()

            if self._rooms is None:
                async with asyncio.timeout(10):
                    await self.async_update_rooms()

            if self._devices is None:
                # Updating the detailed device information takes ~1 second per device on µGWv1
                # and the limit for a µGWv1 system is at 50 devices. µGWv2 devices allow for
                # 100 devices, but update much faster (~500 ms for 30 devices).
                async with asyncio.timeout(75):
                    await self.async_update_devices()

            if self._loads is not None:
                await self._async_cache_impulse_loads()

            if self._touch_displays is None:
                async with asyncio.timeout(30):
                    await self.async_update_touch_displays()

            if self._jobs is None:
                async with asyncio.timeout(10):
                    await self.async_update_jobs()

            if self._scenes is None:
                async with asyncio.timeout(10):
                    await self.async_update_scenes()

            if self._system_flags is None:
                async with asyncio.timeout(10):
                    await self.async_update_system_flags()

            fetched_sensors: list[Sensor] | None = None
            if self._sensors is None and self.gateway_supports_sensors:
                async with asyncio.timeout(10):
                    fetched_sensors = await self.async_update_sensors()

            if self._hvac_groups is None and self.gateway_supports_hvac_groups:
                async with asyncio.timeout(10):
                    await self.async_update_hvac_groups()

            if self._hvac_group_operations is None and self._hvac_groups is not None:
                async with asyncio.timeout(30):
                    await self.async_update_hvac_group_operations()

            if self._managed_buttons is None:
                self._managed_buttons = {}
                if self.supports_feature(MIN_FIRMWARE_MANAGED_BUTTONS):
                    try:
                        async with asyncio.timeout(10):
                            await self.async_update_managed_buttons()
                    except Exception as err:  # noqa: BLE001
                        _LOGGER.warning("Failed to load managed buttons: %s", err)

            async with asyncio.timeout(10):
                await self.async_update_states(prefetched_sensors=fetched_sensors)

            now = time.monotonic()
            if (
                self._last_diagnostic_poll is None
                or (now - self._last_diagnostic_poll)
                >= DIAGNOSTIC_POLL_INTERVAL.total_seconds()
            ):
                async with asyncio.timeout(10):
                    await self.async_update_system_health()

                await self._async_update_gen_b_diagnostics()

                if self.supports_feature(MIN_FIRMWARE_DEVICE_FAULTS):
                    async with asyncio.timeout(10):
                        await self.async_update_device_faults()
                self._last_diagnostic_poll = now

            _LOGGER.debug("Successfully updated data from µGateway.")

            # Reconnect WebSocket if it has died (only after ws_init() ran)
            if self._ws_initialized:
                if self._ws.is_idle():
                    if not self._ws_was_idle:
                        _LOGGER.warning(
                            "WebSocket connection to µGateway is idle/disconnected. Reconnecting..."
                        )
                        self._ws_was_idle = True
                    await self.ws_reconnect()
                elif self._ws_was_idle:
                    _LOGGER.info("WebSocket connection to µGateway re-established.")
                    self._ws_was_idle = False

        except asyncio.TimeoutError as err:
            raise UpdateFailedUnreachable(
                "Timeout while fetching data from µGateway"
            ) from err
        except (AuthorizationFailed, UnauthorizedUser) as err:
            # Raising ConfigEntryAuthFailed will cancel future updates
            # and start a config flow with SOURCE_REAUTH (async_step_reauth)
            raise ConfigEntryAuthFailed from err
        except UnsuccessfulRequest as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err
        except UnexpectedGatewayResult as err:
            raise ConfigEntryError from err

        return self._build_wiser_data()

    def _issue_id(self, name: str) -> str:
        """Return the repair issue id of this µGateway for the given name."""
        return entry_issue_id(
            self.config_entry.entry_id if self.config_entry else None, name
        )

    def _issue_config_entry(self) -> dict[str, Any]:
        """Return the arguments that link a repair issue to the config entry."""
        if not _SUPPORTS_ISSUE_CONFIG_ENTRY or self.config_entry is None:
            return {}
        return {"config_entry_id": self.config_entry.entry_id}

    async def ws_reconnect(self) -> None:
        """Reconnect the WebSocket without cancelling a pending topology refresh."""
        await self._ws.async_close()
        self._ws.reset_error_count()
        self._ws.init()

    async def ws_close(self) -> None:
        """Close the WebSocket connection and cancel pending topology refresh."""
        if (
            self._topology_refresh_task is not None
            and not self._topology_refresh_task.done()
        ):
            self._topology_refresh_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._topology_refresh_task
            self._topology_refresh_task = None
        await self._ws.async_close()

    def ws_init(self) -> None:
        """Set up websocket with µGateway to receive load updates."""
        self._ws_initialized = True
        self._ws.subscribe(self.ws_update_data)
        self._ws.init()
        # WebSocket reconnection is handled in _async_update_data()

    async def _async_cache_impulse_loads(self) -> None:
        """Pre-cache impulse subtype for any uncached on/off DTO loads."""
        for load in (self._loads or {}).values():
            if (
                load.id not in self._impulse_loads
                and load.type == LOAD_TYPE_ONOFF
                and load.sub_type == LOAD_SUBTYPE_ONOFF_DTO
            ):
                try:
                    async with asyncio.timeout(10):
                        await self.async_is_onoff_impulse_load(load)
                except UnsuccessfulRequest as err:
                    _LOGGER.warning(
                        "Unable to check impulse subtype of load %s: %s",
                        load.id,
                        err,
                    )

    def _handle_ws_system_event(self, data: dict[str, Any]) -> bool:
        """Handle database_hash and updater WS events. Return True if handled."""
        if "database_hash" in data:
            new_hash = data["database_hash"]
            _LOGGER.debug("Websocket database_hash event received: %s", new_hash)
            if new_hash != self._database_hash:
                self._database_hash = new_hash
                self._schedule_topology_refresh()
            return True

        if "updater" in data:
            updater = data["updater"]
            _LOGGER.debug("Websocket updater event received: %s", updater)
            if isinstance(updater, dict):
                self._last_updater_event = dict(updater)
            if self.firmware_deployment is not None:
                self.hass.async_create_task(
                    self.firmware_deployment.async_request_refresh(),
                    name="wiser_by_feller_updater_refresh",
                )
            return True

        return False

    def _schedule_topology_refresh(self) -> None:
        """Schedule a debounced topology refresh without blocking the WS callback."""
        if (
            self._topology_refresh_task is not None
            and not self._topology_refresh_task.done()
        ):
            self._topology_refresh_task.cancel()
        self._topology_refresh_task = self.hass.async_create_task(
            self._async_debounced_topology_refresh(),
            name="wiser_by_feller_topology_refresh",
        )

    async def _async_debounced_topology_refresh(self) -> None:
        """Wait for rapid topology changes to settle, then atomically refresh caches."""
        try:
            await asyncio.sleep(TOPOLOGY_REFRESH_DEBOUNCE_SECONDS)
            _LOGGER.debug("Topology changed (database_hash), refreshing coordinator")

            async with asyncio.timeout(10):
                raw_loads = await self._api.async_get_used_loads()
            new_loads = {load.id: load for load in raw_loads}

            async with asyncio.timeout(10):
                raw_rooms = await self._api.async_get_rooms()
            new_rooms = {room.get("id"): room for room in raw_rooms}

            async with asyncio.timeout(75):
                (
                    new_devices,
                    new_device_ids_by_serial,
                    new_gateway,
                ) = await self._fetch_validated_devices()

            new_impulse_loads = await self._fetch_impulse_loads(new_loads)

            async with asyncio.timeout(30):
                new_touch_displays = await self._fetch_touch_displays(new_devices)

            async with asyncio.timeout(10):
                new_jobs = {
                    job.id: job
                    for job in await self._api.async_get_jobs()
                    if job.id is not None
                }

            async with asyncio.timeout(10):
                new_scenes = {
                    scene.id: scene
                    for scene in await self._api.async_get_scenes()
                    if scene.id is not None
                }

            async with asyncio.timeout(10):
                new_system_flags = await self._api.async_get_system_flags()

            raw_sensors: list[Sensor] | None = None
            new_sensors: dict[int, Sensor] | None = None
            if self.gateway_supports_sensors:
                async with asyncio.timeout(10):
                    raw_sensors = await self._api.async_get_sensors()
                new_sensors = {
                    sensor.id: sensor for sensor in raw_sensors if sensor.id is not None
                }

            new_hvac_groups: dict[int, HvacGroup] | None = None
            new_assigned_thermostats: dict[str, int] = {}
            new_hvac_group_operations: dict[int, str] | None = None
            if self.gateway_supports_hvac_groups:
                async with asyncio.timeout(10):
                    groups = await self._api.async_get_hvac_groups()
                new_hvac_groups = {group.id: group for group in groups}
                for group in new_hvac_groups.values():
                    if group.thermostat_ref is not None:
                        new_assigned_thermostats[
                            group.thermostat_ref.unprefixed_address
                        ] = group.id
                async with asyncio.timeout(30):
                    new_hvac_group_operations = await self._fetch_hvac_group_operations(
                        new_hvac_groups
                    )

            new_managed_buttons: dict[int, Button] = {}
            if self.supports_feature(MIN_FIRMWARE_MANAGED_BUTTONS):
                try:
                    async with asyncio.timeout(10):
                        buttons = await self._api.async_get_managed_buttons()
                    new_managed_buttons = {
                        btn.id: btn for btn in buttons if btn.id is not None
                    }
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("Failed to load managed buttons: %s", err)
                    new_managed_buttons = dict(self._managed_buttons or {})

            async with asyncio.timeout(10):
                (
                    new_load_states,
                    new_sensor_states,
                    new_hvac_states,
                ) = await self._fetch_states(prefetched_sensors=raw_sensors)

            # Atomically swap all caches only after every fetch succeeded.
            self._loads = new_loads
            self._rooms = new_rooms
            self._devices = new_devices
            self._device_ids_by_serial = new_device_ids_by_serial
            self._gateway = new_gateway
            self._impulse_loads = new_impulse_loads
            self._touch_displays = new_touch_displays
            self._jobs = new_jobs
            self._scenes = new_scenes
            self._system_flags = new_system_flags
            self._sensors = new_sensors
            self._hvac_groups = new_hvac_groups
            self._assigned_thermostats = new_assigned_thermostats
            self._hvac_group_operations = new_hvac_group_operations
            self._managed_buttons = new_managed_buttons
            self._load_states = new_load_states
            self._sensor_states = new_sensor_states
            self._hvac_states = new_hvac_states

            self._sync_unknown_type_issues(
                raw_loads, "load", extra_log_attrs=["sub_type"]
            )
            if raw_sensors is not None:
                self._sync_unknown_type_issues(raw_sensors, "sensor")

            self.async_set_updated_data(self._build_wiser_data())
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Failed to refresh topology after database_hash event: %s", err
            )
        finally:
            if self._topology_refresh_task is asyncio.current_task():
                self._topology_refresh_task = None

    def _ws_handle_load(self, load_data: Any) -> bool:
        """Apply a load WebSocket event. Return True if state changed."""
        if not isinstance(load_data, dict):
            _LOGGER.debug("Ignoring malformed load websocket event: %s", load_data)
            return False
        load_id = load_data.get("id")
        if load_id is None or "state" not in load_data:
            _LOGGER.debug("Ignoring incomplete load websocket event: %s", load_data)
            return False
        _LOGGER.debug("Websocket load data update received: %s", load_data)
        if self._load_states is None:
            self._load_states = {}
        self._load_states[load_id] = load_data["state"]
        return True

    def _ws_handle_sensor(self, sensor_data: Any) -> bool:
        """Apply a sensor WebSocket event. Return True if state changed."""
        if not isinstance(sensor_data, dict):
            _LOGGER.debug("Ignoring malformed sensor websocket event: %s", sensor_data)
            return False
        sid = sensor_data.get("id")
        if sid is None:
            _LOGGER.debug("Ignoring incomplete sensor websocket event: %s", sensor_data)
            return False
        _LOGGER.debug("Websocket sensor data update received: %s", sensor_data)
        if self._sensor_states is None:
            self._sensor_states = {}
        # The WebSocket payload is partial (only id + value). Merge into the
        # existing full raw_data so type/device/unit fields are preserved.
        existing = self._sensor_states.get(sid)
        if isinstance(existing, dict):
            self._sensor_states[sid] = {**existing, **sensor_data}
        else:
            self._sensor_states[sid] = sensor_data
        return True

    def _ws_handle_hvacgroup(self, hvac_data: Any) -> bool:
        """Apply an HVAC group WebSocket event. Return True if state changed."""
        if not isinstance(hvac_data, dict):
            _LOGGER.debug("Ignoring malformed hvacgroup websocket event: %s", hvac_data)
            return False
        hvac_id = hvac_data.get("id")
        if hvac_id is None or "state" not in hvac_data:
            _LOGGER.debug(
                "Ignoring incomplete hvacgroup websocket event: %s", hvac_data
            )
            return False
        _LOGGER.debug("Websocket hvacgroup data update received: %s", hvac_data)
        if self._hvac_states is None:
            self._hvac_states = {}
        self._hvac_states[hvac_id] = hvac_data["state"]
        return True

    def _ws_handle_flag(self, flag_data: Any) -> bool:
        """Apply a system flag WebSocket event. Return True if state changed."""
        if not isinstance(flag_data, dict) or flag_data.get("id") is None:
            _LOGGER.debug("Ignoring malformed flag websocket event: %s", flag_data)
            return False
        _LOGGER.debug("Websocket flag data update received: %s", flag_data)
        flag = next(
            (f for f in self._system_flags or [] if f.id == flag_data.get("id")),
            None,
        )
        if flag is not None:
            flag.raw_data = flag_data
        elif self._system_flags is not None:
            # A flag created outside Home Assistant — add it so its entity
            # appears without waiting for the next poll.
            self._system_flags.append(SystemFlag(flag_data, self._api.auth))
        return True

    def _ws_handle_westgroup(self, wg_data: Any) -> bool:
        """Apply a westgroup WebSocket event. Return True if state changed."""
        if not isinstance(wg_data, dict):
            return False
        wg_id = wg_data.get("id")
        if wg_id is None:
            return False
        self._west_group_states[int(wg_id)] = wg_data
        return True

    def _ws_handle_device_fault(self, dev_data: Any) -> bool:
        """Apply a device fault WebSocket event. Return True if state changed."""
        _LOGGER.debug("Websocket device fault received: %s", dev_data)
        if self._device_faults is None or not isinstance(dev_data, dict):
            return False  # Fault memory is not supported or not loaded yet.
        device_id = dev_data.get("id")
        fault = dev_data.get("fault")
        if (
            device_id is None
            or not isinstance(fault, dict)
            or fault.get("output") is None
            or fault.get("code") is None
            or "active" not in fault
        ):
            _LOGGER.debug("Ignoring incomplete device fault event: %s", dev_data)
            return False
        faults = self._device_faults.setdefault(device_id, {})
        key = (fault["output"], fault["code"])
        if fault["active"]:
            faults[key] = fault.get("time", "")
        else:
            faults.pop(key, None)
        self._sync_device_fault_issues()
        return True

    def register_button_event_listener(
        self,
        button_id: int,
        callback_fn: Callable[[str, dict[str, Any]], None],
    ) -> Callable[[], None]:
        """Register a listener for WS button events and return an unsubscribe callback."""
        listeners = self._button_event_listeners.setdefault(button_id, [])
        listeners.append(callback_fn)

        def _unsubscribe() -> None:
            current = self._button_event_listeners.get(button_id)
            if current is None:
                return
            if callback_fn in current:
                current.remove(callback_fn)
            if not current:
                self._button_event_listeners.pop(button_id, None)

        return _unsubscribe

    def _ws_handle_button(self, btn: Any) -> None:
        """Fire HA event entity listeners and legacy bus event for a button press."""
        if not isinstance(btn, dict):
            _LOGGER.debug("Ignoring malformed button websocket event: %s", btn)
            return
        _LOGGER.debug("Websocket button event received: %s", btn)
        cmd = btn.get("cmd")
        if not isinstance(cmd, dict):
            cmd = {}
        button_id = btn.get("id")
        event = cmd.get("event")
        if button_id is None or event is None:
            _LOGGER.debug("Ignoring incomplete button event: %s", btn)
            return
        event_attrs: dict[str, Any] = {
            "button_id": button_id,
            "type": cmd.get("type"),
        }
        for listener in list(self._button_event_listeners.get(button_id, ())):
            listener(event, event_attrs)
        if self.config_entry is not None:
            self.hass.bus.async_fire(
                EVENT_BUTTON,
                {
                    "config_entry_id": self.config_entry.entry_id,
                    "button_id": button_id,
                    "event": event,
                    "type": cmd.get("type"),
                },
            )

    def ws_update_data(self, data: dict[str, Any]) -> None:
        """Process websocket data update."""
        if not isinstance(data, dict):
            _LOGGER.debug("Ignoring non-dict websocket payload: %s", data)
            return

        if self._handle_ws_system_event(data):
            return

        if (
            self._load_states is None
            and self._sensor_states is None
            and self._hvac_states is None
        ):
            return  # State is not ready yet.

        if "findme" in data:
            findme = data.get("findme")
            if isinstance(findme, dict) and "button" in findme:
                _LOGGER.debug("Websocket findme button event received: %s", findme)
                if self._findme_button_future and not self._findme_button_future.done():
                    self._findme_button_future.set_result(findme["button"])
            return  # findme events don't update entity state

        if "load" in data:
            changed = self._ws_handle_load(data.get("load"))
        elif "sensor" in data:
            changed = self._ws_handle_sensor(data.get("sensor"))
        elif "hvacgroup" in data:
            changed = self._ws_handle_hvacgroup(data.get("hvacgroup"))
        elif "flag" in data:
            changed = self._ws_handle_flag(data.get("flag"))
        elif (
            "device" in data
            and isinstance(data.get("device"), dict)
            and "fault" in data["device"]
        ):
            changed = self._ws_handle_device_fault(data["device"])
        elif "westgroup" in data:
            changed = self._ws_handle_westgroup(data.get("westgroup"))
        elif "button" in data:
            self._ws_handle_button(data.get("button"))
            return  # button events don't update entity state
        else:
            _LOGGER.debug("Unsupported websocket data update received: %s", data)
            return

        if changed:
            self.async_set_updated_data(self._build_wiser_data())

    async def async_update_loads(self) -> None:
        """Update Wiser device loads from µGateway."""
        _LOGGER.debug("Attempting to update device loads from µGateway...")
        loads = await self._api.async_get_used_loads()
        self._loads = {load.id: load for load in loads}
        self._sync_unknown_type_issues(loads, "load", extra_log_attrs=["sub_type"])

    async def _fetch_validated_devices(
        self,
    ) -> tuple[dict[str, Device], dict[str, str], Device | None]:
        """Fetch and validate detailed device information without mutating caches."""
        result: dict[str, Device] = {}
        serials: dict[str, str] = {}
        gateway: Device | None = self._gateway
        validation_failed = False

        _LOGGER.debug(
            "Attempting to update detailed device information from µGateway..."
        )
        for device in await self._api.async_get_devices_detail():
            try:
                self.validate_device_data(device)
            except UnexpectedGatewayResult:
                validation_failed = True
                continue  # issue already created; process remaining devices

            ir.async_delete_issue(
                self.hass,
                DOMAIN,
                self._issue_id(f"missing_device_data_{device.id or 'unknown'}"),
            )

            if device.id is not None:
                result[device.id] = device
                if device.combined_serial_number is not None:
                    serials[device.combined_serial_number] = device.id

            comm_ref = device.c.get("comm_ref") if isinstance(device.c, dict) else None
            info = parse_wiser_device_ref_c(comm_ref) if comm_ref else {}

            if (
                info.get("wlan")
                and gateway is not None
                and gateway.combined_serial_number != device.combined_serial_number
            ):
                raise UnexpectedGatewayResult(
                    translation_domain=DOMAIN,
                    translation_key="multiple_wlan_devices",
                    translation_placeholders={
                        "first": str(gateway.combined_serial_number),
                        "second": str(device.combined_serial_number),
                    },
                )

            if info.get("wlan"):
                gateway = device

        if validation_failed:
            raise UnexpectedGatewayResult(
                translation_domain=DOMAIN,
                translation_key="unexpected_gateway_result",
                translation_placeholders={
                    "error": "Incomplete device data — see the Repairs panel."
                },
            )

        return result, serials, gateway

    async def async_update_devices(self) -> None:
        """Update Wiser devices from µGateway."""
        result, serials, gateway = await self._fetch_validated_devices()
        self._devices = result
        self._device_ids_by_serial = serials
        self._gateway = gateway

    def validate_device_data(self, device: Device) -> None:
        """Validate API response for critical object keys."""
        if self._options.get(OPTIONS_ALLOW_MISSING_GATEWAY_DATA, False) is True:
            return

        try:
            device.validate_data()
        except aiowiserbyfeller.errors.UnexpectedGatewayResponse as e:
            device_id = device.id or "unknown"
            entry_id = self.config_entry.entry_id if self.config_entry else None
            can_auto_fix = self.supports_feature(MIN_FIRMWARE_REFRESH_PROPERTIES)
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._issue_id(f"missing_device_data_{device_id}"),
                **self._issue_config_entry(),
                is_fixable=True,
                severity=ir.IssueSeverity.ERROR,
                translation_key="missing_device_data",
                translation_placeholders={"device_id": device_id},
                data={
                    "entry_id": entry_id,
                    "device_id": device_id,
                    "can_auto_fix": can_auto_fix,
                },
            )
            raise UnexpectedGatewayResult(
                translation_domain=DOMAIN,
                translation_key="unexpected_gateway_result",
                translation_placeholders={"error": str(e)},
            ) from e

    async def async_update_rooms(self) -> None:
        """Update Wiser rooms from µGateway."""
        _LOGGER.debug("Attempting to update rooms from µGateway...")
        self._rooms = {
            room.get("id"): room for room in await self._api.async_get_rooms()
        }

    async def _fetch_states(
        self, prefetched_sensors: list[Sensor] | None = None
    ) -> tuple[
        dict[int, dict[str, Any]],
        dict[int, dict[str, Any]],
        dict[int, dict[str, Any]],
    ]:
        """Fetch partitioned load, sensor, and HVAC group states."""
        loads: dict[int, dict[str, Any]] = {
            int(load["id"]): load.get("state") or {}
            for load in await self._api.async_get_loads_state()
            if load.get("id") is not None
        }
        if self.gateway_supports_sensors:
            sensor_list = (
                prefetched_sensors
                if prefetched_sensors is not None
                else await self._api.async_get_sensors()
            )
            sensors: dict[int, dict[str, Any]] = {
                sensor.id: sensor.raw_data
                for sensor in sensor_list
                if sensor.id is not None
            }
        else:
            sensors = {}

        hvac_groups: dict[int, dict[str, Any]] = (
            {
                int(group["id"]): group["state"]
                for group in await self._api.async_get_hvac_group_states()
                if group.get("id") is not None and "state" in group
            }
            if self.gateway_supports_hvac_groups
            else {}
        )

        return loads, sensors, hvac_groups

    async def async_update_states(
        self, prefetched_sensors: list[Sensor] | None = None
    ) -> None:
        """Update Wiser device states from µGateway."""
        loads, sensors, hvac_groups = await self._fetch_states(
            prefetched_sensors=prefetched_sensors
        )
        self._load_states = loads
        self._sensor_states = sensors
        self._hvac_states = hvac_groups

    async def async_update_jobs(self) -> None:
        """Update Wiser jobs from µGateway."""
        _LOGGER.debug("Attempting to update jobs from µGateway...")
        self._jobs = {
            job.id: job
            for job in await self._api.async_get_jobs()
            if job.id is not None
        }

    async def async_update_scenes(self) -> None:
        """Update Wiser scenes from µGateway."""
        _LOGGER.debug("Attempting to update scenes from µGateway...")
        self._scenes = {
            scene.id: scene
            for scene in await self._api.async_get_scenes()
            if scene.id is not None
        }

    async def async_update_sensors(self) -> list[Sensor]:
        """Update Wiser sensors from µGateway and return the fetched list."""
        _LOGGER.debug("Attempting to update sensors from µGateway...")
        sensors = await self._api.async_get_sensors()
        self._sensors = {
            sensor.id: sensor for sensor in sensors if sensor.id is not None
        }
        self._sync_unknown_type_issues(sensors, "sensor")
        return sensors

    async def async_update_hvac_groups(self) -> None:
        """Update Wiser HVAC groups from µGateway."""
        _LOGGER.debug("Attempting to update HVAC groups from µGateway...")
        self._hvac_groups = {
            group.id: group for group in await self._api.async_get_hvac_groups()
        }

        self._assigned_thermostats = {}
        for group in self._hvac_groups.values():
            if group.thermostat_ref is None:
                continue

            self._assigned_thermostats[group.thermostat_ref.unprefixed_address] = (
                group.id
            )

    async def _fetch_hvac_group_operations(
        self, hvac_groups: dict[int, HvacGroup]
    ) -> dict[int, str]:
        """Read excluded operations of HVAC groups with a thermostat."""
        _LOGGER.debug("Attempting to update HVAC group operations...")
        result: dict[int, str] = {}
        for group in hvac_groups.values():
            if group.thermostat_ref is None:
                continue
            try:
                async with self._get_hvac_config_lock(group.id):
                    config = await self._api.async_create_hvac_group_config(group.id)
                    try:
                        if "exclude" in config:
                            result[group.id] = config["exclude"]
                    finally:
                        await self._api.async_discard_hvac_group_config(config["id"])
            except UnsuccessfulRequest as err:
                _LOGGER.warning(
                    "Unable to read configuration of HVAC group %s: %s", group.id, err
                )
        return result

    async def async_update_hvac_group_operations(self) -> None:
        """Read the excluded operation of all HVAC groups with a thermostat.

        Reading a HVAC group configuration puts the group into configuration
        mode, so it is discarded right after reading. This is only done once,
        as changes are cached when made through Home Assistant.
        """
        self._hvac_group_operations = await self._fetch_hvac_group_operations(
            self._hvac_groups or {}
        )

    async def async_set_hvac_group_operation(self, group_id: int, exclude: str) -> None:
        """Change the excluded operation of a HVAC group and apply it."""
        try:
            async with self._get_hvac_config_lock(group_id):
                config = await self._api.async_create_hvac_group_config(group_id)
                try:
                    await self._api.async_update_hvac_group_config(
                        config["id"], {"exclude": exclude}
                    )
                    await self._api.async_apply_hvac_group_config(config["id"])
                except Exception:
                    await self._api.async_discard_hvac_group_config(config["id"])
                    raise
        except UnsuccessfulRequest as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="hvac_operation_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        if self._hvac_group_operations is not None:
            self._hvac_group_operations[group_id] = exclude
        self.async_set_updated_data(self._build_wiser_data())

    async def async_update_system_flags(self) -> None:
        """Update Wiser system flags from µGateway."""
        _LOGGER.debug("Attempting to update system flags from µGateway...")
        self._system_flags = await self._api.async_get_system_flags()

    async def _fetch_touch_displays(
        self, devices: dict[str, Device]
    ) -> dict[str, dict[str, Any]]:
        """Read the touch display configuration of all touch display fronts."""
        _LOGGER.debug("Attempting to update touch display configuration...")
        result: dict[str, dict[str, Any]] = {}
        for device in devices.values():
            if device.id is None or not is_self_describing_front(device):
                continue
            try:
                async with self._get_device_config_lock(device.id):
                    config = await self._api.async_get_device_config(device.id)
                    try:
                        if "touch_display" in config:
                            result[device.id] = dict(config["touch_display"])
                    finally:
                        await self._api.async_discard_device_config(config["id"])
            except UnsuccessfulRequest as err:
                _LOGGER.warning(
                    "Unable to read touch display configuration of device %s: %s",
                    device.id,
                    err,
                )
        return result

    async def async_update_touch_displays(self) -> None:
        """Read the touch display configuration of all touch display fronts.

        Reading a device configuration puts the device into configuration
        mode, so the configuration is discarded right after reading it. This
        is only done once, as changes are cached when made through Home
        Assistant.
        """
        self._touch_displays = await self._fetch_touch_displays(self._devices or {})

    async def async_set_touch_display(
        self, device_id: str, data: dict[str, Any]
    ) -> None:
        """Change touch display settings of a device and apply them."""
        try:
            async with self._get_device_config_lock(device_id):
                config = await self._api.async_get_device_config(device_id)
                try:
                    result = await self._api.async_set_device_touch_display_config(
                        config["id"], data
                    )
                    await self._api.async_apply_device_config(config["id"])
                except Exception:
                    await self._api.async_discard_device_config(config["id"])
                    raise
        except UnsuccessfulRequest as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="touch_display_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        if self._touch_displays is not None:
            self._touch_displays[device_id] = dict(result)
        self.async_set_updated_data(self._build_wiser_data())

    async def async_update_device_faults(self) -> None:
        """Update the pending device faults from µGateway."""
        _LOGGER.debug("Attempting to update device faults from µGateway...")
        result: dict[str, dict[tuple[int, str], str]] = {}
        for entry in await self._api.async_get_devices_faults():
            faults = result.setdefault(entry["id"], {})
            for fault in entry["faults"]:
                faults[(fault["output"], fault["code"])] = entry["time"]
        self._device_faults = result
        self._sync_device_fault_issues()

    def _sync_device_fault_issues(self) -> None:
        """Create a repair issue per pending fault and remove gone ones."""
        if self._device_faults is None:
            return

        active: set[str] = set()
        for device_id, faults in self._device_faults.items():
            for output, code in faults:
                issue_id = self._issue_id(f"device_fault_{device_id}_{output}_{code}")
                active.add(issue_id)
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    **self._issue_config_entry(),
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=f"device_fault_{code}",
                    translation_placeholders={
                        "name": self._fault_target_name(device_id, output)
                    },
                )

        prefix = self._issue_id("device_fault_")
        registry = ir.async_get(self.hass)
        for (domain, issue_id), _ in list(registry.issues.items()):
            if (
                domain == DOMAIN
                and issue_id.startswith(prefix)
                and issue_id not in active
            ):
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    def _fault_target_name(self, device_id: str, output: int) -> str:
        """Return a readable name for a device output."""
        device = (self._devices or {}).get(device_id)
        load = next(
            (
                load
                for load in (self._loads or {}).values()
                if load.device == device_id and load.channel == output
            ),
            None,
        )
        if device is None:
            return device_id
        room = None
        if load is not None and load.room is not None and self._rooms is not None:
            room = self._rooms.get(load.room)
        return resolve_device_name(device, room, load)

    async def async_update_system_health(self) -> None:
        """Update Wiser system health from µGateway."""
        _LOGGER.debug("Attempting to update system health from µGateway...")
        self._system_health = await self._api.async_get_system_health()

    async def _async_update_gen_b_diagnostics(self) -> None:
        """Fetch optional Gen B diagnostics and metadata on diagnostic poll cadence."""
        if not self.is_gen_b:
            return
        if not self._firmware_versions_loaded:
            await self._async_load_firmware_versions()
        await self._async_update_devices_info()
        await self._async_update_devices_last_seen()
        await self._async_update_medium_diagnostics()
        await self._async_update_optional_features()

    async def _async_update_optional_features(self) -> None:
        """Gracefully fetch optional/future API endpoints (404-tolerant, zero clutter)."""
        if self._gps_supported:
            try:
                async with asyncio.timeout(10):
                    gps = await self._api.async_get_time_gps_config()
                if isinstance(gps, dict):
                    self._gps_config = gps
            except ClientResponseError as err:
                if err.status == 404:
                    self._gps_supported = False
                    _LOGGER.debug(
                        "GPS time config endpoint unsupported (404); disabling probe"
                    )
                else:
                    _LOGGER.debug("Unable to fetch GPS time config: %s", err)
            except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
                _LOGGER.debug("Unable to fetch GPS time config: %s", err)

        if self._future_caps_loaded:
            return
        self._future_caps_loaded = True

        await self._async_fetch_optional_list(
            "_west_groups", self._api.async_get_westgroups
        )
        await self._async_fetch_optional_list(
            "_schedulers", self._api.async_get_schedulers
        )
        await self._async_fetch_optional_list("_timers", self._api.async_get_timers)
        await self._async_fetch_optional_list(
            "_system_conditions", self._api.async_get_system_conditions
        )
        await self._async_fetch_optional_list("_scripts", self._api.async_get_scripts)

    async def _async_fetch_optional_list(
        self, attr: str, fetcher: Callable[[], Any]
    ) -> None:
        """Fetch an optional list endpoint, falling back to [] on error or 404."""
        try:
            async with asyncio.timeout(10):
                result = await fetcher()
            setattr(self, attr, result if isinstance(result, list) else [])
        except ClientResponseError as err:
            if err.status == 404:
                _LOGGER.debug("Optional endpoint for %s unsupported (404)", attr)
            else:
                _LOGGER.debug("Unable to fetch %s: %s", attr, err)
            setattr(self, attr, [])
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            _LOGGER.debug("Unable to fetch %s: %s", attr, err)
            setattr(self, attr, [])

    async def _async_update_devices_last_seen(self) -> None:
        """Refresh per-device last_seen values via lightweight /api/devices call."""
        if not self._devices:
            return
        try:
            async with asyncio.timeout(10):
                devices = await self._api.async_get_devices()
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            _LOGGER.debug("Unable to refresh device last_seen values: %s", err)
            return
        for dev in devices:
            if dev.id is None or dev.last_seen is None:
                continue
            cached = self._devices.get(dev.id)
            if cached is not None and isinstance(cached.raw_data, dict):
                cached.raw_data["last_seen"] = dev.last_seen

    async def _async_update_medium_diagnostics(self) -> None:
        """Fetch groupctrls, button summary, clock drift, NTP, and net state."""
        if self._group_ctrls is None:
            try:
                async with asyncio.timeout(10):
                    self._group_ctrls = await self._api.async_get_group_ctrls()
            except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
                _LOGGER.debug("Unable to fetch groupctrls: %s", err)
                self._group_ctrls = []

        if self._all_buttons_summary is None:
            try:
                async with asyncio.timeout(10):
                    all_buttons = await self._api.async_get_buttons()
                managed_count = len(self._managed_buttons or {})
                self._all_buttons_summary = {
                    "total": len(all_buttons),
                    "managed": managed_count,
                    "unmanaged": max(0, len(all_buttons) - managed_count),
                }
            except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
                _LOGGER.debug("Unable to fetch all buttons summary: %s", err)

        try:
            async with asyncio.timeout(10):
                time_now = await self._api.async_get_time_now()
            utc_str = time_now.get("utc") if isinstance(time_now, dict) else None
            if isinstance(utc_str, str):
                gw_time = datetime.fromisoformat(utc_str)
                if gw_time.tzinfo is None:
                    gw_time = gw_time.replace(tzinfo=dt_util.UTC)
                self._clock_drift_seconds = round(
                    (gw_time - dt_util.utcnow()).total_seconds(), 1
                )
        except (ClientError, TimeoutError, UnsuccessfulRequest, ValueError) as err:
            _LOGGER.debug("Unable to fetch gateway time: %s", err)

        try:
            async with asyncio.timeout(10):
                ntp = await self._api.async_get_time_ntp_config()
            self._ntp_config = {
                "interval": ntp.interval,
                "urls": list(ntp.urls),
                "synced": ntp.synced,
            }
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            _LOGGER.debug("Unable to fetch NTP config: %s", err)

        try:
            async with asyncio.timeout(10):
                net_state = await self._api.async_get_net_state()
            if isinstance(net_state, dict):
                self._net_state = {
                    k: v
                    for k, v in net_state.items()
                    if k.lower()
                    not in {
                        "password",
                        "psk",
                        "secret",
                        "key",
                        "passphrase",
                        "wifi_password",
                        "token",
                    }
                }
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            _LOGGER.debug("Unable to fetch net state: %s", err)

    async def _async_update_devices_info(self) -> None:
        """Fetch /api/devices/info summary, ignoring unsupported firmware errors."""
        try:
            async with asyncio.timeout(10):
                info = await self._api.async_get_devices_info()
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            _LOGGER.debug("Unable to fetch devices/info: %s", err)
            return
        if isinstance(info, dict):
            self._devices_info = info

    async def _async_load_firmware_versions(self) -> None:
        """Cache FWID -> human-readable version mapping from updater/installed once."""
        self._firmware_versions_loaded = True
        try:
            async with asyncio.timeout(10):
                installed = await self._api.async_get_updater_installed()
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            _LOGGER.debug("Unable to fetch installed firmware versions: %s", err)
            return
        if isinstance(installed, list):
            self._firmware_versions = {
                str(entry["FWID"]): str(entry["version"])
                for entry in installed
                if isinstance(entry, dict)
                and entry.get("FWID") is not None
                and entry.get("version") is not None
            }

    async def async_update_gateway_info(self) -> None:
        """Update Wiser gateway info from µGateway."""
        _LOGGER.debug("Attempting to update µGateway info...")
        self._gateway_info = await self._api.async_get_info_debug()

    async def _fetch_impulse_loads(self, loads: dict[int, Load]) -> dict[int, bool]:
        """Compute impulse subtype flags for loads without mutating coordinator cache."""
        result: dict[int, bool] = {}
        for load in loads.values():
            if load.type != LOAD_TYPE_ONOFF or load.sub_type != LOAD_SUBTYPE_ONOFF_DTO:
                result[load.id] = False
                continue
            try:
                async with asyncio.timeout(10):
                    async with self._get_device_config_lock(load.device):
                        config = await self._api.async_get_device_config(load.device)
                        try:
                            delay = config["outputs"][load.channel]["delay_ms"]
                            result[load.id] = bool(delay < 10000)
                        finally:
                            await self._api.async_discard_device_config(config["id"])
            except UnsuccessfulRequest as err:
                _LOGGER.warning(
                    "Unable to check impulse subtype of load %s: %s",
                    load.id,
                    err,
                )
        return result

    async def async_is_onoff_impulse_load(self, load: Load) -> bool:
        """Check if on/off load is of subtype impulse.

        Note: Impulse and Minuterie (delayed off) are both of the subtype "dto". The only difference is,
              that the Impulse delay ranges from 100ms to 1s and the Minuterie delay from 10s to 30min.
              The result is cached per load and the temporary device config is discarded immediately.
        """
        if load.id in self._impulse_loads:
            return self._impulse_loads[load.id]

        if load.type != LOAD_TYPE_ONOFF or load.sub_type != LOAD_SUBTYPE_ONOFF_DTO:
            self._impulse_loads[load.id] = False
            return False

        async with self._get_device_config_lock(load.device):
            config = await self._api.async_get_device_config(load.device)
            try:
                delay = config["outputs"][load.channel]["delay_ms"]
                is_impulse = bool(delay < 10000)
            finally:
                await self._api.async_discard_device_config(config["id"])

        self._impulse_loads[load.id] = is_impulse
        return is_impulse

    def _sync_unknown_type_issues(
        self,
        items: list[Any],
        kind: str,
        extra_log_attrs: list[str] | None = None,
    ) -> None:
        """Create or delete HA issues for items with unknown types."""
        base_type = Sensor if kind == "sensor" else Load
        for item in items:
            issue_id = self._issue_id(f"unknown_{kind}_type_{item.id}")
            if type(item) is base_type:
                extra_str = ""
                if extra_log_attrs:
                    extra_str = (
                        " ("
                        + ", ".join(
                            f"{a}: '{getattr(item, a)}'" for a in extra_log_attrs
                        )
                        + ")"
                    )
                _LOGGER.warning(
                    "%s %s ('%s') has unknown type '%s'%s and will be ignored",
                    kind.capitalize(),
                    item.id,
                    item.name,
                    item.type,
                    extra_str,
                )
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    **self._issue_config_entry(),
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=f"unknown_{kind}_type",
                    translation_placeholders={
                        "item_type": str(item.type),
                        "item_id": str(item.id),
                        "item_name": str(item.name or item.id),
                    },
                )
            else:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
