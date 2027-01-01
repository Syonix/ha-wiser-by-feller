"""Tests for the shared entity helpers."""

from unittest.mock import MagicMock

from homeassistant.helpers.device_registry import DeviceInfo

from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.entity import WiserEntity, set_via_gateway


def test_set_via_gateway_links_to_gateway_device():
    """Devices are linked to the µGateway device by its registry id."""
    coordinator = MagicMock()
    coordinator.gateway_device_id = "gateway-device-id"
    info = DeviceInfo(identifiers={(DOMAIN, "device")})

    set_via_gateway(info, coordinator)

    assert info.via_device_id == "gateway-device-id"


def test_set_via_gateway_without_gateway():
    """Without a µGateway, the device is not linked."""
    coordinator = MagicMock()
    coordinator.gateway = None
    info = DeviceInfo(identifiers={(DOMAIN, "device")})

    set_via_gateway(info, coordinator)

    assert info == DeviceInfo(identifiers={(DOMAIN, "device")})


def test_device_info_decodes_sw_version_from_fwid_map():
    """Device sw_version resolves FWIDs using coordinator.firmware_versions."""
    coord = MagicMock()
    coord.gateway = None
    coord.firmware_versions = {"0x8402": "2.8.2-0", "0x1001": "1.4.0-0"}
    device = MagicMock()
    device.id = "dev1"
    device.c = {
        "comm_ref": "3406",
        "comm_name": "Front",
        "fw_version": "0x0001",
        "fw_id": "0x8402",
    }
    device.a = {
        "comm_ref": "3406",
        "comm_name": "Actuator",
        "fw_version": "0x0002",
        "fw_id": "0x1001",
    }
    device.c_name = "Front"
    device.a_name = "Actuator"
    device.combined_serial_number = "SN1"

    entity = WiserEntity(coord, None, device, None)
    assert entity.device_info.sw_version == "2.8.2-0 (Controls) / 1.4.0-0 (Actuator)"

    coord.firmware_versions = {}
    assert entity.device_info.sw_version == "0x0001 (Controls) / 0x0002 (Actuator)"
