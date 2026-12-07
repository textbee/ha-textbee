"""Shared entity helpers for textbee."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN


def device_name(device: dict[str, Any]) -> str:
    """Return the label the user knows the device by."""
    if name := device.get("name"):
        return str(name)
    label = " ".join(
        str(part) for part in (device.get("brand"), device.get("model")) if part
    )
    return label or "textbee device"


def device_info(device: dict[str, Any]) -> DeviceInfo:
    """Return the device registry info for a textbee device."""
    return DeviceInfo(
        identifiers={(DOMAIN, device["_id"])},
        name=device_name(device),
        manufacturer=device.get("manufacturer") or device.get("brand"),
        model=device.get("model"),
        sw_version=device.get("appVersionName"),
    )


def async_remove_stale_entity(
    hass: HomeAssistant, platform: str, unique_id: str
) -> None:
    """Remove an entity that this config entry no longer provides."""
    registry = er.async_get(hass)
    if entity_id := registry.async_get_entity_id(platform, DOMAIN, unique_id):
        registry.async_remove(entity_id)
