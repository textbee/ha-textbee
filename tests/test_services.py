"""Tests for the textbee.send_sms action and the notify entity."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)
import voluptuous as vol

from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component

from custom_components.textbee.const import CONF_RECIPIENTS, DOMAIN

from .conftest import DEVICE_ID, FakeTextbee, setup_entry

MANIFEST = "custom_components/textbee/manifest.json"


def send_calls(aioclient_mock: AiohttpClientMocker) -> list[tuple]:
    """Return the recorded POST /gateway/send-sms calls."""
    return [
        call
        for call in aioclient_mock.mock_calls
        if call[0].lower() == "post" and call[1].path.endswith("/gateway/send-sms")
    ]


async def test_send_sms(
    hass: HomeAssistant,
    fake_api: FakeTextbee,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    """The action sends the right body, a fresh idempotency key and returns the batch."""
    await setup_entry(hass, config_entry)
    response = await hass.services.async_call(
        DOMAIN,
        "send_sms",
        {
            "config_entry_id": config_entry.entry_id,
            "recipients": ["+15555550123", "+15555550124"],
            "message": "The garage door is open.",
            "sim_slot": 2,
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "sms_batch_id": "6750a0c0ffee0000000000bb",
        "recipient_count": 1,
        "message": "SMS added to queue for processing",
    }
    assert fake_api.sent == [
        {
            "deviceId": DEVICE_ID,
            "recipients": ["+15555550123", "+15555550124"],
            "message": "The garage door is open.",
            "simSlotIndex": 1,
        }
    ]
    calls = send_calls(aioclient_mock)
    assert len(calls) == 1
    headers = calls[0][3]
    assert headers["x-api-key"] == "test-api-key"
    manifest = json.loads(Path(__file__).parents[1].joinpath(MANIFEST).read_text())
    assert headers["x-sdk-client"] == f"textbee-home-assistant/{manifest['version']}"
    assert uuid.UUID(headers["Idempotency-Key"]).version == 4


async def test_send_sms_new_key_per_call(
    hass: HomeAssistant,
    fake_api: FakeTextbee,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    """Every call gets its own key, and a comma list of numbers is accepted."""
    await setup_entry(hass, config_entry)
    for _ in range(2):
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": config_entry.entry_id,
                "recipients": "+15555550123, +15555550124",
                "message": "Hi",
            },
            blocking=True,
        )
    calls = send_calls(aioclient_mock)
    assert len(calls) == 2
    assert calls[0][3]["Idempotency-Key"] != calls[1][3]["Idempotency-Key"]
    assert fake_api.sent[0] == {
        "deviceId": DEVICE_ID,
        "recipients": ["+15555550123", "+15555550124"],
        "message": "Hi",
    }


async def test_send_sms_api_error(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """An API error becomes a HomeAssistantError with the API message. No retry."""
    await setup_entry(hass, config_entry)
    fake_api.failures["/gateway/send-sms"] = (
        429,
        {"message": "Daily limit reached", "hasReachedLimit": True},
    )
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": config_entry.entry_id,
                "recipients": ["+15555550123"],
                "message": "Hi",
            },
            blocking=True,
        )
    assert err.value.translation_key == "send_failed"
    assert err.value.translation_placeholders == {"error": "Daily limit reached"}


async def test_send_sms_validation_error_list(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A validation error list from the API is joined into one message."""
    await setup_entry(hass, config_entry)
    fake_api.failures["/gateway/send-sms"] = (
        400,
        {"statusCode": 400, "message": ["a", "b"], "error": "Bad Request"},
    )
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": config_entry.entry_id,
                "recipients": ["+15555550123"],
                "message": "Hi",
            },
            blocking=True,
        )
    assert err.value.translation_placeholders == {"error": "a; b"}


async def test_send_sms_auth_error_starts_reauth(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A 401 on send fails the call and starts reauth."""
    await setup_entry(hass, config_entry)
    fake_api.failures["/gateway/send-sms"] = (401, {"message": "Unauthorized"})
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": config_entry.entry_id,
                "recipients": ["+15555550123"],
                "message": "Hi",
            },
            blocking=True,
        )
    assert err.value.translation_key == "invalid_auth"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_send_sms_unknown_entry(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """An unknown entry id is a validation error."""
    await setup_entry(hass, config_entry)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": "nope",
                "recipients": ["+15555550123"],
                "message": "Hi",
            },
            blocking=True,
        )
    assert err.value.translation_key == "entry_not_found"


async def test_send_sms_entry_not_loaded(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """An unloaded entry is a validation error and nothing is sent."""
    await setup_entry(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": config_entry.entry_id,
                "recipients": ["+15555550123"],
                "message": "Hi",
            },
            blocking=True,
        )
    assert err.value.translation_key == "entry_not_loaded"
    assert fake_api.sent == []


async def test_send_sms_rejects_empty_recipients(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """Empty recipients fail validation before any request."""
    await setup_entry(hass, config_entry)
    with pytest.raises((vol.Invalid, ServiceValidationError)):
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": config_entry.entry_id,
                "recipients": " , ",
                "message": "Hi",
            },
            blocking=True,
        )
    assert fake_api.sent == []


async def test_send_sms_rejects_numbers_that_are_not_text(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """An unquoted number loses its plus in YAML, so it is refused."""
    await setup_entry(hass, config_entry)
    with pytest.raises((vol.Invalid, ServiceValidationError)) as err:
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": config_entry.entry_id,
                "recipients": [15555550123],
                "message": "Hi",
            },
            blocking=True,
        )
    details = (
        err.value,
        err.value.__cause__,
        getattr(err.value, "translation_placeholders", None),
    )
    assert "Phone numbers must be text" in " ".join(str(part) for part in details)
    assert fake_api.sent == []


async def test_send_sms_template_list_keeps_plus(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """The template form from the README keeps the plus of the number."""
    await setup_entry(hass, config_entry)
    await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "reply": {
                    "sequence": [
                        {
                            "action": "textbee.send_sms",
                            "data": {
                                "config_entry_id": config_entry.entry_id,
                                "recipients": "{{ [sender] }}",
                                "message": "Got it",
                            },
                        }
                    ]
                }
            }
        },
    )
    await hass.services.async_call(
        "script", "reply", {"sender": "+15555550123"}, blocking=True
    )
    assert fake_api.sent[0]["recipients"] == ["+15555550123"]


async def test_send_sms_timeout_may_have_sent(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A broken connection on send says the SMS may be sent, and does not retry."""
    await setup_entry(hass, config_entry)
    fake_api.failures["/gateway/send-sms"] = TimeoutError()
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": config_entry.entry_id,
                "recipients": ["+15555550123"],
                "message": "Hi",
            },
            blocking=True,
        )
    assert err.value.translation_key == "send_unknown"
    assert fake_api.send_attempts == 1


async def test_send_sms_answer_without_json_may_have_sent(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A success status without a JSON object says the SMS may be sent."""
    await setup_entry(hass, config_entry)
    fake_api.failures["/gateway/send-sms"] = (200, "ok")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "send_sms",
            {
                "config_entry_id": config_entry.entry_id,
                "recipients": ["+15555550123"],
                "message": "Hi",
            },
            blocking=True,
        )
    assert err.value.translation_key == "send_unknown"


async def test_notify_entity(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """With default recipients a notify entity sends to them."""
    await setup_entry(hass, config_entry, recipients=["+15555550123"])
    assert hass.states.get("notify.pixel_8") is not None

    await hass.services.async_call(
        "notify",
        "send_message",
        {"entity_id": "notify.pixel_8", "title": "Alarm", "message": "Smoke detected"},
        blocking=True,
    )
    assert fake_api.sent == [
        {
            "deviceId": DEVICE_ID,
            "recipients": ["+15555550123"],
            "message": "Alarm\nSmoke detected",
        }
    ]
    assert hass.states.get("notify.pixel_8").state != "unknown"


async def test_notify_entity_removed_without_recipients(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """Clearing the recipients removes the notify entity."""
    await setup_entry(hass, config_entry, recipients=["+15555550123"])
    assert hass.states.get("notify.pixel_8") is not None

    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, CONF_RECIPIENTS: []}
    )
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("notify.pixel_8") is None
