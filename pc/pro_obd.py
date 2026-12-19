"""Pro mechanic scan tool OBD-II services, live stats, presets, and log playback.

Protocol references (public sources only):
- SAE J1979 / ISO 15031-5 OBD-II Modes 01, 02, 03, 06, 07, 09, 0A
  https://en.wikipedia.org/wiki/OBD-II_PIDs
- SAE J1979 Mode 06 OBDMID / TID / UASID definitions (ISO 15031-5 Appendix E & G)
  https://www.obd-codes.com/faq/mode-6-obd-ii-explained.php
  https://en.wikipedia.org/wiki/OBD-II_PIDs#Service_06
- ELM327 Datasheet (Elm Electronics, v2.3) for ISO-TP multi-frame OBD-II replies

Safety:
- Read-only services only (Modes 01, 02, 03, 06, 07, 09, 0A; plus FJ 21 82/21 85).
- Never sends Mode 04 or any write/coding/bi-directional service.
- 2023 Ram 1500 TRX remains strictly read-only (Stellantis Secure Gateway).
- 1994 Jeep Cherokee XJ is pre-OBD-II (Chrysler SCI) and honestly reports N/A
  for SAE J1979 Modes 02, 06, 09, and PID 01/41 readiness.
"""

from datetime import datetime, timezone
import csv
import json
import os
import time

from xj_protocol import LinkError, PARAMS, PARAMS_BY_PID, describe_code
from trx_obd import TRX_PARAMS, TRX_BY_PID, format_dtc, describe_dtc
from fj_obd import (
    FJ_PARAMS,
    FJ_BY_PID,
    FJ_ENHANCED_PARAMS,
    FJ_ALL_BY_ID,
)

# Pro-tool capabilities intentionally excluded because they require OEM security
# access, proprietary protocols, or write commands (especially blocked on TRX SGW).
UNIMPLEMENTED_PRO_FEATURES = [
    "Bi-directional / active actuator tests (require OEM security / write access)",
    "ECU coding, variant configuration, and module adaptations (require OEM write access)",
    "Service resets (oil, EPB, SAS, DPF regen, throttle relearn — require OEM write access)",
    "Key / immobilizer programming and Stellantis Secure Gateway (SGW) unlock",
    "Proprietary multi-bus module topology beyond standard OBD-II / documented FJ 21 82 & 21 85 reads",
]

VEHICLE_META = {
    "xj": {
        "name": "1994 Jeep Cherokee XJ (4.0L I6, Chrysler SCI)",
        "obd_standard": "Pre-OBD-II (Chrysler SCI, 1991-1995)",
        "read_only": False,
        "supports_obd2": False,
    },
    "trx": {
        "name": "2023 Ram 1500 TRX (6.2L Supercharged HEMI V8)",
        "obd_standard": "SAE J1979 CAN OBD-II (Read-Only / SGW)",
        "read_only": True,
        "supports_obd2": True,
    },
    "fj": {
        "name": "2012 Toyota FJ Cruiser (4.0L 1GR-FE V6, A750F 5AT)",
        "obd_standard": "SAE J1979 CAN OBD-II + Toyota 21 82/21 85",
        "read_only": False,
        "supports_obd2": True,
    },
}

# ---------------------------------------------------------------------------
# PID Preset Groups (matching Snap-on Smart Data / FORScan / Autel PID groups)
# ---------------------------------------------------------------------------

PID_PRESETS = {
    "trx": {
        "Default": [p.pid for p in TRX_PARAMS if p.default_on],
        "All": [p.pid for p in TRX_PARAMS],
        "Engine": [0x0C, 0x0D, 0x04, 0x05, 0x0E, 0x0F, 0x11, 0x5C, 0x1F, 0x42],
        "Boost & Air": [0x0B, 0x33, 0x100, 0x0C, 0x04, 0x0F, 0x10, 0x11],
        "Fuel": [0x06, 0x07, 0x08, 0x09, 0x2F, 0x0C, 0x04, 0x10],
        "Emissions": [0x24, 0x28, 0x15, 0x19, 0x06, 0x07, 0x08, 0x09],
    },
    "fj": {
        "Default": [p.pid for p in FJ_PARAMS if p.default_on]
        + [p.pid for p in FJ_ENHANCED_PARAMS.values() if p.default_on],
        "All": [p.pid for p in FJ_PARAMS] + list(FJ_ENHANCED_PARAMS.keys()),
        "Engine": [0x0C, 0x0D, 0x04, 0x05, 0x0E, 0x0F, 0x10, 0x11, 0x0B, 0x33, 0x1F, 0x42],
        "Fuel": [0x06, 0x07, 0x08, 0x09, 0x2F, 0x10, 0x0C, 0x04],
        "Emissions": [0x24, 0x28, 0x15, 0x19, 0x3C, 0x3D, 0x3E, 0x3F, 0x06, 0x07],
        "Transmission": list(FJ_ENHANCED_PARAMS.keys()) + [0x0C, 0x0D, 0x05, 0x11],
    },
    "xj": {
        "Default": [p.pid for p in PARAMS if p.default_on],
        "All": [p.pid for p in PARAMS],
        "Engine": [0x09, 0x11, 0x05, 0x0B, 0x0E, 0x0F, 0x12, 0x16, 0x17],
        "Fuel": [0x02, 0x1B, 0x1E, 0x1F, 0x20, 0x19],
        "Electrical & Sensors": [0x07, 0x08, 0x0A, 0x10, 0x13, 0x14, 0x18],
    },
}


def presets_for_vehicle(vehicle):
    """Return ordered dict of {preset_name: [pid, ...]} filtered to valid PIDs."""
    raw = PID_PRESETS.get(vehicle, PID_PRESETS["xj"])
    if vehicle == "trx":
        valid = set(TRX_BY_PID.keys())
    elif vehicle == "fj":
        valid = set(FJ_ALL_BY_ID.keys())
    else:
        valid = set(PARAMS_BY_PID.keys())
    return {name: [pid for pid in pids if pid in valid] for name, pids in raw.items()}


# ---------------------------------------------------------------------------
# Mode 09: Vehicle Information (VIN, CALID, CVN, ECU Name)
# Reference: SAE J1979 / ISO 15031-5 Service 09
# ---------------------------------------------------------------------------

def _clean_ascii(raw_bytes):
    return bytes(b for b in raw_bytes if 32 <= b < 127).decode("ascii", errors="ignore").strip()


def parse_mode09_ascii(resp, info_type, chunk_len=None):
    """Parse Mode 09 ASCII response (49 <type> <count> <data...>)."""
    if not resp or len(resp) < 3 or resp[0] != 0x49 or resp[1] != info_type:
        return []
    count = resp[2]
    data = resp[3:]
    if not data:
        return []
    if chunk_len and len(data) >= chunk_len:
        items = []
        for i in range(0, len(data), chunk_len):
            s = _clean_ascii(data[i:i + chunk_len])
            if s:
                items.append(s)
        return items[:count] if count else items
    s = _clean_ascii(data)
    return [s] if s else []


def parse_mode09_cvn(resp):
    """Parse Mode 09 PID 06 Calibration Verification Numbers (4-byte hex each)."""
    if not resp or len(resp) < 7 or resp[0] != 0x49 or resp[1] != 0x06:
        return []
    count = resp[2]
    data = resp[3:]
    cvns = []
    for i in range(0, len(data) - 3, 4):
        cvns.append(data[i:i + 4].hex().upper())
    return cvns[:count] if count else cvns


def read_vehicle_info(link, vehicle):
    """Read Mode 09 vehicle identity (VIN, CALID, CVN, ECU Name)."""
    meta = VEHICLE_META.get(vehicle, VEHICLE_META["xj"])
    info = {
        "vehicle": vehicle,
        "vehicle_name": meta["name"],
        "obd_standard": meta["obd_standard"],
        "read_only": meta["read_only"],
        "vin": None,
        "calid": [],
        "cvn": [],
        "ecu_name": None,
        "notes": [],
    }
    if not meta["supports_obd2"]:
        info["notes"].append("Pre-OBD-II Chrysler SCI does not support SAE J1979 Mode 09.")
        return info

    def _try(payload):
        try:
            return link.request(payload)
        except LinkError:
            return None

    vin_resp = _try(bytes([0x09, 0x02]))
    vins = parse_mode09_ascii(vin_resp, 0x02, chunk_len=17)
    if vins:
        info["vin"] = vins[0]

    cal_resp = _try(bytes([0x09, 0x04]))
    info["calid"] = parse_mode09_ascii(cal_resp, 0x04, chunk_len=16)

    cvn_resp = _try(bytes([0x09, 0x06]))
    info["cvn"] = parse_mode09_cvn(cvn_resp)

    ecu_resp = _try(bytes([0x09, 0x0A]))
    ecus = parse_mode09_ascii(ecu_resp, 0x0A, chunk_len=20)
    if ecus:
        info["ecu_name"] = ecus[0]

    return info


# ---------------------------------------------------------------------------
# I/M Readiness Monitors (Mode 01 PIDs 01, 41, 21, 31, 4D, 4E)
# Reference: SAE J1979 / Wikipedia OBD-II PIDs (Service 01)
# ---------------------------------------------------------------------------

_CONTINUOUS_MONITORS = [
    ("Misfire", 0, 4),
    ("Fuel System", 1, 5),
    ("Components", 2, 6),
]

_SPARK_MONITORS = [
    ("Catalyst", 0),
    ("Heated Catalyst", 1),
    ("Evaporative System (EVAP)", 2),
    ("Secondary Air System", 3),
    ("A/C Refrigerant", 4),
    ("Oxygen Sensor", 5),
    ("Oxygen Sensor Heater", 6),
    ("EGR / VVT System", 7),
]

_COMPRESSION_MONITORS = [
    ("NMHC Catalyst", 0),
    ("NOx / SCR Monitor", 1),
    ("Boost Pressure", 3),
    ("Exhaust Gas Sensor", 5),
    ("PM Filter Monitoring", 6),
    ("EGR / VVT System", 7),
]


def _decode_monitor_bytes(b, c, d, spark=True):
    monitors = []
    for name, sup_bit, inc_bit in _CONTINUOUS_MONITORS:
        supported = bool(b & (1 << sup_bit))
        incomplete = bool(b & (1 << inc_bit))
        status = "N/A" if not supported else ("Incomplete" if incomplete else "Complete")
        monitors.append({
            "name": name,
            "type": "Continuous",
            "supported": supported,
            "complete": supported and not incomplete,
            "status": status,
        })
    table = _SPARK_MONITORS if spark else _COMPRESSION_MONITORS
    for name, bit in table:
        supported = bool(c & (1 << bit))
        incomplete = bool(d & (1 << bit))
        status = "N/A" if not supported else ("Incomplete" if incomplete else "Complete")
        monitors.append({
            "name": name,
            "type": "Non-Continuous",
            "supported": supported,
            "complete": supported and not incomplete,
            "status": status,
        })
    return monitors


def parse_readiness_pid01(data):
    """Parse 4 data bytes of Mode 01 PID 01 (status since DTCs cleared)."""
    if not data or len(data) < 4:
        return None
    a, b, c, d = data[0], data[1], data[2], data[3]
    mil_on = bool(a & 0x80)
    dtc_count = a & 0x7F
    spark = not bool(b & 0x08)
    monitors = _decode_monitor_bytes(b, c, d, spark=spark)
    supported_count = sum(1 for m in monitors if m["supported"])
    complete_count = sum(1 for m in monitors if m["supported"] and m["complete"])
    incomplete_count = supported_count - complete_count
    return {
        "mil_on": mil_on,
        "dtc_count": dtc_count,
        "ignition_type": "Spark (Gasoline)" if spark else "Compression (Diesel)",
        "monitors": monitors,
        "supported_count": supported_count,
        "complete_count": complete_count,
        "incomplete_count": incomplete_count,
        "ready_for_im": (not mil_on) and (incomplete_count == 0) and (supported_count > 0),
    }


def parse_readiness_pid41(data, spark=True):
    """Parse 4 data bytes of Mode 01 PID 41 (monitor status this drive cycle)."""
    if not data or len(data) < 4:
        return None
    _, b, c, d = data[0], data[1], data[2], data[3]
    monitors = _decode_monitor_bytes(b, c, d, spark=spark)
    supported_count = sum(1 for m in monitors if m["supported"])
    complete_count = sum(1 for m in monitors if m["supported"] and m["complete"])
    return {
        "monitors": monitors,
        "supported_count": supported_count,
        "complete_count": complete_count,
        "incomplete_count": supported_count - complete_count,
    }


def read_im_readiness(link, vehicle):
    """Read PIDs 01, 41, 21, 31, 4D, 4E and return structured readiness dict."""
    meta = VEHICLE_META.get(vehicle, VEHICLE_META["xj"])
    out = {
        "supported": meta["supports_obd2"],
        "since_clear": None,
        "this_cycle": None,
        "distance_mil_km": None,
        "distance_since_clear_km": None,
        "time_mil_min": None,
        "time_since_clear_min": None,
        "note": None,
    }
    if not meta["supports_obd2"]:
        out["note"] = "Pre-OBD-II 1994 Jeep XJ (Chrysler SCI) does not implement SAE J1979 I/M readiness monitors."
        return out

    def _pid(pid):
        try:
            resp = link.request(bytes([0x01, pid]))
        except LinkError:
            return None
        if not resp or len(resp) < 3 or resp[0] != 0x41 or resp[1] != pid:
            return None
        return resp[2:]

    d01 = _pid(0x01)
    if d01:
        out["since_clear"] = parse_readiness_pid01(d01)
    spark = True
    if out["since_clear"]:
        spark = out["since_clear"]["ignition_type"].startswith("Spark")
    d41 = _pid(0x41)
    if d41:
        out["this_cycle"] = parse_readiness_pid41(d41, spark=spark)

    for pid, key in (
        (0x21, "distance_mil_km"),
        (0x31, "distance_since_clear_km"),
        (0x4D, "time_mil_min"),
        (0x4E, "time_since_clear_min"),
    ):
        raw = _pid(pid)
        if raw and len(raw) >= 2:
            out[key] = (raw[0] << 8) | raw[1]

    return out


# ---------------------------------------------------------------------------
# Mode 02: Freeze Frame Data
# Reference: SAE J1979 Service 02 (request 02 <PID> 00 -> reply 42 <PID> 00 <data>)
# ---------------------------------------------------------------------------

FREEZE_FRAME_PIDS = [
    (0x04, "Calculated engine load", "%", lambda d: round(d[0] * 100.0 / 255.0, 1)),
    (0x05, "Coolant temperature", "F", lambda d: round((d[0] - 40) * 9.0 / 5.0 + 32.0, 1)),
    (0x06, "Short-term fuel trim bank 1", "%", lambda d: round((d[0] - 128) * 100.0 / 128.0, 1)),
    (0x07, "Long-term fuel trim bank 1", "%", lambda d: round((d[0] - 128) * 100.0 / 128.0, 1)),
    (0x08, "Short-term fuel trim bank 2", "%", lambda d: round((d[0] - 128) * 100.0 / 128.0, 1)),
    (0x09, "Long-term fuel trim bank 2", "%", lambda d: round((d[0] - 128) * 100.0 / 128.0, 1)),
    (0x0B, "Intake manifold pressure (MAP)", "kPa", lambda d: d[0]),
    (0x0C, "Engine RPM", "rpm", lambda d: round(((d[0] << 8) | d[1]) / 4.0, 1)),
    (0x0D, "Vehicle speed", "mph", lambda d: round(d[0] * 0.621371, 1)),
    (0x0E, "Timing advance", "deg", lambda d: round(d[0] / 2.0 - 64.0, 1)),
    (0x0F, "Intake air temperature", "F", lambda d: round((d[0] - 40) * 9.0 / 5.0 + 32.0, 1)),
    (0x10, "Mass air flow (MAF)", "g/s", lambda d: round(((d[0] << 8) | d[1]) / 100.0, 2)),
    (0x11, "Throttle position", "%", lambda d: round(d[0] * 100.0 / 255.0, 1)),
    (0x42, "Control module voltage", "V", lambda d: round(((d[0] << 8) | d[1]) / 1000.0, 2)),
]


def read_freeze_frame(link, vehicle, frame=0):
    """Read Mode 02 freeze frame DTC and sensor snapshot."""
    meta = VEHICLE_META.get(vehicle, VEHICLE_META["xj"])
    out = {
        "supported": meta["supports_obd2"],
        "frame": frame,
        "dtc": None,
        "dtc_description": None,
        "readings": [],
        "note": None,
    }
    if not meta["supports_obd2"]:
        out["note"] = "Pre-OBD-II 1994 Jeep XJ (Chrysler SCI) does not support SAE J1979 Mode 02 freeze frame."
        return out

    def _req02(pid):
        try:
            resp = link.request(bytes([0x02, pid, frame]))
        except LinkError:
            return None
        if not resp or len(resp) < 4 or resp[0] != 0x42 or resp[1] != pid or resp[2] != frame:
            return None
        return resp[3:]

    dtc_raw = _req02(0x02)
    if dtc_raw and len(dtc_raw) >= 2 and (dtc_raw[0] != 0 or dtc_raw[1] != 0):
        code = format_dtc(dtc_raw[0], dtc_raw[1])
        out["dtc"] = code
        out["dtc_description"] = describe_dtc(code)
    else:
        out["note"] = "No freeze frame stored (no fault triggered a freeze frame)."
        return out

    for pid, name, unit, decode in FREEZE_FRAME_PIDS:
        raw = _req02(pid)
        if not raw:
            continue
        try:
            val = decode(raw)
        except (IndexError, ValueError):
            continue
        out["readings"].append({
            "pid": f"{pid:02X}",
            "name": name,
            "value": val,
            "unit": unit,
        })
    return out


# ---------------------------------------------------------------------------
# Mode 06: On-Board Monitoring Test Results (CAN, SAE J1979 / ISO 15031-5)
# Reference: SAE J1979 Table G1 (OBDMIDs) & Appendix E (UASIDs)
# ---------------------------------------------------------------------------

OBDMID_NAMES = {
    0x01: "O2 Sensor Monitor Bank 1 - Sensor 1",
    0x02: "O2 Sensor Monitor Bank 1 - Sensor 2",
    0x05: "O2 Sensor Monitor Bank 2 - Sensor 1",
    0x06: "O2 Sensor Monitor Bank 2 - Sensor 2",
    0x21: "Catalyst Monitor Bank 1",
    0x22: "Catalyst Monitor Bank 2",
    0x31: "EGR / VVT Monitor Bank 1",
    0x32: "EGR / VVT Monitor Bank 2",
    0x3A: "EVAP Monitor (Cap Off / 0.150 in)",
    0x3B: "EVAP Monitor (0.090 in)",
    0x3C: "EVAP Monitor (0.040 in)",
    0x3D: "EVAP Monitor (0.020 in)",
    0x41: "O2 Sensor Heater Monitor Bank 1 - Sensor 1",
    0x42: "O2 Sensor Heater Monitor Bank 1 - Sensor 2",
    0x45: "O2 Sensor Heater Monitor Bank 2 - Sensor 1",
    0x46: "O2 Sensor Heater Monitor Bank 2 - Sensor 2",
    0xA1: "Misfire Monitor General Data",
    0xA2: "Misfire Cylinder 1 Data",
    0xA3: "Misfire Cylinder 2 Data",
    0xA4: "Misfire Cylinder 3 Data",
    0xA5: "Misfire Cylinder 4 Data",
    0xA6: "Misfire Cylinder 5 Data",
    0xA7: "Misfire Cylinder 6 Data",
    0xA8: "Misfire Cylinder 7 Data",
    0xA9: "Misfire Cylinder 8 Data",
}

TID_NAMES = {
    0x01: "Rich to lean sensor threshold voltage",
    0x02: "Lean to rich sensor threshold voltage",
    0x03: "Low sensor voltage for switch time",
    0x04: "High sensor voltage for switch time",
    0x05: "Rich to lean sensor switch time",
    0x06: "Lean to rich sensor switch time",
    0x07: "Minimum sensor voltage for test cycle",
    0x08: "Maximum sensor voltage for test cycle",
    0x09: "Time between sensor transitions",
    0x0A: "Sensor period",
    0x0B: "EWMA misfire counts for last 10 driving cycles",
    0x0C: "Misfire counts for last/current driving cycle",
}

# SAE J1979 / ISO 15031-5 Unit and Scaling IDs (UASID):
# uasid -> (signed: bool, scale: float, offset: float, unit: str)
UASID_TABLE = {
    0x01: (False, 1.0, 0.0, "counts"),
    0x02: (False, 0.1, 0.0, "counts"),
    0x04: (False, 0.001, 0.0, "ratio"),
    0x05: (False, 0.0000305, 0.0, "ratio"),
    0x0A: (False, 0.122, 0.0, "mV"),
    0x0B: (False, 0.001, 0.0, "V"),
    0x0C: (False, 0.01, 0.0, "V"),
    0x0D: (False, 0.00390625, 0.0, "mA"),
    0x0E: (False, 0.001, 0.0, "A"),
    0x10: (False, 1.0, 0.0, "ms"),
    0x11: (False, 100.0, 0.0, "ms"),
    0x12: (False, 1.0, 0.0, "s"),
    0x14: (False, 1.0, 0.0, "ohm"),
    0x15: (False, 1.0, 0.0, "kohm"),
    0x16: (False, 0.1, -40.0, "C"),
    0x1C: (False, 0.01, 0.0, "deg"),
    0x20: (False, 0.00390625, 0.0, "%"),
    0x21: (False, 0.01, 0.0, "%"),
    0x24: (False, 1.0, 0.0, "counts"),
    0x25: (False, 0.0000305, 0.0, "lambda"),
    0x27: (False, 0.01, 0.0, "g/s"),
    0x29: (False, 0.25, 0.0, "Pa"),
    0x2A: (False, 0.001, 0.0, "kg/h"),
    0x2F: (False, 0.01, 0.0, "%"),
    0x81: (True, 1.0, 0.0, "counts"),
    0x8A: (True, 0.122, 0.0, "mV"),
    0x8B: (True, 0.001, 0.0, "V"),
    0x8C: (True, 0.01, 0.0, "V"),
    0x8E: (True, 0.001, 0.0, "A"),
    0x90: (True, 1.0, 0.0, "ms"),
    0x96: (True, 0.1, -40.0, "C"),
    0x9C: (True, 0.01, 0.0, "deg"),
    0xA0: (True, 0.00390625, 0.0, "%"),
    0xA9: (True, 0.25, 0.0, "Pa"),
    0xFC: (True, 0.01, 0.0, "kPa"),
    0xFD: (True, 0.001, 0.0, "kPa"),
    0xFE: (True, 0.25, 0.0, "Pa"),
}


def decode_uasid_value(raw_u16, uasid):
    """Scale a 16-bit Mode 06 raw value using SAE J1979 UASID."""
    spec = UASID_TABLE.get(uasid)
    if spec is None:
        return float(raw_u16), f"raw(0x{uasid:02X})"
    signed, scale, offset, unit = spec
    val = raw_u16 - 0x10000 if (signed and raw_u16 >= 0x8000) else raw_u16
    scaled = round(val * scale + offset, 4)
    return scaled, unit


def parse_mode06_records(resp):
    """Parse CAN Mode 06 response bytes (46 + N*9-byte records)."""
    if not resp or resp[0] != 0x46:
        return []
    body = resp[1:]
    records = []
    for i in range(0, len(body) - 8, 9):
        mid = body[i]
        tid = body[i + 1]
        uasid = body[i + 2]
        raw_val = (body[i + 3] << 8) | body[i + 4]
        raw_min = (body[i + 5] << 8) | body[i + 6]
        raw_max = (body[i + 7] << 8) | body[i + 8]
        val, unit = decode_uasid_value(raw_val, uasid)
        min_v, _ = decode_uasid_value(raw_min, uasid)
        max_v, _ = decode_uasid_value(raw_max, uasid)
        passed = (min_v <= val <= max_v)
        mid_name = OBDMID_NAMES.get(mid, f"OBDMID 0x{mid:02X}")
        tid_name = TID_NAMES.get(tid, f"Manufacturer Test 0x{tid:02X}")
        records.append({
            "mid": f"0x{mid:02X}",
            "tid": f"0x{tid:02X}",
            "uasid": f"0x{uasid:02X}",
            "monitor": mid_name,
            "test": tid_name,
            "value": val,
            "min": min_v,
            "max": max_v,
            "unit": unit,
            "passed": passed,
            "status": "PASS" if passed else "FAIL",
        })
    return records


def _parse_supported_bitmask(resp, base):
    if not resp or len(resp) < 6 or resp[0] != 0x46 or resp[1] != base:
        return []
    mask = (resp[2] << 24) | (resp[3] << 16) | (resp[4] << 8) | resp[5]
    return [base + bit for bit in range(1, 33) if mask & (1 << (32 - bit))]


def read_mode06(link, vehicle):
    """Query supported Mode 06 OBDMIDs and decode all test results."""
    meta = VEHICLE_META.get(vehicle, VEHICLE_META["xj"])
    out = {
        "supported": meta["supports_obd2"],
        "tests": [],
        "pass_count": 0,
        "fail_count": 0,
        "note": None,
    }
    if not meta["supports_obd2"]:
        out["note"] = "Pre-OBD-II 1994 Jeep XJ (Chrysler SCI) does not support SAE J1979 Mode 06."
        return out

    supported_mids = []
    for base in (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0):
        try:
            resp = link.request(bytes([0x06, base]))
        except LinkError:
            resp = None
        mids = _parse_supported_bitmask(resp, base)
        supported_mids.extend(m for m in mids if m not in (0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0))
        if (base + 0x20) not in mids:
            break

    for mid in supported_mids:
        try:
            resp = link.request(bytes([0x06, mid]))
        except LinkError:
            continue
        out["tests"].extend(parse_mode06_records(resp))

    out["pass_count"] = sum(1 for t in out["tests"] if t["passed"])
    out["fail_count"] = sum(1 for t in out["tests"] if not t["passed"])
    if not out["tests"]:
        out["note"] = "No Mode 06 test results returned by ECU."
    return out


# ---------------------------------------------------------------------------
# Auto Health Check (aggregates Mode 09, DTCs, Readiness, Freeze Frame, Mode 06, Live)
# ---------------------------------------------------------------------------

def read_all_dtcs(link, vehicle):
    """Read stored, pending, and permanent DTCs in a unified structure."""
    if vehicle == "xj":
        codes, ok, _ = link.read_codes()
        stored = [{"code": f"SCI-{c:02X}", "description": describe_code(c)} for c in codes]
        return {
            "stored": stored,
            "pending": [],
            "permanent": [],
            "checksum_ok": ok,
        }
    out = {"stored": [], "pending": [], "permanent": []}
    for mode, key in ((0x03, "stored"), (0x07, "pending"), (0x0A, "permanent")):
        try:
            codes = link.read_dtcs(mode)
        except LinkError:
            codes = []
        out[key] = [{"code": c, "description": describe_dtc(c)} for c in codes]
    return out


def read_live_snapshot(link, vehicle, pids=None):
    """Read one snapshot of live parameters for health report inclusion."""
    if vehicle == "trx":
        by_pid = TRX_BY_PID
        pid_list = pids or [p.pid for p in TRX_PARAMS if p.default_on]
    elif vehicle == "fj":
        by_pid = FJ_ALL_BY_ID
        pid_list = pids or (
            [p.pid for p in FJ_PARAMS if p.default_on]
            + [p.pid for p in FJ_ENHANCED_PARAMS.values() if p.default_on]
        )
    else:
        by_pid = PARAMS_BY_PID
        pid_list = pids or [p.pid for p in PARAMS if p.default_on]

    rows = []
    for pid in pid_list:
        p = by_pid.get(pid)
        if not p:
            continue
        try:
            if vehicle == "fj":
                val = link.read_any(pid)
            else:
                val = link.read_param(pid)
        except LinkError:
            continue
        rows.append({
            "pid": f"{pid:02X}" if isinstance(pid, int) else str(pid),
            "name": p.name,
            "value": val,
            "unit": p.unit,
        })
    return rows


def run_health_check(link, vehicle, live_stats=None):
    """Run full pro-tool Auto Health Check and return JSON-serializable report dict."""
    ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    veh_info = read_vehicle_info(link, vehicle)
    dtcs = read_all_dtcs(link, vehicle)
    readiness = read_im_readiness(link, vehicle)
    freeze = read_freeze_frame(link, vehicle)
    mode06 = read_mode06(link, vehicle)
    snapshot = read_live_snapshot(link, vehicle)

    # Enrich live snapshot with min/max/avg if caller has active LiveStats
    if live_stats is not None:
        for row in snapshot:
            st = live_stats.get_by_key(row["pid"])
            if st:
                row["min"] = st["min"]
                row["max"] = st["max"]
                row["avg"] = st["avg"]

    total_dtcs = len(dtcs["stored"]) + len(dtcs["pending"]) + len(dtcs["permanent"])
    mil_on = False
    if readiness.get("since_clear"):
        mil_on = bool(readiness["since_clear"]["mil_on"])
    elif dtcs["stored"]:
        mil_on = True

    if total_dtcs == 0 and mode06["fail_count"] == 0:
        overall = "HEALTHY"
    elif mode06["fail_count"] > 0 or len(dtcs["stored"]) > 0:
        overall = "ATTENTION REQUIRED"
    else:
        overall = "ADVISORY"

    return {
        "generated_at": ts,
        "overall_status": overall,
        "mil_on": mil_on,
        "total_dtcs": total_dtcs,
        "vehicle_info": veh_info,
        "dtcs": dtcs,
        "readiness": readiness,
        "freeze_frame": freeze,
        "mode06": mode06,
        "live_snapshot": snapshot,
        "unimplemented_pro_features": list(UNIMPLEMENTED_PRO_FEATURES),
    }


# ---------------------------------------------------------------------------
# Live Data Statistics (Min / Max / Avg)
# ---------------------------------------------------------------------------

class LiveStats:
    """Track per-PID current, min, max, and running average for numeric PIDs."""

    def __init__(self):
        self._data = {}

    def reset(self):
        self._data.clear()

    @staticmethod
    def _key(pid):
        return f"{pid:02X}" if isinstance(pid, int) else str(pid)

    def update(self, pid, value):
        k = self._key(pid)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            self._data[k] = {"current": value, "min": None, "max": None, "avg": None, "count": 1}
            return self._data[k]
        f = float(value)
        rec = self._data.get(k)
        if rec is None or rec["min"] is None:
            rec = {"current": f, "min": f, "max": f, "sum": f, "count": 1, "avg": f}
        else:
            rec["current"] = f
            if f < rec["min"]:
                rec["min"] = f
            if f > rec["max"]:
                rec["max"] = f
            rec["sum"] += f
            rec["count"] += 1
            rec["avg"] = rec["sum"] / rec["count"]
        self._data[k] = rec
        return rec

    def get(self, pid):
        return self._data.get(self._key(pid))

    def get_by_key(self, key):
        return self._data.get(str(key))


# ---------------------------------------------------------------------------
# Session Recording & Playback (JSONL + CSV)
# ---------------------------------------------------------------------------

class SessionRecorder:
    """Record live data frames to JSONL (for exact playback) and CSV."""

    def __init__(self, vehicle, pids, by_pid, out_dir="."):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.jsonl_path = os.path.join(out_dir, f"{vehicle}-session-{stamp}.jsonl")
        self.csv_path = os.path.join(out_dir, f"{vehicle}-session-{stamp}.csv")
        self.vehicle = vehicle
        self.pids = list(pids)
        self.by_pid = by_pid
        self.start_ts = time.monotonic()
        self.frame_count = 0

        self._jf = open(self.jsonl_path, "w", encoding="utf-8")
        meta = {
            "type": "meta",
            "vehicle": vehicle,
            "started_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "pids": [
                {
                    "id": pid,
                    "key": f"{pid:02X}" if isinstance(pid, int) else str(pid),
                    "name": by_pid[pid].name,
                    "unit": by_pid[pid].unit,
                }
                for pid in self.pids if pid in by_pid
            ],
        }
        self._jf.write(json.dumps(meta) + "\n")
        self._jf.flush()

        self._cf = open(self.csv_path, "w", newline="", encoding="utf-8")
        self._cw = csv.writer(self._cf)
        self._cw.writerow(["elapsed_s"] + [f"{by_pid[p].name} ({by_pid[p].unit})" for p in self.pids if p in by_pid])
        self._cf.flush()

    def write(self, values):
        elapsed = round(time.monotonic() - self.start_ts, 3)
        frame = {
            "type": "frame",
            "elapsed_s": elapsed,
            "values": {
                (f"{k:02X}" if isinstance(k, int) else str(k)): v
                for k, v in values.items()
            },
        }
        self._jf.write(json.dumps(frame) + "\n")
        self._jf.flush()
        self._cw.writerow([f"{elapsed:.3f}"] + [values.get(p, "") for p in self.pids if p in self.by_pid])
        self._cf.flush()
        self.frame_count += 1

    def close(self):
        self._jf.close()
        self._cf.close()


class SessionPlayer:
    """Load and step/play back a recorded JSONL session log."""

    def __init__(self, path):
        self.path = path
        self.vehicle = "xj"
        self.started_at = ""
        self.pids = []
        self.frames = []
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if obj.get("type") == "meta":
                    self.vehicle = obj.get("vehicle", "xj")
                    self.started_at = obj.get("started_at", "")
                    self.pids = obj.get("pids", [])
                elif obj.get("type") == "frame":
                    self.frames.append(obj)

    def __len__(self):
        return len(self.frames)

    def frame(self, index):
        if not self.frames:
            return None
        idx = max(0, min(index, len(self.frames) - 1))
        return self.frames[idx]
