"""Constants for the textbee integration."""

from typing import Final

DOMAIN: Final = "textbee"

DEFAULT_BASE_URL: Final = "https://api.textbee.dev/api/v1"

# Keep in step with "version" in manifest.json.
VERSION: Final = "1.0.0"
CLIENT_NAME: Final = f"textbee-home-assistant/{VERSION}"

CONF_ADVANCED: Final = "advanced_options"
CONF_DEVICE_ID: Final = "device_id"
CONF_RECEIVE_SMS: Final = "receive_sms"
CONF_RECIPIENTS: Final = "recipients"
CONF_SCAN_INTERVAL: Final = "scan_interval"

DEFAULT_RECEIVE_SMS: Final = True
DEFAULT_SCAN_INTERVAL: Final = 60
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 600

EVENT_SMS_RECEIVED: Final = "textbee_sms_received"

SERVICE_SEND_SMS: Final = "send_sms"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_MESSAGE: Final = "message"
ATTR_RECIPIENTS: Final = "recipients"
ATTR_SIM_SLOT: Final = "sim_slot"

STORAGE_VERSION: Final = 1
