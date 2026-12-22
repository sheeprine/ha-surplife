"""Integration tests: config flow, setup and light service calls with a fake lamp."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from bleak.backends.device import BLEDevice
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.surplife.const import DOMAIN
from custom_components.surplife.device import DeviceState
from custom_components.surplife.protocol import Family

ADDRESS = "AA:BB:CC:DD:EE:FF"


def _service_info(name: str = "IOTBT144") -> BluetoothServiceInfoBleak:
    device = BLEDevice(ADDRESS, name, {})
    return BluetoothServiceInfoBleak(
        name=name,
        address=ADDRESS,
        rssi=-60,
        manufacturer_data={0x5A01: b"\x00"},
        service_data={},
        service_uuids=[],
        source="local",
        device=device,
        advertisement=MagicMock(),
        connectable=True,
        time=0,
        tx_power=None,
    )


async def test_bluetooth_discovery_flow(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=_service_info()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    with patch("custom_components.surplife.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_ADDRESS: ADDRESS}


async def test_user_flow(hass: HomeAssistant) -> None:
    with patch(
        "custom_components.surplife.config_flow.async_discovered_service_info",
        return_value=[_service_info()],
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        assert result["type"] is FlowResultType.FORM
        with patch("custom_components.surplife.async_setup_entry", return_value=True):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_ADDRESS: ADDRESS}
            )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_setup_and_light(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_ADDRESS: ADDRESS}, unique_id=ADDRESS, title="Lamp")
    entry.add_to_hass(hass)

    fake = MagicMock()
    fake.address = ADDRESS
    fake.name = "IOTBT144"
    fake.family = Family.SYMPHONY
    fake.segment_count = 20
    fake.is_connected = False
    fake.state = DeviceState(is_on=True, hue=240, saturation=100, brightness=40, product_id=170)
    fake.update = AsyncMock(return_value=fake.state)
    fake.set_power = AsyncMock()
    fake.set_color = AsyncMock()
    fake.set_segments = AsyncMock()
    fake.disconnect = AsyncMock()

    with (
        patch(
            "homeassistant.components.bluetooth.async_ble_device_from_address",
            return_value=BLEDevice(ADDRESS, "IOTBT144", {}),
        ),
        patch("custom_components.surplife.SurplifeDevice", return_value=fake),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        state = hass.states.get("light.lamp")
        assert state is not None
        assert state.state == "on"
        assert state.attributes["brightness"] == 102
        assert state.attributes["hs_color"] == (240, 100)

        await hass.services.async_call(
            "light", "turn_on", {"entity_id": "light.lamp", "brightness": 255}, blocking=True
        )
        fake.set_color.assert_awaited_with(hue=None, saturation=None, brightness=100)

        await hass.services.async_call("light", "turn_off", {"entity_id": "light.lamp"}, blocking=True)
        fake.set_power.assert_awaited_with(False)

        await hass.services.async_call(
            DOMAIN,
            "set_segments",
            {"entity_id": "light.lamp", "colors": [[255, 0, 0], [0, 0, 255]]},
            blocking=True,
        )
        colors = fake.set_segments.await_args.args[0]
        assert [round(c[0]) for c in colors] == [0, 240]

        assert await hass.config_entries.async_unload(entry.entry_id)
        fake.disconnect.assert_awaited()
