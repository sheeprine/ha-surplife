#!/usr/bin/env python3
"""Test a Surplife lamp from a computer, using the integration's own protocol code.

    pip install bleak bleak-retry-connector
    python tools/surplife_cli.py scan
    python tools/surplife_cli.py state  <address>
    python tools/surplife_cli.py on     <address>
    python tools/surplife_cli.py off    <address>
    python tools/surplife_cli.py color  <address> ff7a00 [brightness 1-100]
    python tools/surplife_cli.py raw    <address> <hex inner payload> [cmd_id hex, default 0b]

Add -v for protocol debug logs. --family symphony|standard forces the command family.
On macOS, <address> is the CoreBluetooth UUID printed by `scan`.
Close the Surplife app first: the lamp accepts a single connection.
"""

from __future__ import annotations

import argparse
import asyncio
import colorsys
import importlib.util
import logging
import sys
import types
from pathlib import Path

from bleak import BleakScanner

# Load protocol.py/device.py without importing the HA-dependent package __init__.
PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "surplife"
pkg = types.ModuleType("surplife")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["surplife"] = pkg
for mod in ("protocol", "device"):
    spec = importlib.util.spec_from_file_location(f"surplife.{mod}", PKG_DIR / f"{mod}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"surplife.{mod}"] = module
    spec.loader.exec_module(module)

from surplife import protocol as p  # noqa: E402
from surplife.device import SurplifeDevice  # noqa: E402


async def scan(show_all: bool) -> None:
    found = await BleakScanner.discover(timeout=8, return_adv=True)
    for dev, adv in sorted(found.values(), key=lambda x: -x[1].rssi):
        name = adv.local_name or dev.name or ""
        match = (
            name.startswith(p.LOCAL_NAME_PREFIXES)
            or p.SERVICE_UUID in adv.service_uuids
            or any(k in p.MANUFACTURER_ID_RANGE for k in adv.manufacturer_data)
        )
        if match or show_all:
            mfr = {hex(k): v.hex() for k, v in adv.manufacturer_data.items()}
            print(f"{'*' if match else ' '} {dev.address}  {name:<16} rssi {adv.rssi:>4}  {mfr}")


async def run(args: argparse.Namespace) -> None:
    ble_device = await BleakScanner.find_device_by_address(args.address, timeout=15)
    if ble_device is None:
        sys.exit(f"{args.address} not found")
    lamp = SurplifeDevice(ble_device, family=p.Family(args.family), idle_disconnect=0)
    try:
        state = await lamp.update()
        print(
            f"product={state.product_id} firmware={state.firmware} family={lamp.family} "
            f"segments={lamp.segment_count} power={'on' if state.is_on else 'off'} "
            f"hsb=({state.hue:.0f}, {state.saturation:.0f}, {state.brightness}) raw={state.last_raw}"
        )
        if args.cmd == "on":
            await lamp.set_power(True)
        elif args.cmd == "off":
            await lamp.set_power(False)
        elif args.cmd == "color":
            hx = args.value.lstrip("#")
            r, g, b = (int(hx[i : i + 2], 16) for i in (0, 2, 4))
            h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
            bright = int(args.extra) if args.extra else round(v * 100)
            await lamp.set_color(h * 360, s * 100, bright)
        elif args.cmd == "raw":
            cmd_id = int(args.extra, 16) if args.extra else p.CMD_ID_COMMAND
            reply = await lamp.send_raw(bytes.fromhex(args.value), cmd_id)
            print("reply:", reply.hex() if reply else None)
        if args.cmd != "state":
            await asyncio.sleep(0.3)
            print(f"now: power={'on' if lamp.state.is_on else 'off'} raw={lamp.state.last_raw}")
    finally:
        await lamp.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("cmd", choices=["scan", "state", "on", "off", "color", "raw"])
    parser.add_argument("address", nargs="?")
    parser.add_argument("value", nargs="?")
    parser.add_argument("extra", nargs="?")
    parser.add_argument("--family", default="auto", choices=[f.value for f in p.Family])
    parser.add_argument("--all", action="store_true", help="scan: list every device")
    parser.add_argument("-v", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.v else logging.WARNING)
    if not args.v:
        logging.getLogger("surplife").setLevel(logging.WARNING)
    if args.cmd == "scan":
        asyncio.run(scan(args.all))
        return
    if not args.address or (args.cmd in ("color", "raw") and not args.value):
        parser.error("missing arguments")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
