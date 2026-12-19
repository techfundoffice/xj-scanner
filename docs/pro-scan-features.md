# Pro Mechanic Scan Tool Features

This document describes the professional scan tool features added to `pc/xj_scan.py` (GUI and CLI), inspired by commercial mechanic scan tools (Autel MaxiSys, Snap-on ZEUS, Launch X-431, Toyota Techstream, FORScan, OBDLink App, Topdon Phoenix, Innova 5610, and BlueDriver).

## Implemented Features (Read-Only over Standard ELM327/STN & CAN OBD-II)

1. **Auto Health Check & Vehicle Identification (Mode 09)**
   - Reads VIN (`09 02`), Calibration IDs / CALID (`09 04`), Calibration Verification Numbers / CVN (`09 06`), and ECU Name (`09 0A`).
   - Aggregates MIL status, Stored (Mode 03), Pending (Mode 07), and Permanent (Mode 0A) DTCs with descriptions, I/M readiness summary, Freeze Frame, Mode 06 pass/fail counts, and a live sensor snapshot.
   - For the pre-OBD-II 1994 Jeep Cherokee XJ (Chrysler SCI), Mode 09 / 02 / 06 and I/M readiness are honestly reported as `N/A`, while SCI fault codes and live data are still included.

2. **I/M Readiness Monitors (Mode 01 PIDs 01, 41, 21, 31, 4D, 4E)**
   - Decodes PID `01` (monitor status since DTCs cleared, spark vs. compression ignition, MIL flag, emission DTC count) and PID `41` (this drive cycle).
   - Displays PID `21` (distance with MIL on), PID `31` (distance since DTCs cleared), PID `4D` (time run with MIL on), and PID `4E` (time since DTCs cleared).

3. **Freeze Frame Data (Mode 02)**
   - Reads the trigger DTC (`02 02 00`) and Mode 02 frame 00 sensor snapshot (load, coolant, STFT/LTFT banks 1 & 2, MAP, RPM, speed, timing advance, IAT, MAF, throttle, battery/module voltage).

4. **On-Board Monitor Test Results (Mode 06)**
   - Discovers supported CAN OBDMIDs (`06 00`, `06 20`, ..., `06 A0`) and decodes 9-byte SAE J1979 records (`MID, TID, UASID, value, min, max`) with PASS/FAIL evaluation.
   - Uses public SAE J1979 / ISO 15031-5 Unit and Scaling IDs (UASIDs, both unsigned and signed 16-bit).

5. **Pro Live Data Screen**
   - Live **Min / Max / Avg** columns alongside current Value and Unit, with a **Reset Min/Max** button.
   - **PID Preset Groups** per vehicle (Default, All, Engine, Fuel, Emissions, plus Transmission on FJ, Boost & Air on TRX, and Electrical & Sensors on XJ).
   - **Pause / Resume** display freeze, **Record Session** (simultaneous `.jsonl` + `.csv`), and **Log Playback** (Prev / Play / Pause / Next / timeline slider in GUI, and `--playback FILE` in CLI).

6. **Health Report Export (HTML, JSON, CSV)**
   - One-click export in the Health Check tab or `--export-report PATH` in CLI.
   - Includes Vehicle ID (VIN/CALID/CVN/ECU), MIL & DTCs with descriptions, I/M Readiness, Freeze Frame, Mode 06 results, Live Data snapshot (with Min/Max/Avg), and the list of unimplemented OEM-only features.

## CLI Examples

```bash
# Full Auto Health Check + Readiness + Freeze Frame + Mode 06 (DEMO)
python3 pc/xj_scan.py --vehicle fj --cli DEMO --health-check --readiness --freeze-frame --mode06
python3 pc/xj_scan.py --vehicle trx --cli DEMO --health-check --readiness --freeze-frame --mode06
python3 pc/xj_scan.py --vehicle xj --cli DEMO --health-check

# Export HTML, JSON, and CSV health reports
python3 pc/xj_scan.py --vehicle fj --cli DEMO --export-report /tmp/fj-report

# Play back a recorded .jsonl session log
python3 pc/xj_scan.py --playback pc/logs/fj-session-20261219-150000.jsonl
```

## Pro-Tool Features Not Implemented (Require OEM Security / Write Access)

- Bi-directional / active actuator tests (require OEM security / write access)
- ECU coding, variant configuration, and module adaptations (require OEM write access)
- Service resets (oil, EPB, SAS, DPF regen, throttle relearn — require OEM write access)
- Key / immobilizer programming and Stellantis Secure Gateway (SGW) unlock
- Proprietary multi-bus module topology beyond standard OBD-II and the documented Toyota FJ `21 82` / `21 85` reads

The 2023 Ram 1500 TRX profile remains strictly read-only: Mode 04 and all write services are refused.

## Protocol Sources

- SAE J1979 / ISO 15031-5 OBD-II Modes 01, 02, 03, 06, 07, 09, 0A: https://en.wikipedia.org/wiki/OBD-II_PIDs
- Mode 06 OBDMID / TID / UASID reference: https://www.obd-codes.com/faq/mode-6-obd-ii-explained.php
- ELM327 Datasheet (Elm Electronics, v2.3)
- OBDb Toyota FJ Cruiser (CC BY-SA 4.0) for FJ `21 82` / `21 85` transmission reads
