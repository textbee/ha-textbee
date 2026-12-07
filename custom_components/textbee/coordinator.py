"""Poll textbee for received SMS and fire an event for each new one."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import TextbeeAuthError, TextbeeClient, TextbeeError
from .const import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_SMS_RECEIVED,
)

if TYPE_CHECKING:
    from . import TextbeeConfigEntry

_LOGGER = logging.getLogger(__name__)

# 10 pages of 100 messages. A larger backlog continues on the next poll.
MAX_PAGES_PER_POLL = 10
PAGE_SIZE = 100

# Each poll reads again this far back from the newest message it has seen.
# A message whose createdAt is a little older than one already read (two
# uploads at the same moment, or clocks of two API servers) is still found.
LOOKBACK = timedelta(minutes=2)


def _parse(value: Any) -> datetime | None:
    """Parse an API timestamp."""
    return dt_util.parse_datetime(value) if isinstance(value, str) else None


def _iso(value: datetime) -> str:
    """Format a time the way the API expects in the from filter."""
    return (
        value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )


def sms_event_data(
    message: dict[str, Any],
    *,
    config_entry_id: str,
    device_id: str | None,
    textbee_device_id: str,
) -> dict[str, Any]:
    """Build the event data for one received message."""
    sim = message.get("simUsed")
    if not isinstance(sim, dict):
        sim = {}
    slot_index = sim.get("slotIndex")
    return {
        "config_entry_id": config_entry_id,
        "device_id": device_id,
        "textbee_device_id": textbee_device_id,
        "message_id": message.get("_id"),
        "sender": message.get("sender"),
        "message": message.get("message") or "",
        "encrypted": bool(message.get("encrypted", False)),
        "received_at": message.get("receivedAt") or message.get("createdAt"),
        "sim_slot": slot_index + 1 if isinstance(slot_index, int) else None,
        "sim_carrier": sim.get("carrierName"),
        "sim_name": sim.get("displayName"),
    }


class TextbeeReceiveCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Find new received SMS for one device.

    The data is the event data of the newest received message, or None.

    Dedupe: the coordinator keeps the createdAt of the newest message it has
    seen, and the ids and createdAt of every message seen in the LOOKBACK
    window before it. Each poll asks for messages with createdAt from the
    start of that window, oldest first, and skips the ids it knows. The state
    is saved before events fire, so a restart never fires a message twice.
    """

    config_entry: TextbeeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TextbeeConfigEntry,
        client: TextbeeClient,
        textbee_device_id: str,
        ha_device_id: str | None,
        store: Store[dict[str, Any]],
    ) -> None:
        """Set up the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} received SMS",
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
        )
        self.client = client
        self.textbee_device_id = textbee_device_id
        self.ha_device_id = ha_device_id
        self._store = store
        self._initialized = False
        self.newest: datetime | None = None
        self.seen: dict[str, str] = {}
        self._last: dict[str, Any] | None = None
        # A manual refresh can overlap a scheduled one.
        self._poll_lock = asyncio.Lock()

    async def _async_setup(self) -> None:
        """Load the stored poll position."""
        stored = await self._store.async_load()
        if stored is None or "seen" not in stored:
            # Nothing stored, or an unknown layout: take a new baseline.
            return
        self._initialized = True
        self.newest = _parse(stored.get("newest"))
        self.seen = dict(stored.get("seen") or {})
        self._last = stored.get("last_message")

    async def _async_update_data(self) -> dict[str, Any] | None:
        """Poll for new received messages."""
        try:
            async with self._poll_lock:
                if self._initialized:
                    await self._async_fetch_new()
                else:
                    await self._async_take_baseline()
        except TextbeeAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except TextbeeError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        return self._last

    def _event_data(self, message: dict[str, Any]) -> dict[str, Any]:
        return sms_event_data(
            message,
            config_entry_id=self.config_entry.entry_id,
            device_id=self.ha_device_id,
            textbee_device_id=self.textbee_device_id,
        )

    async def _async_take_baseline(self) -> None:
        """Mark the messages that exist now as seen, so they never fire."""
        cutoff: datetime | None = None
        cursor: str | None = None
        done = False
        for _ in range(MAX_PAGES_PER_POLL):
            page = await self.client.async_get_received_messages(
                self.textbee_device_id,
                newest_first=True,
                limit=PAGE_SIZE,
                cursor=cursor,
            )
            for message in page.messages:
                created = _parse(message.get("createdAt"))
                if not message.get("_id") or created is None:
                    continue
                if cutoff is None:
                    self.newest = created
                    cutoff = created - LOOKBACK
                    self._last = self._event_data(message)
                if created < cutoff:
                    done = True
                    break
                self.seen[message["_id"]] = message["createdAt"]
            if done or not page.has_more or not page.next_cursor:
                break
            cursor = page.next_cursor
        self._initialized = True
        await self._async_save()

    async def _async_fetch_new(self) -> None:
        """Fetch messages the coordinator has not seen and fire events."""
        since = _iso(self.newest - LOOKBACK) if self.newest else None
        new: list[tuple[dict[str, Any], datetime]] = []
        cursor: str | None = None
        for _ in range(MAX_PAGES_PER_POLL):
            page = await self.client.async_get_received_messages(
                self.textbee_device_id, since=since, cursor=cursor, limit=PAGE_SIZE
            )
            for message in page.messages:
                created = _parse(message.get("createdAt"))
                if message.get("_id") and created and message["_id"] not in self.seen:
                    new.append((message, created))
            if not page.has_more or not page.next_cursor:
                break
            cursor = page.next_cursor

        if not new:
            return

        events = []
        for message, created in new:
            self.seen[message["_id"]] = message["createdAt"]
            event_data = self._event_data(message)
            events.append(event_data)
            if self.newest is None or created >= self.newest:
                self.newest = created
                self._last = event_data

        if self.newest is not None:
            cutoff = self.newest - LOOKBACK
            self.seen = {
                message_id: stamp
                for message_id, stamp in self.seen.items()
                if (parsed := _parse(stamp)) is not None and parsed >= cutoff
            }

        # Save first: after a crash a message is missed rather than fired twice.
        await self._async_save()
        for event_data in events:
            self.hass.bus.async_fire(EVENT_SMS_RECEIVED, event_data)

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "newest": _iso(self.newest) if self.newest else None,
                "seen": self.seen,
                "last_message": self._last,
            }
        )
