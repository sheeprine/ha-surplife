"""Surplife (ZENGGE MagicHome2) BLE protocol: framing, commands and state parsing.

This module has no Home Assistant dependency so it can be unit tested and reused by
the standalone ``tools/surplife_cli.py`` script.

Transport
---------
GATT service ``FFFF``; commands are written to ``FF01``, replies arrive as
notifications on ``FF02``. Every command is wrapped in an 8-byte header::

    [0] ctrl  [1] seq  [2..3] 80 00  [4..5] len (BE)  [6] len+1  [7] cmd_id  [8..] payload

A long payload is split into segments (ctrl bit 6 set). The first segment has
``[2..3] == 00 00`` and the *total* length in ``[4..5]``; later segments carry
``ctrl seq <index BE16, bit15 on last> <chunk len>`` and data.

Replies use the same framing. Some firmwares wrap the state as JSON:
``{"code":0,"payload":"EA81..."}``.

Lamp families
-------------
* ``symphony`` - addressable / segment lamps (IOTBT..., product 170 and friends).
  Colour via ``E1 03`` segment frames, power via ``switch_led_v3`` (``E0 01 ..``).
* ``standard`` - non-addressable lamps (IOTWF... / LEDnetWF... ring and floor lamps).
  Colour via ``3B A1``, power via ``71 23 0F``.

Both answer the ``EA 81 8A 8B`` state query with an ``EA 81`` frame whose bytes 3-4
are the product id and byte 6 the power state (0x23 on / 0x24 off).
"""

from __future__ import annotations

import colorsys
import json
from dataclasses import dataclass, field
from enum import StrEnum

SERVICE_UUID = "0000ffff-0000-1000-8000-00805f9b34fb"
WRITE_CHAR_UUID = "0000ff01-0000-1000-8000-00805f9b34fb"
NOTIFY_CHAR_UUID = "0000ff02-0000-1000-8000-00805f9b34fb"

LOCAL_NAME_PREFIXES = ("IOTBT", "IOTWF", "LEDnetWF")
# Zengge BLE adverts use manufacturer ids in this range.
MANUFACTURER_ID_RANGE = range(0x5A00, 0x5B00)

CMD_ID_QUERY = 0x0A
CMD_ID_COMMAND = 0x0B

POWER_ON = 0x23
POWER_OFF = 0x24

HEADER_LEN = 8
CONTINUATION_HEADER_LEN = 5
CTRL_SEGMENTED = 0x40
CTRL_TYPE_MASK = 0x0C
CTRL_TYPE_ACK = 0x08
LAST_SEGMENT = 0x8000

QUERY_STATE = bytes.fromhex("ea818a8b")
QUERY_STATE_LEGACY = bytes.fromhex("818a8b96")

# Products using the symphony (E1) protocol family, from the Surplife app's
# ble_devices.json (category hc3 + protocol symphonyE1 + state wifibleSymphony).
SYMPHONY_PRODUCTS = frozenset(
    {57, 69, 76, 83, 86, 170, 171, 175, 181, 182, 183, 184, 186, 187, 188}
)
# Products seen answering EA 81 that take the plain 3B A1 colour command.
STAR_PRODUCT = 2
DEFAULT_SEGMENTS = 20

# Symphony EA 81 field positions (confirmed on product 170 by state diffs).
POS_POWER = 6
POS_MODE = 7
POS_SUB_MODE = 8
POS_SPEED = 9
POS_HUE = 11
POS_SAT = 12
POS_BRIGHTNESS = 13
POS_WHITE_BRIGHTNESS = 15
MODE_COLOR = 0x24
MODE_WHITE_OR_EFFECT = 0x25
SUB_MODE_WHITE = 0x6F
SUB_MODE_REMOTE_COLOR = 0x6E


class Family(StrEnum):
    """Command family of a lamp."""

    AUTO = "auto"
    SYMPHONY = "symphony"
    STANDARD = "standard"


# --------------------------------------------------------------------------- utils


def clamp(value: float, low: int, high: int) -> int:
    return int(max(low, min(high, round(value))))


def checksum(data: bytes | bytearray) -> int:
    return sum(data) & 0xFF


def with_checksum(data: bytes) -> bytes:
    return data + bytes((checksum(data),))


def pack_hs(hue: float, saturation: float) -> tuple[int, int]:
    """Pack hue (0-360 deg) and saturation (0-100 %) into the 16-bit hs field."""
    packed = (clamp(hue, 0, 360) % 360) << 7 | clamp(saturation, 0, 100)
    return (packed >> 8) & 0xFF, packed & 0xFF


def unpack_hs(high: int, low: int) -> tuple[int, int]:
    packed = high << 8 | low
    return min(packed >> 7, 359), min(packed & 0x7F, 100)


def rgb_to_hs(red: int, green: int, blue: int) -> tuple[float, float]:
    h, s, _ = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
    return h * 360, s * 100


# ------------------------------------------------------------------------- framing


def wrap(payload: bytes, seq: int, cmd_id: int) -> bytes:
    """Wrap a payload in a single unsegmented frame."""
    if len(payload) > 0xFFFF:
        raise ValueError("payload too long")
    return (
        bytes((0x00, seq & 0xFF, 0x80, 0x00))
        + len(payload).to_bytes(2, "big")
        + bytes(((len(payload) + 1) & 0xFF, cmd_id))
        + payload
    )


def frame(payload: bytes, seq: int, cmd_id: int, max_len: int = 255) -> list[bytes]:
    """Frame a payload, segmenting it when it does not fit in ``max_len`` bytes."""
    if len(payload) + HEADER_LEN <= max_len:
        return [wrap(payload, seq, cmd_id)]
    if max_len <= HEADER_LEN + 1:
        raise ValueError("max_len too small")
    first = max_len - HEADER_LEN
    frames = [
        bytes((CTRL_SEGMENTED, seq & 0xFF, 0x00, 0x00))
        + len(payload).to_bytes(2, "big")
        + bytes((first + 1, cmd_id))
        + payload[:first]
    ]
    chunk_size = max_len - CONTINUATION_HEADER_LEN
    offset, index = first, 1
    while offset < len(payload):
        chunk = payload[offset : offset + chunk_size]
        offset += len(chunk)
        marker = index | (LAST_SEGMENT if offset >= len(payload) else 0)
        frames.append(
            bytes((CTRL_SEGMENTED, seq & 0xFF))
            + marker.to_bytes(2, "big")
            + bytes((len(chunk),))
            + chunk
        )
        index += 1
    return frames


class Reassembler:
    """Turn a stream of FF02 notifications into complete reply payloads."""

    def __init__(self) -> None:
        self._seq: int | None = None
        self._total = 0
        self._next = 0
        self._buf = bytearray()

    def reset(self) -> None:
        self._seq = None
        self._buf.clear()

    def feed(self, data: bytes) -> bytes | None:
        """Feed one notification; return a payload once one is complete."""
        if len(data) < CONTINUATION_HEADER_LEN:
            return None
        ctrl, seq = data[0], data[1]
        if ctrl & CTRL_TYPE_MASK == CTRL_TYPE_ACK:
            return None
        if ctrl & CTRL_SEGMENTED:
            marker = int.from_bytes(data[2:4], "big")
            if marker == 0 and len(data) >= HEADER_LEN:
                self._seq = seq
                self._total = int.from_bytes(data[4:6], "big")
                self._next = 1
                self._buf = bytearray(data[HEADER_LEN : HEADER_LEN + data[6] - 1])
            elif self._seq == seq and (marker & 0x7FFF) == self._next:
                self._buf += data[CONTINUATION_HEADER_LEN : CONTINUATION_HEADER_LEN + data[4]]
                self._next += 1
            else:
                self.reset()
                return None
            if len(self._buf) >= self._total or (marker & LAST_SEGMENT):
                out = bytes(self._buf[: self._total])
                self.reset()
                return out
            return None
        if len(data) >= HEADER_LEN and data[2:4] == b"\x80\x00":
            length = int.from_bytes(data[4:6], "big")
            return bytes(data[HEADER_LEN : HEADER_LEN + length])
        # Unframed reply (some firmwares answer raw).
        return bytes(data)


def decode_payload(payload: bytes) -> bytes:
    """Unwrap a JSON ``{"payload": "<hex>"}`` reply into raw bytes."""
    stripped = payload.strip(b"\x00")
    if stripped[:1] == b"{":
        try:
            doc = json.loads(stripped.decode())
            hexstr = doc.get("payload") if isinstance(doc, dict) else None
            if isinstance(hexstr, str):
                return bytes.fromhex(hexstr.replace(" ", ""))
        except (ValueError, UnicodeDecodeError):
            pass
    return payload


# ------------------------------------------------------------------------ commands


@dataclass(frozen=True, slots=True)
class Command:
    """An inner command and the transport cmd_id it is sent with."""

    payload: bytes
    cmd_id: int = CMD_ID_COMMAND


def query_state() -> Command:
    return Command(QUERY_STATE, CMD_ID_QUERY)


def query_state_legacy() -> Command:
    return Command(QUERY_STATE_LEGACY, CMD_ID_QUERY)


def query_symphony_config() -> Command:
    """``get_symp_config_v2``: asks for pixel and segment counts."""
    return Command(with_checksum(bytes.fromhex("631221f0")), CMD_ID_QUERY)


def power_switch_v3(on: bool) -> Command:
    """App ``switch_led_v3``: ``E0 01 00 3B {open} 00x5 {gradient:3} {delay:2}``."""
    return Command(bytes((0xE0, 0x01, 0x00, 0x3B, POWER_ON if on else POWER_OFF)) + bytes(10))


def power_switch_v2(on: bool) -> Command:
    """App ``switch_led_v2``: ``3B {open} 00x5 {gradient:3} {delay:2}`` + checksum."""
    return Command(with_checksum(bytes((0x3B, POWER_ON if on else POWER_OFF)) + bytes(10)))


def power_classic(on: bool) -> Command:
    """Classic MagicHome power: ``71 {open} 0F`` + checksum."""
    return Command(with_checksum(bytes((0x71, POWER_ON if on else POWER_OFF, 0x0F))))


POWER_FORMS = {
    "switch_v3": power_switch_v3,
    "switch_v2": power_switch_v2,
    "classic": power_classic,
}
POWER_ORDER = {
    Family.SYMPHONY: ("switch_v3", "switch_v2", "classic"),
    Family.STANDARD: ("classic", "switch_v3", "switch_v2"),
}


def color_3b(hue: float, saturation: float, brightness: float) -> Command:
    """``3B A1 <hs hi> <hs lo> <value 1-100> 00x8``: plain HSV colour."""
    hi, lo = pack_hs(hue, saturation)
    return Command(bytes((0x3B, 0xA1, hi, lo, clamp(brightness, 1, 100))) + bytes(8))


def color_segments(colors: list[tuple[float, float, float]]) -> Command:
    """Symphony ``E1 03``: one ``A1 <hs hi> <hs lo> <value>`` record per segment.

    ``colors`` holds (hue 0-360, saturation 0-100, brightness 0-100) tuples.
    Unlike ``3B A1`` this also updates the lamp's stored EA 81 state.
    """
    count = len(colors)
    if not 1 <= count <= 255:
        raise ValueError("1-255 segments supported")
    out = bytearray((0xE1, 0x03, 0x00, count, 0x00, 0x00, count))
    for hue, sat, bright in colors:
        hi, lo = pack_hs(hue, sat)
        out += bytes((0xA1, hi, lo, clamp(bright, 1, 100)))
    return Command(bytes(out))


def white_3b(brightness: float, cct: float = 50) -> Command:
    """``temp_value_v2``: ``3B B1 00 00 00 {cct} {bright} 00 00 1E 00 00`` + cs."""
    payload = bytes(
        (0x3B, 0xB1, 0, 0, 0, clamp(cct, 0, 100), clamp(brightness, 1, 100), 0, 0, 0x1E, 0, 0)
    )
    return Command(with_checksum(payload))


# --------------------------------------------------------------------------- state


@dataclass(slots=True)
class LampState:
    """Normalised lamp state decoded from a reply."""

    power: bool | None = None
    product_id: int | None = None
    firmware: int | None = None
    mode: int | None = None
    sub_mode: int | None = None
    hue: int | None = None
    saturation: int | None = None
    brightness: int | None = None  # 0-100
    color_reliable: bool = False
    raw: bytes = b""
    extra: dict[str, int] = field(default_factory=dict)

    @property
    def family(self) -> Family:
        return family_for_product(self.product_id)


def family_for_product(product_id: int | None) -> Family:
    if product_id is None:
        return Family.STANDARD
    if (product_id & 0xFF) in SYMPHONY_PRODUCTS and product_id <= 0xFF:
        return Family.SYMPHONY
    return Family.STANDARD


def parse_state(payload: bytes) -> LampState | None:
    """Parse an EA 81 or classic 81 state reply. Returns None for anything else."""
    data = decode_payload(payload)
    if len(data) >= 14 and data[0] == 0xEA and data[1] == 0x81:
        product = int.from_bytes(data[3:5], "big")
        state = LampState(
            power=data[POS_POWER] == POWER_ON,
            product_id=product,
            firmware=data[5],
            mode=data[POS_MODE],
            sub_mode=data[POS_SUB_MODE],
            raw=data,
        )
        if family_for_product(product) is Family.SYMPHONY or (product & 0xFF) == STAR_PRODUCT:
            hue, sat = unpack_hs(data[POS_HUE], data[POS_SAT])
            white = data[POS_MODE] == MODE_WHITE_OR_EFFECT and data[POS_SUB_MODE] == SUB_MODE_WHITE
            if white and len(data) > POS_WHITE_BRIGHTNESS:
                state.hue, state.saturation = 0, 0
                state.brightness = min(data[POS_WHITE_BRIGHTNESS], 100)
                state.color_reliable = True
            else:
                state.hue, state.saturation = hue, sat
                state.brightness = min(data[POS_BRIGHTNESS], 100)
                # Outside colour mode the colour bytes hold the last BLE colour.
                state.color_reliable = data[POS_MODE] == MODE_COLOR
        else:
            # Standard lamps don't echo BLE colours back; only power/mode are useful.
            state.extra = {"effect": data[POS_SUB_MODE], "speed": data[POS_SPEED]}
        return state
    if len(data) == 14 and data[0] == 0x81 and checksum(data[:-1]) == data[-1]:
        red, green, blue = data[6], data[7], data[8]
        hue, sat = rgb_to_hs(red, green, blue)
        return LampState(
            power=data[2] == POWER_ON,
            product_id=data[1],
            firmware=data[10],
            mode=data[3],
            hue=round(hue),
            saturation=round(sat),
            brightness=round(max(red, green, blue) * 100 / 255),
            color_reliable=data[3] == 0x61,
            raw=data,
        )
    return None


def parse_symphony_config(payload: bytes) -> dict[str, int] | None:
    """Parse a ``get_symp_config_v2`` reply: ``[type] 63 pts:2 part:2 ic sort music:2 cs``."""
    data = decode_payload(payload)
    for start in (0, 1):
        if len(data) >= start + 9 and data[start] == 0x63:
            body = data[start:]
            points = int.from_bytes(body[1:3], "big")
            segments = int.from_bytes(body[3:5], "big")
            if 0 < segments <= 255 and 0 < points <= 4096:
                return {
                    "points": points,
                    "segments": segments,
                    "ic_type": body[5],
                    "color_order": body[6],
                }
    return None
