"""Constants for the Sungrow SG integration."""

from datetime import timedelta

DOMAIN = "sungrow_sg"
DEFAULT_PORT = 502
DEFAULT_SCAN_INTERVAL = timedelta(seconds=20)
CONF_PVOUTPUT_ENABLED = "pvoutput_enabled"
CONF_PVOUTPUT_API_KEY = "pvoutput_api_key"
CONF_PVOUTPUT_SYSTEM_ID = "pvoutput_system_id"
CONF_OVERFLOWEV_ENABLED = "overflowev_enabled"
CONF_OVERFLOWEV_KEY = "overflowev_key"
