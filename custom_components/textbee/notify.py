"""Notify entity that sends an SMS to the default recipients."""

from __future__ import annotations

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TextbeeConfigEntry
from .const import CONF_RECIPIENTS
from .entity import async_remove_stale_entity, device_info
from .services import async_send_sms

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TextbeeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the notify entity when default recipients are set."""
    unique_id = f"{entry.runtime_data.device['_id']}_sms"
    if not entry.options.get(CONF_RECIPIENTS):
        async_remove_stale_entity(hass, Platform.NOTIFY, unique_id)
        return
    async_add_entities([TextbeeNotifyEntity(entry, unique_id)])


class TextbeeNotifyEntity(NotifyEntity):
    """Send the message as an SMS to the recipients set in the options."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "sms"
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, entry: TextbeeConfigEntry, unique_id: str) -> None:
        """Set up the entity."""
        self._entry = entry
        self._attr_unique_id = unique_id
        self._attr_device_info = device_info(entry.runtime_data.device)

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Send the message. A title is put on its own line before the text."""
        text = f"{title}\n{message}" if title else message
        await async_send_sms(
            self.hass, self._entry, list(self._entry.options[CONF_RECIPIENTS]), text
        )
