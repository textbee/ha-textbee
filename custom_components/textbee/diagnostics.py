"""Diagnostics for textbee. The API key and personal data are redacted."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant

from . import TextbeeConfigEntry
from .const import CONF_RECIPIENTS

TO_REDACT = {
    CONF_API_KEY,
    CONF_RECIPIENTS,
    "user",
    "iccId",
    "simNumbers",
    "osBuildFingerprint",
    "sender",
    "message",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TextbeeConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    data = entry.runtime_data
    coordinator = data.coordinator
    receive: dict[str, Any] | None = None
    if coordinator is not None:
        receive = {
            "last_update_success": coordinator.last_update_success,
            "update_interval": coordinator.update_interval.total_seconds()
            if coordinator.update_interval
            else None,
            "since": coordinator.since,
            "seen_ids_count": len(coordinator.seen_ids),
            "last_message": async_redact_data(coordinator.data or {}, TO_REDACT),
        }
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
        "device": async_redact_data(data.device, TO_REDACT),
        "receive": receive,
    }
