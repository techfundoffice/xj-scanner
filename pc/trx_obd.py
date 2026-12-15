"""Standard OBD-II for a 2023 Ram 1500 TRX (6.2L supercharged Hemi).

ISO 15765-4, 11-bit IDs, 500 kbit/s, through the OBD-II connector. This file
requests only published SAE J1979 services:

  Mode 01  live data
  Mode 02  freeze frame (raw send only)
  Mode 03  stored codes
  Mode 06  test results (raw send only)
  Mode 07  pending codes
  Mode 09  vehicle information (raw send only)
  Mode 0A  permanent codes

The truck's Secure Gateway forwards those reads and drops writes (Mode 04 clear,
Mode 08 actuator tests, manufacturer-enhanced services). This module refuses
the dropped services. It does not authenticate with AutoAuth and it does not
bypass the gateway.

Two adapters speak the same decoder:

  ELM327 / STN USB (or a Bluetooth adapter already bound to a serial port)
  Arduino Nano + MCP2515, sketch arduino/trx_can

DEMO and DEMO-CAN simulate the truck so the laptop side can be proven with
neither an adapter nor a vehicle. Horsepower is not an OBD reading. Transmission
fluid temperature is not a standard Mode 01 PID; no enhanced address is used.
"""

import math
import time

from xj_protocol import LinkError, hexs

# Physical request to the engine controller, and its response ID.
REQUEST_ID = 0x7E0
RESPONSE_ID = 0x7E8

# SAE J1979 modes a generic tool is allowed to send. Anything else is refused
# before it reaches the adapter, so a raw "04" cannot clear codes.
READ_SERVICES = {0x01, 0x02, 0x03, 0x06, 0x07, 0x09, 0x0A}

# Not a Mode 01 PID. The link reads MAP (0x0B) and baro (0x33) and subtracts.
BOOST_PID = 0x100

KPA_TO_PSI = 0.1450377

SGW_SHORT = (
    "Reads only. The Secure Gateway blocks clearing codes (Mode 04), actuator tests, "
    "and enhanced commands. This tool does not bypass it."
)

SGW_LONG = (
    "The 2023 Ram's Secure Gateway sits between the OBD port and the powertrain CAN bus. "
    "It forwards standard reads: live data (Mode 01), stored codes (Mode 03), pending codes "
    "(Mode 07), and permanent codes (Mode 0A). It drops writes from a generic adapter, including "
    "clearing codes (Mode 04) and dealer-level enhanced commands. Clearing codes needs a dealer tool "
    "or a scanner that has signed in through AutoAuth. This project does not implement AutoAuth "
    "and does not describe a bypass. Transmission temperature is not a standard Mode 01 PID, so it "
    "is not requested. Horsepower is not an OBD reading (the stock TRX rating is 702 hp)."
)


class SecureGatewayError(LinkError):
    """The user asked for a service the gateway blocks. Nothing was sent."""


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


def _u16(data):
    return (data[0] << 8) | data[1]


def _pct255(data):
    return round(data[0] * 100 / 255, 1)


def _trim(data):
    # SAE: (100/128)*A - 100, which is (A - 128) * 100/128.
    return round((data[0] - 128) * 100 / 128, 1)


def _temp_f(data):
    c = data[0] - 40
    return round(c * 1.8 + 32)


def _lambda(data):
    # PID 0x24/0x26: AB is the equivalence ratio. CD is a voltage this display does not use.
    return round((2 / 65536) * _u16(data), 3)


TRX_PARAMS = [
    ObdParam(0x0C, "Engine speed", "rpm", lambda d: round(_u16(d) / 4), True),
    ObdParam(0x0D, "Vehicle speed", "mph", lambda d: round(d[0] * 0.621371), True),
    ObdParam(0x05, "Coolant temp", "°F", _temp_f, True),
    ObdParam(0x0F, "Intake air temp", "°F", _temp_f, True),
    ObdParam(0x04, "Engine load", "%", _pct255, True),
    ObdParam(0x11, "Throttle position", "%", _pct255, True),
    ObdParam(BOOST_PID, "Boost (MAP - baro)", "psi", None, True),
    ObdParam(0x0B, "Manifold pressure", "kPa", lambda d: d[0], True),
    ObdParam(0x33, "Barometric pressure", "kPa", lambda d: d[0], True),
    ObdParam(0x0E, "Timing advance", "deg", lambda d: round(d[0] / 2 - 64, 1), True),
    ObdParam(0x06, "Short-term fuel trim bank 1", "%", _trim, True),
    ObdParam(0x07, "Long-term fuel trim bank 1", "%", _trim, True),
    ObdParam(0x08, "Short-term fuel trim bank 2", "%", _trim, True),
    ObdParam(0x09, "Long-term fuel trim bank 2", "%", _trim, True),
    # SAE sensor order: sensor 1 is bank 1 sensor 1, sensor 3 is bank 2 sensor 1.
    ObdParam(0x24, "O2 bank 1 sensor 1", "lambda", _lambda, True),
    ObdParam(0x26, "O2 bank 2 sensor 1", "lambda", _lambda, True),
    ObdParam(0x14, "O2 bank 1 sensor 1", "V", lambda d: round(d[0] / 200, 3), False),
    ObdParam(0x16, "O2 bank 2 sensor 1", "V", lambda d: round(d[0] / 200, 3), False),
    ObdParam(0x2F, "Fuel level", "%", _pct255, True),
    ObdParam(0x42, "Battery voltage", "V", lambda d: round(_u16(d) / 1000, 2), True),
    ObdParam(0x5C, "Engine oil temp", "°F", _temp_f, False),
    ObdParam(0x46, "Ambient air temp", "°F", _temp_f, False),
    ObdParam(0x10, "Mass air flow", "g/s", lambda d: round(_u16(d) / 100, 2), False),
]
TRX_BY_PID = {p.pid: p for p in TRX_PARAMS}

# Mode 01 PIDs the simulator (and the decoder) actually know. Boost is computed.
MODE01_PIDS = {p.pid for p in TRX_PARAMS if p.pid != BOOST_PID}


def _support_payload(base):
    """Four-byte SAE bitmap for PIDs base+1 .. base+0x20. Bit 0 means the next page exists."""
    bits = 0
    for pid in MODE01_PIDS:
        if base < pid <= base + 0x20:
            bits |= 1 << (0x20 - (pid - base))
    if any(pid > base + 0x20 for pid in MODE01_PIDS):
        bits |= 1
    return bits.to_bytes(4, "big")


DTC_TEXT = {
    "P0300": "Random or multiple cylinder misfire",
    "P0171": "System too lean (bank 1)",
    "P0172": "System too rich (bank 1)",
    "P0174": "System too lean (bank 2)",
    "P0175": "System too rich (bank 2)",
    "P0420": "Catalyst efficiency below threshold (bank 1)",
    "P0430": "Catalyst efficiency below threshold (bank 2)",
    "P0128": "Coolant temperature below thermostat regulating temperature",
    "P0455": "Evaporative emission system leak detected (large)",
    "P0456": "Evaporative emission system leak detected (very small)",
}


def format_dtc(a, b):
    kind = "PCBU"[(a >> 6) & 0x03]
    return f"{kind}{(a >> 4) & 0x03}{a & 0x0F:X}{b >> 4:X}{b & 0x0F:X}"


def describe_dtc(code):
    if code in DTC_TEXT:
        return DTC_TEXT[code]
    if code.startswith("P03") and len(code) == 5:
        try:
            n = int(code[3:], 16)
        except ValueError:
            n = 0
        if 1 <= n <= 12:
            return f"Cylinder {n} misfire"
    return "standard OBD code"


def parse_dtcs(payload):
    """DTC pairs after the service echo. A leading count byte (odd length) is skipped."""
    if not payload:
        return []
    body = payload[1:]
    if len(body) % 2 == 1:
        body = body[1:]
    codes = []
    for i in range(0, len(body) - 1, 2):
        a, b = body[i], body[i + 1]
        if a == 0 and b == 0:
            continue
        codes.append(format_dtc(a, b))
    return codes


# --- simulated truck ---------------------------------------------------------

def _temp_byte(deg_f):
    return int(round((deg_f - 32) / 1.8 + 40)) & 0xFF


def _trim_byte(pct):
    return int(round(pct * 128 / 100 + 128)) & 0xFF


def _pct_byte(pct):
    return int(round(pct * 255 / 100)) & 0xFF


class TruckModel:
    """A 6.2L supercharged Hemi on a repeating 90 s loop.

    Loop structure (seconds within the loop):
      0–10   Normal pull (rich, stable — no alert)
      10–22  Highway cruise
      22–30  Closed-throttle idle
      30–60  Second pull with lean excursion mid-pull (alerts SHOULD fire)
      60–70  Cruise recovery
      70–90  Idle / decel

    Deterministic when seeded via ``seed``. The XJ model is not changed.
    Values are engineering units, then encoded with the SAE formulas so the
    decoder is what the UI actually runs. The two stored codes are fake.

    The lean excursion in the second pull is intentional demo content. It
    fires all three heuristic rules (A: trim, B: lambda, C: timing pull) so
    the graph and banner show something within the first 120 s of DEMO.
    """

    # Total loop length in simulated seconds
    LOOP_S = 90

    def __init__(self, seed=42):
        self.t0 = time.monotonic()
        self.services = []  # every service byte that actually reached the model
        self._seed = seed

    def scene(self):
        phase = (time.monotonic() - self.t0) % self.LOOP_S
        return self._scene_at(phase)

    def scene_at(self, phase):
        """Return scene dict for a given phase within the loop (0..LOOP_S). Public for tests."""
        return self._scene_at(phase % self.LOOP_S)

    def _scene_at(self, phase):  # noqa: PLR0912
        baro = 99  # kPa, sea-level-ish

        # --- 0–10 s: normal pull (healthy, rich, no alerts) ----------------
        if phase < 10:
            u = phase / 10
            boost = 5 + 6 * u
            return {
                "rpm": 2500 + 1800 * u,
                "mph": 40 + 35 * u,
                "coolant_f": 198,
                "iat_f": 110 + 20 * u,
                "load": 60 + 30 * u,
                "throttle": 50 + 35 * u,
                "boost": boost,
                "baro": baro,
                "timing": 20 - 3 * u,
                "stft1": 2.0,
                "ltft1": 4.7,
                "stft2": -1.5,
                "ltft2": 1.6,
                "lambda1": 0.86,
                "lambda2": 0.88,
                "o2v1": 0.78,
                "o2v2": 0.74,
                "fuel": 63,
                "volts": 14.3,
                "oil_f": 230,
                "ambient_f": 78,
                "maf": 90 + 130 * u,
            }

        # --- 10–22 s: highway cruise (closed-loop, stable) -----------------
        if phase < 22:
            return {
                "rpm": 1750, "mph": 68, "coolant_f": 196, "iat_f": 108,
                "load": 38, "throttle": 22, "boost": 2.4, "baro": baro,
                "timing": 24, "stft1": 0.8, "ltft1": 4.7, "stft2": -0.4, "ltft2": 1.6,
                "lambda1": 1.00, "lambda2": 1.01, "o2v1": 0.45, "o2v2": 0.48,
                "fuel": 63, "volts": 14.2, "oil_f": 226, "ambient_f": 78, "maf": 45,
            }

        # --- 22–30 s: closed-throttle idle (vacuum, blower upstream) -------
        if phase < 30:
            rich = int((time.monotonic() - self.t0) * 2) % 2 == 0
            return {
                "rpm": 740, "mph": 0, "coolant_f": 194, "iat_f": 100,
                "load": 18, "throttle": 4.5, "boost": -10.2, "baro": baro,
                "timing": 14, "stft1": -1.2, "ltft1": 4.7, "stft2": 0.6, "ltft2": 1.6,
                "lambda1": 0.98 if rich else 1.03, "lambda2": 0.99 if rich else 1.02,
                "o2v1": 0.80 if rich else 0.12, "o2v2": 0.76 if rich else 0.15,
                "fuel": 63, "volts": 14.1, "oil_f": 220, "ambient_f": 78, "maf": 8,
            }

        # --- 30–60 s: second pull with lean excursion -----------------------
        # Sub-phases within [30, 60):
        #   30–35  ramp-up (normal, rich)
        #   35–45  peak boost — mid-pull lean excursion (all 3 rules fire)
        #   45–55  trailing boost (recovering to rich)
        #   55–60  throttle-off / decel
        p2 = phase - 30
        if p2 < 5:
            # ramp-up: healthy
            u = p2 / 5
            boost = 3 + 8 * u
            return {
                "rpm": 2200 + 1500 * u,
                "mph": 30 + 40 * u,
                "coolant_f": 198,
                "iat_f": 112 + 18 * u,
                "load": 55 + 35 * u,
                "throttle": 45 + 40 * u,
                "boost": boost,
                "baro": baro,
                "timing": 20 - 2 * u,
                "stft1": 1.5,
                "ltft1": 4.7,
                "stft2": -1.0,
                "ltft2": 1.6,
                "lambda1": 0.87,
                "lambda2": 0.89,
                "o2v1": 0.76,
                "o2v2": 0.72,
                "fuel": 62,
                "volts": 14.3,
                "oil_f": 232,
                "ambient_f": 78,
                "maf": 100 + 100 * u,
            }

        if p2 < 15:
            # Peak boost + lean excursion.
            # All three rules fire here:
            #   Rule A: STFT1 + LTFT1 = 10 + 7 = 17 % (>= LEAN_TRIM_PCT=15)
            #   Rule B: lambda1 = 1.02 (> LAMBDA_LEAN=0.95) — engine is lean
            #   Rule C: timing drops from ~18 to 10 deg under boost (8 deg > TIMING_PULL_DEG=5)
            u = (p2 - 5) / 10
            # Timing: starts at 18, pulled down to 10 at mid-excursion, recovers slightly
            timing = 18 - 8 * math.sin(math.pi * u)
            boost = 11 + 2 * math.sin(math.pi * u)
            # Trims go lean over first half, recover second half
            lean_factor = math.sin(math.pi * u)
            stft1 = 2 + 8 * lean_factor
            ltft1 = 4.7 + 2.4 * lean_factor   # combined can reach 17 %
            stft2 = -1 + 6 * lean_factor
            ltft2 = 1.6 + 2 * lean_factor
            lam1 = 0.87 + 0.17 * lean_factor   # peaks at 1.04 at u=0.5
            lam2 = 0.89 + 0.14 * lean_factor
            return {
                "rpm": 3700 + 300 * u,
                "mph": 70 + 10 * u,
                "coolant_f": 200,
                "iat_f": 130,
                "load": 90 + 5 * u,
                "throttle": 85 + 5 * u,
                "boost": boost,
                "baro": baro,
                "timing": timing,
                "stft1": stft1,
                "ltft1": ltft1,
                "stft2": stft2,
                "ltft2": ltft2,
                "lambda1": lam1,
                "lambda2": lam2,
                "o2v1": 0.70 + 0.30 * lean_factor,
                "o2v2": 0.68 + 0.28 * lean_factor,
                "fuel": 61,
                "volts": 14.2,
                "oil_f": 235,
                "ambient_f": 78,
                "maf": 200 + 50 * u,
            }

        if p2 < 25:
            # Trailing boost — recovering to rich; trims settling back
            u = (p2 - 15) / 10
            boost = 13 - 8 * u
            return {
                "rpm": 4000 - 1500 * u,
                "mph": 80 - 15 * u,
                "coolant_f": 200,
                "iat_f": 130 - 15 * u,
                "load": 95 - 50 * u,
                "throttle": 90 - 60 * u,
                "boost": boost,
                "baro": baro,
                "timing": 10 + 10 * u,
                "stft1": 10 - 8 * u,
                "ltft1": 7.1 - 2.4 * u,
                "stft2": 5 - 6 * u,
                "ltft2": 3.6 - 2 * u,
                "lambda1": 1.04 - 0.18 * u,
                "lambda2": 1.03 - 0.15 * u,
                "o2v1": 0.80 - 0.10 * u,
                "o2v2": 0.76 - 0.08 * u,
                "fuel": 62,
                "volts": 14.2,
                "oil_f": 234,
                "ambient_f": 78,
                "maf": 250 - 150 * u,
            }

        # 55–60 s within loop (p2=25–30): decel / throttle off
        if p2 < 30:
            u = (p2 - 25) / 5
            return {
                "rpm": 2500 - 1800 * u,
                "mph": 65 - 20 * u,
                "coolant_f": 198,
                "iat_f": 115 - 10 * u,
                "load": 45 - 30 * u,
                "throttle": 30 - 25 * u,
                "boost": 5 - 15 * u,
                "baro": baro,
                "timing": 20 + 5 * u,
                "stft1": 2.0 - 3.2 * u,
                "ltft1": 4.7,
                "stft2": -1 - 0.5 * u,
                "ltft2": 1.6,
                "lambda1": 0.86 + 0.12 * u,
                "lambda2": 0.88 + 0.11 * u,
                "o2v1": 0.70 - 0.25 * u,
                "o2v2": 0.68 - 0.22 * u,
                "fuel": 62,
                "volts": 14.1,
                "oil_f": 230,
                "ambient_f": 78,
                "maf": 100 - 70 * u,
            }

        # --- 60–70 s: cruise recovery (phase 60–70) -------------------------
        if phase < 70:
            return {
                "rpm": 1750, "mph": 65, "coolant_f": 196, "iat_f": 108,
                "load": 38, "throttle": 22, "boost": 2.4, "baro": baro,
                "timing": 24, "stft1": 0.8, "ltft1": 4.7, "stft2": -0.4, "ltft2": 1.6,
                "lambda1": 1.00, "lambda2": 1.01, "o2v1": 0.45, "o2v2": 0.48,
                "fuel": 63, "volts": 14.2, "oil_f": 226, "ambient_f": 78, "maf": 45,
            }

        # --- 70–90 s: idle / decel (closed throttle, blower in vacuum) -----
        rich = int((time.monotonic() - self.t0) * 2) % 2 == 0
        return {
            "rpm": 740, "mph": 0, "coolant_f": 194, "iat_f": 100,
            "load": 18, "throttle": 4.5, "boost": -10.2, "baro": baro,
            "timing": 14, "stft1": -1.2, "ltft1": 4.7, "stft2": 0.6, "ltft2": 1.6,
            "lambda1": 0.98 if rich else 1.03, "lambda2": 0.99 if rich else 1.02,
            "o2v1": 0.80 if rich else 0.12, "o2v2": 0.76 if rich else 0.15,
            "fuel": 63, "volts": 14.1, "oil_f": 220, "ambient_f": 78, "maf": 8,
        }

    def request(self, payload):
        """OBD payload in, response payload out, or None when the ECU would stay silent."""
        if not payload or payload[0] not in READ_SERVICES:
            return None
        self.services.append(payload[0])
        mode = payload[0]
        if mode == 0x01:
            return self._mode01(payload)
        if mode == 0x03:
            return bytes([0x43, 0x03, 0x00, 0x01, 0x71])  # P0300, P0171
        if mode == 0x07:
            return bytes([0x47])
        if mode == 0x0A:
            return bytes([0x4A])
        if mode == 0x09 and len(payload) > 1 and payload[1] == 0x02:
            vin = b"DEMOTRXSIMULATED1"  # 17 chars, obviously not a real VIN
            return bytes([0x49, 0x02, 0x01]) + vin
        return None

    def _mode01(self, payload):
        if len(payload) < 2:
            return None
        pid = payload[1]
        s = self.scene()
        if pid in (0x00, 0x20, 0x40):
            return bytes([0x41, pid]) + _support_payload(pid)
        data = self._encode(pid, s)
        if data is None:
            return None
        return bytes([0x41, pid]) + data

    def _encode(self, pid, s):
        map_kpa = int(round(s["baro"] + s["boost"] / KPA_TO_PSI))
        map_kpa = max(0, min(255, map_kpa))
        table = {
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
            0x14: bytes([int(round(s["o2v1"] * 200)), _trim_byte(s["stft1"])]),
            0x16: bytes([int(round(s["o2v2"] * 200)), _trim_byte(s["stft2"])]),
            0x24: _lambda_bytes(s["lambda1"]),
            0x26: _lambda_bytes(s["lambda2"]),
            0x2F: bytes([_pct_byte(s["fuel"])]),
            0x33: bytes([int(s["baro"])]),
            0x42: bytes([int(s["volts"] * 1000) >> 8, int(s["volts"] * 1000) & 0xFF]),
            0x46: bytes([_temp_byte(s["ambient_f"])]),
            0x5C: bytes([_temp_byte(s["oil_f"])]),
        }
        return table.get(pid)


def _lambda_bytes(lam):
    ab = int(round(lam * 32768))
    # CD is the sensor voltage field. A fixed mid-scale value keeps the frame the right length.
    return bytes([ab >> 8, ab & 0xFF, 0x40, 0x00])


class _FakeSerial:
    def __init__(self):
        self.timeout = 0.05
        self.rx = bytearray()
        self._line = bytearray()

    def read(self, n):
        if not self.rx:
            return b""
        take = bytes(self.rx[:n])
        del self.rx[:n]
        return take

    def write(self, data):
        self._line += data
        while b"\r" in self._line or b"\n" in self._line:
            for sep in (b"\r", b"\n"):
                if sep in self._line:
                    line, _, self._line = self._line.partition(sep)
                    self._on_line(line.decode("ascii", "replace").strip())
                    break

    def close(self):
        pass

    def reset_input_buffer(self):
        self.rx.clear()

    def _on_line(self, line):
        raise NotImplementedError


class FakeElm(_FakeSerial):
    """ELM327-shaped front end on TruckModel. Speaks the same bytes as a USB clone."""

    def __init__(self):
        super().__init__()
        self.model = TruckModel()

    def _on_line(self, line):
        cmd = line.upper().replace(" ", "")
        if not cmd:
            return
        if cmd.startswith("AT"):
            if cmd == "ATZ":
                self.rx += b"ELM327 v1.5\r>"
            elif cmd in ("ATE0", "ATL0", "ATS0", "ATH0", "ATSP6", "ATAL", "ATD"):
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


def _pad8(data):
    return data + bytes(8 - len(data))


def _emit_isotp(payload):
    """CAN data bytes for one ISO-TP reply (single frame, or first + consecutive)."""
    frames = []
    if len(payload) <= 7:
        frames.append(_pad8(bytes([len(payload)]) + payload))
        return frames
    frames.append(_pad8(bytes([0x10 | ((len(payload) >> 8) & 0x0F), len(payload) & 0xFF]) + payload[:6]))
    rest = payload[6:]
    seq = 1
    while rest:
        chunk, rest = rest[:7], rest[7:]
        frames.append(_pad8(bytes([0x20 | (seq & 0x0F)]) + chunk))
        seq += 1
    return frames


class FakeCan(_FakeSerial):
    """Nano bridge protocol in front of the same truck. Exercises ISO-TP on the PC."""

    def __init__(self):
        super().__init__()
        self.model = TruckModel()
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
            return  # flow control and anything else: the eager ECU already replied
        n = data[0] & 0x0F
        resp = self.model.request(data[1:1 + n])
        if resp is None:
            return
        for frame in _emit_isotp(resp):
            self.rx += f"R {RESPONSE_ID:03X} {frame.hex()}\n".encode("ascii")


# --- transports --------------------------------------------------------------

class ElmTransport:
    def __init__(self, ser, on_raw=None):
        self.ser = ser
        self.on_raw = on_raw

    def close(self):
        self.ser.close()

    def prepare(self, on_info, can_clock=8):
        text = self._command("ATZ", 3.0)
        ident = " ".join(text.split())
        if not any(tag in ident.upper() for tag in ("ELM", "STN", "OBDLINK")):
            raise LinkError(f"This port did not answer as an ELM327 or STN adapter (got {ident!r}).")
        on_info(f"Adapter: {ident}")
        for cmd in ("ATE0", "ATL0", "ATS0", "ATH0", "ATSP6"):
            reply = self._command(cmd, 1.5)
            if reply.strip() not in ("OK", ""):
                raise LinkError(f"{cmd} was refused ({reply.strip()!r}). Protocol 6 is ISO 15765-4 CAN 11-bit 500 kbit/s.")
        on_info("Protocol 6: ISO 15765-4, 11-bit, 500 kbit/s.")

    def request(self, payload, timeout=1.5):
        cmd = payload.hex().upper()
        text = self._command(cmd, timeout)
        if "NO DATA" in text.upper():
            raise LinkError(f"NO DATA for {cmd}")
        if "UNABLE" in text.upper() or "ERROR" in text.upper() or "CAN ERROR" in text.upper():
            raise LinkError(text.strip())
        data = []
        for token in text.replace("\r", " ").replace("\n", " ").split():
            if len(token) == 2:
                try:
                    data.append(int(token, 16))
                except ValueError:
                    pass
        if not data:
            raise LinkError(f"No OBD bytes in reply to {cmd}: {text.strip()!r}")
        return bytes(data)

    def _command(self, cmd, timeout):
        if self.on_raw:
            self.on_raw(f"TX {cmd}")
        # A banner or a previous prompt must not count as this command's reply.
        try:
            self.ser.reset_input_buffer()
        except Exception:
            pass
        self.ser.write((cmd + "\r").encode("ascii"))
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while time.monotonic() < deadline:
            chunk = self.ser.read(64)
            if chunk:
                buf += chunk
                if b">" in buf:
                    break
            elif not buf:
                time.sleep(0.01)
        text = buf.decode("ascii", "replace")
        if self.on_raw:
            self.on_raw(f"RX {text.strip()}")
        # Drop the echo of the command and the prompt.
        lines = []
        for line in text.replace("\r", "\n").split("\n"):
            line = line.replace(">", "").strip()
            if not line or line.upper() == cmd.upper() or line.upper() == "SEARCHING...":
                continue
            lines.append(line)
        return "\n".join(lines)


class CanTransport:
    """Text frames to arduino/trx_can. ISO-TP is done here, not on the Nano."""

    def __init__(self, ser, on_raw=None):
        self.ser = ser
        self.on_raw = on_raw

    def close(self):
        self.ser.close()

    def prepare(self, on_info, can_clock=8):
        banner = self._read_line(2.5)
        if "TRXCAN" not in banner:
            raise LinkError(f"No TRXCAN bridge on this port (got {banner!r}). Is trx_can.ino uploaded?")
        on_info(f"Bridge: {banner}")
        if "FAIL" in banner:
            raise LinkError("The MCP2515 did not start. Check 5 V, ground, SPI pins, and the crystal (8 MHz unless you pass --can-clock 16).")
        if can_clock != 8:
            self.ser.write(f"CLOCK {can_clock}\n".encode("ascii"))
            ok = self._read_line(1.0)
            on_info(ok)
            if not ok.startswith("OK"):
                raise LinkError(f"The bridge did not switch crystal ({ok!r}).")

    def request(self, payload, timeout=1.0):
        if len(payload) > 7:
            raise LinkError("This tool sends short OBD requests (one CAN frame).")
        frame = _pad8(bytes([len(payload)]) + payload)
        self._send(REQUEST_ID, frame)
        first = self._recv(timeout)
        if first is None:
            raise LinkError(f"NO DATA for {payload.hex().upper()}")
        pci = first[0] & 0xF0
        if pci == 0x00:
            n = first[0] & 0x0F
            return first[1:1 + n]
        if pci != 0x10:
            raise LinkError(f"Unexpected CAN frame {first.hex()}")
        total = ((first[0] & 0x0F) << 8) | first[1]
        out = bytearray(first[2:8])
        self._send(REQUEST_ID, _pad8(bytes([0x30, 0x00, 0x00])))
        seq = 1
        while len(out) < total:
            nxt = self._recv(timeout)
            if nxt is None or (nxt[0] & 0xF0) != 0x20:
                raise LinkError("ISO-TP reply ended early")
            if (nxt[0] & 0x0F) != (seq & 0x0F):
                raise LinkError("ISO-TP sequence number skipped")
            out += nxt[1:8]
            seq += 1
        return bytes(out[:total])

    def _send(self, can_id, data):
        line = f"C {can_id:03X} {data.hex()}\n"
        if self.on_raw:
            self.on_raw(f"TX {line.strip()}")
        self.ser.write(line.encode("ascii"))

    def _recv(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            line = self._read_line(max(0.05, deadline - time.monotonic()))
            if not line:
                return None
            if self.on_raw:
                self.on_raw(f"RX {line}")
            parts = line.split()
            if len(parts) == 3 and parts[0] == "R":
                try:
                    if int(parts[1], 16) != RESPONSE_ID:
                        continue
                    return bytes.fromhex(parts[2])
                except ValueError:
                    continue
        return None

    def _read_line(self, timeout):
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while time.monotonic() < deadline:
            c = self.ser.read(1)
            if not c:
                continue
            if c in (b"\n", b"\r"):
                if buf:
                    return buf.decode("ascii", "replace").strip()
                continue
            buf += c
        return buf.decode("ascii", "replace").strip()


# --- link --------------------------------------------------------------------

class TrxLink:
    def __init__(self, transport, demo=False):
        self.transport = transport
        self.demo = demo
        self.on_raw = None
        self._baro_val = None
        self._baro_at = 0.0

    def close(self):
        self.transport.close()

    def prepare(self, on_info, can_clock=8):
        self.transport.on_raw = lambda text: self.on_raw(text) if self.on_raw else None
        self.transport.prepare(on_info, can_clock)
        on_info("2023 Ram 1500 TRX, standard OBD-II only.")
        on_info(SGW_SHORT)
        if self.demo:
            on_info("DEMO: simulated 6.2L supercharged Hemi. Not connected to a truck.")

    def request(self, payload):
        if not payload or payload[0] not in READ_SERVICES:
            raise SecureGatewayError(SGW_LONG)
        return self.transport.request(payload)

    def read_pid_bytes(self, pid):
        if pid not in MODE01_PIDS:
            raise LinkError(f"PID {pid:02X} is not a Mode 01 PID this tool has a published formula for.")
        # A real ELM327 spends tens of milliseconds on each PID. The simulator
        # answers instantly, which would fill a log with thousands of copies.
        if self.demo:
            time.sleep(0.012)
        payload = self.request(bytes([0x01, pid]))
        if len(payload) < 2 or payload[0] != 0x41 or payload[1] != pid:
            raise LinkError(f"Bad reply for PID {pid:02X}: {hexs(payload)}")
        return payload[2:]

    def read_param(self, pid):
        if pid == BOOST_PID:
            map_kpa = TRX_BY_PID[0x0B].decode(self.read_pid_bytes(0x0B))
            return round((map_kpa - self._baro()) * KPA_TO_PSI, 1)
        return TRX_BY_PID[pid].decode(self.read_pid_bytes(pid))

    def _baro(self):
        now = time.monotonic()
        if self._baro_val is not None and now - self._baro_at < 2:
            return self._baro_val
        self._baro_val = TRX_BY_PID[0x33].decode(self.read_pid_bytes(0x33))
        self._baro_at = now
        return self._baro_val

    def read_dtcs(self, mode):
        try:
            payload = self.request(bytes([mode]))
        except LinkError as e:
            if "NO DATA" in str(e):
                return []
            raise
        return parse_dtcs(payload)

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
            lines.append("DEMO: these codes are simulated, not read from a truck.")
        return lines

    def raw_request(self, data):
        payload = self.request(data)
        text = hexs(payload)
        if len(data) >= 2 and data[0] == 0x01 and data[1] in TRX_BY_PID:
            try:
                val = TRX_BY_PID[data[1]].decode(payload[2:])
                text += f"  ->  {val} {TRX_BY_PID[data[1]].unit}"
            except (IndexError, TypeError, ValueError):
                pass
        return f"Sent {hexs(data)}  ->  {text}"


def _usb_candidates():
    from serial.tools import list_ports
    names = ("usbserial", "wchusbserial", "usbmodem", "ttyUSB", "ttyACM", "rfcomm")
    found = []
    for p in list_ports.comports():
        if p.vid or any(n in (p.device or "") for n in names):
            found.append(p.device)
    return found


def _open_serial(port, baud):
    import serial
    return serial.Serial(port, baud, timeout=0.05)


def identify_port(port, on_info):
    """Return ('can' or 'elm', baud). The Nano prints TRXCAN when the port opens.
    ELM327 and STN adapters answer ATZ, usually at 38400 and sometimes at 115200."""
    last_text = ""
    for baud in (115200, 38400):
        ser = _open_serial(port, baud)
        try:
            banner = CanTransport(ser)._read_line(1.2)
            if "TRXCAN" in banner:
                on_info(f"{port} at {baud}: {banner}")
                if "FAIL" in banner:
                    raise LinkError("The MCP2515 did not start. Check wiring and the crystal.")
                return "can", baud
            try:
                ser.reset_input_buffer()
            except Exception:
                pass
            ser.write(b"ATZ\r")
            text = _collect_prompt(ser, 2.0)
            last_text = (banner + " " + text).strip()
            upper = last_text.upper()
            if any(tag in upper for tag in ("ELM", "STN", "OBDLINK")):
                on_info(f"{port} at {baud}: ELM/STN adapter")
                return "elm", baud
        finally:
            try:
                ser.close()
            except Exception:
                pass
    raise LinkError(f"No ELM327, STN, or TRXCAN bridge answered on {port}. Last reply: {last_text!r}")


def _collect_prompt(ser, timeout):
    deadline = time.monotonic() + timeout
    buf = bytearray()
    while time.monotonic() < deadline:
        chunk = ser.read(64)
        if chunk:
            buf += chunk
            if b">" in buf:
                break
    return buf.decode("ascii", "replace")


def open_link(port, adapter, on_info, can_clock=8):
    """Open a TRX link. `port` is DEMO, DEMO-CAN, auto, or a serial device."""
    key = (port or "").upper()
    if key.startswith("DEMO"):
        ser = FakeCan() if "CAN" in key else FakeElm()
        transport = CanTransport(ser) if "CAN" in key else ElmTransport(ser)
        link = TrxLink(transport, demo=True)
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
            raise LinkError(str(last) if last else "No USB serial adapter found. Plug in the ELM327 or the Nano.")
    elif kind == "auto":
        kind, baud = identify_port(port, on_info)
    else:
        baud = 115200 if kind == "can" else 38400

    ser = _open_serial(port, baud)
    transport = CanTransport(ser) if kind == "can" else ElmTransport(ser)
    link = TrxLink(transport, demo=False)
    try:
        link.prepare(on_info, can_clock)
    except Exception:
        ser.close()
        raise
    return link


def run_cli(port, adapter, codes_only, pids, seconds, want_all, o2_only, send, can_clock, on_info=print):
    """Text-mode TRX scan. Imports the CSV logger lazily so this module stays usable alone."""
    link = open_link(port, adapter, on_info, can_clock)
    try:
        if send:
            print(link.raw_request(bytes.fromhex(send)))
            return
        for line in link.code_lines():
            print(line)
        if codes_only:
            return
        if o2_only:
            pids = [0x24]
        elif want_all:
            pids = [p.pid for p in TRX_PARAMS]
        elif not pids:
            pids = [p.pid for p in TRX_PARAMS if p.default_on]
        from xj_scan import CsvLog
        log = CsvLog(pids, TRX_BY_PID, "trx")
        print(f"Logging to {log.path}  (Ctrl+C to stop)", flush=True)
        stop_at = time.monotonic() + seconds if seconds else None
        try:
            while stop_at is None or time.monotonic() < stop_at:
                values = {}
                for pid in pids:
                    try:
                        values[pid] = link.read_param(pid)
                    except LinkError as e:
                        values[pid] = ""
                        print(f"  {TRX_BY_PID[pid].name}: {e}")
                log.write(values)
                print(" | ".join(
                    f"{TRX_BY_PID[p].name}: {values[p]}{TRX_BY_PID[p].unit}" for p in pids
                ), flush=True)
        except KeyboardInterrupt:
            pass
        finally:
            log.close()
            print(f"Saved {log.path}")
    finally:
        link.close()
