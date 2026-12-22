"""Data update coordinator for Surplife lamps."""

from __future__ import annotations

import logging
from datetime import timedelta

from bleak.exc import BleakError
from bleak_retry_connector import BleakNotFoundError
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN
from .device import DeviceState, SurplifeDevice

_LOGGER = logging.getLogger(__name__)

type SurplifeConfigEntry = ConfigEntry[SurplifeCoordinator]


class SurplifeCoordinator(DataUpdateCoordinator[DeviceState]):
    """Polls the lamp and relays pushed state updates."""

    config_entry: SurplifeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SurplifeConfigEntry,
        device: SurplifeDevice,
        poll_interval: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {device.name}",
            update_interval=timedelta(seconds=poll_interval) if poll_interval > 0 else None,
        )
        self.device = device
        device.register_callback(self._on_device_update)

    @callback
    def _on_device_update(self) -> None:
        self.async_set_updated_data(self.device.state)

    async def _async_update_data(self) -> DeviceState:
        if ble_device := bluetooth.async_ble_device_from_address(
            self.hass, self.device.address, connectable=True
        ):
            self.device.set_ble_device(ble_device)
        try:
            return await self.device.update()
        except (BleakError, BleakNotFoundError, TimeoutError) as err:
            raise UpdateFailed(f"Could not reach {self.device.name}: {err}") from err
