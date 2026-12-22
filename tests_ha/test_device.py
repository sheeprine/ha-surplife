"""SurplifeDevice against a simulated lamp (no real Bluetooth)."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from bleak.backends.device import BLEDevice

from custom_components.surplife import protocol as p
from custom_components.surplife.device import SurplifeDevice


class FakeLamp:
    """Emulates the GATT side of a lamp: answers EA 81 queries, applies commands."""

    def __init__(self, product: int, accepted_power: set[str], mtu: int = 247) -> None:
        self.product = product
        self.accepted_power = accepted_power
        self.power = False
        self.hs = (0, 0)
        self.bright = 100
        self.writes: list[bytes] = []
        self.inner: list[bytes] = []
        self.mtu_size = mtu
        self.is_connected = True
        self._notify = None
        self._reasm = p.Reassembler()
        char = MagicMock()
        char.properties = ["write-without-response", "write"]
        self.services = MagicMock()
        self.services.get_characteristic.return_value = char

    async def start_notify(self, _uuid, cb) -> None:
        self._notify = cb

    async def disconnect(self) -> None:
        self.is_connected = False

    def _state(self) -> bytes:
        hi, lo = p.pack_hs(*self.hs)
        data = bytearray(27)
        data[0:5] = bytes((0xEA, 0x81, 0x01, self.product >> 8, self.product & 0xFF))
        data[6] = p.POWER_ON if self.power else p.POWER_OFF
        data[7] = p.MODE_COLOR
        data[11], data[12], data[13] = hi, lo, self.bright
        return bytes(data)

    async def write_gatt_char(self, _char, data: bytes, response: bool = False) -> None:
        self.writes.append(bytes(data))
        inner = self._reasm.feed(bytes(data))
        if inner is None:
            return
        self.inner.append(inner)
        if inner == p.QUERY_STATE:
            asyncio.get_running_loop().call_soon(
                self._notify, None, bytearray(p.wrap(self._state(), 1, 0x0A))
            )
            return
        for name, builder in p.POWER_FORMS.items():
            for on in (True, False):
                if inner == builder(on).payload and name in self.accepted_power:
                    self.power = on
        if inner[:2] == b"\xe1\x03":
            _a1, hi, lo, bright = inner[7:11]
            self.hs, self.bright, self.power = p.unpack_hs(hi, lo), bright, True


@pytest.fixture(autouse=True)
def fast_sleep():
    real_sleep = asyncio.sleep
    with patch("custom_components.surplife.device.asyncio.sleep", lambda *_: real_sleep(0)):
        yield


async def _device(lamp: FakeLamp, **kwargs) -> SurplifeDevice:
    async def connect(*_args, **_kw):
        return lamp

    patcher = patch("custom_components.surplife.device.establish_connection", connect)
    patcher.start()
    dev = SurplifeDevice(BLEDevice("AA:BB", "IOTBT1", {}), idle_disconnect=0, **kwargs)
    dev._patcher = patcher  # noqa: SLF001
    return dev


async def test_symphony_lamp() -> None:
    lamp = FakeLamp(170, {"switch_v3"})
    dev = await _device(lamp)
    state = await dev.update()
    assert dev.family is p.Family.SYMPHONY
    assert state.is_on is False

    await dev.set_power(True)
    assert lamp.power and dev.state.is_on
    assert dev._power_form == "switch_v3"  # noqa: SLF001

    await dev.set_color(120, 100, 55)
    e1 = [i for i in lamp.inner if i[:2] == b"\xe1\x03"]
    assert len(e1) == 1 and e1[0][3] == p.DEFAULT_SEGMENTS
    assert (dev.state.hue, dev.state.saturation, dev.state.brightness) == (120, 100, 55)
    dev._patcher.stop()  # noqa: SLF001


async def test_standard_lamp_power_fallback() -> None:
    lamp = FakeLamp(0x77, {"classic"})
    dev = await _device(lamp)
    await dev.update()
    assert dev.family is p.Family.STANDARD
    await dev.set_power(True)
    assert lamp.power
    assert dev._power_form == "classic"  # noqa: SLF001
    await dev.set_color(30, 100, 80)
    assert p.color_3b(30, 100, 80).payload in lamp.inner
    dev._patcher.stop()  # noqa: SLF001


async def test_small_mtu_segments_long_commands() -> None:
    lamp = FakeLamp(170, {"switch_v3"}, mtu=23)
    dev = await _device(lamp)
    await dev.update()
    await dev.set_color(240, 100, 40)
    assert all(len(w) <= 20 for w in lamp.writes)
    assert lamp.hs == (240, 100) and lamp.bright == 40
    dev._patcher.stop()  # noqa: SLF001


async def test_family_override() -> None:
    lamp = FakeLamp(0x77, {"switch_v3"})
    dev = await _device(lamp, family=p.Family.SYMPHONY, segments=4)
    await dev.update()
    await dev.set_color(0, 100, 50)
    e1 = [i for i in lamp.inner if i[:2] == b"\xe1\x03"]
    assert e1 and e1[0][3] == 4
    dev._patcher.stop()  # noqa: SLF001
