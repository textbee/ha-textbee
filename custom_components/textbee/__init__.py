"""The textbee integration: send and receive SMS through your own Android phone."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .api import TextbeeApiError, TextbeeAuthError, TextbeeClient, TextbeeError
from .const import (
    CONF_DEVICE_ID,
    CONF_RECEIVE_SMS,
    DEFAULT_BASE_URL,
    DEFAULT_RECEIVE_SMS,
    DOMAIN,
    STORAGE_VERSION,
)
from .coordinator import TextbeeReceiveCoordinator
from .entity import device_info
from .services import async_setup_services

PLATFORMS: list[Platform] = [Platform.NOTIFY, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class TextbeeData:
    """Runtime data of one config entry."""

    client: TextbeeClient
    device: dict[str, Any]
    coordinator: TextbeeReceiveCoordinator | None


type TextbeeConfigEntry = ConfigEntry[TextbeeData]


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the store that keeps the received SMS poll position."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions of the integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: TextbeeConfigEntry) -> bool:
    """Set up one textbee device from a config entry."""
    client = TextbeeClient(
        async_get_clientsession(hass),
        entry.data[CONF_API_KEY],
        entry.data.get(CONF_URL, DEFAULT_BASE_URL),
    )
    textbee_device_id: str = entry.data[CONF_DEVICE_ID]

    try:
        device = await client.async_get_device(textbee_device_id)
    except TextbeeAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except TextbeeApiError as err:
        if err.status in (400, 404):
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="device_not_found",
                translation_placeholders={"device_id": textbee_device_id},
            ) from err
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err
    except TextbeeError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err

    ha_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **device_info(device)
    )

    store = _store(hass, entry.entry_id)
    coordinator: TextbeeReceiveCoordinator | None = None
    if entry.options.get(CONF_RECEIVE_SMS, DEFAULT_RECEIVE_SMS):
        coordinator = TextbeeReceiveCoordinator(
            hass, entry, client, textbee_device_id, ha_device.id, store
        )
        await coordinator.async_config_entry_first_refresh()
    else:
        # Start fresh when receiving is turned on again, so old messages
        # never fire events.
        await store.async_remove()

    entry.runtime_data = TextbeeData(
        client=client, device=device, coordinator=coordinator
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TextbeeConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: TextbeeConfigEntry) -> None:
    """Delete the stored poll position when the entry is removed."""
    await _store(hass, entry.entry_id).async_remove()
