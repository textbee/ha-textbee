"""Tests for polling received SMS and the textbee_sms_received event."""

from __future__ import annotations

from typing import Any

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.textbee.const import (
    CONF_RECEIVE_SMS,
    EVENT_SMS_RECEIVED,
)
from custom_components.textbee.coordinator import TextbeeReceiveCoordinator

from .conftest import (
    DEVICE_ID,
    OTHER_DEVICE_ID,
    FakeTextbee,
    make_message,
    setup_entry,
)

SENSOR = "sensor.pixel_8_last_received_sms"


async def poll(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Run one poll now."""
    coordinator: TextbeeReceiveCoordinator = entry.runtime_data.coordinator
    await coordinator.async_refresh()
    await hass.async_block_till_done()


def ids(events: list[Any]) -> list[str]:
    """Return the message ids of captured events."""
    return [event.data["message_id"] for event in events]


async def test_old_messages_never_fire(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """Messages that exist at setup fire no event but fill the sensor."""
    fake_api.messages = [
        make_message("a1", "2026-12-01T10:00:00.000Z", text="old one"),
        make_message("a2", "2026-12-01T11:00:00.000Z", text="old two"),
    ]
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)
    await poll(hass, config_entry)

    assert events == []
    state = hass.states.get(SENSOR)
    assert state is not None
    assert state.state == "2026-12-01T11:00:00+00:00"
    assert state.attributes["sender"] == "+15555550123"
    assert state.attributes["message"] == "old two"

    # The baseline asks for the newest received message of this device only.
    first = fake_api.message_queries[0]
    assert first["direction"] == "received"
    assert first["deviceIds"] == DEVICE_ID
    assert first["order"] == "desc"
    assert first["limit"] == "100"


async def test_new_messages_fire_once(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """Each new message fires one event, in order, and never again."""
    fake_api.messages = [make_message("a1", "2026-12-01T10:00:00.000Z")]
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)

    fake_api.messages += [
        make_message("b2", "2026-12-01T10:05:00.000Z", text="second"),
        make_message("b1", "2026-12-01T10:04:00.000Z", text="first"),
        make_message("x1", "2026-12-01T10:06:00.000Z", device_id=OTHER_DEVICE_ID),
    ]
    await poll(hass, config_entry)
    assert ids(events) == ["b1", "b2"]

    (ha_device,) = dr.async_entries_for_config_entry(
        dr.async_get(hass), config_entry.entry_id
    )
    assert events[0].data == {
        "config_entry_id": config_entry.entry_id,
        "device_id": ha_device.id,
        "textbee_device_id": DEVICE_ID,
        "message_id": "b1",
        "sender": "+15555550123",
        "message": "first",
        "encrypted": False,
        "received_at": "2026-12-01T10:04:00.000Z",
        "sim_slot": 1,
        "sim_carrier": "Example",
        "sim_name": "Work",
    }
    assert hass.states.get(SENSOR).attributes["message"] == "second"

    # The next poll reads from 2 minutes before the newest message and fires
    # nothing new.
    await poll(hass, config_entry)
    assert ids(events) == ["b1", "b2"]
    assert fake_api.message_queries[-1]["from"] == "2026-12-01T10:03:00.000Z"
    assert fake_api.message_queries[-1]["order"] == "asc"


async def test_same_timestamp_is_not_lost(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A message stored in the same millisecond as the last one still fires."""
    fake_api.messages = [make_message("a1", "2026-12-01T10:00:00.000Z")]
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)

    fake_api.messages.append(make_message("a2", "2026-12-01T10:00:00.000Z"))
    await poll(hass, config_entry)
    assert ids(events) == ["a2"]

    fake_api.messages.append(make_message("a0", "2026-12-01T10:00:00.000Z"))
    await poll(hass, config_entry)
    assert ids(events) == ["a2", "a0"]

    await poll(hass, config_entry)
    assert ids(events) == ["a2", "a0"]


async def test_baseline_tie_never_fires(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """Old messages stored in the same millisecond as the newest never fire."""
    fake_api.messages = [
        make_message("t1", "2026-12-01T10:00:00.000Z"),
        make_message("t2", "2026-12-01T10:00:00.000Z"),
        make_message("t3", "2026-12-01T09:59:30.000Z"),
    ]
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)
    await poll(hass, config_entry)
    assert events == []


async def test_late_insert_inside_window_fires(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A message that shows up after a newer one, with an older time, still fires."""
    fake_api.messages = [make_message("a1", "2026-12-01T10:00:00.000Z")]
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)

    fake_api.messages.append(make_message("a3", "2026-12-01T10:05:00.000Z"))
    await poll(hass, config_entry)
    fake_api.messages.append(make_message("a2", "2026-12-01T10:04:30.000Z"))
    await poll(hass, config_entry)
    await poll(hass, config_entry)

    assert ids(events) == ["a3", "a2"]
    # The sensor keeps the newest message.
    assert hass.states.get(SENSOR).state == "2026-12-01T10:05:00+00:00"


async def test_empty_account_then_first_message(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """With no messages at setup, the first message fires."""
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)
    assert hass.states.get(SENSOR).state == "unknown"

    fake_api.messages.append(make_message("c1", "2026-12-02T08:00:00.000Z"))
    await poll(hass, config_entry)
    assert ids(events) == ["c1"]
    assert hass.states.get(SENSOR).state == "2026-12-02T08:00:00+00:00"


async def test_backlog_follows_cursor(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """More than one page of new messages is read in one poll."""
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)

    fake_api.messages = [
        make_message(f"m{i:03d}", f"2026-12-03T10:{i // 60:02d}:{i % 60:02d}.000Z")
        for i in range(150)
    ]
    await poll(hass, config_entry)
    assert ids(events) == [f"m{i:03d}" for i in range(150)]
    assert "cursor" in fake_api.message_queries[-1]


async def test_restart_does_not_fire_again(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """The poll position is stored, so a reload fires nothing old."""
    fake_api.messages = [make_message("a1", "2026-12-01T10:00:00.000Z")]
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)

    fake_api.messages.append(make_message("a2", "2026-12-01T10:01:00.000Z"))
    await poll(hass, config_entry)
    assert ids(events) == ["a2"]

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    await poll(hass, config_entry)
    assert ids(events) == ["a2"]

    # A message that came in while Home Assistant was down still fires.
    fake_api.messages.append(make_message("a3", "2026-12-01T10:02:00.000Z"))
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert ids(events) == ["a2", "a3"]


async def test_unknown_store_layout_takes_new_baseline(
    hass: HomeAssistant,
    fake_api: FakeTextbee,
    config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A stored position in an unknown layout never fires old messages."""
    hass_storage[f"textbee.{config_entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"textbee.{config_entry.entry_id}",
        "data": {"since": "2026-12-01T09:00:00.000Z", "seen_ids": []},
    }
    fake_api.messages = [make_message("a1", "2026-12-01T10:00:00.000Z")]
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)
    await poll(hass, config_entry)
    assert events == []


async def test_store_without_newest_takes_baseline(
    hass: HomeAssistant,
    fake_api: FakeTextbee,
    config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """A stored position without newest takes a new baseline and fires nothing."""
    hass_storage[f"textbee.{config_entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"textbee.{config_entry.entry_id}",
        "data": {"seen": {}, "last_message": None},
    }
    fake_api.messages = [make_message("a1", "2026-12-01T10:00:00.000Z")]
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)
    await poll(hass, config_entry)
    assert events == []
    assert fake_api.message_queries[0]["order"] == "desc"


async def test_turning_receive_off_resets_position(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """Messages that arrive while receiving is off never fire later."""
    fake_api.messages = [make_message("a1", "2026-12-01T10:00:00.000Z")]
    events = async_capture_events(hass, EVENT_SMS_RECEIVED)
    await setup_entry(hass, config_entry)

    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, CONF_RECEIVE_SMS: False}
    )
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.runtime_data.coordinator is None
    assert hass.states.get(SENSOR) is None

    fake_api.messages.append(make_message("a2", "2026-12-01T10:01:00.000Z"))
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, CONF_RECEIVE_SMS: True}
    )
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    await poll(hass, config_entry)
    assert events == []


async def test_poll_auth_error_starts_reauth(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A 401 while polling starts the reauth flow."""
    await setup_entry(hass, config_entry)
    fake_api.failures["/gateway/messages"] = (401, {"message": "Unauthorized"})
    await poll(hass, config_entry)
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_poll_error_marks_unavailable(
    hass: HomeAssistant, fake_api: FakeTextbee, config_entry: MockConfigEntry
) -> None:
    """A failed poll makes the sensor unavailable until the next good poll."""
    await setup_entry(hass, config_entry)
    fake_api.failures["/gateway/messages"] = (500, {"message": "Server error"})
    await poll(hass, config_entry)
    assert hass.states.get(SENSOR).state == "unavailable"

    fake_api.failures.clear()
    await poll(hass, config_entry)
    assert hass.states.get(SENSOR).state == "unknown"
