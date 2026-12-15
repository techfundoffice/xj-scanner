# 2023 Ram 1500 TRX

This is the second vehicle in the scanner. The 1991–95 Jeep path is unchanged and still uses the under-hood 6-cavity plug. The TRX does not. It uses the OBD-II connector under the dash, the round 16-pin port, on ISO 15765-4 (11-bit CAN, 500 kbit/s).

The profile is a stock-shaped 6.2L supercharged Hemi. Stock output is rated 702 hp. Horsepower is not an OBD reading, so a tune does not show up as a number here.

## What the Secure Gateway allows

2018 and newer Ram, Jeep, Dodge, and Chrysler vehicles put a Secure Gateway between the OBD port and the powertrain bus. A generic adapter can still read the standard services the gateway is required to pass:

| Service | What it is | This tool |
|---|---|---|
| Mode 01 | Live data (SAE J1979 PIDs) | read |
| Mode 03 | Stored fault codes | read |
| Mode 07 | Pending fault codes | read |
| Mode 0A | Permanent fault codes | read |
| Mode 02, 06, 09 | Freeze frame, onboard tests, VIN | raw send only, still a read |

Clearing codes (Mode 04), actuator tests (Mode 08), and manufacturer-enhanced commands are dropped by the gateway unless the scan tool authenticates. AutoAuth is Stellantis' paid login for that. This project does not implement AutoAuth, and it does not describe how to bypass the gateway. If you ask it to clear codes, it explains the limit and sends nothing.

Transmission fluid temperature is not a standard Mode 01 PID. Enhanced transmission data sits behind the gateway, and this tool does not invent an address for it. Engine oil temperature (PID `5C`) is the standard temperature that is available, and only when the truck answers it.

## PIDs it knows

Every address below is a published SAE J1979 Mode 01 PID. Formulas are the SAE ones. `100` is not a PID: the program reads manifold pressure (`0B`) and barometric pressure (`33`) and subtracts, then converts kPa to psi. PID `0B` saturates at 255 kPa (about 22 psi of boost at sea level). There is no second, wider MAP PID in this tool, because the public formula for PID `87` is not filled in well enough to ship.

| PID | Reading |
|---|---|
| `0C` | Engine speed (rpm) |
| `0D` | Vehicle speed, converted from km/h to mph |
| `05` | Coolant temperature |
| `0F` | Intake air temperature |
| `04` | Calculated engine load |
| `11` | Throttle position |
| `0B` | Intake manifold absolute pressure (kPa) |
| `33` | Barometric pressure (kPa) |
| `100` | Boost, MAP minus baro, in psi. Negative means vacuum |
| `0E` | Timing advance |
| `06` `07` | Short and long fuel trim, bank 1, percent |
| `08` `09` | Short and long fuel trim, bank 2, percent |
| `24` | Bank 1 sensor 1 wideband lambda |
| `26` | Bank 2 sensor 1 wideband lambda (SAE sensor 3) |
| `14` `16` | Narrowband-style O2 voltage, same two sensors, off by default |
| `2F` | Fuel level |
| `42` | Control-module voltage |
| `5C` | Engine oil temperature, off by default |
| `46` | Ambient air temperature, off by default |
| `10` | Mass air flow, off by default. Many of these engines do not answer it |

Fuel trim here really is a percent. That is not true of the 1994 Jeep, whose trim is counts from 128. The log tools look at the column name and keep the two scales apart.

Wideband lambda near 1.0 is stoich. Under boost the demo (and a real pull) goes richer, down around 0.86. If the truck does not answer `24` or `26`, uncheck them and turn on the voltage PIDs.

## Hardware

Use one adapter, not both at once.

### ELM327 or STN USB (the simpler one)

An ELM327-compatible USB adapter, or an STN-based one such as OBDLink, plugs straight into the OBD port. The laptop program speaks the AT command set and forces protocol 6, which is ISO 15765-4 CAN, 11-bit, 500 kbit/s.

Many cheap Bluetooth clones are noisy, and a few are electrically rude. A USB adapter avoids the pairing step. If you already have a Bluetooth one, pair it in the operating system so it shows up as a serial port (`/dev/rfcomm0` on Linux, a COM port on Windows) and pass that port.

```sh
.venv/bin/python pc/xj_scan.py --vehicle trx --cli /dev/ttyUSB0
.venv/bin/python pc/xj_scan.py --vehicle trx --cli auto --adapter elm
```

`auto` skips built-in ports such as `/dev/ttyS0` and probes USB serial ports at 115200 and 38400.

### Arduino Nano + MCP2515

This is the path that reuses the Nano from the Jeep setup. Add a CAN module (the common blue MCP2515 + TJA1050 board) and an OBD-II pigtail.

| Nano | Module |
|---|---|
| D13 | SCK |
| D12 | SO / MISO |
| D11 | SI / MOSI |
| D10 | CS |
| 5V | VCC |
| GND | GND |

INT is not used. The sketch polls.

| Module | OBD-II pin |
|---|---|
| CANH | 6 |
| CANL | 14 |
| GND | 5 (signal ground) |

**Do not connect OBD pin 16.** That pin is battery 12 V. The module runs on the Nano's 5 V, and the Nano runs from USB. Pin 16 onto VCC will damage the module.

Open the module's 120 Ω jumper. The truck already has two terminators on the bus. A third one changes the bus.

The sketch assumes an 8 MHz crystal, which is what is printed on most of these boards. If the crystal says 16.000, pass `--can-clock 16` or pick "Nano + CAN (16 MHz)" in the window. Bit timing is the 500 kbit/s table from Cory Fowler's MCP_CAN library.

```sh
arduino-cli compile --upload -p /dev/ttyUSB0 --fqbn arduino:avr:nano:cpu=atmega328old arduino/trx_can
.venv/bin/python pc/xj_scan.py --vehicle trx --cli auto --adapter can
```

The bridge prints `TRXCAN 1.0 OK 8MHz` when the chip starts. `FAIL` means SPI wiring, power, or the wrong crystal.

### Bluetooth adapters

Any ELM327-compatible Bluetooth adapter works. There are two Bluetooth flavors: classic SPP (Serial Port Profile) and BLE (Bluetooth Low Energy). Both appear as adapters to this tool, through different address formats.

**Adapter compatibility notes.** Many cheap adapters (especially the red "ELM327 v2.1" clones) have firmware bugs that cause CAN protocol detection to fail. OBDLink MX+, Vgate iCar Pro, and Carista are known-good choices. The free `--scan-bt` flag lists what your OS can see without opening any connection.

```sh
.venv/bin/python pc/xj_scan.py --scan-bt          # classic Bluetooth (fast)
.venv/bin/python pc/xj_scan.py --scan-bt --scan-ble  # classic + BLE scan (~8 s, needs bleak)
```

#### Linux

Classic Bluetooth SPP adapters show up as `bt:<MAC>` once paired:

```sh
bluetoothctl scan on            # wait for the adapter to appear, then Ctrl+C
bluetoothctl pair AA:BB:CC:DD:EE:FF
bluetoothctl trust AA:BB:CC:DD:EE:FF
.venv/bin/python pc/xj_scan.py --vehicle trx --cli bt:AA:BB:CC:DD:EE:FF
```

Alternatively, bind the adapter to an rfcomm device first:

```sh
sudo rfcomm bind 0 AA:BB:CC:DD:EE:FF 1
.venv/bin/python pc/xj_scan.py --vehicle trx --cli /dev/rfcomm0
```

BLE adapters (Vgate iCar Pro BLE, OBDLink CX) need the optional `bleak` package:

```sh
.venv/bin/pip install bleak>=0.21
.venv/bin/python pc/xj_scan.py --vehicle trx --cli ble:AA:BB:CC:DD:EE:FF
# or by name substring:
.venv/bin/python pc/xj_scan.py --vehicle trx --cli "ble:iCar Pro"
```

#### Windows

Pair the adapter in **Settings → Bluetooth & devices → Add device**. Windows creates an outgoing COM port. Find it in **Device Manager → Ports (COM & LPT)**:

```sh
.venv/bin/python pc/xj_scan.py --vehicle trx --cli COM5
# or if your Python is 3.9+ with AF_BLUETOOTH support:
.venv/bin/python pc/xj_scan.py --vehicle trx --cli bt:AA:BB:CC:DD:EE:FF
```

BLE on Windows (10 build 1709+):

```sh
.venv/bin/pip install bleak>=0.21
.venv/bin/python pc/xj_scan.py --vehicle trx --cli ble:AA:BB:CC:DD:EE:FF
```

#### macOS

macOS Python does not expose `AF_BLUETOOTH` RFCOMM sockets. Pair the adapter in **System Settings → Bluetooth**, then use the `/dev/cu.*` port it creates:

```sh
ls /dev/cu.*Bluetooth* /dev/cu.*OBD* 2>/dev/null    # find the port name
.venv/bin/python pc/xj_scan.py --vehicle trx --cli /dev/cu.OBDII
```

BLE adapters work on macOS via bleak:

```sh
.venv/bin/pip install bleak>=0.21
.venv/bin/python pc/xj_scan.py --vehicle trx --cli ble:AA:BB:CC:DD:EE:FF
```

#### Classic vs BLE — which one do you have?

| Classic (SPP) | BLE |
|---|---|
| Looks like a serial port after pairing | Needs `bleak`; use `ble:` prefix |
| Faster, lower latency | Works on macOS without a COM port |
| `bt:` prefix, or use the `/dev/rfcomm` / COM port | `ble:` prefix or name substring |
| Most ELM327 sticks and OBDLink MX | Vgate iCar Pro BLE, OBDLink CX |

If you are unsure, run `--scan-bt --scan-ble`. Classic adapters appear immediately; BLE takes ~8 seconds.

## Run it before the truck

```sh
.venv/bin/python pc/xj_scan.py --vehicle trx --cli DEMO --seconds 5
.venv/bin/python pc/xj_scan.py --vehicle trx --cli DEMO-CAN --codes
.venv/bin/python pc/xj_scan.py --vehicle trx          # window, DEMO already selected
.venv/bin/python tools/summarize.py pc/logs/trx_XXXX.csv
.venv/bin/python tools/drive_report.py pc/logs/trx_XXXX.csv
```

`DEMO` is the ELM-shaped simulator. `DEMO-CAN` is the same truck behind the Nano's text protocol, which is how the ISO-TP reassembly is checked. Both invent a pull, a cruise, and an idle, and both invent stored codes P0300 and P0171. The console says those codes are simulated.

Key on (engine running if you want rpm and O2 to mean something) for a real truck. Close any other program that has the serial port open.
