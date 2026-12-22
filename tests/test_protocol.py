"""Unit tests for the pure protocol module (golden bytes from public captures)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "custom_components" / "surplife" / "protocol.py"
_spec = importlib.util.spec_from_file_location("surplife_protocol", _PATH)
p = importlib.util.module_from_spec(_spec)
sys.modules["surplife_protocol"] = p
_spec.loader.exec_module(p)

# DX23012 (product 170) state after setting blue at 40 % with E1 03.
DX_STATE = bytes.fromhex("ea810100aa0923240150f0786428006405001dffffffff01000000")


def test_classic_power_matches_capture() -> None:
    assert p.power_classic(True).payload == bytes.fromhex("71230fa3")
    assert p.power_classic(False).payload == bytes.fromhex("71240fa4")


def test_wrap_header() -> None:
    framed = p.wrap(bytes.fromhex("71230fa3"), 1, p.CMD_ID_COMMAND)
    assert framed == bytes.fromhex("0001800000040 50b71230fa3".replace(" ", ""))


def test_switch_v3_layout() -> None:
    cmd = p.power_switch_v3(True)
    assert cmd.payload == bytes.fromhex("e001003b23") + bytes(10)
    assert cmd.cmd_id == 0x0B


def test_segments_blue_40() -> None:
    cmd = p.color_segments([(240, 100, 40)] * 20)
    assert cmd.payload[:7] == bytes.fromhex("e1030014000014")
    assert cmd.payload[7:] == bytes.fromhex("a1786428") * 20
    assert len(p.wrap(cmd.payload, 1, cmd.cmd_id)) == 95


def test_color_3b_matches_ring_lamp_encoding() -> None:
    # Ring lamps document "3b a1 <hue/2> <sat> <val>" - same as packed hs for even hues.
    cmd = p.color_3b(30, 100, 80)
    assert cmd.payload == bytes((0x3B, 0xA1, 15, 100, 80)) + bytes(8)


def test_pack_roundtrip() -> None:
    for hue in (0, 1, 120, 241, 359):
        for sat in (0, 37, 100):
            assert p.unpack_hs(*p.pack_hs(hue, sat)) == (hue, sat)


def test_parse_symphony_state() -> None:
    state = p.parse_state(DX_STATE)
    assert state is not None
    assert state.power is True
    assert state.product_id == 170
    assert state.family is p.Family.SYMPHONY
    assert (state.hue, state.saturation, state.brightness) == (240, 100, 40)
    assert state.color_reliable


def test_parse_wrapped_json_state_standard_lamp() -> None:
    inner = "EA8104007709232 56E32F0B40000000000000000".replace(" ", "")
    payload = json.dumps({"code": 0, "payload": inner}).encode()
    notification = p.wrap(payload, 3, 0x0A)
    reassembler = p.Reassembler()
    reply = reassembler.feed(notification)
    state = p.parse_state(reply)
    assert state is not None
    assert state.product_id == 0x77
    assert state.family is p.Family.STANDARD
    assert state.power is True
    assert state.extra["effect"] == 0x6E
    assert not state.color_reliable


def test_parse_power_off() -> None:
    off = bytearray(DX_STATE)
    off[6] = p.POWER_OFF
    assert p.parse_state(bytes(off)).power is False


def test_parse_classic_81() -> None:
    body = bytes((0x81, 0x33, 0x23, 0x61, 0x00, 0x10, 0xFF, 0x00, 0x00, 0x00, 0x05, 0x00, 0xF0))
    state = p.parse_state(body + bytes((p.checksum(body),)))
    assert state is not None and state.power and state.hue == 0 and state.saturation == 100


def test_parse_rejects_noise() -> None:
    assert p.parse_state(b"\x01\x02\x03") is None
    assert p.parse_state(b"") is None


@pytest.mark.parametrize("size", [8, 50, 200, 600])
def test_segmentation_roundtrip(size: int) -> None:
    payload = bytes(range(256)) * 3
    payload = payload[:size]
    frames = p.frame(payload, 9, 0x0B, max_len=40)
    assert all(len(f) <= 40 for f in frames)
    reassembler = p.Reassembler()
    out = [r for f in frames if (r := reassembler.feed(f)) is not None]
    assert out == [payload]


def test_ack_frames_ignored() -> None:
    assert p.Reassembler().feed(bytes((0x08, 1, 0x80, 0, 0, 0, 1, 0x0B))) is None


def test_symphony_config_parse() -> None:
    body = bytes((0x00, 0x63, 0x00, 0x1D, 0x00, 0x14, 0x03, 0x02, 0x00, 0x14))
    cfg = p.parse_symphony_config(body + bytes((p.checksum(body),)))
    assert cfg == {"points": 29, "segments": 20, "ic_type": 3, "color_order": 2}


def test_white_checksum() -> None:
    cmd = p.white_3b(50, 0)
    assert cmd.payload[-1] == p.checksum(cmd.payload[:-1])
    assert cmd.payload[:2] == b"\x3b\xb1"
