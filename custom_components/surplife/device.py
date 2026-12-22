"""BLE client for Surplife lamps.

No Home Assistant imports: this is shared with ``tools/surplife_cli.py``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    establish_connection,
)

from . import protocol as p

_LOGGER = logging.getLogger(__name__)

REPLY_TIMEOUT = 2.0
DEFAULT_IDLE_DISCONNECT = 30.0
POWER_CONFIRM_DELAYS = (0.15, 0.35)


@dataclass(slots=True)
class DeviceState:
    """State exposed to Home Assistant."""

    is_on: bool | None = None
    hue: float = 0.0
    saturation: float = 0.0
    brightness: int = 100  # 0-100
    product_id: int | None = None
    firmware: int | None = None
    family: p.Family | None = None
    segments: int | None = None
    mode: int | None = None
    last_raw: str | None = None
    config: dict[str, int] = field(default_factory=dict)


class SurplifeDevice:
    """A connection to one Surplife lamp."""

    def __init__(
        self,
        ble_device: BLEDevice,
        *,
        family: p.Family = p.Family.AUTO,
        segments: int | None = None,
        idle_disconnect: float = DEFAULT_IDLE_DISCONNECT,
    ) -> None:
        self._ble_device = ble_device
        self._family_override = family
        self._segments_override = segments
        self._idle_disconnect = idle_disconnect
        self._client: BleakClient | None = None
        self._connect_lock = asyncio.Lock()
        self._op_lock = asyncio.Lock()
        self._seq = 0
        self._reassembler = p.Reassembler()
        self._waiter: tuple[Callable[[bytes], bool], asyncio.Future[bytes]] | None = None
        self._idle_handle: asyncio.TimerHandle | None = None
        self._power_form: str | None = None
        self._probed = False
        self._callbacks: list[Callable[[], None]] = []
        self.state = DeviceState()

    # ----------------------------------------------------------------- properties

    @property
    def address(self) -> str:
        return self._ble_device.address

    @property
    def name(self) -> str:
        return self._ble_device.name or self._ble_device.address

    @property
    def family(self) -> p.Family:
        if self._family_override is not p.Family.AUTO:
            return self._family_override
        return self.state.family or p.Family.STANDARD

    @property
    def segment_count(self) -> int:
        return self._segments_override or self.state.segments or p.DEFAULT_SEGMENTS

    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    def set_ble_device(self, ble_device: BLEDevice) -> None:
        """Refresh the BLEDevice (e.g. when a better adapter/proxy sees the lamp)."""
        self._ble_device = ble_device

    def register_callback(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._callbacks.append(callback)
        return lambda: self._callbacks.remove(callback)

    def _fire_callbacks(self) -> None:
        for callback in list(self._callbacks):
            callback()

    # ----------------------------------------------------------------- connection

    async def _ensure_connected(self) -> BleakClient:
        if self.is_connected:
            self._reset_idle_timer()
            assert self._client is not None
            return self._client
        async with self._connect_lock:
            if self.is_connected:
                assert self._client is not None
                return self._client
            _LOGGER.debug("%s: connecting", self.name)
            client = await establish_connection(
                BleakClientWithServiceCache,
                self._ble_device,
                self.name,
                disconnected_callback=self._on_disconnected,
                ble_device_callback=lambda: self._ble_device,
            )
            self._reassembler.reset()
            # The lamp ignores writes until notifications are enabled.
            await client.start_notify(p.NOTIFY_CHAR_UUID, self._on_notify)
            self._client = client
            self._reset_idle_timer()
            return client

    def _on_disconnected(self, _client: BleakClient) -> None:
        _LOGGER.debug("%s: disconnected", self.name)
        self._client = None
        self._cancel_idle_timer()

    def _reset_idle_timer(self) -> None:
        self._cancel_idle_timer()
        if self._idle_disconnect > 0:
            loop = asyncio.get_running_loop()
            self._idle_handle = loop.call_later(
                self._idle_disconnect, lambda: asyncio.ensure_future(self.disconnect())
            )

    def _cancel_idle_timer(self) -> None:
        if self._idle_handle is not None:
            self._idle_handle.cancel()
            self._idle_handle = None

    async def disconnect(self) -> None:
        """Release the BLE link so the phone app can connect."""
        self._cancel_idle_timer()
        async with self._connect_lock:
            client, self._client = self._client, None
            if client is not None and client.is_connected:
                _LOGGER.debug("%s: disconnecting", self.name)
                try:
                    await client.disconnect()
                except BleakError as err:
                    _LOGGER.debug("%s: disconnect failed: %s", self.name, err)

    # ------------------------------------------------------------------- transport

    def _on_notify(self, _char: object, data: bytearray) -> None:
        payload = self._reassembler.feed(bytes(data))
        if payload is None:
            return
        decoded = p.decode_payload(payload)
        _LOGGER.debug("%s: <- %s", self.name, decoded.hex())
        if self._waiter is not None:
            predicate, future = self._waiter
            if not future.done() and predicate(decoded):
                future.set_result(decoded)
                return
        # Unsolicited push (e.g. IR remote / app change): apply if it's a state frame.
        if (state := p.parse_state(decoded)) is not None:
            self._apply_state(state)
            self._fire_callbacks()

    async def _write(self, command: p.Command) -> None:
        client = await self._ensure_connected()
        self._seq = (self._seq + 1) & 0xFF
        mtu = getattr(client, "mtu_size", 23) or 23
        max_len = max(20, min(mtu - 3, 255))
        frames = p.frame(command.payload, self._seq, command.cmd_id, max_len)
        char = client.services.get_characteristic(p.WRITE_CHAR_UUID)
        if char is None:
            raise BleakError(f"{self.name}: write characteristic FF01 not found")
        no_response = "write-without-response" in char.properties
        for data in frames:
            _LOGGER.debug("%s: -> %s", self.name, data.hex())
            await client.write_gatt_char(
                char, data, response=len(frames) > 1 or not no_response
            )

    async def _request(
        self,
        command: p.Command,
        predicate: Callable[[bytes], bool],
        timeout: float = REPLY_TIMEOUT,
    ) -> bytes | None:
        future: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._waiter = (predicate, future)
        try:
            await self._write(command)
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            return None
        finally:
            self._waiter = None

    # ----------------------------------------------------------------------- state

    def _apply_state(self, state: p.LampState) -> None:
        s = self.state
        s.last_raw = state.raw.hex()
        if state.power is not None:
            s.is_on = state.power
        s.product_id = state.product_id
        s.firmware = state.firmware
        s.mode = state.mode
        s.family = state.family
        if state.color_reliable:
            s.hue = float(state.hue or 0)
            s.saturation = float(state.saturation or 0)
            if state.brightness:
                s.brightness = state.brightness

    async def _query_state(self) -> p.LampState | None:
        for command in (p.query_state(), p.query_state_legacy()):
            reply = await self._request(command, lambda d: p.parse_state(d) is not None)
            if reply is not None:
                state = p.parse_state(reply)
                assert state is not None
                self._apply_state(state)
                return state
        return None

    async def _probe(self) -> None:
        """First contact: learn product/family and, for symphony lamps, segments."""
        if self._probed:
            return
        state = await self._query_state()
        if state is None:
            raise BleakError(f"{self.name}: no state reply; is this a Surplife lamp?")
        if self.family is p.Family.SYMPHONY and self._segments_override is None:
            reply = await self._request(
                p.query_symphony_config(),
                lambda d: p.parse_symphony_config(d) is not None,
                timeout=1.5,
            )
            if reply and (config := p.parse_symphony_config(reply)):
                self.state.config = config
                self.state.segments = config["segments"]
        _LOGGER.debug(
            "%s: product %s, family %s, segments %s",
            self.name,
            self.state.product_id,
            self.family,
            self.segment_count,
        )
        self._probed = True

    async def update(self) -> DeviceState:
        """Poll the lamp's state."""
        async with self._op_lock:
            await self._ensure_connected()
            await self._probe()
            if await self._query_state() is None:
                raise BleakError(f"{self.name}: state query timed out")
        return self.state

    # -------------------------------------------------------------------- commands

    async def set_power(self, on: bool) -> None:
        async with self._op_lock:
            await self._ensure_connected()
            await self._probe()
            order = p.POWER_ORDER[self.family]
            forms = (self._power_form,) if self._power_form else order
            if self._power_form:
                forms += tuple(f for f in order if f != self._power_form)
            prior = self.state.is_on
            for form in forms:
                await self._write(p.POWER_FORMS[form](on))
                if await self._confirm_power(on):
                    # Only cache when the lamp actually changed state.
                    if prior is not on:
                        self._power_form = form
                    break
                _LOGGER.debug("%s: power form %s not confirmed", self.name, form)
            else:
                self.state.is_on = on  # assume it worked; next poll corrects it
        self._fire_callbacks()

    async def _confirm_power(self, on: bool) -> bool:
        for delay in POWER_CONFIRM_DELAYS:
            await asyncio.sleep(delay)
            state = await self._query_state()
            if state is not None and state.power is on:
                return True
        return False

    async def set_color(
        self, hue: float | None = None, saturation: float | None = None, brightness: int | None = None
    ) -> None:
        """Set colour (hue 0-360, saturation 0-100) and/or brightness (1-100)."""
        s = self.state
        hue = s.hue if hue is None else hue
        saturation = s.saturation if saturation is None else saturation
        brightness = s.brightness if brightness is None else max(1, min(100, brightness))
        async with self._op_lock:
            await self._ensure_connected()
            await self._probe()
            if self.family is p.Family.SYMPHONY:
                command = p.color_segments([(hue, saturation, brightness)] * self.segment_count)
            else:
                command = p.color_3b(hue, saturation, brightness)
            await self._write(command)
            s.hue, s.saturation, s.brightness = hue, saturation, brightness
            # A colour command also powers the lamp on.
            s.is_on = True
            # Symphony lamps commit one long frame per state round trip; the query
            # also confirms the colour. Standard lamps don't echo colours back.
            # _apply_state only overwrites the colour when the reply carries it.
            await asyncio.sleep(0.1)
            await self._query_state()
        self._fire_callbacks()

    async def set_segments(self, colors: list[tuple[float, float, float]]) -> None:
        """Paint individual segments (symphony lamps only)."""
        if self.family is not p.Family.SYMPHONY:
            raise ValueError("per-segment colours need a symphony (IOTBT) lamp")
        async with self._op_lock:
            await self._ensure_connected()
            await self._probe()
            count = self.segment_count
            padded = (list(colors) * ((count // max(len(colors), 1)) + 1))[:count]
            await self._write(p.color_segments(padded))
            await asyncio.sleep(0.1)
            await self._query_state()
        self._fire_callbacks()

    async def send_raw(self, payload: bytes, cmd_id: int = p.CMD_ID_COMMAND) -> bytes | None:
        """Send a raw inner command and return the next reply (for protocol research)."""
        async with self._op_lock:
            return await self._request(p.Command(payload, cmd_id), lambda _d: True)
