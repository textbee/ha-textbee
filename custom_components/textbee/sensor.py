"""Sensor with the last received SMS."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import TextbeeConfigEntry
from .coordinator import TextbeeReceiveCoordinator
from .entity import async_remove_stale_entity, device_info

# Coordinator based: the sensor never polls on its own.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TextbeeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensor when receiving SMS is on."""
    unique_id = f"{entry.runtime_data.device['_id']}_last_received_sms"
    coordinator = entry.runtime_data.coordinator
    if coordinator is None:
        async_remove_stale_entity(hass, Platform.SENSOR, unique_id)
        return
    async_add_entities([TextbeeLastSmsSensor(entry, coordinator, unique_id)])


class TextbeeLastSmsSensor(CoordinatorEntity[TextbeeReceiveCoordinator], SensorEntity):
    """Time of the last received SMS, with the sender and text as attributes."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_received_sms"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    # Keep message text out of the recorder database.
    _unrecorded_attributes = frozenset({"message"})

    def __init__(
        self,
        entry: TextbeeConfigEntry,
        coordinator: TextbeeReceiveCoordinator,
        unique_id: str,
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = unique_id
        self._attr_device_info = device_info(entry.runtime_data.device)

    @property
    def native_value(self) -> datetime | None:
        """Return when the last SMS was received."""
        if not self.coordinator.data or not self.coordinator.data.get("received_at"):
            return None
        return dt_util.parse_datetime(self.coordinator.data["received_at"])

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the sender and the text of the last SMS."""
        data = self.coordinator.data
        if not data:
            return None
        return {
            "sender": data.get("sender"),
            "message": data.get("message"),
            "message_id": data.get("message_id"),
            "sim_slot": data.get("sim_slot"),
        }
