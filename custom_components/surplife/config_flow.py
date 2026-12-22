"""Config flow for Surplife lamps."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_FAMILY,
    CONF_IDLE_DISCONNECT,
    CONF_POLL_INTERVAL,
    CONF_SEGMENTS,
    DEFAULT_IDLE_DISCONNECT,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
)
from .protocol import LOCAL_NAME_PREFIXES, MANUFACTURER_ID_RANGE, SERVICE_UUID, Family


def is_surplife(info: BluetoothServiceInfoBleak) -> bool:
    """Best-effort match of a Surplife / ZENGGE BLE lamp advert."""
    name = info.name or ""
    return (
        name.startswith(LOCAL_NAME_PREFIXES)
        or SERVICE_UUID in info.service_uuids
        or any(mid in MANUFACTURER_ID_RANGE for mid in info.manufacturer_data)
    )


def _title(info: BluetoothServiceInfoBleak) -> str:
    return f"{info.name or 'Surplife lamp'} ({info.address[-5:]})"


class SurplifeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Surplife."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a device found by Bluetooth discovery."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": _title(discovery_info)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._discovery is not None
        if user_input is not None:
            return self.async_create_entry(
                title=_title(self._discovery),
                data={CONF_ADDRESS: self._discovery.address},
            )
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": _title(self._discovery)},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a lamp from the devices currently seen over Bluetooth."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            info = self._discovered[address]
            return self.async_create_entry(title=_title(info), data={CONF_ADDRESS: address})

        configured = self._async_current_ids(include_ignore=False)
        candidates = {
            info.address: info
            for info in async_discovered_service_info(self.hass, connectable=True)
            if info.address not in configured
        }
        matching = {a: i for a, i in candidates.items() if is_surplife(i)}
        # Unknown advert? Fall back to every named connectable device.
        self._discovered = matching or {a: i for a, i in candidates.items() if i.name}
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")

        options = {
            address: f"{_title(info)}{'' if address in matching else ' - unrecognised'}"
            for address, info in sorted(
                self._discovered.items(), key=lambda kv: (kv[0] not in matching, kv[1].name or "")
            )
        }
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(options)}),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SurplifeOptionsFlow()


class SurplifeOptionsFlow(OptionsFlow):
    """Tune protocol detection and connection behaviour."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            user_input[CONF_SEGMENTS] = int(user_input.get(CONF_SEGMENTS, 0))
            user_input[CONF_IDLE_DISCONNECT] = int(user_input[CONF_IDLE_DISCONNECT])
            user_input[CONF_POLL_INTERVAL] = int(user_input[CONF_POLL_INTERVAL])
            return self.async_create_entry(data=user_input)

        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(CONF_FAMILY, default=opts.get(CONF_FAMILY, Family.AUTO)): SelectSelector(
                    SelectSelectorConfig(
                        options=[f.value for f in Family],
                        translation_key=CONF_FAMILY,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(CONF_SEGMENTS, default=opts.get(CONF_SEGMENTS, 0)): NumberSelector(
                    NumberSelectorConfig(min=0, max=255, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Required(
                    CONF_IDLE_DISCONNECT,
                    default=opts.get(CONF_IDLE_DISCONNECT, DEFAULT_IDLE_DISCONNECT),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=0, max=3600, step=1, unit_of_measurement="s", mode=NumberSelectorMode.BOX
                    )
                ),
                vol.Required(
                    CONF_POLL_INTERVAL,
                    default=opts.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=0, max=3600, step=1, unit_of_measurement="s", mode=NumberSelectorMode.BOX
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
