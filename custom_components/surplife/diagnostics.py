"""Diagnostics for Surplife lamps (raw state helps support new models)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import SurplifeConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SurplifeConfigEntry
) -> dict[str, Any]:
    device = entry.runtime_data.device
    return {
        "options": dict(entry.options),
        "name": device.name,
        "family": str(device.family),
        "segment_count": device.segment_count,
        "connected": device.is_connected,
        "state": asdict(device.state),
    }
