"""Diagnostics support for Wiser by Feller integration."""

from __future__ import annotations

import json
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import DOMAIN
from .coordinator import WiserConfigEntry, WiserCoordinator
from .util import gateway_identifier

TO_REDACT = (
    "token",
    "serial_nr",
    "serial_number",
    "sn",
    "instance_id",
    "identifiers",
    "host",
    "api_host",
    "username",
    "import_user",
    "mac",
    "bssid",
    "ip",
    "ip_address",
    "wlan_ip",
    "ssid",
    "wifi_ssid",
    "gateway",
    "dns",
    "hostname",
    "latitude",
    "longitude",
    "lat",
    "lon",
    "title",
    "name",
    "password",
    "psk",
    "secret",
    "key",
    "passphrase",
    "wifi_password",
)


def _coordinator_meta(coordinator: WiserCoordinator) -> dict[str, Any]:
    """Return coordinator runtime/capability metadata useful for debugging."""
    ws_connected = coordinator.ws_connected
    websocket_idle = None if ws_connected is None else not ws_connected
    load_states = coordinator.load_states or {}
    sensor_states = coordinator.sensor_states or {}
    hvac_states = coordinator.hvac_states or {}

    return {
        "last_update_success": coordinator.last_update_success,
        "last_exception": (
            str(coordinator.last_exception) if coordinator.last_exception else None
        ),
        "update_interval_seconds": (
            coordinator.update_interval.total_seconds()
            if coordinator.update_interval
            else None
        ),
        "gateway_api_major_version": coordinator.gateway_api_major_version,
        "is_gen_b": coordinator.is_gen_b,
        "gateway_supports_sensors": coordinator.gateway_supports_sensors,
        "gateway_supports_hvac_groups": coordinator.gateway_supports_hvac_groups,
        "api_host": coordinator.api_host,
        "websocket_connected": ws_connected,
        "websocket_idle": websocket_idle,
        "counts": {
            "loads": len(coordinator.loads or {}),
            "devices": len(coordinator.devices or {}),
            "rooms": len(coordinator.rooms or {}),
            "scenes": len(coordinator.scenes or {}),
            "sensors": len(coordinator.sensors or {}),
            "hvac_groups": len(coordinator.hvac_groups or {}),
            "jobs": len(coordinator.jobs or {}),
            "managed_buttons": len(coordinator.managed_buttons or {}),
            "load_states": len(load_states),
            "sensor_states": len(sensor_states),
            "hvac_states": len(hvac_states),
            "states": len(load_states) + len(sensor_states) + len(hvac_states),
            "system_flags": len(coordinator.system_flags or []),
        },
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WiserConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator: WiserCoordinator = entry.runtime_data

    # Diagnostics should never fail just because some data has not (yet) loaded.
    # Missing sections are emitted as empty rather than raising.
    loads_json = [load.raw_data for load in (coordinator.loads or {}).values()]
    devices_json = [device.raw_data for device in (coordinator.devices or {}).values()]
    gateway_info_json = coordinator.gateway_info

    sensors_json = (
        [sensor.raw_data for sensor in coordinator.sensors.values()]
        if coordinator.sensors
        else []
    )

    managed_buttons_json = [
        button.raw_data for button in (coordinator.managed_buttons or {}).values()
    ]
    hvac_groups_json = [
        group.raw_data for group in (coordinator.hvac_groups or {}).values()
    ]
    jobs_json = [job.raw_data for job in (coordinator.jobs or {}).values()]
    system_flags_json = [flag.raw_data for flag in (coordinator.system_flags or [])]

    return {
        "entry_data": async_redact_data(entry.data, TO_REDACT),
        "coordinator": async_redact_data(_coordinator_meta(coordinator), TO_REDACT),
        "gateway_info": async_redact_data(gateway_info_json, TO_REDACT),
        "system_health": async_redact_data(coordinator.system_health or {}, TO_REDACT),
        "system_flags": async_redact_data(system_flags_json, TO_REDACT),
        "loads": async_redact_data(loads_json, TO_REDACT),
        "states": async_redact_data(coordinator.load_states or {}, TO_REDACT),
        "sensor_states": async_redact_data(coordinator.sensor_states or {}, TO_REDACT),
        "hvac_states": async_redact_data(coordinator.hvac_states or {}, TO_REDACT),
        "rooms": async_redact_data(coordinator.rooms or {}, TO_REDACT),
        "devices": async_redact_data(devices_json, TO_REDACT),
        "scenes": async_redact_data(
            [scene.raw_data for scene in (coordinator.scenes or {}).values()], TO_REDACT
        ),
        "jobs": async_redact_data(jobs_json, TO_REDACT),
        "sensors": async_redact_data(sensors_json, TO_REDACT),
        "hvac_groups": async_redact_data(hvac_groups_json, TO_REDACT),
        "managed_buttons": async_redact_data(managed_buttons_json, TO_REDACT),
        "devices_info": async_redact_data(coordinator.devices_info or {}, TO_REDACT),
        "buttons_summary": async_redact_data(
            coordinator.all_buttons_summary or {}, TO_REDACT
        ),
        "group_ctrls": async_redact_data(
            [gc.raw_data for gc in (coordinator.group_ctrls or [])],
            TO_REDACT,
        ),
        "clock_drift_seconds": coordinator.clock_drift_seconds,
        "ntp_config": async_redact_data(coordinator.ntp_config or {}, TO_REDACT),
        "network_state": async_redact_data(coordinator.net_state or {}, TO_REDACT),
        "west_groups": async_redact_data(
            [wg.raw_data for wg in coordinator.west_groups], TO_REDACT
        ),
        "west_group_states": async_redact_data(
            coordinator.west_group_states, TO_REDACT
        ),
        "schedulers": async_redact_data(
            [s.raw_data for s in coordinator.schedulers], TO_REDACT
        ),
        "timers": async_redact_data(
            [t.raw_data for t in coordinator.timers], TO_REDACT
        ),
        "system_conditions": async_redact_data(
            [c.raw_data for c in coordinator.system_conditions], TO_REDACT
        ),
        "scripts": async_redact_data(coordinator.scripts, TO_REDACT),
        "gps_config": async_redact_data(coordinator.gps_config or {}, TO_REDACT),
    }


def _is_gateway_device(coordinator: WiserCoordinator, device: DeviceEntry) -> bool:
    """Return True if the device entry represents the µGateway."""
    if coordinator.gateway_device_id is not None and (
        device.id == coordinator.gateway_device_id
    ):
        return True
    try:
        gw_id = gateway_identifier(coordinator)
    except AssertionError:
        return False
    return (DOMAIN, gw_id) in device.identifiers


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: WiserConfigEntry, device: DeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for a device."""
    coordinator: WiserCoordinator = entry.runtime_data
    result: dict[str, Any] = {}
    result["device"] = async_redact_data(
        json.loads(device.json_repr or b"{}"), TO_REDACT
    )

    if _is_gateway_device(coordinator, device):
        result["coordinator"] = async_redact_data(
            _coordinator_meta(coordinator), TO_REDACT
        )
        result["gateway_info"] = async_redact_data(coordinator.gateway_info, TO_REDACT)
        result["system_health"] = async_redact_data(
            coordinator.system_health or {}, TO_REDACT
        )
        result["system_flags"] = async_redact_data(
            [flag.raw_data for flag in (coordinator.system_flags or [])], TO_REDACT
        )
        result["scenes"] = async_redact_data(
            [scene.raw_data for scene in (coordinator.scenes or {}).values()], TO_REDACT
        )
    else:
        raw_identifier = next(
            (ident for domain, ident in device.identifiers if domain == DOMAIN),
            None,
        )
        if raw_identifier is None:
            return result
        device_id = raw_identifier.partition("_")[0]
        wiser_device = (coordinator.devices or {}).get(device_id)
        if wiser_device is not None:
            result["device_data"] = async_redact_data(wiser_device.raw_data, TO_REDACT)
        result["managed_buttons"] = async_redact_data(
            [
                button.raw_data
                for button in (coordinator.managed_buttons or {}).values()
                if button.device == device_id
            ],
            TO_REDACT,
        )

    return result
