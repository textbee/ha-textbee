"""Tests for the textbee config flow and options flow."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData

from custom_components.textbee.const import (
    CONF_ADVANCED,
    CONF_DEVICE_ID,
    CONF_RECEIVE_SMS,
    CONF_RECIPIENTS,
    CONF_SCAN_INTERVAL,
    DEFAULT_BASE_URL,
    DOMAIN,
)

from .conftest import (
    API_KEY,
    DEVICE,
    DEVICE_ID,
    OTHER_DEVICE,
    OTHER_DEVICE_ID,
    FakeTextbee,
)


@pytest.fixture(autouse=True)
def mock_setup_entry() -> Generator[AsyncMock]:
    """Do not set up the entry the flow creates."""
    with patch(
        "custom_components.textbee.async_setup_entry", return_value=True
    ) as mock:
        yield mock


def user_input(api_key: str = API_KEY, url: str = DEFAULT_BASE_URL) -> dict:
    """Return the user step input."""
    return {"api_key": api_key, CONF_ADVANCED: {"url": url}}


async def test_user_flow_success(hass: HomeAssistant, fake_api: FakeTextbee) -> None:
    """A valid key lists the devices and creates one entry per device."""
    fake_api.devices.append(OTHER_DEVICE)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: OTHER_DEVICE_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "samsung SM-A156B"
    assert result["data"] == {
        "api_key": API_KEY,
        "url": DEFAULT_BASE_URL,
        CONF_DEVICE_ID: OTHER_DEVICE_ID,
    }
    assert result["result"].unique_id == OTHER_DEVICE_ID


async def test_user_flow_self_hosted_url(
    hass: HomeAssistant, fake_api: FakeTextbee
) -> None:
    """A self-hosted base URL is used for the check and stored without a slash."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input(url="https://sms.example.com/api/v1/")
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Pixel 8"
    assert result["data"]["url"] == "https://sms.example.com/api/v1"


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ((401, {"message": "Unauthorized"}), "invalid_auth"),
        (aiohttp.ClientConnectionError("refused"), "cannot_connect"),
        ((502, {"message": "Bad gateway"}), "cannot_connect"),
        ((404, {"message": "Cannot GET /x"}), "invalid_url"),
        ((403, {"message": "Forbidden"}), "unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    fake_api: FakeTextbee,
    failure: tuple[int, dict] | Exception,
    error: str,
) -> None:
    """Errors show on the form and the user can try again."""
    fake_api.failures["/gateway/devices"] = failure
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    fake_api.failures.clear()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"


async def test_user_flow_no_devices(hass: HomeAssistant, fake_api: FakeTextbee) -> None:
    """An account without devices gets a clear error."""
    fake_api.devices = []
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_devices"}


async def test_user_flow_device_already_configured(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A device that is set up already is not offered again."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input()
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_offers_only_new_devices(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """With one device set up, the picker shows the other devices only."""
    config_entry.add_to_hass(hass)
    fake_api.devices.append(OTHER_DEVICE)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input()
    )
    assert result["step_id"] == "device"
    selector = result["data_schema"].schema[CONF_DEVICE_ID]
    assert [o["value"] for o in selector.config["options"]] == [OTHER_DEVICE_ID]


async def test_user_flow_duplicate_device_aborts(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """Two flows for the same device: the second one aborts."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input()
    )
    assert result["step_id"] == "device"
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: DEVICE_ID}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_flow(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """Reauth checks the new key and keeps the device."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    fake_api.failures["/gateway/devices"] = (401, {"message": "Unauthorized"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"api_key": "bad-key"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    fake_api.failures.clear()
    fake_api.devices = [OTHER_DEVICE]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"api_key": "key-of-other-account"}
    )
    assert result["errors"] == {"base": "device_not_on_account"}

    fake_api.devices.append(
        {"_id": DEVICE_ID, "enabled": True, "brand": "google", "model": "Pixel 8"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"api_key": " new-key "}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data["api_key"] == "new-key"
    assert config_entry.data[CONF_DEVICE_ID] == DEVICE_ID


async def test_options_flow(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Options are saved and recipients are split and trimmed."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_RECEIVE_SMS: False,
            CONF_SCAN_INTERVAL: 120.0,
            CONF_RECIPIENTS: ["+15555550123, +15555550124", " ", "+15555550125"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        CONF_RECEIVE_SMS: False,
        CONF_SCAN_INTERVAL: 120,
        CONF_RECIPIENTS: ["+15555550123", "+15555550124", "+15555550125"],
    }


async def test_options_flow_rejects_short_interval(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """The poll interval stays between 30 and 600 seconds."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_RECEIVE_SMS: True, CONF_SCAN_INTERVAL: 5}
        )


async def test_user_flow_preselects_default_device(
    hass: HomeAssistant, fake_api: FakeTextbee
) -> None:
    """The picker preselects the default sender and marks it."""
    fake_api.devices = [OTHER_DEVICE, DEVICE]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input()
    )
    assert result["step_id"] == "device"
    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_DEVICE_ID)
    assert key.default() == DEVICE_ID
    options = schema[CONF_DEVICE_ID].config["options"]
    labels = {option["value"]: option["label"] for option in options}
    assert labels[DEVICE_ID] == "Pixel 8 (default)"
    assert labels[OTHER_DEVICE_ID] == "samsung SM-A156B"
