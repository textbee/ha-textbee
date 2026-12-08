"""Config flow for textbee."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    TextbeeApiError,
    TextbeeAuthError,
    TextbeeClient,
    TextbeeConnectionError,
    TextbeeError,
)
from .const import (
    CONF_ADVANCED,
    CONF_DEVICE_ID,
    CONF_RECEIVE_SMS,
    CONF_RECIPIENTS,
    CONF_SCAN_INTERVAL,
    DEFAULT_BASE_URL,
    DEFAULT_RECEIVE_SMS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .entity import device_name

_LOGGER = logging.getLogger(__name__)

DASHBOARD_URL = "https://app.textbee.dev"

API_KEY_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): API_KEY_SELECTOR,
        vol.Required(CONF_ADVANCED): section(
            vol.Schema(
                {
                    vol.Required(CONF_URL, default=DEFAULT_BASE_URL): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.URL)
                    ),
                }
            ),
            {"collapsed": True},
        ),
    }
)

STEP_REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_API_KEY): API_KEY_SELECTOR})


def _normalize_url(url: str) -> str:
    return url.strip().rstrip("/")


async def _async_fetch_devices(
    flow: ConfigFlow, api_key: str, base_url: str
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Load the devices of an account. Return them and any form errors."""
    client = TextbeeClient(async_get_clientsession(flow.hass), api_key, base_url)
    try:
        devices = await client.async_get_devices()
    except TextbeeAuthError:
        return [], {"base": "invalid_auth"}
    except TextbeeConnectionError:
        return [], {"base": "cannot_connect"}
    except TextbeeApiError as err:
        if err.status == 404 or err.status < 400:
            return [], {"base": "invalid_url"}
        if err.status >= 500:
            return [], {"base": "cannot_connect"}
        _LOGGER.warning("Unexpected answer from textbee: %s", err)
        return [], {"base": "unknown"}
    except TextbeeError:
        _LOGGER.exception("Unexpected error from textbee")
        return [], {"base": "unknown"}
    return [d for d in devices if d.get("_id")], {}


class TextbeeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for textbee."""

    VERSION = 1

    def __init__(self) -> None:
        """Set up the flow."""
        self._api_key = ""
        self._base_url = DEFAULT_BASE_URL
        self._devices: dict[str, dict[str, Any]] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            base_url = _normalize_url(
                user_input.get(CONF_ADVANCED, {}).get(CONF_URL) or DEFAULT_BASE_URL
            )
            devices, errors = await _async_fetch_devices(self, api_key, base_url)
            if not errors and not devices:
                errors["base"] = "no_devices"
            if not errors:
                self._api_key = api_key
                self._base_url = base_url
                self._devices = {d["_id"]: d for d in devices}
                return await self.async_step_device()

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_SCHEMA, user_input
            ),
            errors=errors,
            description_placeholders={
                "dashboard_url": DASHBOARD_URL,
                "default_url": DEFAULT_BASE_URL,
            },
        )

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the device this entry sends and receives with."""
        if user_input is not None:
            device_id = user_input[CONF_DEVICE_ID]
            await self.async_set_unique_id(device_id)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=device_name(self._devices[device_id]),
                data={
                    CONF_API_KEY: self._api_key,
                    CONF_URL: self._base_url,
                    CONF_DEVICE_ID: device_id,
                },
            )

        configured = self._async_current_ids(include_ignore=False)
        options = [
            SelectOptionDict(
                value=device_id,
                label=f"{device_name(device)} (default)"
                if device.get("isDefault")
                else device_name(device),
            )
            for device_id, device in self._devices.items()
            if device_id not in configured
        ]
        if not options:
            return self.async_abort(reason="already_configured")

        # Preselect the account's default sender, as the send-sms API does.
        preselected = next(
            (
                option["value"]
                for option in options
                if self._devices[option["value"]].get("isDefault")
            ),
            options[0]["value"],
        )

        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_DEVICE_ID, default=preselected
                    ): SelectSelector(SelectSelectorConfig(options=options)),
                }
            ),
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauth after the API key stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            devices, errors = await _async_fetch_devices(
                self, api_key, entry.data.get(CONF_URL, DEFAULT_BASE_URL)
            )
            if not errors and entry.data[CONF_DEVICE_ID] not in {
                d["_id"] for d in devices
            }:
                errors["base"] = "device_not_on_account"
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_KEY: api_key}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> TextbeeOptionsFlow:
        """Return the options flow."""
        return TextbeeOptionsFlow()


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_RECEIVE_SMS, default=DEFAULT_RECEIVE_SMS): BooleanSelector(),
        vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): NumberSelector(
            NumberSelectorConfig(
                min=MIN_SCAN_INTERVAL,
                max=MAX_SCAN_INTERVAL,
                step=1,
                unit_of_measurement="s",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Optional(CONF_RECIPIENTS): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEL, multiple=True)
        ),
    }
)


class TextbeeOptionsFlow(OptionsFlowWithReload):
    """Options: receiving, poll interval and default recipients."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and save the options."""
        if user_input is not None:
            recipients: list[str] = []
            for item in user_input.get(CONF_RECIPIENTS) or []:
                recipients.extend(
                    part.strip() for part in str(item).split(",") if part.strip()
                )
            return self.async_create_entry(
                data={
                    CONF_RECEIVE_SMS: user_input[CONF_RECEIVE_SMS],
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                    CONF_RECIPIENTS: recipients,
                }
            )

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
