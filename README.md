# Surplife BLE Lamp for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![Validate](https://github.com/sheeprine/ha-surplife/actions/workflows/validate.yml/badge.svg)](https://github.com/sheeprine/ha-surplife/actions/workflows/validate.yml)
[![Tests](https://github.com/sheeprine/ha-surplife/actions/workflows/tests.yml/badge.svg)](https://github.com/sheeprine/ha-surplife/actions/workflows/tests.yml)

Local Bluetooth control of lamps sold with the **Surplife** app (ZENGGE / MagicHome2
firmware), for example the **VASAGLE LFL025** LED floor lamp. No cloud, no account.

## Features

- Auto-discovery of lamps advertising as `IOTBT…`, `IOTWF…` or `LEDnetWF…`
- On / off, colour (HS), brightness, with state read back from the lamp
- Pushed updates when the lamp reports a change (e.g. from the IR remote)
- `surplife.set_segments` action to paint individual segments (addressable lamps)
- Releases the Bluetooth link when idle, so the Surplife phone app can still connect
- Works with local adapters and ESPHome Bluetooth proxies
- Diagnostics download containing the raw state frame (helps support new models)

## Installation

1. Install the integration:
   - **HACS (recommended):** HACS → ⋮ → **Custom repositories**, add
     `https://github.com/sheeprine/ha-surplife` with type **Integration**, then
     search for **Surplife BLE Lamp** and download it. Or click:

     [![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=sheeprine&repository=ha-surplife&category=integration)
   - **Manual:** download `surplife.zip` from the
     [latest release](https://github.com/sheeprine/ha-surplife/releases/latest) and
     extract it into `config/custom_components/surplife/`.
2. Restart Home Assistant.
3. **Close the Surplife app** (or turn off Bluetooth on your phone): the lamp accepts
   only one connection.
4. The lamp should appear under **Settings → Devices & services → Discovered**. If not,
   click **Add integration → Surplife BLE Lamp** and choose it from the list.

## Options

| Option | Default | Meaning |
| --- | --- | --- |
| Protocol family | Auto | `symphony` = addressable/segment lamps (E1 commands), `standard` = plain RGB lamps (3B A1 / 71 commands). Auto picks from the product id the lamp reports. |
| Segment count | 0 (ask lamp) | Number of segments painted by colour commands on symphony lamps. |
| Disconnect after idle | 30 s | 0 keeps the connection open (faster, but blocks the phone app). |
| Poll interval | 60 s | 0 disables polling (state then only updates after commands / pushes). |

## Segment example

```yaml
action: surplife.set_segments
target:
  entity_id: light.iotbt144_ee_ff
data:
  colors: [[255, 0, 0], [255, 128, 0], [0, 0, 255]]
```

## Testing your lamp from a computer

`tools/surplife_cli.py` uses the integration's own protocol code:

```bash
pip install bleak bleak-retry-connector
python tools/surplife_cli.py scan                     # '*' marks likely Surplife lamps
python tools/surplife_cli.py state <address>
python tools/surplife_cli.py on <address>
python tools/surplife_cli.py color <address> ff0000 60
python tools/surplife_cli.py -v raw <address> ea818a8b 0a   # send a raw command
```

On macOS the address is a CoreBluetooth UUID rather than a MAC.

## Protocol summary

GATT service `FFFF`: write `FF01`, notify `FF02`. Commands are wrapped as
`00 <seq> 80 00 <len:2> <len+1> <cmd_id> <payload>` (`cmd_id` 0x0A = query, 0x0B = command).

| Function | Payload |
| --- | --- |
| State query | `EA 81 8A 8B` → `EA 81 …` reply (byte 6: `23` on / `24` off, bytes 3-4: product id) |
| Power (symphony) | `E0 01 00 3B 23/24 00×10` |
| Power (standard) | `71 23/24 0F <cs>` |
| Colour (symphony) | `E1 03 00 N 00 00 N` + N × `A1 <hs hi> <hs lo> <bright>` |
| Colour (standard) | `3B A1 <hs hi> <hs lo> <bright> 00×8` |

`hs` packs hue (0-359) and saturation (0-100) as `hue << 7 | sat`.

The protocol is based on the public reverse-engineering work in
[NathanBland/ha-surplife-ble](https://github.com/NathanBland/ha-surplife-ble),
[ArthurPierce23/surplife-ble](https://github.com/ArthurPierce23/surplife-ble) and
[8none1/zengge_lednetwf](https://github.com/8none1/zengge_lednetwf).

## Known limitations

- Built-in effects and scenes are not exposed yet: their byte layout hasn't been
  confirmed.
- Standard (non-addressable) lamps don't report colours set over Bluetooth, so
  Home Assistant shows the last colour it set.

## Development

```bash
pip install pytest-homeassistant-custom-component
pytest tests tests_ha
```
