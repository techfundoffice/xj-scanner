# xj-scanner

Read the engine computer of a 1991–95 Jeep from a laptop, and let an AI agent do the reading. The same program also reads a **2023 Ram 1500 TRX** over the standard OBD-II port. The Jeep instructions below are unchanged; the TRX is [its own section](#2023-ram-1500-trx).

Three wires go from the diagnostic plug under the hood to a $3 Arduino Nano. The Nano plugs into your laptop over USB. From there Claude Code, Codex or any coding agent can read fault codes and live engine data, log a drive, and run the computer's built-in tests.

It was built and tested on one car: a **1994 Jeep Cherokee XJ, 4.0L, engine computer 56030117**. Other 1991–95 Chrysler/Jeep computers of this family (SBEC, OBD1) should be close, but measure your own plug before you connect anything.

![Wiring: Nano D10, D11 and GND to cavities 4, 3 and 2 of the diagnostic plug](docs/img/wiring.svg)

## The easy way

1. Clone this repo and open it in Claude Code, Codex or another coding agent.
2. Say: **"Help me hook this up to my Jeep."**

The agent reads [AGENTS.md](AGENTS.md) and walks you through it one step at a time: the software, the breadboard, finding the right holes in the plug with a meter, and the first reading. Ask it to explain anything in simpler words.

## What you need (about $15)

- Arduino Nano clone (5 V, USB-C or mini-USB) and its cable
- Small breadboard and a few jumper wires
- Three wires long enough to reach from the plug to where the laptop sits
- Three 1/4" male spade terminals (they push into the plug)
- A multimeter

## The one thing to get right

**Cavity 6 is 12 volts with the key on. Never connect anything to it.** On the test car its wire is the same black/white as the ground wire, so don't go by color. Check every cavity with a meter first; [docs/connector.md](docs/connector.md) has the measurements to expect.

<img src="docs/img/plug.jpg" width="360" alt="The diagnostic plug with its six cavities numbered down each column">

## Doing it by hand

This runs offline. The only Python package is `pyserial`. `DEMO` is a simulated 1994 4.0L, so the laptop side can be proven before the Arduino or the car is connected.

On Debian or Ubuntu, install the venv module first. The window also needs Tk:

```sh
sudo apt install python3-venv python3-tk
```

Then, from the repo root:

```sh
python3 -m venv .venv && .venv/bin/pip install -r pc/requirements.txt

.venv/bin/python pc/xj_scan.py --vehicle xj --cli DEMO --seconds 5   # simulated Jeep, then it stops
.venv/bin/python pc/xj_scan.py --vehicle xj             # the window: pick DEMO, Connect, Start live data
```

Logs land in `pc/logs/` (gitignored). Summarize one with:

```sh
.venv/bin/python tools/summarize.py pc/logs/xj_XXXX.csv
```

Fuel trim in those logs is **counts from 128**, not a percent. 128 (logged as 0) means no correction. See [docs/parameters.md](docs/parameters.md).

Flash the Nano only when you are ready to wire it. On macOS:

```sh
brew install arduino-cli && arduino-cli core install arduino:avr
arduino-cli compile --upload -p /dev/cu.usbserial-XXXX --fqbn arduino:avr:nano:cpu=atmega328old arduino/xj_bridge
```

On Linux, install [Arduino CLI](https://arduino.github.io/arduino-cli/installation/), run the same `core install`, and pass the port the Nano actually shows (often `/dev/ttyUSB0` on a CH340 clone). Close the Arduino Serial Monitor before the scanner, or the port is busy.

```sh
.venv/bin/python pc/xj_scan.py --vehicle xj --cli auto   # key ON: fault codes, then live data logged to pc/logs/
```

`auto` finds the Nano. Wiring, the breadboard layout and troubleshooting are in [docs/](docs/).

## Installing as a package (pipx / pip)

If you want `xj-scan` and friends on your PATH without managing a venv yourself, install the package directly from the repo.

### Linux and macOS

```sh
# Option A: pipx (recommended — keeps it isolated)
pipx install git+https://github.com/techfundoffice/xj-scanner   # or a local checkout: pipx install path/to/xj-scanner

# Option B: pip into a venv you manage
python3 -m venv ~/.local/xj-scanner
~/.local/xj-scanner/bin/pip install git+https://github.com/techfundoffice/xj-scanner
```

On Debian/Ubuntu the GUI window also needs Tk. If you plan to use the window (not just `--cli`):

```sh
sudo apt install python3-tk
```

On Linux the serial port belongs to the `dialout` group. Add yourself once and log out:

```sh
sudo usermod -aG dialout "$USER"
```

After installing you get four commands:

| Command | Does |
|---|---|
| `xj-scan` | Jeep scanner (window or `--cli`) |
| `xj-scan-trx` | Same as `xj-scan --vehicle trx` |
| `xj-summarize` | Timeline summary of a CSV log |
| `xj-drive-report` | Speed-band breakdown of a drive log |

Logs go to `~/.local/share/xj-scan/logs/` (Linux), `~/Library/Application Support/xj-scan/logs/` (macOS), or `%LOCALAPPDATA%\xj-scan\logs\` (Windows) when installed. When running from a repo checkout they still go to `pc/logs/` as before.

#### Desktop shortcuts

```sh
xj-scan --install-shortcut     # creates .desktop files (Linux) or .command files (macOS)
xj-scan --uninstall-shortcut   # removes them
```

On Linux the launchers appear in `~/.local/share/applications/` and on the Desktop if that folder exists. On macOS they go to `~/Applications/` as `.command` files; right-click → Open to bypass Gatekeeper on first launch.

### Windows

```sh
# In PowerShell, inside the repo:
pip install .
# or:
pipx install .
```

```powershell
xj-scan --install-shortcut   # adds .lnk files to Start Menu → XJ Scan
```

Windows Defender SmartScreen will warn about an unsigned executable on first run. Click "More info" → "Run anyway".

### Pre-built binaries

Each tagged release on GitHub includes a single-file executable for Linux, macOS and Windows — no Python needed.

| Platform | File |
|---|---|
| Linux (x86_64) | `xj-scan-linux.tar.gz` |
| macOS | `xj-scan-macos.tar.gz` |
| Windows | `xj-scan-windows.zip` |

Download, unpack, and run:

```sh
# Linux / macOS
tar xzf xj-scan-linux.tar.gz
./xj-scan --cli DEMO --seconds 5     # prove it works
./xj-scan --vehicle trx --cli DEMO --seconds 5
```

```powershell
# Windows
Expand-Archive xj-scan-windows.zip
.\xj-scan.exe --cli DEMO --seconds 5
```

macOS: on first launch, right-click → Open to bypass Gatekeeper for unsigned apps.

## 2023 Ram 1500 TRX

A 6.2L supercharged Hemi, read through the 16-pin OBD-II connector under the dash. This is not the under-hood Jeep plug. Do not run the Jeep wiring to a TRX.

The truck's Secure Gateway passes standard reads and blocks writes. Live data (Mode 01), stored codes (Mode 03), pending codes (Mode 07), and permanent codes (Mode 0A) are what this profile requests. Clearing codes, actuator tests, and enhanced commands are refused in software and are not sent. Transmission temperature is not a standard PID, so it is not invented here. Horsepower is not an OBD reading (the stock rating is 702 hp). Details, the PID list, and both wiring options are in [docs/trx.md](docs/trx.md).

Prove the laptop side with no adapter and no truck:

```sh
.venv/bin/python pc/xj_scan.py --vehicle trx --cli DEMO --seconds 5
.venv/bin/python pc/xj_scan.py --vehicle trx            # window: DEMO, Connect, Start live data
.venv/bin/python tools/summarize.py pc/logs/trx_XXXX.csv
.venv/bin/python tools/drive_report.py pc/logs/trx_XXXX.csv
```

Fuel trim in a TRX log is a real percent. Boost is manifold pressure minus barometric pressure, in psi.

**ELM327 or STN USB** is the simpler hardware: plug it into the OBD port and the laptop. No CAN wiring.

```sh
.venv/bin/python pc/xj_scan.py --vehicle trx --cli auto
```

**Nano + MCP2515** reuses the Nano from the Jeep setup. Add a CAN module (8 MHz crystal on the common blue board) and an OBD pigtail: CANH to pin 6, CANL to pin 14, ground to pin 5. Power the Nano from USB. **Do not connect OBD pin 16 (12 V) to the module.** Open the module's 120 Ω jumper; the truck already terminates the bus. A 16 MHz crystal needs `--can-clock 16`.

```sh
arduino-cli compile --upload -p /dev/ttyUSB0 --fqbn arduino:avr:nano:cpu=atmega328old arduino/trx_can
.venv/bin/python pc/xj_scan.py --vehicle trx --cli auto --adapter can
```

## 2012 Toyota FJ Cruiser

A 4.0L 1GR-FE V6 (naturally aspirated) with the A750F 5-speed automatic. It uses standard OBD-II on the 16-pin port under the dash: ISO 15765-4 CAN, 11-bit IDs, 500 kbit/s, CANH on pin 6 and CANL on pin 14. **The 2012 FJ Cruiser is the default vehicle:** starting the program with no `--vehicle` opens it, in the window and in text mode. You can also pick it with `--vehicle fj`, or choose **2012 Toyota FJ Cruiser** in the window's Vehicle list. The Jeep is `--vehicle xj` and the TRX is `--vehicle trx`.

Prove the laptop side with no adapter and no vehicle:

```sh
.venv/bin/python pc/xj_scan.py --cli DEMO --seconds 5  # simulated FJ Cruiser (the default), then it stops
.venv/bin/python pc/xj_scan.py                         # the window opens on the FJ Cruiser: DEMO, Connect, Start live data
.venv/bin/python pc/test_fj.py
```

**Standard Mode 01 readings:** engine speed, vehicle speed, coolant and intake air temperature, engine load, throttle, manifold pressure (kPa; there is no boost reading because the engine is naturally aspirated), barometric pressure, timing advance, mass air flow, short- and long-term fuel trim for banks 1 and 2, upstream A/F sensors bank 1 and bank 2 sensor 1 (lambda, PIDs 24 and 28), downstream O2 sensors bank 1 and bank 2 sensor 2 (volts, PIDs 15 and 19), catalyst temperatures 3C-3F, fuel level, battery voltage, and (off by default) ambient temperature, run time and oil temperature. At connect the tool reads the Mode 01 support bitmaps and skips any of these the ECU says it does not support.

**Fault codes:** stored (Mode 03), pending (Mode 07) and permanent (Mode 0A). A 2012 Toyota has no Secure Gateway, so clearing codes (Mode 04) is allowed, always after a confirmation: the window asks "Erase fault codes...", and the CLI asks you to type YES.

```sh
.venv/bin/python pc/xj_scan.py --vehicle fj --cli auto --codes
.venv/bin/python pc/xj_scan.py --vehicle fj --cli auto --clear-codes     # asks for YES first
```

Clearing codes also turns off the check-engine light and resets the readiness monitors and learned fuel trims, so the emissions monitors have to run again before an inspection.

**Transmission data (Toyota enhanced reads):** ATF pan temperature and torque-converter temperature (header 7E0, request `21 82`), and current gear and torque-converter lock-up (header 7E0, request `21 85`). These definitions come from OBDb's Toyota FJ Cruiser signal set. OBDb's recorded 2012 test responses list both commands as supported on model year 2012. They are kept in `pc/fj_enhanced_pids.json` with the source and license. No other enhanced commands are sent.

**Adapters:** the same two as the TRX.

- **ELM327 or STN USB** is the simpler choice: plug it into the OBD port and the laptop. A Bluetooth adapter already paired as a serial port also works.

```sh
.venv/bin/python pc/xj_scan.py --vehicle fj --cli auto
```

- **Nano + MCP2515** running `arduino/trx_can`: CANH to OBD pin 6, CANL to pin 14, ground to pin 5. Power the Nano from USB. **Do not connect OBD pin 16 (12 V).**

```sh
arduino-cli compile --upload -p /dev/ttyUSB0 --fqbn arduino:avr:nano:cpu=atmega328old arduino/trx_can
.venv/bin/python pc/xj_scan.py --vehicle fj --cli auto --adapter can
```

## Shift Log (FJ Cruiser)

The **Shift Log** tab records where the 2012 FJ Cruiser's A750F 5-speed automatic shifts. It is **read-only**: it only reads rpm, vehicle speed, throttle, accelerator pedal (if supported), engine load, gear and torque-converter lock-up (`21 85`) and ATF temperature (`21 82`). It never writes to the vehicle and never resets adaptations. Changing shift points needs ECU reprogramming, which this app does not do.

Connect (DEMO works), open **Shift Log** and press **Start**. Each upshift, downshift, lock-up engage and lock-up release is listed with the time, gears, RPM before and after, mph and km/h, throttle, pedal, load, ATF temperature and lock-up state. The summary groups shifts (1->2, 2->3, ...) by throttle band (light < 20%, medium 20-45%, heavy > 45%) with average, minimum and maximum RPM and mph. **Stop**, **Clear**, **Export CSV...** and **Export JSON...** are on the same bar. **From recording...** builds the same log from a session saved with **Record session** (keep gear and lock-up ticked when recording). Shifts are detected from the gear PID; if `21 85` does not answer, the gear is inferred from the RPM / speed ratio instead (lock-up events need the PID). The DEMO simulator drives a repeating 80 s A750F cycle with upshifts, downshifts, a kickdown and lock-up.

```sh
python pc/xj_scan.py --cli DEMO --shift-log --seconds 80 --export fj-shifts   # writes fj-shifts.csv and fj-shifts.json
python pc/xj_scan.py --shift-log --playback pc/logs/fj-session-XXXX.jsonl     # analyze a recorded session
```

## Manuals & PDFs (FJ Cruiser)

The FJ **Reference** tab has a **Manuals & PDFs** section: the 3 official 2012 FJ Cruiser owner's manuals (US, Canada English, Canada French), the 40 NHTSA recall PDFs grouped by campaign, and 237 TSB PDFs (filter by words or component). Each entry has **Open** and **Download**. Downloads are cached in `~/.config/xj-scanner/manuals/fj/cache`. **Add PDF...** copies your own PDFs (for example a service manual you own) into `~/.config/xj-scanner/manuals/fj/` as **My Manuals**. They stay on your computer and are never added to the repo. Some Reference sections link straight to a manual page (fuses p.415, maintenance p.370, engine compartment p.381).

```sh
python pc/xj_scan.py --manuals                 # list (or: --manuals list brake)
python pc/xj_scan.py --manuals download om-us
python pc/xj_scan.py --manuals open om-us --page 415
```

### For AI agents

The manuals can be turned into a local full-text index (SQLite FTS5) so an agent can look things up with page citations. Text extraction uses `pypdf` or `pdfminer.six` if installed, otherwise `pdftotext` (poppler-utils). The index is stored at `~/.config/xj-scanner/manuals/fj/index.sqlite`, never in the repo.

```sh
python pc/xj_scan.py --manuals ingest all              # download if needed, extract page by page, chunk, index
python pc/xj_scan.py --manuals ingest om-us            # one document (also mine:<file>.pdf)
python pc/xj_scan.py --manuals search "fuse box" --limit 5 --json
python pc/xj_scan.py --manuals export-jsonl chunks.jsonl
python pc/xj_scan.py --manuals index-stats
```

Each JSON result has `doc_id`, `title`, `group`, `page`, `url`, `page_url` (`url#page=N`), `text` and `score`. The Manuals section also has a **Search manual text** box that uses the same index.

## AI assistant

The **Ask** tab is a chat with an AI mechanic's assistant for the 2012 FJ Cruiser. Pick a provider (OpenAI, xAI/Grok, or Custom OpenAI-compatible), check the base URL and model, enter the API key (Show / Test connection), and tick **Save key** to keep it. Type a question and press Enter or **Send**. **Clear** starts over. Answers cite the manuals as clickable `[title p.N](url#page=N)` links, using the manuals index above (run `--manuals ingest all` first). When the scanner is connected or in DEMO, the question also carries the live data on screen, stored/pending/permanent DTCs and the freeze frame. Network calls run in the background so the window stays responsive.

The key comes from the entry, then `OPENAI_API_KEY` / `XAI_API_KEY`, then the OS keyring (optional `pip install keyring`), then `~/.config/xj-scanner/ai.json` (mode 600, only if you ticked Save key). Keys are never logged.

```sh
python pc/xj_scan.py --ask "Which fuse is for the dome lamp?"
python pc/xj_scan.py --ask "Why is P0301 set?" --cli DEMO --json   # include simulated live data, DTCs, freeze frame
```

## Virtual Tuning Tool & Driving Simulator (2012 FJ Cruiser)

This is a **virtual / simulation tuning tool** for the 2012 FJ Cruiser (1GR-FE 4.0L V6 and A750F 5-speed automatic). The editable maps are seeded with representative simulation values (**not** Toyota factory calibration data). It edits an in-memory virtual ECU and **does not reprogram a real vehicle ECU**.

Changing real shift points or engine calibrations requires ECU flash reprogramming with verified calibration data. That work carries **ECU brick risk** and **emissions-law considerations**. Keep a known-good calibration backup, confirm the truck's identity, and follow local emissions rules before any real flash.

**Real-world flash backend:** **VF Tuner (OVTune) WiFlash** (~$99 Laptop+Phone OBDII interface and Windows software) is the documented real-world tool for 2010-2014 FJ Cruiser 1GR-FE/A750F PCM/TCM flashing. **HP Tuners does not support the 2010+ FJ PCM.** Before any real flash, verify the truck's exact **Primary Calibration ID** on VF Tuner's vehicle selector.

- VF Tuner Supported Vehicle List: https://vftuner.com/pages/new-supported-vehicle-list
- VF Tuner Setup & Guides: https://vftuner.com/pages/end-user-tuning
- VF Tuner ECU ID Identification Manual: https://cdn.shopify.com/s/files/1/0885/5830/files/ECU_ID_Identification_Manual_PDF.pdf?v=1702466651
- 1GR-FE / A750F Shift & Lockup Reference: https://tuning.wales/wiki/a/toyota-tacoma-4-0-1gr-fe-hp-tuners-shift-and-lockup-logging

The virtual editor exposes 12 calibration blocks:

| Block | What it holds |
|---|---|
| `shift_upshift` | Upshift speeds (mph vs throttle %) |
| `shift_downshift` | Downshift speeds (mph vs throttle %) |
| `tcc_lockup` | Torque-converter lock-up apply/release speeds |
| `line_pressure` | Shift firmness / line-pressure offset |
| `throttle_torque` | Requested torque vs pedal % |
| `fuel_afr` | Target lambda vs RPM and load |
| `ignition_timing` | Spark advance vs RPM and load |
| `vvt_cam_timing` | Dual VVT-i intake/exhaust cam targets |
| `idle_control` | Idle RPM vs coolant temperature |
| `cold_start_enrichment` | Cranking and post-start fuel enrichment |
| `knock_correction` | Knock retard limits |
| `vsc_atrac` | VSC / A-TRAC slip thresholds |

**Experimental Test Vehicle mode** is on by default for the FJ profile, so the virtual maps can be edited without a password. Toggle it off to engage the password gate: the first unlock stores a salted PBKDF2-HMAC-SHA256 hash in `~/.config/xj-scanner/tuning.json` (mode 600). Real-ECU writes stay refused even while Experimental Test Vehicle mode is on.

The default virtual profile uses **295/75R17** tires (34.42 in) and a **3.73** axle. The tire / speedometer calculator reports speedometer correction, revs per mile, effective final drive, and indicated-vs-actual speed, and can recommend scaled shift and TCC speeds for that tire size versus the stock 265/70R17 / 3.73 setup.

The **Driving Simulator** is driven live by the active virtual tune. Throttle, brake, gear range, grade, and payload change the simulated FJ, and a map edit (shift point, fuel, spark, limiters) shows up on the next simulator steps. Recordings save and reload as JSON.

CLI examples (DEMO is the simulated FJ; a real serial port is refused):

```sh
python pc/xj_scan.py --vehicle fj --cli DEMO --tuning show --json
python pc/xj_scan.py --vehicle fj --cli DEMO --tuning recommend-tires --json
python pc/xj_scan.py --vehicle fj --cli DEMO --tuning export /tmp/fj_tune.json
python pc/xj_scan.py --vehicle fj --cli DEMO --tuning apply /tmp/fj_tune.json
python pc/xj_scan.py --vehicle fj --cli DEMO --tuning unlock          # uses XJ_TUNING_PASSWORD
python pc/xj_scan.py --vehicle fj --cli DEMO --tuning apply /tmp/fj_tune.json --lock-password
python pc/test_virtual_tuning.py
```
## FJ Plus: Overview, Maintenance, Trips and DTC History

The FJ Cruiser window adds four tabs on top of the existing Live Data, Health Check, I/M Readiness, Freeze Frame, Mode 06, Reference, and Ask tabs. Everything here is read-only: the scanner never writes to the ECU, and these tabs do not use the network. Data files live under `~/.config/xj-scanner/` (or `$XDG_CONFIG_HOME/xj-scanner/`). Tests can point that folder elsewhere with `XJ_SCANNER_CONFIG_DIR`.

**Overview** is the first tab. It shows connection state (Not connected / Connected / DEMO, plus whether live data is running), a short vehicle summary (1GR-FE 4.0L V6, A750F 5-speed automatic, tires 295/75R17, axle 3.73), and large gauges for RPM, speed, coolant, ATF pan temperature, and battery voltage, with smaller tiles for gear, engine load, and throttle. Cards cover stored/pending/permanent DTC counts, I/M readiness (MIL, monitors complete, ready yes/no, incomplete monitors), maintenance items that are overdue or due soon, the last trip, and recent DTC history. **Refresh DTCs & readiness** reads Modes 03/07/0A and I/M readiness.

**Maintenance** tracks the FJ schedule from the Reference maintenance section: tire rotation / minor inspection (5,000 mi / 6 months), engine oil and filter (10,000 mi / 12 months normal; severe service 5,000 mi), propeller shaft lubrication, air filters, drive belt inspection, ATF if severe use, coolant, spark plugs, and the inspect-only items from that same section. Set the odometer, add a service record (date, miles, notes, optional cost), and the table shows last done, next due, miles left, and status (`OVERDUE`, `DUE SOON`, `OK`, `NO RECORD`). Records and the odometer are stored in `maintenance.json`.

**Trips** records a drive while live data is running. Start trip / Stop trip, then review duration, distance (integrated from vehicle speed), idle time, average speed, fuel used, and MPG. Fuel prefers PID 0x5E when the ECU reports it; otherwise the trip uses a MAF estimate (stoich 14.7:1, gasoline 745 g/L). Disconnecting auto-stops and saves an active trip. **Import session log...** builds a trip from a recorded `.jsonl` session. Trips are stored in `trips.json`; Export CSV / JSON writes a copy wherever you choose.

**DTC History** keeps a local log of codes from Read fault codes, Health Check, and Refresh DTCs & readiness. Search and status filters update the table as you type. Selecting a row shows the reference lookup (meaning, likely causes, checks, source) and any freeze frame stored with that entry. **Record current codes** uses the existing Read fault codes command. History is stored in `dtc_history.json`. Clear history asks for confirmation first.

## What's in here

| Folder | What |
|---|---|
| `arduino/` | Nano sketches: `xj_bridge` (Jeep SCI), `xj_sniff`, and `trx_can` (MCP2515) |
| `pc/` | The scanner. With no `--vehicle` it opens the 2012 FJ Cruiser (the default). `--vehicle xj` is the Jeep; `--vehicle trx` is the TRX |
| `tools/` | Small helpers: summarize a log, sweep every parameter, check the computer's part number |
| `docs/` | The plug, the wiring, the protocol, every parameter and its scaling, troubleshooting |
| `.claude/skills/` | Step-by-step playbooks an agent follows with you |

## Credits and license

Parameter IDs, scaling formulas, the OBD1 message sequence and fault code text come from [ChryslerScanner](https://github.com/laszlodaniel/ChryslerScanner) by László Dániel (GPLv3). The fuel-trim scale was settled from the disassembled SBEC code in [AR1972/jeep_2.5L](https://github.com/AR1972/jeep_2.5L). This repo is GPLv3 as well. The Toyota enhanced transmission readings for the FJ Cruiser (ATF temperatures, gear, lock-up) come from [OBDb Toyota-FJ-Cruiser](https://github.com/OBDb/Toyota-FJ-Cruiser) by [OBDb](https://github.com/OBDb), licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); `pc/fj_enhanced_pids.json` is under CC BY-SA 4.0.

This is a hobby project. It talks to your engine computer; you use it at your own risk.
