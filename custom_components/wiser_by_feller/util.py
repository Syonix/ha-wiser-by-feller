"""Various utility methods."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiowiserbyfeller import Device, Load
from aiowiserbyfeller.const import INPUT_TYPE_BUTTON
from aiowiserbyfeller.util import parse_wiser_device_fwid

from .const import BUTTON_POSITIONS, SELF_DESCRIBING_FRONT_HW_TYPES

if TYPE_CHECKING:
    from .coordinator import WiserCoordinator


def gateway_identifier(coordinator: WiserCoordinator) -> str:
    """Return the gateway identifier, falling back to the config entry title."""
    if coordinator.gateway is not None:
        serial = coordinator.gateway.combined_serial_number
        if serial is not None:
            return serial
    assert coordinator.config_entry is not None
    return coordinator.config_entry.title


def resolve_load_name(load: Load, room: dict[str, Any] | None) -> str:
    """Get the name of a load."""
    name = load.name or ""
    if room is None or room["name"] in name:
        return name

    return f"{room['name']} {name}"


def is_self_describing_front(device: Device) -> bool:
    """Return True if the front module name fully describes the device.

    Fronts like the touch display thermostat are identified by the hardware
    type category encoded in the C-block firmware ID. For those, the actuator
    module name (e.g. "Thermostat Nebenstelle") adds no useful information.
    """
    info = parse_wiser_device_fwid(device.c.get("fw_id", ""))
    return info.get("hw_type") in SELF_DESCRIBING_FRONT_HW_TYPES


def resolve_device_name(
    device: Device, room: dict[str, Any] | None, load: Load | None
) -> str:
    """Get the name of a device."""
    if load is not None:
        name = load.name or ""
    else:
        name_c = device.c["comm_name"]
        name_a = device.a["comm_name"]
        if name_a in name_c or (name_c and is_self_describing_front(device)):
            name = name_c
        else:
            name = f"{name_c} ({name_a})"

    if room is None or room["name"] in name:
        return name

    return f"{room['name']} {name}"


def resolve_button_inputs(device: Device) -> dict[int, dict[str, Any]]:
    """Map input channels of a device to their button description.

    The `inputs` list of a device also contains non-button inputs (sensor
    values on a room sensor or weather station), so only inputs of type
    `button` can be targeted by LED services.

    Buttons are numbered down the left column first, then down the right
    column, where a rocker (up/down) occupies a single channel. The physical
    position can therefore only be derived from the number of buttons on the
    front, which is what BUTTON_POSITIONS maps.
    """
    buttons = {
        channel: entry
        for channel, entry in enumerate(device.inputs)
        if entry.get("type") == INPUT_TYPE_BUTTON
    }
    positions = BUTTON_POSITIONS.get(len(buttons), ())

    return {
        channel: {
            "sub_type": entry.get("sub_type") or "",
            "position": positions[index] if index < len(positions) else None,
            "button_id": entry.get("button"),
        }
        for index, (channel, entry) in enumerate(buttons.items())
    }


def format_button_inputs(buttons: dict[int, dict[str, Any]]) -> str:
    """Format button inputs as a list of channels for error messages."""
    return ", ".join(
        f"{channel} ({info['sub_type']})" if info["sub_type"] else str(channel)
        for channel, info in buttons.items()
    )


def wiser_to_brightness(value: int | None) -> int | None:
    """Convert a Wiser brightness value (0..10000) to a HA brightness value (0..255)."""
    if value is None:
        return None
    return round(value / 10000 * 255)


def brightness_to_wiser(brightness: int) -> int:
    """Convert a HA brightness value (0..255) to a Wiser brightness value (0..10000)."""
    return round(brightness / 255 * 10000)


def wiser_to_cover_position(value: int | None, *, invert: bool = True) -> int | None:
    """Convert a Wiser cover position (0..10000) to a HA cover position (0..100).

    For blinds/shades (`invert=True`), Wiser 0 (retracted/up) maps to HA 100 (open)
    and Wiser 10000 (extended/down) maps to HA 0 (closed).
    For awnings (`invert=False`), Wiser 0 (retracted/in) maps to HA 0 (closed)
    and Wiser 10000 (extended/out) maps to HA 100 (open).
    """
    if value is None:
        return None
    position = round(value / 100)
    return 100 - position if invert else position


def cover_position_to_wiser(cover_position: int, *, invert: bool = True) -> int:
    """Convert a HA cover position (0..100) to a Wiser cover position (0..10000).

    For blinds/shades (`invert=True`), HA 100 (open) maps to Wiser 0 and HA 0 (closed)
    maps to Wiser 10000.
    For awnings (`invert=False`), HA 0 (closed/retracted) maps to Wiser 0 and
    HA 100 (open/extended) maps to Wiser 10000.
    """
    return (100 - cover_position) * 100 if invert else cover_position * 100


def wiser_to_cover_tilt(value: int | None) -> int | None:
    """Convert a Wiser cover tilt (0..9) to a HA cover tilt (0..100)."""
    if value is None:
        return None
    return round(value / 9 * 100)


def cover_tilt_to_wiser(cover_position: int) -> int:
    """Convert a HA cover tilt (0..100) to a Wiser cover tilt (0..9)."""
    return round(cover_position / 100 * 9)


def hex_to_rgb_tuple(hexval: str) -> tuple[int, ...]:
    """Convert a hex color code to an RGB tuple."""
    color = hexval.lstrip("#")
    return tuple(int(color[i : i + 2], 16) for i in (0, 2, 4))


# Backwards-compatible alias for the original misspelled name.
hex_to_rbg_tuple = hex_to_rgb_tuple


def rgb_tuple_to_hex(rgb: tuple[int, int, int]) -> str:
    """Convert an RGB color tuple to a hex color code."""
    return "#{:02x}{:02x}{:02x}".format(*rgb)
