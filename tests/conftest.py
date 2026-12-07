"""Shared fixtures for the textbee tests."""

from __future__ import annotations

from collections.abc import Generator
from http import HTTPStatus
import re
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.core import HomeAssistant

from custom_components.textbee.const import (
    CONF_DEVICE_ID,
    CONF_RECEIVE_SMS,
    CONF_RECIPIENTS,
    CONF_SCAN_INTERVAL,
    DEFAULT_BASE_URL,
    DOMAIN,
)

API_KEY = "test-api-key"
DEVICE_ID = "6750a0c0ffee000000000001"
OTHER_DEVICE_ID = "6750a0c0ffee000000000002"

DEVICE: dict[str, Any] = {
    "_id": DEVICE_ID,
    "user": "6750a0c0ffee0000000000ff",
    "enabled": True,
    "isDefault": True,
    "name": "Pixel 8",
    "brand": "google",
    "manufacturer": "Google",
    "model": "Pixel 8",
    "buildId": "AP3A.241105.008",
    "os": "Android",
    "osVersion": "15",
    "appVersionName": "2.10.0",
    "osBuildFingerprint": "google/shiba/shiba:15/AP3A/1:user/release-keys",
    "receiveSMSEnabled": True,
    "simInfo": {
        "lastUpdated": "2026-12-01T00:00:00.000Z",
        "sims": [{"subscriptionId": 1, "simSlotIndex": 0, "iccId": "8901000000"}],
    },
}

OTHER_DEVICE: dict[str, Any] = {
    "_id": OTHER_DEVICE_ID,
    "enabled": True,
    "brand": "samsung",
    "manufacturer": "samsung",
    "model": "SM-A156B",
}


def make_message(
    message_id: str,
    created_at: str,
    *,
    sender: str = "+15555550123",
    text: str = "Hello",
    device_id: str = DEVICE_ID,
) -> dict[str, Any]:
    """Return a received message as the API returns it."""
    return {
        "_id": message_id,
        "device": {"_id": device_id, "enabled": True, "brand": "google"},
        "type": "RECEIVED",
        "direction": "received",
        "status": "received",
        "sender": sender,
        "message": text,
        "receivedAt": created_at,
        "createdAt": created_at,
        "updatedAt": created_at,
        "simUsed": {"slotIndex": 0, "carrierName": "Example", "displayName": "Work"},
    }


class FakeTextbee:
    """In memory stand in for the textbee API, with its paging rules."""

    def __init__(self) -> None:
        """Start with one device and no messages."""
        self.devices: list[dict[str, Any]] = [DEVICE]
        self.messages: list[dict[str, Any]] = []
        self.message_queries: list[dict[str, str]] = []
        self.sent: list[dict[str, Any]] = []
        self.send_attempts = 0
        self.failures: dict[str, tuple[int, Any] | Exception] = {}
        self.send_result: dict[str, Any] = {
            "success": True,
            "message": "SMS added to queue for processing",
            "smsBatchId": "6750a0c0ffee0000000000bb",
            "recipientCount": 1,
        }

    def _response(
        self, method: str, url: URL, status: int, body: Any
    ) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(method, url, status=status, json=body)

    async def handle(
        self, method: str, url: URL, data: Any
    ) -> AiohttpClientMockResponse:
        """Answer one request."""
        path = url.path.split("/api/v1", 1)[1]
        if path == "/gateway/send-sms":
            self.send_attempts += 1
        for prefix, failure in self.failures.items():
            if path.startswith(prefix):
                if isinstance(failure, Exception):
                    raise failure
                return self._response(method, url, failure[0], failure[1])

        if method.lower() == "get" and path == "/gateway/devices":
            return self._response(method, url, HTTPStatus.OK, {"data": self.devices})
        if method.lower() == "get" and path.startswith("/gateway/devices/"):
            device_id = path.rsplit("/", 1)[1]
            for device in self.devices:
                if device["_id"] == device_id:
                    return self._response(method, url, HTTPStatus.OK, {"data": device})
            return self._response(
                method, url, HTTPStatus.NOT_FOUND, {"error": "Device not found"}
            )
        if method.lower() == "get" and path == "/gateway/messages":
            return self._response(method, url, HTTPStatus.OK, self._messages(url))
        if method.lower() == "post" and path == "/gateway/send-sms":
            self.sent.append(data)
            return self._response(
                method, url, HTTPStatus.OK, {"data": self.send_result}
            )
        return self._response(
            method, url, HTTPStatus.NOT_FOUND, {"message": "Not Found"}
        )

    def _messages(self, url: URL) -> dict[str, Any]:
        """Filter, sort and page like GET /gateway/messages."""
        query = dict(url.query)
        self.message_queries.append(query)
        device_ids = query.get("deviceIds", "").split(",")
        items = [m for m in self.messages if m["device"]["_id"] in device_ids]
        if "from" in query:
            items = [m for m in items if m["createdAt"] >= query["from"]]
        desc = query.get("order", "desc") == "desc"
        items.sort(key=lambda m: (m["createdAt"], m["_id"]), reverse=desc)
        if "cursor" in query:
            position = tuple(query["cursor"].split("|", 1))
            if desc:
                items = [m for m in items if (m["createdAt"], m["_id"]) < position]
            else:
                items = [m for m in items if (m["createdAt"], m["_id"]) > position]
        limit = int(query.get("limit", "50"))
        page = items[:limit]
        has_more = len(items) > limit
        next_cursor = (
            f"{page[-1]['createdAt']}|{page[-1]['_id']}" if has_more and page else None
        )
        return {
            "data": page,
            "meta": {"limit": limit, "nextCursor": next_cursor, "hasMore": has_more},
        }


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: Any) -> Generator[None]:
    """Load the integration from custom_components."""
    yield


@pytest.fixture
def fake_api(aioclient_mock: AiohttpClientMocker) -> FakeTextbee:
    """Route every textbee request to the fake API."""
    fake = FakeTextbee()
    for method in ("get", "post"):
        aioclient_mock.request(
            method, re.compile(r"^https://"), side_effect=fake.handle
        )
    return fake


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Return a config entry for the test device."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Pixel 8",
        unique_id=DEVICE_ID,
        data={
            "api_key": API_KEY,
            "url": DEFAULT_BASE_URL,
            CONF_DEVICE_ID: DEVICE_ID,
        },
        options={
            CONF_RECEIVE_SMS: True,
            CONF_SCAN_INTERVAL: 60,
            CONF_RECIPIENTS: [],
        },
    )


async def setup_entry(
    hass: HomeAssistant, entry: MockConfigEntry, **option_updates: Any
) -> None:
    """Add a config entry, apply option changes and set it up."""
    entry.add_to_hass(hass)
    if option_updates:
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, **option_updates}
        )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
