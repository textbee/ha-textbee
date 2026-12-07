"""Actions of the textbee integration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
import uuid

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .api import TextbeeApiError, TextbeeAuthError, TextbeeConnectionError
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_MESSAGE,
    ATTR_RECIPIENTS,
    ATTR_SIM_SLOT,
    CONF_DEVICE_ID,
    DOMAIN,
    SERVICE_SEND_SMS,
)

if TYPE_CHECKING:
    from . import TextbeeConfigEntry


def normalize_recipients(value: Any) -> list[str]:
    """Accept a list or a comma separated string of phone numbers.

    Numbers must be text. YAML and templates turn an unquoted +15555550123
    into the number 15555550123, which drops the plus and can reach a
    different person, so numbers that are not text are refused.
    """
    recipients: list[str] = []
    for item in cv.ensure_list(value):
        if not isinstance(item, str):
            raise vol.Invalid(
                "Phone numbers must be text. In YAML put each number in quotes, "
                "for example \"+15555550123\". In a template, return a list, "
                "for example \"{{ [trigger.event.data.sender] }}\""
            )
        recipients.extend(part.strip() for part in item.split(",") if part.strip())
    if not recipients:
        raise vol.Invalid("At least one recipient is required")
    return recipients


SEND_SMS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_RECIPIENTS): normalize_recipients,
        vol.Required(ATTR_MESSAGE): vol.All(cv.string, vol.Length(min=1)),
        vol.Optional(ATTR_SIM_SLOT): vol.All(vol.Coerce(int), vol.Range(min=1, max=8)),
    }
)


async def async_send_sms(
    hass: HomeAssistant,
    entry: TextbeeConfigEntry,
    recipients: list[str],
    message: str,
    sim_slot: int | None = None,
) -> dict[str, Any]:
    """Send one SMS through the device of a config entry.

    One new Idempotency-Key per call: the server never sends the same
    request twice. This function never retries.
    """
    try:
        return await entry.runtime_data.client.async_send_sms(
            device_id=entry.data[CONF_DEVICE_ID],
            recipients=recipients,
            message=message,
            idempotency_key=str(uuid.uuid4()),
            sim_slot_index=sim_slot - 1 if sim_slot is not None else None,
        )
    except TextbeeAuthError as err:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except TextbeeConnectionError as err:
        # The request may have reached textbee before the connection failed.
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="send_unknown",
            translation_placeholders={"error": str(err)},
        ) from err
    except TextbeeApiError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="send_unknown" if err.status < 400 else "send_failed",
            translation_placeholders={"error": str(err)},
        ) from err


def _get_loaded_entry(hass: HomeAssistant, entry_id: str) -> TextbeeConfigEntry:
    """Return a loaded textbee config entry or raise a clear error."""
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_found",
            translation_placeholders={"entry_id": entry_id},
        )
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_loaded",
            translation_placeholders={"title": entry.title},
        )
    return entry


async def _async_handle_send_sms(call: ServiceCall) -> ServiceResponse:
    """Handle the textbee.send_sms action."""
    entry = _get_loaded_entry(call.hass, call.data[ATTR_CONFIG_ENTRY_ID])
    result = await async_send_sms(
        call.hass,
        entry,
        call.data[ATTR_RECIPIENTS],
        call.data[ATTR_MESSAGE],
        call.data.get(ATTR_SIM_SLOT),
    )
    if not call.return_response:
        return None
    return {
        "sms_batch_id": result.get("smsBatchId"),
        "recipient_count": result.get("recipientCount"),
        "message": result.get("message"),
    }


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the textbee actions."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_SMS,
        _async_handle_send_sms,
        schema=SEND_SMS_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
