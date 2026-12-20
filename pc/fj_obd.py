"""Standard OBD-II for a 2012 Toyota FJ Cruiser (4.0L 1GR-FE V6, A750F 5-speed automatic).

ISO 15765-4, 11-bit IDs, 500 kbit/s, through the OBD-II connector.

Services used:
  Mode 01  live data (with PID support-bitmap gating)
  Mode 03  stored codes
  Mode 04  clear codes  (allowed; the FJ has no Secure Gateway)
  Mode 07  pending codes
  Mode 0A  permanent codes
  Mode 21  Toyota enhanced reads (ATF temps, gear, lock-up)

Adapters:
  ELM327 / STN USB (or Bluetooth bound to a serial port)
  Arduino Nano + MCP2515, sketch arduino/trx_can

DEMO / DEMO-CAN simulate a 1GR-FE on a repeating loop so the laptop side can
be proven without an adapter or vehicle.

Toyota enhanced PID definitions from OBDb Toyota-FJ-Cruiser
(https://github.com/OBDb/Toyota-FJ-Cruiser), licensed CC BY-SA 4.0.
See pc/fj_enhanced_pids.json for the full attribution.
"""

import json
import os
import sys
import time

from trx_obd import (
    CanTransport,
    ElmTransport,
    FakeCan as _TrxFakeCan,
    FakeElm as _TrxFakeElm,
    LinkError,
    _FakeSerial,
    _collect_prompt,
    _emit_isotp,
    _open_serial,
    _pad8,
    _pct_byte,
    _pct255,
    _temp_byte,
    _temp_f,
    _trim,
    _trim_byte,
    _u16,
    _usb_candidates,
    format_dtc,
    hexs,
    identify_port,
    parse_dtcs,
    describe_dtc,
)

# Physical request/response IDs (same as TRX — same OBD-II functional address).
REQUEST_ID = 0x7E0
RESPONSE_ID = 0x7E8

# Mode 01 PID that is NOT a real PID but is used by TRX for computed boost.
# The FJ is naturally aspirated — there is no boost parameter.
# Keep this check here so tests can verify its absence.
BOOST_PID = 0x100  # TRX only — not in FJ_PARAMS

# Services the FJ allows. Mode 04 (clear codes) is included because there is no
# Secure Gateway. All other write / manufacturer-enhanced services are refused.
FJ_READ_SERVICES = {0x01, 0x02, 0x03, 0x04, 0x06, 0x07, 0x09, 0x0A, 0x21}
# The only Mode 21 commands this profile sends (from OBDb, confirmed on model year 2012).
FJ_ENHANCED_COMMANDS = {bytes([0x21, 0x82]), bytes([0x21, 0x85])}

# Internal string keys for Toyota enhanced parameters so they can never collide
# with the integer Mode 01 PID space.
ENH_ATF_PAN = "FJ_ATF_PAN_T"
ENH_ATF_TQC = "FJ_ATF_TQC_T"
ENH_GEAR = "FJ_GEAR"
ENH_LOCKUP = "FJ_TQC_LOCKUP"

# Load the enhanced PID definitions from the companion JSON file.
_HERE = os.path.dirname(os.path.abspath(__file__))


def _enhanced_pids_path():
    """Repo checkout: next to this module. Installed package: data-files put it in sys.prefix."""
    beside = os.path.join(_HERE, "fj_enhanced_pids.json")
    if os.path.exists(beside):
        return beside
    installed = os.path.join(sys.prefix, "fj_enhanced_pids.json")
    return installed if os.path.exists(installed) else beside


with open(_enhanced_pids_path(), encoding="utf-8") as _f:
    ENHANCED_PID_DEFS = json.load(_f)


def _lambda_b(data):
    """PID 0x24/0x28: equivalence ratio from the two MSBs (AB)."""
    return round((2 / 65536) * _u16(data), 3)


def _lambda_bytes(lam):
    ab = int(round(lam * 32768))
    return bytes([ab >> 8, ab & 0xFF, 0x40, 0x00])


def _cat_temp_f(data):
    """PIDs 0x3C–0x3F: ((A*256)+B)/10 - 40 degC, converted to degF."""
    c = _u16(data) / 10 - 40
    return round(c * 1.8 + 32)


def _cat_temp_encode_f(deg_f):
    """Inverse of _cat_temp_f for the simulator."""
    c = (deg_f - 32) / 1.8
    raw = int(round((c + 40) * 10))
    raw = max(0, min(65535, raw))
    return bytes([raw >> 8, raw & 0xFF])


class ObdParam:
    def __init__(self, pid, name, unit, decode, default_on):
        self.pid = pid
        self.name = name
        self.unit = unit
        self.decode = decode
        self.default_on = default_on

    @property
    def label(self):
        return f"{self.name} ({self.unit})" if self.unit else self.name


FJ_PARAMS = [
    ObdParam(0x0C, "Engine speed", "rpm",    lambda d: round(_u16(d) / 4),          True),
    ObdParam(0x0D, "Vehicle speed", "mph",   lambda d: round(d[0] * 0.621371),       True),
    ObdParam(0x05, "Coolant temp", "°F",     _temp_f,                                True),
    ObdParam(0x0F, "Intake air temp", "°F",  _temp_f,                                True),
    ObdParam(0x04, "Engine load", "%",       _pct255,                                True),
    ObdParam(0x11, "Throttle position", "%", _pct255,                                True),
    ObdParam(0x0B, "Manifold pressure", "kPa", lambda d: d[0],                       True),
    ObdParam(0x33, "Barometric pressure", "kPa", lambda d: d[0],                     True),
    ObdParam(0x0E, "Timing advance", "deg",  lambda d: round(d[0] / 2 - 64, 1),      True),
    ObdParam(0x10, "Mass air flow", "g/s",   lambda d: round(_u16(d) / 100, 2),      True),
    ObdParam(0x06, "Short-term fuel trim bank 1", "%", _trim,                        True),
    ObdParam(0x07, "Long-term fuel trim bank 1", "%",  _trim,                        True),
    ObdParam(0x08, "Short-term fuel trim bank 2", "%", _trim,                        True),
    ObdParam(0x09, "Long-term fuel trim bank 2", "%",  _trim,                        True),
    # Wide-range A/F sensors upstream (bank 1 = PID 0x24, bank 2 = PID 0x28)
    ObdParam(0x24, "O2/A-F bank 1 sensor 1", "lambda", _lambda_b,                   True),
    ObdParam(0x28, "O2/A-F bank 2 sensor 1", "lambda", _lambda_b,                   True),
    # Downstream narrow-band sensors
    ObdParam(0x15, "O2 bank 1 sensor 2", "V", lambda d: round(d[0] / 200, 3),       True),
    ObdParam(0x19, "O2 bank 2 sensor 2", "V", lambda d: round(d[0] / 200, 3),       True),
    # Catalyst temperatures (degF, formula: ((A*256)+B)/10 - 40 degC then to F)
    ObdParam(0x3C, "Catalyst temp B1S1", "°F", _cat_temp_f,                          True),
    ObdParam(0x3D, "Catalyst temp B2S1", "°F", _cat_temp_f,                          True),
    ObdParam(0x3E, "Catalyst temp B1S2", "°F", _cat_temp_f,                          True),
    ObdParam(0x3F, "Catalyst temp B2S2", "°F", _cat_temp_f,                          True),
    ObdParam(0x2F, "Fuel level", "%",     _pct255,                                   True),
    ObdParam(0x42, "Battery voltage", "V", lambda d: round(_u16(d) / 1000, 2),       True),
    ObdParam(0x49, "Accelerator pedal", "%", _pct255,                                False),
    ObdParam(0x46, "Ambient air temp", "°F", _temp_f,                                False),
    ObdParam(0x1F, "Engine run time", "s",  lambda d: _u16(d),                       False),
    ObdParam(0x5C, "Engine oil temp", "°F", _temp_f,                                 False),
]
FJ_BY_PID = {p.pid: p for p in FJ_PARAMS}

# Enhanced parameters keyed by string ID.
FJ_ENHANCED_PARAMS = {
    ENH_ATF_PAN: ObdParam(ENH_ATF_PAN, "ATF pan temp (Toyota enhanced)",       "°F", None, True),
    ENH_ATF_TQC: ObdParam(ENH_ATF_TQC, "ATF torque converter temp (Toyota enhanced)", "°F", None, True),
    ENH_GEAR:    ObdParam(ENH_GEAR,    "Gear (Toyota enhanced)",                "",   None, True),
    ENH_LOCKUP:  ObdParam(ENH_LOCKUP,  "Lock-up (Toyota enhanced)",             "",   None, True),
}

# All Mode 01 PIDs the simulator knows (enhanced params are not in here).
_MODE01_PIDS = {p.pid for p in FJ_PARAMS}


def _support_payload(base):
    """Four-byte SAE bitmap for PIDs base+1 .. base+0x20. Bit 0 means next page exists."""
    bits = 0
    for pid in _MODE01_PIDS:
        if base < pid <= base + 0x20:
            bits |= 1 << (0x20 - (pid - base))
    if any(pid > base + 0x20 for pid in _MODE01_PIDS):
        bits |= 1
    return bits.to_bytes(4, "big")


# --- Fault code helpers (reuse trx_obd's implementations) -------------------
# parse_dtcs, format_dtc, describe_dtc are imported from trx_obd above.


# --- Simulated FJ Cruiser ----------------------------------------------------

class FjModel:
    """1GR-FE on a repeating 30 s loop: idle, cruise, light acceleration.

    MAP is always below baro (naturally aspirated). The drive follows a repeating
    80 s A750F cycle: pull away, upshifts 1-2-3-4-5, lock-up, lift-foot downshifts,
    a kickdown, and a stop. Two simulated fault codes are stored.
    """

    def __init__(self):
        self.t0 = time.monotonic()
        self.services = []
        self._stored_codes = [(0x04, 0x56), (0x01, 0x71)]  # P0456, P0171
        self._pending_codes = [(0x01, 0x71)]                # P0171 pending
        self._codes_cleared = False

    def _clear_codes(self):
        self._stored_codes = []
        self._pending_codes = []
        self._codes_cleared = True

    # Simulated drive cycle (seconds, mph, gear, throttle %, lock-up). The A750F
    # shifts up as speed rises, locks the torque converter in 4th/5th, and
    # downshifts on a lift or a kickdown. Loops every SHIFT_CYCLE_S seconds.
    DRIVE_CYCLE = [
        (0.0, 0.0, 1, 3, False),
        (3.0, 0.0, 1, 3, False),
        (4.0, 1.0, 1, 20, False),
        (8.0, 12.0, 1, 22, False),
        (8.3, 12.5, 2, 20, False),
        (12.0, 22.0, 2, 22, False),
        (12.3, 22.5, 3, 20, False),
        (17.0, 33.0, 3, 22, False),
        (17.3, 33.5, 4, 20, False),
        (21.0, 41.0, 4, 18, False),
        (22.0, 43.0, 4, 17, True),
        (22.3, 43.5, 5, 16, True),
        (30.0, 55.0, 5, 17, True),
        (33.0, 57.0, 5, 16, True),
        (34.0, 56.0, 5, 4, True),
        (36.0, 52.0, 5, 3, False),
        (38.0, 47.0, 5, 3, False),
        (38.3, 46.5, 4, 3, False),
        (41.0, 40.0, 4, 3, False),
        (41.3, 39.5, 3, 3, False),
        (43.0, 36.0, 3, 35, False),
        (44.0, 38.0, 3, 60, False),
        (46.0, 44.0, 3, 62, False),
        (46.3, 44.5, 4, 58, False),
        (49.0, 52.0, 4, 45, False),
        (49.5, 53.0, 4, 40, True),
        (51.0, 56.0, 4, 30, True),
        (51.3, 56.5, 5, 28, True),
        (55.0, 60.0, 5, 22, True),
        (56.0, 60.0, 5, 70, False),
        (56.3, 60.0, 3, 72, False),
        (59.0, 64.0, 3, 65, False),
        (59.3, 64.5, 4, 60, False),
        (62.0, 68.0, 4, 40, True),
        (65.0, 66.0, 4, 8, True),
        (66.0, 62.0, 4, 4, False),
        (68.0, 55.0, 4, 3, False),
        (68.3, 54.0, 3, 3, False),
        (71.0, 42.0, 3, 3, False),
        (71.3, 41.0, 2, 3, False),
        (74.0, 25.0, 2, 3, False),
        (74.3, 22.0, 1, 8, False),
        (77.0, 6.0, 1, 10, False),
        (78.5, 0.0, 1, 3, False),
        (80.0, 0.0, 1, 3, False),
    ]
    SHIFT_CYCLE_S = 80.0
    # Engine rpm per mph for each A750F gear (3.520/2.042/1.400/1.000/0.716, axle ~3.73, P265/70R17).
    RPM_PER_MPH = {1: 138.0, 2: 80.0, 3: 55.0, 4: 39.3, 5: 28.1}
    SHIFT_BLEND_S = 0.7

    def _drive(self, t):
        """Interpolate the drive cycle at time t (seconds into the loop).

        Returns mph, gear, throttle, lock-up and rpm. During the SHIFT_BLEND_S after a
        gear change the rpm moves from the old gear's speed to the new gear's speed.
        """
        pts = self.DRIVE_CYCLE
        i = 0
        while i + 1 < len(pts) and pts[i + 1][0] <= t:
            i += 1
        t0, v0, gear, th0, lock = pts[i]
        if i + 1 < len(pts):
            t1, v1, _g, th1, _l = pts[i + 1]
            u = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
        else:
            v1, th1, u = v0, th0, 0.0
        mph = v0 + (v1 - v0) * u
        throttle = th0 + (th1 - th0) * u

        def coupled(g, v, lk):
            r = v * self.RPM_PER_MPH[g]
            if not lk:
                r *= 1.05  # torque converter slip when unlocked
            return r

        rpm = coupled(gear, mph, lock)
        # gear change happens at the start of this segment if the previous point had another gear
        if i > 0 and pts[i - 1][2] != gear and t - t0 < self.SHIFT_BLEND_S:
            prev_gear, prev_lock = pts[i - 1][2], pts[i - 1][4]
            b = (t - t0) / self.SHIFT_BLEND_S
            rpm = coupled(prev_gear, mph, prev_lock) * (1 - b) + coupled(gear, mph, lock) * b
        if mph < 1.0:
            rpm = 700.0 + 40.0 * min(1.0, throttle / 20.0) if throttle > 6 else 700.0
        else:
            rpm = max(rpm, 750.0)
        return mph, gear, throttle, lock, rpm

    def scene(self):
        t = (time.monotonic() - self.t0) % self.SHIFT_CYCLE_S
        mph, gear, throttle, lock, rpm = self._drive(t)
        baro = 100  # kPa
        moving = mph >= 1.0
        thr = max(0.0, min(100.0, throttle))
        load = max(8.0, min(95.0, 12.0 + thr * 0.9 + (rpm - 700) / 200.0))
        rich = int(t * 4) % 2 == 0
        phase = "idle" if not moving else ("accel" if thr >= 30 else ("decel" if thr < 10 else "cruise"))
        return {
            "phase": phase,
            "rpm": round(rpm), "mph": round(mph, 1), "coolant_f": 191, "iat_f": 92,
            "load": round(load, 1), "throttle": round(thr, 1),
            "pedal": round(min(100.0, thr * 0.92 + 1.5), 1),
            "map": int(min(96, 32 + thr * 0.85 + (10 if moving else 0))), "baro": baro,
            "timing": round(24 - thr * 0.15, 1), "maf": round(4.0 + rpm * load / 9000.0, 2),
            "stft1": -1.0 if rich else 1.2, "ltft1": 2.4,
            "stft2": 0.8 if rich else -0.9, "ltft2": 1.8,
            "lambda1": 0.98 if rich else 1.03,
            "lambda2": 0.99 if rich else 1.02,
            "o2v1": 0.80 if rich else 0.12,
            "o2v2": 0.76 if rich else 0.14,
            "cat11_f": 950 + int(load * 3), "cat21_f": 970 + int(load * 3),
            "cat12_f": 890 + int(load * 2), "cat22_f": 910 + int(load * 2),
            "fuel": 68, "volts": 14.2, "oil_f": 192, "ambient_f": 72,
            "run_time": int(t) + 60,
            "atf_f": 160 + min(20.0, t / 4.0),
            "gear": gear, "lockup": lock,
        }

    def request(self, payload):
        """OBD payload in, response payload out, or None when the ECU would stay silent."""
        if payload and payload[0] == 0x21 and bytes(payload) not in FJ_ENHANCED_COMMANDS:
            raise LinkError(
                "Only the Toyota enhanced reads 21 82 (ATF temps) and 21 85 (gear, lock-up) "
                "are allowed for the FJ profile."
            )
        if not payload or payload[0] not in FJ_READ_SERVICES:
            return None
        self.services.append(payload[0])
        mode = payload[0]
        if mode == 0x01:
            return self._mode01(payload)
        if mode == 0x03:
            return self._dtc_response(0x43, self._stored_codes)
        if mode == 0x04:
            self._clear_codes()
            return bytes([0x44])
        if mode == 0x07:
            return self._dtc_response(0x47, self._pending_codes)
        if mode == 0x0A:
            return bytes([0x4A, 0x00])
        if mode == 0x02:
            return self._mode02(payload)
        if mode == 0x06:
            return self._mode06(payload)
        if mode == 0x09:
            return self._mode09(payload)
        if mode == 0x21:
            return self._mode21(payload)
        return None

    def _mode09(self, payload):
        if len(payload) < 2:
            return None
        info_type = payload[1]
        if info_type == 0x02:
            return bytes([0x49, 0x02, 0x01]) + b"DEMOFJ1SIMULATED1"
        if info_type == 0x04:
            return bytes([0x49, 0x04, 0x01]) + b"33583000        "  # 16-byte demo CALID
        if info_type == 0x06:
            return bytes([0x49, 0x06, 0x01, 0x5E, 0x7A, 0x20, 0x12])
        if info_type == 0x0A:
            return bytes([0x49, 0x0A, 0x01]) + b"ECM-EngineControl   "
        return None

    def _mode02(self, payload):
        if len(payload) < 3 or payload[2] != 0x00:
            return None
        pid = payload[1]
        if not self._stored_codes:
            if pid == 0x02:
                return bytes([0x42, 0x02, 0x00, 0x00, 0x00])
            return None
        if pid == 0x02:
            a, b = self._stored_codes[0]
            return bytes([0x42, 0x02, 0x00, a, b])
        ff = {
            "load": 42.0, "coolant_f": 192.0, "stft1": 1.6, "ltft1": 3.1,
            "stft2": -0.8, "ltft2": 2.3, "map": 58.0, "baro": 100.0,
            "rpm": 1950.0, "mph": 55.0, "timing": 26.0, "iat_f": 88.0,
            "maf": 24.5, "throttle": 22.0, "volts": 14.2,
            "o2v1": 0.62, "o2v2": 0.44, "lambda1": 1.00, "lambda2": 1.01,
            "cat11_f": 1120.0, "cat21_f": 1105.0, "cat12_f": 1080.0, "cat22_f": 1010.0,
            "fuel": 65.0, "oil_f": 195.0, "ambient_f": 72.0, "run_time": 420,
        }
        data = self._encode(pid, ff)
        if data is None:
            return None
        return bytes([0x42, pid, 0x00]) + data

    @staticmethod
    def _m06_rec(mid, tid, uasid, val, mn, mx):
        return bytes([
            mid, tid, uasid,
            (val >> 8) & 0xFF, val & 0xFF,
            (mn >> 8) & 0xFF, mn & 0xFF,
            (mx >> 8) & 0xFF, mx & 0xFF,
        ])

    def _mode06(self, payload):
        if len(payload) < 2:
            return None
        mid = payload[1]
        if mid == 0x00:
            return bytes([0x46, 0x00, 0x80, 0x00, 0x00, 0x01])  # 0x01 + 0x20
        if mid == 0x20:
            return bytes([0x46, 0x20, 0xC0, 0x00, 0x00, 0x11])  # 0x21, 0x22, 0x3C + 0x40
        if mid == 0x40:
            return bytes([0x46, 0x40, 0x00, 0x00, 0x00, 0x01])  # + 0x60
        if mid == 0x60:
            return bytes([0x46, 0x60, 0x00, 0x00, 0x00, 0x01])  # + 0x80
        if mid == 0x80:
            return bytes([0x46, 0x80, 0x00, 0x00, 0x00, 0x01])  # + 0xA0
        if mid == 0xA0:
            return bytes([0x46, 0xA0, 0x80, 0x00, 0x00, 0x00])  # 0xA1
        cat1_val = 820 if self._stored_codes else 240  # FAIL when P0420 active
        records = {
            0x01: self._m06_rec(0x01, 0x01, 0x0B, 455, 300, 600),
            0x21: self._m06_rec(0x21, 0x81, 0x04, cat1_val, 0, 650),
            0x22: self._m06_rec(0x22, 0x81, 0x04, 210, 0, 650),
            0x3C: self._m06_rec(0x3C, 0x81, 0x29, 32, 0, 160),
            0xA1: self._m06_rec(0xA1, 0x0B, 0x01, 0, 0, 50),
        }
        rec = records.get(mid)
        return (bytes([0x46]) + rec) if rec else None

    def _dtc_response(self, echo_byte, code_list):
        out = bytearray([echo_byte, len(code_list)])
        for a, b in code_list:
            out += bytes([a, b])
        return bytes(out)

    def _mode01(self, payload):
        if len(payload) < 2:
            return None
        pid = payload[1]
        if pid in (0x00, 0x20, 0x40, 0x60):
            return bytes([0x41, pid]) + _support_payload(pid)
        s = self.scene()
        data = self._encode(pid, s)
        if data is None:
            return None
        return bytes([0x41, pid]) + data

    def _mode21(self, payload):
        if len(payload) < 2:
            return None
        cmd = payload[1]
        s = self.scene()
        if cmd == 0x82:
            # ATF pan temp and torque converter temp
            atf_c = (s["atf_f"] - 32) / 1.8
            raw = int(round((atf_c + 40) * 256))
            raw = max(0, min(65535, raw))
            pan_bytes = bytes([raw >> 8, raw & 0xFF])
            # Torque converter is typically a few degrees warmer when locked
            tqc_c = atf_c + (1.5 if s["lockup"] else 0.5)
            raw2 = int(round((tqc_c + 40) * 256))
            raw2 = max(0, min(65535, raw2))
            tqc_bytes = bytes([raw2 >> 8, raw2 & 0xFF])
            return bytes([0x61, 0x82]) + pan_bytes + tqc_bytes
        if cmd == 0x85:
            gear = max(1, min(5, int(s["gear"])))
            lockup_byte = 0x80 if s["lockup"] else 0x00
            return bytes([0x61, 0x85, gear, lockup_byte])
        return None

    def _encode(self, pid, s):
        map_kpa = max(0, min(255, int(round(s["map"]))))
        table = {
            0x01: (
                bytes([0x80 | len(self._stored_codes), 0x07, 0xE5, 0x04])
                if self._stored_codes else bytes([0x00, 0x07, 0xE5, 0xE5])
            ),
            0x04: bytes([_pct_byte(s["load"])]),
            0x05: bytes([_temp_byte(s["coolant_f"])]),
            0x06: bytes([_trim_byte(s["stft1"])]),
            0x07: bytes([_trim_byte(s["ltft1"])]),
            0x08: bytes([_trim_byte(s["stft2"])]),
            0x09: bytes([_trim_byte(s["ltft2"])]),
            0x0B: bytes([map_kpa]),
            0x0C: bytes([int(s["rpm"] * 4) >> 8, int(s["rpm"] * 4) & 0xFF]),
            0x0D: bytes([int(round(s["mph"] / 0.621371))]),
            0x0E: bytes([int(round((s["timing"] + 64) * 2))]),
            0x0F: bytes([_temp_byte(s["iat_f"])]),
            0x10: bytes([int(s["maf"] * 100) >> 8, int(s["maf"] * 100) & 0xFF]),
            0x11: bytes([_pct_byte(s["throttle"])]),
            0x15: bytes([int(round(s["o2v1"] * 200)), _trim_byte(s["stft1"])]),
            0x19: bytes([int(round(s["o2v2"] * 200)), _trim_byte(s["stft2"])]),
            0x1F: bytes([int(s["run_time"]) >> 8, int(s["run_time"]) & 0xFF]),
            0x24: _lambda_bytes(s["lambda1"]),
            0x28: _lambda_bytes(s["lambda2"]),
            0x2F: bytes([_pct_byte(s["fuel"])]),
            0x33: bytes([int(s["baro"])]),
            0x3C: _cat_temp_encode_f(s["cat11_f"]),
            0x3D: _cat_temp_encode_f(s["cat21_f"]),
            0x3E: _cat_temp_encode_f(s["cat12_f"]),
            0x3F: _cat_temp_encode_f(s["cat22_f"]),
            0x21: bytes([0x00, 0x12]) if self._stored_codes else bytes([0x00, 0x00]),
            0x31: bytes([0x0D, 0x5C]) if self._stored_codes else bytes([0x00, 0x00]),
            0x41: bytes([0x00, 0x07, 0xE5, 0x04 if self._stored_codes else 0xE5]),
            0x42: bytes([int(s["volts"] * 1000) >> 8, int(s["volts"] * 1000) & 0xFF]),
            0x4D: bytes([0x00, 0x18]) if self._stored_codes else bytes([0x00, 0x00]),
            0x4E: bytes([0x10, 0x18]) if self._stored_codes else bytes([0x00, 0x00]),
            0x49: bytes([_pct_byte(s.get("pedal", s["throttle"]))]),
            0x46: bytes([_temp_byte(s["ambient_f"])]),
            0x5C: bytes([_temp_byte(s["oil_f"])]),
        }
        return table.get(pid)


# --- Fake serial devices (ELM327 and CAN bridge fronting FjModel) ------------

class FakeFjElm(_FakeSerial):
    """ELM327-shaped interface on FjModel, same protocol as TRX FakeElm."""

    def __init__(self):
        super().__init__()
        self.model = FjModel()
        self._header = None  # tracks the last ATSH command

    def _on_line(self, line):
        cmd = line.upper().replace(" ", "")
        if not cmd:
            return
        if cmd.startswith("AT"):
            at = cmd[2:]
            if cmd == "ATZ":
                self.rx += b"ELM327 v1.5\r>"
            elif at in ("E0", "L0", "S0", "H0", "SP6", "AL", "D"):
                self.rx += b"OK\r>"
            elif at.startswith("SH"):
                # Set header for enhanced requests
                self._header = at[2:]
                self.rx += b"OK\r>"
            else:
                self.rx += b"?\r>"
            return
        try:
            payload = bytes.fromhex(cmd)
        except ValueError:
            self.rx += b"?\r>"
            return
        resp = self.model.request(payload)
        if resp is None:
            self.rx += b"NO DATA\r>"
            return
        self.rx += (hexs(resp) + "\r>").encode("ascii")


class FakeFjCan(_FakeSerial):
    """Nano bridge protocol fronting FjModel, same framing as TRX FakeCan."""

    def __init__(self):
        super().__init__()
        self.model = FjModel()
        self.rx += b"TRXCAN 1.0 OK 8MHz\n"

    def _on_line(self, line):
        if line.upper().startswith("CLOCK"):
            mhz = line.split()[-1]
            self.rx += f"OK {mhz}MHz\n".encode("ascii")
            return
        parts = line.split()
        if len(parts) != 3 or parts[0].upper() != "C":
            return
        try:
            data = bytes.fromhex(parts[2])
        except ValueError:
            self.rx += b"ERR bad frame\n"
            return
        if not data or (data[0] & 0xF0) != 0x00:
            return
        n = data[0] & 0x0F
        resp = self.model.request(data[1:1 + n])
        if resp is None:
            return
        for frame in _emit_isotp(resp):
            self.rx += f"R {RESPONSE_ID:03X} {frame.hex()}\n".encode("ascii")


# --- FjLink: wraps a transport with FJ-specific behavior --------------------

class FjLink:
    """High-level FJ OBD link. Reuses ElmTransport / CanTransport from trx_obd."""

    def __init__(self, transport, demo=False):
        self.transport = transport
        self.demo = demo
        self.on_raw = None
        # Bitmap of supported Mode 01 PIDs, populated at connect time.
        self._supported_pids = set()
        self._supported_known = False

    def close(self):
        self.transport.close()

    def prepare(self, on_info, can_clock=8):
        self.transport.on_raw = lambda text: self.on_raw(text) if self.on_raw else None
        self.transport.prepare(on_info, can_clock)
        on_info("2012 Toyota FJ Cruiser (1GR-FE V6, A750F), standard OBD-II + Toyota enhanced.")
        if self.demo:
            on_info("DEMO: simulated 1GR-FE. Not connected to an FJ Cruiser.")
        self._probe_support(on_info)

    def _probe_support(self, on_info):
        """Read Mode 01 support bitmaps (00, 20, 40) and populate _supported_pids."""
        self._supported_pids = set()
        self._supported_known = False
        for base in (0x00, 0x20, 0x40):
            try:
                raw = self.transport.request(bytes([0x01, base]), timeout=1.5)
            except LinkError:
                break
            if len(raw) < 6 or raw[0] != 0x41 or raw[1] != base:
                break
            bits = int.from_bytes(raw[2:6], "big")
            for i in range(32):
                pid = base + (32 - i)
                if bits & (1 << i):
                    self._supported_pids.add(pid)
            # Bit 0 of the bitmap (LSB of the 4-byte value, i.e. bit position 0 in the loop)
            # indicates another page exists. The loop already added it via the PID calculation,
            # but we don't want to treat the support-bitmap PID itself as a data PID.
            # Remove the next base PID from the working set; it's a capability flag, not data.
            self._supported_pids.discard(base + 0x20)
            if not (bits & 0x01):
                break
        # Remove the base support PIDs themselves (0x00, 0x20, 0x40) from the data set.
        for b in (0x00, 0x20, 0x40):
            self._supported_pids.discard(b)
        self._supported_known = bool(self._supported_pids)
        if self._supported_known:
            on_info(f"Mode 01 support: {len(self._supported_pids)} PIDs confirmed.")
        else:
            on_info("Mode 01 support bitmap not read; polling every FJ parameter.")

    def supported_pids(self):
        """Mode 01 PIDs the ECU reported, or None when the bitmap could not be read."""
        return set(self._supported_pids) if self._supported_known else None

    def is_pid_supported(self, pid):
        if not self._supported_known:
            return True  # bitmap unknown: try the PID rather than hide it
        return pid in self._supported_pids

    def request(self, payload):
        """Send a raw OBD payload. Only the allowed services go through."""
        if not payload or payload[0] not in FJ_READ_SERVICES:
            raise LinkError(
                f"Service 0x{payload[0]:02X} is not permitted for the FJ profile. "
                "Allowed: 01 02 03 04 06 07 09 0A 21 (Toyota enhanced only)."
            )
        return self.transport.request(payload)

    def read_pid_bytes(self, pid):
        """Request a Mode 01 PID and return the data bytes (after the 41 xx echo)."""
        if pid not in FJ_BY_PID:
            raise LinkError(f"PID {pid:02X} has no FJ formula.")
        if self.demo:
            time.sleep(0.012)
        payload = self.request(bytes([0x01, pid]))
        if len(payload) < 2 or payload[0] != 0x41 or payload[1] != pid:
            raise LinkError(f"Bad Mode 01 reply for PID {pid:02X}: {hexs(payload)}")
        return payload[2:]

    def read_param(self, pid):
        return FJ_BY_PID[pid].decode(self.read_pid_bytes(pid))

    def read_any(self, pid):
        """Read a Mode 01 PID (int) or a Toyota enhanced parameter (string id)."""
        if isinstance(pid, str):
            return self.read_enhanced(pid)
        return self.read_param(pid)

    def read_enhanced(self, param_id):
        """Read one Toyota enhanced parameter. Returns the decoded value or raises LinkError."""
        if self.demo:
            time.sleep(0.012)
        if param_id in (ENH_ATF_PAN, ENH_ATF_TQC):
            return self._read_2182(param_id)
        if param_id in (ENH_GEAR, ENH_LOCKUP):
            return self._read_2185(param_id)
        raise LinkError(f"Unknown enhanced param ID: {param_id}")

    def _set_header_elm(self, header_hex):
        """Send ATSH<header> if transport is ELM-based. No-op for CAN transport."""
        if isinstance(self.transport, ElmTransport):
            self.transport._command(f"ATSH{header_hex}", 1.0)

    def _read_2182(self, param_id):
        """Command 21 82: ATF pan temp (bytes 0,1) and torque converter temp (bytes 2,3)."""
        if isinstance(self.transport, ElmTransport):
            self._set_header_elm("7E0")
        try:
            raw = self.request(bytes([0x21, 0x82]))
        except LinkError as e:
            if "NO DATA" in str(e):
                raise LinkError(f"{param_id}: no data from Toyota enhanced command 21 82")
            raise
        # raw = [0x61, 0x82, A, B, C, D, ...]
        if len(raw) < 6 or raw[0] != 0x61 or raw[1] != 0x82:
            raise LinkError(f"Unexpected reply to 21 82: {hexs(raw)}")
        A, B = raw[2], raw[3]
        C, D = raw[4], raw[5]
        atf_pan_c = (A * 256 + B) / 256 - 40
        atf_tqc_c = (C * 256 + D) / 256 - 40
        if param_id == ENH_ATF_PAN:
            return round(atf_pan_c * 1.8 + 32, 1)
        return round(atf_tqc_c * 1.8 + 32, 1)

    def _read_2185(self, param_id):
        """Command 21 85: gear (byte 0) and lock-up status (bit 7 of byte 1)."""
        if isinstance(self.transport, ElmTransport):
            self._set_header_elm("7E0")
        try:
            raw = self.request(bytes([0x21, 0x85]))
        except LinkError as e:
            if "NO DATA" in str(e):
                raise LinkError(f"{param_id}: no data from Toyota enhanced command 21 85")
            raise
        # raw = [0x61, 0x85, gear, lockup_byte, ...]
        if len(raw) < 4 or raw[0] != 0x61 or raw[1] != 0x85:
            raise LinkError(f"Unexpected reply to 21 85: {hexs(raw)}")
        if param_id == ENH_GEAR:
            return raw[2]
        return 1 if (raw[3] >> 7) & 1 else 0

    def read_gear_lockup(self):
        """One 21 85 request returning (gear, lock-up 0/1). Used by the Shift Log to poll fast."""
        if self.demo:
            time.sleep(0.012)
        if isinstance(self.transport, ElmTransport):
            self._set_header_elm("7E0")
        raw = self.request(bytes([0x21, 0x85]))
        if len(raw) < 4 or raw[0] != 0x61 or raw[1] != 0x85:
            raise LinkError(f"Unexpected reply to 21 85: {hexs(raw)}")
        return raw[2], (1 if (raw[3] >> 7) & 1 else 0)

    def read_dtcs(self, mode):
        """Read stored (03), pending (07), or permanent (0A) fault codes."""
        try:
            payload = self.request(bytes([mode]))
        except LinkError as e:
            if "NO DATA" in str(e):
                return []
            raise
        return parse_dtcs(payload)

    def clear_codes(self):
        """Send Mode 04. Returns the raw response bytes."""
        payload = self.request(bytes([0x04]))
        return payload

    def code_lines(self):
        lines = []
        for title, mode in (("Stored (Mode 03)", 0x03), ("Pending (Mode 07)", 0x07), ("Permanent (Mode 0A)", 0x0A)):
            codes = self.read_dtcs(mode)
            if not codes:
                lines.append(f"{title}: none")
                continue
            lines.append(f"{title}:")
            for code in codes:
                lines.append(f"  {code}  {describe_dtc(code)}")
        if self.demo:
            lines.append("DEMO: these codes are simulated, not read from an FJ Cruiser.")
        return lines

    def raw_request(self, data):
        payload = self.request(data)
        text = hexs(payload)
        if len(data) >= 2 and data[0] == 0x01 and data[1] in FJ_BY_PID:
            try:
                val = FJ_BY_PID[data[1]].decode(payload[2:])
                text += f"  ->  {val} {FJ_BY_PID[data[1]].unit}"
            except (IndexError, TypeError, ValueError):
                pass
        return f"Sent {hexs(data)}  ->  {text}"


# --- Link factory ------------------------------------------------------------

def open_link(port, adapter, on_info, can_clock=8):
    """Open an FJ link. port is DEMO, DEMO-CAN, auto, or a serial device."""
    key = (port or "").upper()
    if key.startswith("DEMO"):
        ser = FakeFjCan() if "CAN" in key else FakeFjElm()
        transport = CanTransport(ser) if "CAN" in key else ElmTransport(ser)
        link = FjLink(transport, demo=True)
        link.prepare(on_info, can_clock)
        return link

    kind, baud = adapter, None
    if port == "auto":
        last = None
        for cand in _usb_candidates():
            try:
                kind, baud = identify_port(cand, on_info)
                port = cand
                break
            except LinkError as e:
                last = e
        else:
            raise LinkError(str(last) if last else "No USB serial adapter found.")
    elif kind == "auto":
        kind, baud = identify_port(port, on_info)
    else:
        baud = 115200 if kind == "can" else 38400

    ser = _open_serial(port, baud)
    transport = CanTransport(ser) if kind == "can" else ElmTransport(ser)
    link = FjLink(transport, demo=False)
    try:
        link.prepare(on_info, can_clock)
    except Exception:
        ser.close()
        raise
    return link


# All parameter IDs for a full scan: Mode 01 pids + enhanced string keys.
ALL_PARAM_IDS = [p.pid for p in FJ_PARAMS] + [ENH_ATF_PAN, ENH_ATF_TQC, ENH_GEAR, ENH_LOCKUP]

# Combined by-id lookup (for CsvLog and display).
FJ_ALL_BY_ID = dict(FJ_BY_PID)
FJ_ALL_BY_ID.update(FJ_ENHANCED_PARAMS)


# --- CLI runner --------------------------------------------------------------

JEEP_ONLY_SWITCHES = ("--actuator", "--idle", "--fast-o2", "--normal-logic")

JEEP_ONLY_MSG = (
    "That switch is for the 1991-95 Jeep SCI bus. "
    "The FJ Cruiser profile uses standard OBD-II and Toyota enhanced reads only. "
    "Use --codes, --pids, --all, --adapter, --can-clock, or --clear-codes."
)


def run_cli(port, adapter, codes_only, pids, seconds, want_all, clear_codes, yes, can_clock,
            on_info=print, send=None):
    """Text-mode FJ scan."""
    link = open_link(port, adapter, on_info, can_clock)
    try:
        if send:
            print(link.raw_request(bytes.fromhex(send)))
            return
        if clear_codes:
            if not yes:
                print("Type YES to clear all stored and pending fault codes on the FJ Cruiser: ", end="", flush=True)
                answer = input().strip()
                if answer != "YES":
                    print("Aborted.")
                    return
            link.clear_codes()
            print("Codes cleared.")
        for line in link.code_lines():
            print(line)
        if codes_only:
            return
        # Build the PID list for live data.
        if want_all:
            active_pids = ALL_PARAM_IDS
        elif pids:
            active_pids = pids
        else:
            active_pids = [p.pid for p in FJ_PARAMS if p.default_on] + \
                          [ENH_ATF_PAN, ENH_ATF_TQC, ENH_GEAR, ENH_LOCKUP]

        # Filter Mode 01 PIDs against support bitmap; enhanced params are always attempted.
        filtered = []
        for pid in active_pids:
            if isinstance(pid, int) and not link.is_pid_supported(pid):
                on_info(f"Note: PID {pid:02X} not in support bitmap, skipping.")
                continue
            filtered.append(pid)
        active_pids = filtered

        from xj_scan import CsvLog
        log = CsvLog(active_pids, FJ_ALL_BY_ID, "fj")
        print(f"Logging to {log.path}  (Ctrl+C to stop)", flush=True)
        stop_at = time.monotonic() + seconds if seconds else None
        try:
            while stop_at is None or time.monotonic() < stop_at:
                values = {}
                for pid in active_pids:
                    try:
                        values[pid] = link.read_any(pid)
                    except LinkError as e:
                        values[pid] = ""
                        on_info(f"  {FJ_ALL_BY_ID[pid].name}: {e}")
                log.write(values)
                print(" | ".join(
                    f"{FJ_ALL_BY_ID[p].name}: {values[p]}{FJ_ALL_BY_ID[p].unit}"
                    for p in active_pids
                ), flush=True)
        except KeyboardInterrupt:
            pass
        finally:
            log.close()
            print(f"Saved {log.path}")
    finally:
        link.close()
