"""Tests for the shared entity helpers."""

from unittest.mock import MagicMock

from homeassistant.helpers.device_registry import DeviceInfo

from custom_components.wiser_by_feller.const import DOMAIN
from custom_components.wiser_by_feller.entity import set_via_gateway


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
