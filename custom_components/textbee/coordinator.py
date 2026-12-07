"""Poll textbee for received SMS and fire an event for each new one."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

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
    seen and the ids of the messages with that exact createdAt. Each poll asks
    for messages with createdAt at or after that time, oldest first, and skips
    the ids it already knows. The state is stored on disk, so a restart does
    not fire old messages again.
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
        self.since: str | None = None
        self.seen_ids: set[str] = set()
        self._last: dict[str, Any] | None = None

    async def _async_setup(self) -> None:
        """Load the stored poll position."""
        stored = await self._store.async_load()
        if stored is None:
            return
        self._initialized = True
        self.since = stored.get("since")
        self.seen_ids = set(stored.get("seen_ids") or [])
        self._last = stored.get("last_message")

    async def _async_update_data(self) -> dict[str, Any] | None:
        """Poll for new received messages."""
        try:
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
        """Remember the newest existing message so it never fires an event."""
        page = await self.client.async_get_received_messages(
            self.textbee_device_id, newest_first=True, limit=1
        )
        if page.messages:
            newest = page.messages[0]
            self.since = newest.get("createdAt")
            self.seen_ids = {newest["_id"]} if newest.get("_id") else set()
            self._last = self._event_data(newest)
        self._initialized = True
        await self._async_save()

    async def _async_fetch_new(self) -> None:
        """Fetch messages newer than the stored position and fire events."""
        new: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(MAX_PAGES_PER_POLL):
            page = await self.client.async_get_received_messages(
                self.textbee_device_id, since=self.since, cursor=cursor
            )
            new.extend(
                message
                for message in page.messages
                if message.get("_id") and message["_id"] not in self.seen_ids
            )
            if not page.has_more or not page.next_cursor:
                break
            cursor = page.next_cursor

        if not new:
            return

        newest_created = new[-1].get("createdAt")
        if newest_created:
            boundary_ids = {
                message["_id"]
                for message in new
                if message.get("createdAt") == newest_created
            }
            if newest_created == self.since:
                boundary_ids |= self.seen_ids
            self.since = newest_created
            self.seen_ids = boundary_ids

        for message in new:
            event_data = self._event_data(message)
            self.hass.bus.async_fire(EVENT_SMS_RECEIVED, event_data)
            self._last = event_data
        await self._async_save()

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "since": self.since,
                "seen_ids": sorted(self.seen_ids),
                "last_message": self._last,
            }
        )
