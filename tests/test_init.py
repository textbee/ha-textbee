"""Tests for setting up and unloading textbee entries."""

from __future__ import annotations

import aiohttp
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.textbee.const import CONF_RECEIVE_SMS, DOMAIN

from .conftest import DEVICE_ID, FakeTextbee, setup_entry


async def test_setup_and_unload(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """The entry loads, creates the device and sensor, and unloads."""
    await setup_entry(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED

    registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(registry, config_entry.entry_id)
    assert len(devices) == 1
    device = devices[0]
    assert device.identifiers == {(DOMAIN, DEVICE_ID)}
    assert device.name == "Pixel 8"
    assert device.manufacturer == "Google"
    assert device.sw_version == "2.10.0"

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{DEVICE_ID}_last_received_sms"
    )
    assert entity_id == "sensor.pixel_8_last_received_sms"
    # No recipients in the options: no notify entity.
    assert hass.states.async_entity_ids("notify") == []

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_auth_failed_starts_reauth(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A 401 at setup starts the reauth flow."""
    fake_api.failures["/gateway/devices"] = (401, {"message": "Unauthorized"})
    await setup_entry(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_setup_device_removed(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A device that is gone from the account fails setup for good."""
    fake_api.devices = []
    await setup_entry(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_cannot_connect_retries(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A network error makes Home Assistant retry setup later."""
    fake_api.failures["/gateway/devices"] = aiohttp.ClientConnectionError("refused")
    await setup_entry(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_server_error_retries(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A 5xx answer makes Home Assistant retry setup later."""
    fake_api.failures["/gateway/devices"] = (503, {"message": "Unavailable"})
    await setup_entry(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_receive_off_skips_polling(
    hass: HomeAssistant, fake_api: FakeTextbee
) -> None:
    """With Receive SMS off there is no sensor and no message request."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            "api_key": "k",
            "url": "https://api.textbee.dev/api/v1",
            "device_id": DEVICE_ID,
        },
        options={CONF_RECEIVE_SMS: False},
    )
    await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.coordinator is None
    assert fake_api.message_queries == []
    assert hass.states.async_entity_ids("sensor") == []
