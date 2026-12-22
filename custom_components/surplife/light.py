"""Light platform for Surplife lamps."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from bleak.exc import BleakError
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.color import color_RGB_to_hs

from .const import ATTR_COLORS, DOMAIN, MANUFACTURER, SERVICE_SET_SEGMENTS
from .coordinator import SurplifeConfigEntry, SurplifeCoordinator

PARALLEL_UPDATES = 1

RGB_SCHEMA = vol.All(vol.ExactSequence((cv.byte, cv.byte, cv.byte)), vol.Coerce(tuple))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SurplifeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the light."""
    async_add_entities([SurplifeLight(entry.runtime_data)])

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SET_SEGMENTS,
        {vol.Required(ATTR_COLORS): vol.All(cv.ensure_list, [RGB_SCHEMA], vol.Length(min=1))},
        "async_set_segments",
    )


def _ha_to_pct(value: int) -> int:
    return max(1, min(100, round(value * 100 / 255)))


def _pct_to_ha(value: int) -> int:
    return max(1, min(255, round(value * 255 / 100)))


class SurplifeLight(CoordinatorEntity[SurplifeCoordinator], LightEntity):
    """A Surplife lamp."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_color_mode = ColorMode.HS
    _attr_supported_color_modes = {ColorMode.HS}

    def __init__(self, coordinator: SurplifeCoordinator) -> None:
        super().__init__(coordinator)
        device = coordinator.device
        self._device = device
        self._attr_unique_id = device.address
        state = device.state
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, device.address)},
            identifiers={(DOMAIN, device.address)},
            manufacturer=MANUFACTURER,
            name=coordinator.config_entry.title,
            model=f"Product {state.product_id}" if state.product_id is not None else None,
            sw_version=str(state.firmware) if state.firmware is not None else None,
        )
        self._update_attrs()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_attrs()
        super()._handle_coordinator_update()

    @callback
    def _update_attrs(self) -> None:
        state = self._device.state
        self._attr_is_on = state.is_on
        self._attr_hs_color = (state.hue, state.saturation)
        self._attr_brightness = _pct_to_ha(state.brightness)
        self._attr_extra_state_attributes = {
            "protocol_family": str(self._device.family),
            "product_id": state.product_id,
            "segments": self._device.segment_count,
        }

    @property
    def available(self) -> bool:
        # Keep the entity usable after a failed poll if we are still connected.
        return super().available or self._device.is_connected

    async def async_turn_on(self, **kwargs: Any) -> None:
        hs = kwargs.get(ATTR_HS_COLOR)
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        try:
            if hs is not None or brightness is not None:
                await self._device.set_color(
                    hue=hs[0] if hs else None,
                    saturation=hs[1] if hs else None,
                    brightness=_ha_to_pct(brightness) if brightness is not None else None,
                )
            else:
                await self._device.set_power(True)
        except BleakError as err:
            raise HomeAssistantError(f"Failed to turn on {self._device.name}: {err}") from err

    async def async_turn_off(self, **kwargs: Any) -> None:
        try:
            await self._device.set_power(False)
        except BleakError as err:
            raise HomeAssistantError(f"Failed to turn off {self._device.name}: {err}") from err

    async def async_set_segments(self, colors: list[tuple[int, int, int]]) -> None:
        """Paint segments with a list of RGB colours (repeated to fill the lamp)."""
        hsb = []
        for red, green, blue in colors:
            hue, sat = color_RGB_to_hs(red, green, blue)
            hsb.append((hue, sat, self._device.state.brightness))
        try:
            await self._device.set_segments(hsb)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        except BleakError as err:
            raise HomeAssistantError(f"Failed to set segments: {err}") from err
