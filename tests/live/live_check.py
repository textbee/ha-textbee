"""Live end-to-end test of the textbee integration in a real Home Assistant.

The live-test workflow starts Home Assistant in a container with this
integration mounted. This script then drives Home Assistant through its REST
and websocket APIs, against the real textbee API and the real phone, and
writes one pass or fail line per step.

A live run sends exactly one real SMS: from the phone to its own number. That
one SMS tests both sending and receiving. With --dry-run nothing needs the
textbee secrets and no SMS is sent.

Environment:
  TEXTBEE_API_KEY       required for a live run
  TEXTBEE_TEST_NUMBER   required for a live run, the phone's own number
  TEXTBEE_DEVICE_ID     optional, default: the device the form preselects
  GITHUB_STEP_SUMMARY   optional, the result table is added to this file
  GITHUB_RUN_ID         optional, put in the test SMS text
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
import contextlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from typing import Any

import aiohttp
from playwright.async_api import (
    Page,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

DOMAIN = "textbee"
EVENT_SMS_RECEIVED = "textbee_sms_received"
API_URL = "https://api.textbee.dev/api/v1"
REPO = Path(__file__).resolve().parents[2]
ICON_FILE = REPO / "custom_components" / DOMAIN / "brand" / "icon.png"

# The shortest poll interval the options flow allows.
POLL_SECONDS = 30
RECEIVE_TIMEOUT = 300
START_TIMEOUT = 300

# Reads the textbee events that the recorder stored. Runs inside the
# container, so the events from before and after a restart are both there.
RECORDER_QUERY = """
import json, sqlite3
db = sqlite3.connect("/config/home-assistant_v2.db")
rows = db.execute(
    "SELECT e.time_fired_ts, d.shared_data FROM events e"
    " JOIN event_types t ON t.event_type_id = e.event_type_id"
    " LEFT JOIN event_data d ON d.data_id = e.data_id"
    " WHERE t.event_type = ?",
    ("textbee_sms_received",),
).fetchall()
print(json.dumps(rows))
"""


class CheckFailed(Exception):
    """A check did not get the expected result."""


class HaError(Exception):
    """Home Assistant answered a websocket command with an error."""

    def __init__(self, code: str, message: str) -> None:
        """Keep the error code with the message."""
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def mask(value: str) -> None:
    """Hide a value in the GitHub Actions log."""
    if value:
        print(f"::add-mask::{value}", flush=True)


async def wait_for(
    check: Callable[[], Awaitable[bool]], timeout: float, error: str
) -> None:
    """Call check every 2 seconds until it returns True."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await check():
            return
        await asyncio.sleep(2)
    raise CheckFailed(error)


class HaSocket:
    """Small client for the Home Assistant websocket API."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Start reading messages."""
        self._ws = ws
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.closed = asyncio.Event()
        self._reader = asyncio.create_task(self._read())

    @classmethod
    async def connect(
        cls, session: aiohttp.ClientSession, url: str, token: str
    ) -> HaSocket:
        """Open the websocket and log in."""
        ws = await session.ws_connect(
            f"{url.replace('http', 'ws', 1)}/api/websocket", max_msg_size=0
        )
        hello = await ws.receive_json()
        if hello.get("type") != "auth_required":
            await ws.close()
            raise CheckFailed(f"unexpected websocket greeting: {hello.get('type')}")
        await ws.send_json({"type": "auth", "access_token": token})
        answer = await ws.receive_json()
        if answer.get("type") != "auth_ok":
            await ws.close()
            raise CheckFailed(f"websocket login failed: {answer.get('message')}")
        return cls(ws)

    async def _read(self) -> None:
        try:
            async for msg in self._ws:
                if msg.type is not aiohttp.WSMsgType.TEXT:
                    continue
                data = json.loads(msg.data)
                if data.get("type") == "event":
                    self.events.put_nowait(data["event"])
                elif data.get("type") == "result":
                    future = self._pending.pop(data["id"], None)
                    if future is not None and not future.done():
                        future.set_result(data)
        finally:
            self.closed.set()
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("websocket closed"))
            self._pending.clear()

    async def send(
        self,
        payload: dict[str, Any],
        future: asyncio.Future[dict[str, Any]] | None = None,
    ) -> None:
        """Send a command. Its result goes to future, if given."""
        self._next_id += 1
        if future is not None:
            self._pending[self._next_id] = future
        await self._ws.send_json({**payload, "id": self._next_id})

    async def call(self, payload: dict[str, Any], timeout: float = 60) -> Any:
        """Send a command and return its result."""
        future = asyncio.get_running_loop().create_future()
        await self.send(payload, future)
        answer = await asyncio.wait_for(future, timeout)
        if not answer.get("success"):
            error = answer.get("error") or {}
            raise HaError(error.get("code", "unknown"), error.get("message", ""))
        return answer.get("result")

    async def close(self) -> None:
        """Close the websocket."""
        await self._ws.close()
        await self.closed.wait()


@dataclass
class Run:
    """Settings and state shared by the steps."""

    url: str
    container: str
    out_dir: Path
    dry_run: bool
    api_key: str
    number: str
    device_id: str
    run_id: str
    session: aiohttp.ClientSession
    token: str = ""
    browser_tokens: dict[str, Any] = field(default_factory=dict)
    ws: HaSocket | None = None
    entry_id: str = ""
    entry_title: str = ""
    ha_device_id: str = ""
    message: str = ""
    message_id: str = ""
    sms_sent: bool = False

    @property
    def socket(self) -> HaSocket:
        """Return the open websocket."""
        if self.ws is None:
            raise CheckFailed("no websocket connection")
        return self.ws

    def headers(self) -> dict[str, str]:
        """Return the auth header, once there is a token."""
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def private_values(self) -> list[tuple[str, str]]:
        """Return the values that must never show up in output."""
        return [
            ("API key", self.api_key),
            ("phone number", self.number),
            ("phone number without +", self.number.lstrip("+")),
            ("phone number digits", number_tail(self.number)),
            ("message text", self.message),
        ]

    def scrub(self, text: str) -> str:
        """Replace the API key and the phone number in a text."""
        for name, value in self.private_values()[:4]:
            if len(value) >= 6:
                text = text.replace(value, f"[{name}]")
        return text

    async def rest(
        self, method: str, path: str, *, json_body: Any = None, auth: bool = True
    ) -> Any:
        """Call the REST API, expect HTTP 200 and return the JSON body."""
        async with self.session.request(
            method,
            f"{self.url}{path}",
            json=json_body,
            headers=self.headers() if auth else {},
        ) as response:
            text = await response.text()
            if response.status != 200:
                raise CheckFailed(
                    f"{method} {path} answered HTTP {response.status}: {text[:300]}"
                )
        return json.loads(text) if text else None

    async def answers(self, path: str) -> bool:
        """Return True when a GET on path answers HTTP 200."""
        try:
            async with self.session.get(
                f"{self.url}{path}",
                headers=self.headers(),
                timeout=aiohttp.ClientTimeout(total=5),
            ) as response:
                return response.status == 200
        except (aiohttp.ClientError, TimeoutError):
            return False

    async def is_running(self) -> bool:
        """Return True when Home Assistant has fully started."""
        try:
            config = await self.rest("GET", "/api/config")
        except (CheckFailed, aiohttp.ClientError, TimeoutError, ValueError):
            return False
        return config.get("state") == "RUNNING"

    async def entry_loaded(self) -> bool:
        """Return True when the textbee entry is loaded."""
        path = f"/api/config/config_entries/entry?domain={DOMAIN}"
        entries = await self.rest("GET", path)
        return any(
            e["entry_id"] == self.entry_id and e["state"] == "loaded" for e in entries
        )

    async def entities(self, domain: str) -> list[dict[str, Any]]:
        """Return the registry entries of one entity domain for the entry."""
        entities = await self.socket.call({"type": "config/entity_registry/list"})
        return [
            e
            for e in entities
            if e.get("config_entry_id") == self.entry_id
            and e["entity_id"].startswith(f"{domain}.")
        ]


# Helpers for config flows and options.


def user_input(api_key: str) -> dict[str, Any]:
    """Return the first config flow step as the frontend sends it."""
    return {"api_key": api_key, "advanced_options": {"url": API_URL}}


def flow_summary(result: dict[str, Any]) -> str:
    """Describe a flow result in one line."""
    return (
        f"type {result.get('type')}, step {result.get('step_id')}, "
        f"errors {result.get('errors')}, reason {result.get('reason')}"
    )


async def start_flow(run: Run) -> dict[str, Any]:
    """Start the textbee config flow and check the first form."""
    form = await run.rest(
        "POST",
        "/api/config/config_entries/flow",
        json_body={"handler": DOMAIN, "show_advanced_options": False},
    )
    if form.get("type") != "form" or form.get("step_id") != "user":
        raise CheckFailed(f"expected the user form, got {flow_summary(form)}")
    return form


async def submit(run: Run, flow: dict[str, Any], data: dict[str, Any]) -> Any:
    """Send one step of a config flow."""
    return await run.rest(
        "POST", f"/api/config/config_entries/flow/{flow['flow_id']}", json_body=data
    )


async def abort_flow(run: Run, flow: dict[str, Any]) -> None:
    """Remove a config flow that is still open."""
    with contextlib.suppress(CheckFailed):
        await run.rest("DELETE", f"/api/config/config_entries/flow/{flow['flow_id']}")


def device_choices(form: dict[str, Any]) -> list[str]:
    """Return the device ids offered in the device step."""
    for item in form.get("data_schema") or []:
        if item.get("name") == "device_id":
            options = item.get("selector", {}).get("select", {}).get("options", [])
            return [option["value"] for option in options]
    raise CheckFailed("the device step has no device_id field")


def device_preselected(form: dict[str, Any]) -> str:
    """Return the device the device step preselects (the default sender)."""
    for item in form.get("data_schema") or []:
        if item.get("name") == "device_id":
            return str(item.get("default") or "")
    return ""


def pick_device(choices: list[str], wanted: str, preselected: str) -> str:
    """Use TEXTBEE_DEVICE_ID, or the device the form preselects."""
    if wanted:
        if wanted not in choices:
            raise CheckFailed(
                "TEXTBEE_DEVICE_ID is not one of the devices on this account"
            )
        return wanted
    if preselected in choices:
        return preselected
    raise CheckFailed("the device step preselects no device")


async def set_options(run: Run, recipients: list[str]) -> None:
    """Save the options with the shortest poll interval and reload."""
    flow = await run.rest(
        "POST",
        "/api/config/config_entries/options/flow",
        json_body={"handler": run.entry_id},
    )
    if flow.get("type") != "form":
        raise CheckFailed(f"expected the options form, got {flow_summary(flow)}")
    data: dict[str, Any] = {"receive_sms": True, "scan_interval": POLL_SECONDS}
    if recipients:
        data["recipients"] = recipients
    result = await run.rest(
        "POST",
        f"/api/config/config_entries/options/flow/{flow['flow_id']}",
        json_body=data,
    )
    if result.get("type") != "create_entry":
        raise CheckFailed(f"the options were not saved: {flow_summary(result)}")
    # The entry reloads after the options are saved.
    await asyncio.sleep(3)
    await wait_for(run.entry_loaded, 60, "the entry did not load again within 60 s")


def number_tail(number: str) -> str:
    """Return the last 9 digits of a number.

    The secret may be in local format (with a leading 0) while textbee reports the
    sender in international format (with the country code). Both end in the same 9
    digits, so hiding those hides the number in either format.
    """
    digits = "".join(ch for ch in number if ch.isdigit())
    return digits[-9:] if len(digits) >= 9 else ""


def describe_sender(sender: Any, number: str) -> str:
    """Say whether the sender is the test number, without the full number."""
    digits = "".join(ch for ch in str(sender or "") if ch.isdigit())
    own = "".join(ch for ch in number if ch.isdigit())
    if digits and own and digits[-9:] == own[-9:]:
        return f"the test number (ending in {digits[-4:]})"
    return f"another number (ending in {digits[-4:] or 'nothing'})"


async def recorded_events(run: Run) -> list[tuple[float, dict[str, Any]]]:
    """Return (time fired, event data) of every stored textbee event."""
    result = await asyncio.to_thread(
        subprocess.run,
        ["docker", "exec", run.container, "python3", "-c", RECORDER_QUERY],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode != 0:
        raise CheckFailed(f"could not read the recorder: {result.stderr[-300:]}")
    rows = json.loads(result.stdout)
    return [(fired, json.loads(data or "{}")) for fired, data in rows]


# The steps. Each returns a short detail line or raises.


async def step_start(run: Run) -> str:
    """Wait until the Home Assistant API answers."""
    started = time.monotonic()
    await wait_for(
        lambda: run.answers("/api/onboarding"),
        START_TIMEOUT,
        f"the API did not answer within {START_TIMEOUT} s",
    )
    return f"API answered after {time.monotonic() - started:.0f} s"


async def step_onboarding(run: Run) -> str:
    """Create the owner, finish onboarding and get tokens."""
    client_id = f"{run.url}/"
    password = secrets.token_urlsafe(24)
    mask(password)
    user = await run.rest(
        "POST",
        "/api/onboarding/users",
        auth=False,
        json_body={
            "client_id": client_id,
            "name": "Live test",
            "username": "livetest",
            "password": password,
            "language": "en",
        },
    )
    async with run.session.post(
        f"{run.url}/auth/token",
        data={
            "grant_type": "authorization_code",
            "code": user["auth_code"],
            "client_id": client_id,
        },
    ) as response:
        if response.status != 200:
            raise CheckFailed(f"token request answered HTTP {response.status}")
        tokens = await response.json()
    mask(tokens["access_token"])
    mask(tokens["refresh_token"])
    run.token = tokens["access_token"]
    # The frontend reads these from local storage, so the browser is logged in.
    run.browser_tokens = {
        **tokens,
        "hassUrl": run.url,
        "clientId": client_id,
        "expires": int(time.time() * 1000) + tokens["expires_in"] * 1000,
    }

    await run.rest("POST", "/api/onboarding/core_config")
    await run.rest("POST", "/api/onboarding/analytics")
    await run.rest(
        "POST",
        "/api/onboarding/integration",
        json_body={
            "client_id": client_id,
            "redirect_uri": f"{client_id}?auth_callback=1",
        },
    )
    steps = await run.rest("GET", "/api/onboarding", auth=False)
    if open_steps := [step["step"] for step in steps if not step["done"]]:
        raise CheckFailed(f"onboarding steps still open: {', '.join(open_steps)}")

    await wait_for(
        run.is_running, START_TIMEOUT, f"not running after {START_TIMEOUT} s"
    )
    run.ws = await HaSocket.connect(run.session, run.url, run.token)
    # A long-lived token keeps working through the restart and long waits.
    long_lived = await run.socket.call(
        {
            "type": "auth/long_lived_access_token",
            "client_name": f"live test {run.run_id}",
            "lifespan": 1,
        }
    )
    mask(long_lived)
    run.token = long_lived
    config = await run.rest("GET", "/api/config")
    return f"owner created, onboarding done, Home Assistant {config['version']} running"


async def step_icon(run: Run) -> str:
    """Check that Home Assistant serves the icon from brand/icon.png."""
    async with run.session.get(
        f"{run.url}/api/brands/integration/{DOMAIN}/icon.png",
        params={"placeholder": "no"},
        headers=run.headers(),
    ) as response:
        body = await response.read()
        if response.status != 200:
            raise CheckFailed(f"HTTP {response.status}")
    if body != ICON_FILE.read_bytes():
        raise CheckFailed(
            f"the served icon ({len(body)} bytes) is not brand/icon.png. "
            "Another integration with the domain textbee may be in the way"
        )
    return f"/api/brands/integration/{DOMAIN}/icon.png is brand/icon.png"


async def step_flow_form(run: Run) -> str:
    """Start the config flow: this loads the integration."""
    form = await start_flow(run)
    await abort_flow(run, form)
    fields = [item.get("name") for item in form.get("data_schema") or []]
    if "api_key" not in fields:
        raise CheckFailed(f"the form has no api_key field: {fields}")
    return f"user form with the fields {', '.join(map(str, fields))}"


async def step_wrong_key(run: Run) -> str:
    """Enter a key that cannot work and expect the invalid key error."""
    form = await start_flow(run)
    try:
        result = await submit(run, form, user_input(f"wrong-{secrets.token_hex(16)}"))
    finally:
        await abort_flow(run, form)
    errors = result.get("errors") or {}
    if result.get("type") != "form" or errors.get("base") != "invalid_auth":
        raise CheckFailed(f"expected invalid_auth, got {flow_summary(result)}")
    return "the form shows invalid_auth (The API key is not valid)"


async def step_add_entry(run: Run) -> str:
    """Enter the real key, pick the device and expect a new entry."""
    form = await start_flow(run)
    try:
        device_form = await submit(run, form, user_input(run.api_key))
        if device_form.get("step_id") != "device":
            summary = flow_summary(device_form)
            raise CheckFailed(f"expected the device step, got {summary}")
        choices = device_choices(device_form)
        preselected = device_preselected(device_form)
        device_id = pick_device(choices, run.device_id, preselected)
    except CheckFailed:
        await abort_flow(run, form)
        raise
    result = await submit(run, device_form, {"device_id": device_id})
    if result.get("type") != "create_entry":
        raise CheckFailed(f"expected a new entry, got {flow_summary(result)}")
    run.entry_id = result["result"]["entry_id"]
    run.entry_title = result.get("title") or ""
    await wait_for(run.entry_loaded, 60, "the new entry did not load within 60 s")
    return (
        f"entry {run.entry_title!r} loaded, device ...{device_id[-6:]}, "
        f"{len(choices)} device(s) offered, preselected ...{preselected[-6:]}"
    )


async def step_entities(run: Run) -> str:
    """Check that the device and the last received SMS sensor exist."""
    devices = await run.socket.call({"type": "config/device_registry/list"})
    ours = [d for d in devices if run.entry_id in (d.get("config_entries") or [])]
    if len(ours) != 1:
        raise CheckFailed(f"expected 1 device for the entry, found {len(ours)}")
    run.ha_device_id = ours[0]["id"]
    sensors = [
        e
        for e in await run.entities("sensor")
        if str(e.get("unique_id")).endswith("_last_received_sms")
    ]
    if len(sensors) != 1:
        raise CheckFailed(f"expected 1 last received SMS sensor, found {len(sensors)}")
    entity_id = sensors[0]["entity_id"]
    state = await run.rest("GET", f"/api/states/{entity_id}")
    if state["state"] == "unavailable":
        raise CheckFailed(f"{entity_id} is unavailable")
    return f"device {ours[0].get('name')!r}, {entity_id} is {state['state']}"


async def step_subscribe(run: Run) -> str:
    """Poll every 30 s and listen for received SMS events."""
    await set_options(run, [])
    await run.socket.call(
        {"type": "subscribe_events", "event_type": EVENT_SMS_RECEIVED}
    )
    return f"poll interval {POLL_SECONDS} s, subscribed to {EVENT_SMS_RECEIVED}"


async def step_send(run: Run) -> str:
    """Send the one real SMS of this run, from the phone to itself."""
    if run.sms_sent:
        raise CheckFailed("refused: this run already sent its one SMS")
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    run.message = f"textbee Home Assistant live test {run.run_id} {stamp}"
    # Set before the call: whatever happens, nothing sends again.
    run.sms_sent = True
    result = await run.socket.call(
        {
            "type": "call_service",
            "domain": DOMAIN,
            "service": "send_sms",
            "service_data": {
                "config_entry_id": run.entry_id,
                "recipients": [run.number],
                "message": run.message,
            },
            "return_response": True,
        },
        timeout=90,
    )
    response = (result or {}).get("response") or {}
    if not response.get("sms_batch_id"):
        raise CheckFailed(f"no sms_batch_id in the response: {response}")
    return f"sms_batch_id {response['sms_batch_id']}, text {run.message!r}"


async def step_receive(run: Run) -> str:
    """Wait for the event of the SMS the phone sent to itself."""
    started = time.monotonic()
    deadline = started + RECEIVE_TIMEOUT
    others = 0
    while (left := deadline - time.monotonic()) > 0:
        try:
            event = await asyncio.wait_for(run.socket.events.get(), left)
        except TimeoutError:
            break
        data = event.get("data") or {}
        if data.get("message") != run.message:
            others += 1
            continue
        run.message_id = data.get("message_id") or ""
        return (
            f"after {time.monotonic() - started:.0f} s, sender "
            f"{describe_sender(data.get('sender'), run.number)}, "
            f"text {data['message']!r}"
        )
    raise CheckFailed(
        f"no event with the test text within {RECEIVE_TIMEOUT} s "
        f"({others} other textbee event(s))"
    )


async def step_numeric(run: Run) -> str:
    """Call send_sms with a number instead of text and expect the error."""
    try:
        await run.socket.call(
            {
                "type": "call_service",
                "domain": DOMAIN,
                "service": "send_sms",
                # No entry has this id. The recipients check runs first, so
                # the expected error is the same. If that check ever breaks,
                # the call fails on the unknown entry and still sends nothing.
                "service_data": {
                    "config_entry_id": "live-test-no-such-entry",
                    "recipients": [15555550123],
                    "message": "live test, never sent",
                },
                "return_response": True,
            }
        )
    except HaError as err:
        if "Phone numbers must be text" in err.message:
            return f"refused before sending ({err.code}): Phone numbers must be text"
        raise CheckFailed(f"wrong error: {err}") from err
    raise CheckFailed("the action accepted a numeric recipient")


async def step_restart(run: Run) -> str:
    """Restart Home Assistant and check that no old event fires again."""
    restart_at = time.time()
    await run.socket.send(
        {"type": "call_service", "domain": "homeassistant", "service": "restart"}
    )
    # Home Assistant closes every websocket when it stops.
    try:
        await asyncio.wait_for(run.socket.closed.wait(), 120)
    except TimeoutError as err:
        raise CheckFailed("Home Assistant did not stop within 120 s") from err
    await asyncio.sleep(5)
    await wait_for(run.is_running, START_TIMEOUT, "not running after the restart")
    run.ws = await HaSocket.connect(run.session, run.url, run.token)
    await wait_for(run.entry_loaded, 120, "the entry did not load after the restart")
    # The first poll runs at setup. Wait for two more.
    await asyncio.sleep(2 * POLL_SECONDS + 15)

    events = await recorded_events(run)
    before = {data.get("message_id") for fired, data in events if fired < restart_at}
    after = [data for fired, data in events if fired >= restart_at]
    if run.message_id and run.message_id not in before:
        raise CheckFailed("the recorder has no event for the test SMS to compare")
    refired = [data for data in after if data.get("message_id") in before]
    if refired:
        raise CheckFailed(f"{len(refired)} old event(s) fired again after the restart")
    return (
        f"{len(before)} event(s) before the restart, none fired again, "
        f"{len(after)} new event(s) after it"
    )


async def step_notify(run: Run) -> str:
    """Set default recipients and check the notify entity. Sends nothing."""
    await set_options(run, [run.number])
    notify = await run.entities("notify")
    if len(notify) != 1:
        raise CheckFailed(f"expected 1 notify entity, found {len(notify)}")
    entity_id = notify[0]["entity_id"]
    state = await run.rest("GET", f"/api/states/{entity_id}")
    if state["state"] == "unavailable":
        raise CheckFailed(f"{entity_id} is unavailable")
    return f"{entity_id} exists. Nothing was sent through it"


async def step_diagnostics(run: Run) -> str:
    """Download diagnostics and look for private values."""
    async with run.session.get(
        f"{run.url}/api/diagnostics/config_entry/{run.entry_id}",
        headers=run.headers(),
    ) as response:
        text = await response.text()
        if response.status != 200:
            raise CheckFailed(f"HTTP {response.status}")
    json.loads(text)
    leaks = [name for name, value in run.private_values() if value and value in text]
    if leaks:
        raise CheckFailed(f"the diagnostics contain the {', '.join(leaks)}")
    return f"{len(text)} bytes, no API key, phone number or message text"


async def capture(page: Page, run: Run, shot: tuple[str, str, str, str]) -> bool:
    """Open a page, wait for a text on it and save a screenshot.

    A shot is (path, file name, text to wait for, button to click first).
    Return False when the text did not show up.
    """
    path, name, text, click = shot
    await page.goto(f"{run.url}{path}", wait_until="load")
    if click:
        button = page.get_by_role("button", name=click, exact=True)
        with contextlib.suppress(PlaywrightTimeoutError):
            await button.click(timeout=15_000)
    shown = True
    try:
        await page.get_by_text(text).first.wait_for(timeout=30_000)
    except PlaywrightTimeoutError:
        shown = False
    await page.wait_for_timeout(3000)
    await page.screenshot(path=run.out_dir / f"{name}.png")
    return shown


async def step_screenshots(run: Run) -> str:
    """Log in with a browser and capture the main pages."""
    dashboard = "/config/integrations/dashboard"
    card = "Add integration" if run.dry_run else DOMAIN
    shots = [
        (dashboard, "integrations", card, ""),
        # The add link first asks "Do you want to set up textbee?".
        (f"{dashboard}/add?domain={DOMAIN}", "config-flow", "Connect to textbee", "OK"),
    ]
    if not run.dry_run:
        device = f"/config/devices/device/{run.ha_device_id}"
        shots += [
            (f"/config/integrations/integration/{DOMAIN}", "integration", card, ""),
            (device, "device", run.entry_title, ""),
        ]
    problems: list[str] = []
    icons = 0
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            context = await browser.new_context(viewport={"width": 1280, "height": 900})
            # The frontend reads its login from local storage. Keep tokens
            # that the frontend refreshed on an earlier page.
            tokens = json.dumps(json.dumps(run.browser_tokens))
            await context.add_init_script(
                f"if (!localStorage.hassTokens) localStorage.hassTokens = {tokens};"
            )
            page = await context.new_page()
            for shot in shots:
                if not await capture(page, run, shot):
                    problems.append(f"{shot[2]!r} not shown on {shot[1]}.png")
                if shot[1] == "integrations":
                    icons = await page.locator(
                        f'img[src*="/api/brands/integration/{DOMAIN}/icon"]'
                    ).count()
        finally:
            await browser.close()
    if not run.dry_run and not icons:
        problems.append("no textbee icon on the integrations page")
    if problems:
        raise CheckFailed("; ".join(problems))
    names = ", ".join(f"{shot[1]}.png" for shot in shots)
    return f"{names}; textbee icons on the integrations page: {icons}"


@dataclass(frozen=True)
class Check:
    """One step of the test."""

    number: str
    title: str
    func: Callable[[Run], Awaitable[str]]
    live_only: bool = False
    # When a blocking step fails, the later steps do not run.
    blocking: bool = False
    # A failed optional step shows WARN and does not fail the job.
    required: bool = True


LIVE = {"live_only": True}
LIVE_BLOCKING = {"live_only": True, "blocking": True}

CHECKS = [
    Check("1", "Home Assistant starts", step_start, blocking=True),
    Check("2", "Onboarding and access token", step_onboarding, blocking=True),
    Check("3", "Brand icon is served", step_icon),
    Check("4a", "Integration loads (config flow form)", step_flow_form, blocking=True),
    Check("4b", "Wrong API key shows the invalid key error", step_wrong_key),
    Check("4c", "Real API key creates the entry", step_add_entry, **LIVE_BLOCKING),
    Check("5", "Device and sensor exist", step_entities, **LIVE_BLOCKING),
    Check("6", "Poll every 30 s and subscribe", step_subscribe, **LIVE_BLOCKING),
    Check("7", "send_sms returns an sms_batch_id", step_send, **LIVE_BLOCKING),
    Check("8", "The SMS fires textbee_sms_received", step_receive, **LIVE),
    Check("9", "Numeric recipient is refused", step_numeric, **LIVE),
    Check("10", "No old event fires after a restart", step_restart, **LIVE_BLOCKING),
    Check("11", "Default recipients add the notify entity", step_notify, **LIVE),
    Check("12", "Diagnostics hold no key, number or text", step_diagnostics, **LIVE),
    Check("13", "Screenshots", step_screenshots, required=False),
]


@dataclass
class Step:
    """The result of one check."""

    check: Check
    status: str = "NOT RUN"
    detail: str = ""


async def run_checks(run: Run) -> list[Step]:
    """Run the checks in order and return their results."""
    results: list[Step] = []
    stopped_by = ""
    for check in CHECKS:
        step = Step(check)
        results.append(step)
        if check.live_only and run.dry_run:
            step.status, step.detail = "SKIP", "dry run"
            continue
        if stopped_by:
            step.detail = f"step {stopped_by} failed"
            continue
        print(f"::group::{check.number}. {check.title}", flush=True)
        try:
            step.detail = await check.func(run)
            step.status = "PASS"
        except Exception as err:
            step.status = "FAIL" if check.required else "WARN"
            text = str(err) if isinstance(err, CheckFailed) else repr(err)
            step.detail = text or type(err).__name__
            if check.blocking:
                stopped_by = check.number
        step.detail = run.scrub(step.detail)
        print(f"{step.status}: {step.detail}", flush=True)
        print("::endgroup::", flush=True)
        if step.status == "FAIL":
            print(f"::error title=Step {check.number}::{check.title}: {step.detail}")
    return results


def write_summary(results: list[Step], dry_run: bool) -> None:
    """Print the result table and add it to the job summary."""
    lines = [
        f"## textbee live test{' (dry run)' if dry_run else ''}",
        "",
        "| Step | Check | Result | Details |",
        "| --- | --- | --- | --- |",
    ]
    for step in results:
        detail = step.detail.replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {step.check.number} | {step.check.title} | {step.status} | {detail} |"
        )
    lines += [
        "",
        "PASS: works. FAIL: a required check failed, so the job fails. "
        "WARN: an optional check failed. SKIP: not part of a dry run. "
        "NOT RUN: an earlier step that it needs failed.",
    ]
    text = "\n".join(lines) + "\n"
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(text)


async def main() -> int:
    """Run the live test and return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:8123")
    parser.add_argument("--container", default="ha")
    parser.add_argument("--out", type=Path, default=Path("live-test-output"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    api_key = os.environ.get("TEXTBEE_API_KEY", "").strip()
    number = os.environ.get("TEXTBEE_TEST_NUMBER", "").strip()
    if not args.dry_run and not (api_key and number):
        print("::error::Set TEXTBEE_API_KEY and TEXTBEE_TEST_NUMBER, or use --dry-run")
        return 2
    mask(api_key)
    mask(number)
    mask(number.lstrip("+"))
    mask(number_tail(number))
    args.out.mkdir(parents=True, exist_ok=True)

    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=120)
    ) as session:
        run = Run(
            url=args.url.rstrip("/"),
            container=args.container,
            out_dir=args.out,
            dry_run=args.dry_run,
            api_key="" if args.dry_run else api_key,
            number="" if args.dry_run else number,
            device_id=os.environ.get("TEXTBEE_DEVICE_ID", "").strip(),
            run_id=os.environ.get("GITHUB_RUN_ID", "local"),
            session=session,
        )
        try:
            results = await run_checks(run)
        finally:
            if run.ws is not None:
                await run.ws.close()

    write_summary(results, args.dry_run)
    failed = [
        step
        for step in results
        if step.check.required and step.status in ("FAIL", "NOT RUN")
    ]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
