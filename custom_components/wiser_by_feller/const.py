"""Constants for the Wiser by Feller integration."""

from homeassistant.const import MAJOR_VERSION, MINOR_VERSION

# UnitOfRatio exists since HA 2026.7; CONCENTRATION_PARTS_PER_MILLION is
# deprecated since 2026.12.
if (MAJOR_VERSION, MINOR_VERSION) >= (2026, 7):
    from homeassistant.const import UnitOfRatio

    UNIT_PARTS_PER_MILLION: str = UnitOfRatio.PARTS_PER_MILLION
else:
    from homeassistant.const import CONCENTRATION_PARTS_PER_MILLION

    UNIT_PARTS_PER_MILLION = CONCENTRATION_PARTS_PER_MILLION

DOMAIN = "wiser_by_feller"
# Repair issue ids from before they were prefixed with the config entry id.
LEGACY_ISSUE_PREFIXES = ("missing_device_data_", "device_fault_", "unknown_")
DEFAULT_API_USER = "homeassistant"
DEFAULT_IMPORT_USER = "admin"
MANUFACTURER = "Feller by Schneider Electric"
CONF_IMPORTUSER = "import_user"
# Marker stored when the import user is unknown (e.g. for entries created before
# the import user was persisted). Distinguishes "we don't know" from a real user.
IMPORT_USER_UNKNOWN = "<unknown>"
OPTIONS_ALLOW_MISSING_GATEWAY_DATA = "allow_missing_gateway_data"
OPTIONS_BINARY_SENSOR_DOMAIN = "binary_sensor_domain"
BINARY_SENSOR_DOMAIN_BINARY = "binary_sensor"
BINARY_SENSOR_DOMAIN_SENSOR = "sensor"
HA_BLUE = "#1abcf2"
LED_OFF_COLOR = "#000000"
MIN_FIRMWARE_BUTTON_LED_OVERRIDE = (6, 0, 41)
# foreground_color / background_color on the device input config. Note that
# the physical device also needs firmware 2.8.2-0 or newer for it to take
# effect (https://github.com/Feller-AG/wiser-api/blob/main/CHANGELOG.md).
MIN_FIRMWARE_STATUS_LIGHT_COLOR_OFF = (6, 0, 41)
MIN_FIRMWARE_MANAGED_BUTTONS = (6, 0, 42)
MIN_FIRMWARE_REFRESH_PROPERTIES = (6, 0, 40)
MIN_FIRMWARE_DEVICE_FAULTS = (6, 0, 50)

EVENT_BUTTON = f"{DOMAIN}_button_event"

# Physical position of each button on a front, by number of button inputs.
# Buttons are numbered down the left column first, then down the right column,
# and a rocker (up/down) occupies a single channel. Fronts with a different
# number of buttons report no position.
POSITION_SINGLE = "single"
POSITION_LEFT = "left"
POSITION_RIGHT = "right"
POSITION_TOP_LEFT = "top_left"
POSITION_BOTTOM_LEFT = "bottom_left"
POSITION_TOP_RIGHT = "top_right"
POSITION_BOTTOM_RIGHT = "bottom_right"

BUTTON_POSITIONS: dict[int, tuple[str, ...]] = {
    1: (POSITION_SINGLE,),
    2: (POSITION_LEFT, POSITION_RIGHT),
    3: (POSITION_LEFT, POSITION_TOP_RIGHT, POSITION_BOTTOM_RIGHT),
    4: (
        POSITION_TOP_LEFT,
        POSITION_BOTTOM_LEFT,
        POSITION_TOP_RIGHT,
        POSITION_BOTTOM_RIGHT,
    ),
}

# C-block hardware type categories (bits 9-14 of the C-block firmware ID, see
# aiowiserbyfeller.util.parse_wiser_device_fwid) whose front module name fully
# describes the device. For these, the actuator module name is omitted from the
# device name, e.g. "Touch Thermostat" instead of
# "Touch Thermostat (Thermostat Nebenstelle)".
SELF_DESCRIBING_FRONT_HW_TYPES = {
    0x09,  # Touch display fronts
}

# Links shown in translated messages, passed as placeholders
FELLER_MISSING_DATA_ISSUE_URL = "https://github.com/Feller-AG/wiser-api/issues/43"
MISSING_DATA_ISSUE_URL = "https://github.com/Syonix/ha-wiser-by-feller/issues/48"
LED_CONTROL_DOCS_URL = (
    "https://github.com/Syonix/ha-wiser-by-feller/blob/main/docs/led-control.md"
)


def entry_issue_id(entry_id: str | None, name: str) -> str:
    """Return a repair issue id that is unique across µGateways.

    Device, load and sensor ids are only unique per µGateway.
    """
    return name if entry_id is None else f"{entry_id}_{name}"
