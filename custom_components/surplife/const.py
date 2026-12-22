"""Constants for the Surplife integration."""

from datetime import timedelta

DOMAIN = "surplife"
MANUFACTURER = "Surplife / ZENGGE"

CONF_FAMILY = "family"
CONF_SEGMENTS = "segments"
CONF_IDLE_DISCONNECT = "idle_disconnect"
CONF_POLL_INTERVAL = "poll_interval"

DEFAULT_IDLE_DISCONNECT = 30
DEFAULT_POLL_INTERVAL = 60
UPDATE_INTERVAL_MIN = timedelta(seconds=10)

SERVICE_SET_SEGMENTS = "set_segments"
ATTR_COLORS = "colors"
