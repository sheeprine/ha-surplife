"""The Surplife BLE lamp integration."""

from __future__ import annotations

import logging

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.match import ADDRESS, BluetoothCallbackMatcher
from homeassistant.const import CONF_ADDRESS, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady

from .const import (
    CONF_FAMILY,
    CONF_IDLE_DISCONNECT,
    CONF_POLL_INTERVAL,
    CONF_SEGMENTS,
    DEFAULT_IDLE_DISCONNECT,
    DEFAULT_POLL_INTERVAL,
)
from .coordinator import SurplifeConfigEntry, SurplifeCoordinator
from .device import SurplifeDevice
from .protocol import Family

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.LIGHT]


async def async_setup_entry(hass: HomeAssistant, entry: SurplifeConfigEntry) -> bool:
    """Set up a Surplife lamp from a config entry."""
    address: str = entry.data[CONF_ADDRESS]
    ble_device = bluetooth.async_ble_device_from_address(hass, address.upper(), connectable=True)
    if ble_device is None:
        raise ConfigEntryNotReady(f"Could not find Surplife lamp with address {address}")

    options = entry.options
    device = SurplifeDevice(
        ble_device,
        family=Family(options.get(CONF_FAMILY, Family.AUTO)),
        segments=options.get(CONF_SEGMENTS) or None,
        idle_disconnect=float(options.get(CONF_IDLE_DISCONNECT, DEFAULT_IDLE_DISCONNECT)),
    )
    coordinator = SurplifeCoordinator(
        hass, entry, device, int(options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))
    )

    @callback
    def _async_update_ble(
        service_info: bluetooth.BluetoothServiceInfoBleak,
        _change: bluetooth.BluetoothChange,
    ) -> None:
        """Keep the BLEDevice fresh so the best adapter/proxy is used."""
        device.set_ble_device(service_info.device)

    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            _async_update_ble,
            BluetoothCallbackMatcher({ADDRESS: address.upper()}),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )
    )

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    async def _async_stop(_event: Event) -> None:
        await device.disconnect()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop))
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: SurplifeConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SurplifeConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.device.disconnect()
    return unload_ok
