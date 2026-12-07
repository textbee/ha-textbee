"""Small async client for the textbee REST API."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

import aiohttp

from .const import CLIENT_NAME, DEFAULT_BASE_URL

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class TextbeeError(Exception):
    """Base error for the textbee client."""


class TextbeeConnectionError(TextbeeError):
    """The server could not be reached or did not answer in time."""


class TextbeeAuthError(TextbeeError):
    """The API key is missing, invalid or revoked."""


class TextbeeApiError(TextbeeError):
    """The server answered with an error."""

    def __init__(self, status: int, message: str) -> None:
        """Store the HTTP status with the message."""
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class MessagePage:
    """One page of messages from GET /gateway/messages."""

    messages: list[dict[str, Any]]
    next_cursor: str | None
    has_more: bool


def _error_message(body: Any) -> str | None:
    """Read the human readable error from an error body."""
    if not isinstance(body, dict):
        return None
    message = body.get("message")
    if isinstance(message, list):
        message = "; ".join(str(part) for part in message)
    if isinstance(message, str) and message:
        return message
    error = body.get("error")
    if isinstance(error, str) and error:
        return error
    return None


class TextbeeClient:
    """Client for one textbee account (one API key)."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        """Set up the client."""
        self._session = session
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send one request and return the JSON body."""
        request_headers = {
            "x-api-key": self._api_key,
            "x-sdk-client": CLIENT_NAME,
            "Accept": "application/json",
        }
        if headers:
            request_headers.update(headers)
        try:
            async with self._session.request(
                method,
                f"{self._base_url}{path}",
                params=params,
                json=json_body,
                headers=request_headers,
                timeout=REQUEST_TIMEOUT,
            ) as response:
                status = response.status
                text = await response.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise TextbeeConnectionError(str(err) or type(err).__name__) from err

        try:
            body: Any = json.loads(text) if text else None
        except ValueError:
            body = None

        if status == 401:
            raise TextbeeAuthError(_error_message(body) or "Invalid API key")
        if status >= 400:
            raise TextbeeApiError(status, _error_message(body) or f"HTTP {status}")
        if not isinstance(body, dict):
            raise TextbeeApiError(status, "The server did not answer with JSON")
        return body

    async def async_get_devices(self) -> list[dict[str, Any]]:
        """Return every device on the account."""
        body = await self._request("GET", "/gateway/devices")
        data = body.get("data")
        return data if isinstance(data, list) else []

    async def async_get_device(self, device_id: str) -> dict[str, Any]:
        """Return one device."""
        body = await self._request("GET", f"/gateway/devices/{device_id}")
        data = body.get("data")
        if not isinstance(data, dict):
            raise TextbeeApiError(200, "The server did not return the device")
        return data

    async def async_send_sms(
        self,
        *,
        device_id: str,
        recipients: list[str],
        message: str,
        idempotency_key: str,
        sim_slot_index: int | None = None,
    ) -> dict[str, Any]:
        """Send one message to one or more recipients. Never retries."""
        payload: dict[str, Any] = {
            "deviceId": device_id,
            "recipients": recipients,
            "message": message,
        }
        if sim_slot_index is not None:
            payload["simSlotIndex"] = sim_slot_index
        body = await self._request(
            "POST",
            "/gateway/send-sms",
            json_body=payload,
            headers={"Idempotency-Key": idempotency_key},
        )
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    async def async_get_received_messages(
        self,
        device_id: str,
        *,
        since: str | None = None,
        cursor: str | None = None,
        newest_first: bool = False,
        limit: int = 100,
    ) -> MessagePage:
        """Return one page of received messages for a device."""
        params = {
            "direction": "received",
            "deviceIds": device_id,
            "order": "desc" if newest_first else "asc",
            "limit": str(limit),
        }
        if since is not None:
            params["from"] = since
        if cursor is not None:
            params["cursor"] = cursor
        body = await self._request("GET", "/gateway/messages", params=params)
        data = body.get("data")
        meta = body.get("meta")
        if not isinstance(meta, dict):
            meta = {}
        return MessagePage(
            messages=[m for m in data if isinstance(m, dict)]
            if isinstance(data, list)
            else [],
            next_cursor=meta.get("nextCursor") or None,
            has_more=bool(meta.get("hasMore")),
        )
