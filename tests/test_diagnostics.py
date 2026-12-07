"""Tests for textbee diagnostics."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant

from custom_components.textbee.const import CONF_RECIPIENTS
from custom_components.textbee.diagnostics import async_get_config_entry_diagnostics

from .conftest import FakeTextbee, make_message, setup_entry


async def test_diagnostics_redacts_secrets(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """The API key, numbers, message text and SIM ids are redacted."""
    fake_api.messages = [make_message("a1", "2026-12-01T10:00:00.000Z", text="secret")]
    await setup_entry(hass, config_entry, recipients=["+15555550123"])

    result = await async_get_config_entry_diagnostics(hass, config_entry)

    assert result["entry"]["data"]["api_key"] == REDACTED
    assert result["entry"]["data"]["url"] == "https://api.textbee.dev/api/v1"
    assert result["entry"]["options"][CONF_RECIPIENTS] == REDACTED
    assert result["device"]["user"] == REDACTED
    assert result["device"]["osBuildFingerprint"] == REDACTED
    assert result["device"]["simInfo"]["sims"][0]["iccId"] == REDACTED
    assert result["device"]["model"] == "Pixel 8"
    assert result["receive"]["last_message"]["sender"] == REDACTED
    assert result["receive"]["last_message"]["message"] == REDACTED
    assert result["receive"]["newest_created_at"] == "2026-12-01T10:00:00+00:00"
    assert result["receive"]["seen_count"] == 1
    assert "test-api-key" not in str(result)
    assert "secret" not in str(result)
