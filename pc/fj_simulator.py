"""Live FJ Cruiser driving simulator driven by the in-memory VirtualFJEcu tune.

SIMULATION ONLY. Reads calibration maps every step so a tune apply immediately
changes vehicle behavior. Never opens a serial port or writes a real ECU.

Python 3.9+, stdlib only.
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import virtual_tuning as vt

RECORDING_FORMAT = "xj-scanner-sim-recording-v1"

A750F_GEAR_RATIOS = (3.520, 2.042, 1.400, 1.000, 0.716)  # 1st-5th
A750F_REVERSE_RATIO = 3.224
CURB_WEIGHT_LBS = 4300.0
DRAG_COEFF = 0.39
FRONTAL_AREA_M2 = 2.85
ROLLING_RESISTANCE = 0.015
AIR_DENSITY = 1.225
GRAVITY = 9.80665
LBS_TO_KG = 0.45359237
MPH_TO_MPS = 0.44704
LBFT_TO_NM = 1.35581795
DRIVETRAIN_EFFICIENCY = 0.88
SHIFT_COOLDOWN_S = 0.6
PEAK_TORQUE_LBFT = 278.0
DEFAULT_TIRE_DIAMETER_IN = 34.42
DEFAULT_FINAL_DRIVE = 3.73
STOCK_TIRE_DIAMETER_IN = 31.61
STOCK_FINAL_DRIVE = 3.73
MAX_BRAKE_DECEL_MPS2 = 8.4
HISTORY_LEN = 120

DRIVE_MODES = ("P", "R", "N", "D", "4", "3", "2", "L")
PRESET_MODES = ("manual", "idle", "city", "highway", "hill_climb", "wot", "drive_cycle")
MODE_MAX_GEAR = {"D": 5, "4": 4, "3": 3, "2": 2, "L": 1, "P": 0, "N": 0, "R": -1}

# Representative 1GR-FE torque curve (lb-ft). Peak ~278 around 4200-4400 RPM.
_TORQUE_CURVE_RPM = (800.0, 1200.0, 1600.0, 2200.0, 2800.0, 3400.0, 4000.0, 4300.0, 4800.0, 5200.0, 5600.0, 6000.0)
_TORQUE_CURVE_LBFT = (168.0, 205.0, 232.0, 252.0, 266.0, 273.0, 276.0, 278.0, 268.0, 248.0, 228.0, 205.0)

# drive_cycle: idle -> accelerate -> cruise -> hill -> WOT -> brake
_DRIVE_CYCLE_PHASES = (
    (3.0, {"throttle_pct": 0.0, "brake_pct": 0.0, "road_grade_pct": 0.0, "drive_mode": "D"}),
    (8.0, {"throttle_pct": 42.0, "brake_pct": 0.0, "road_grade_pct": 0.0, "drive_mode": "D"}),
    (10.0, {"throttle_pct": 28.0, "brake_pct": 0.0, "road_grade_pct": 0.0, "drive_mode": "D"}),
    (10.0, {"throttle_pct": 58.0, "brake_pct": 0.0, "road_grade_pct": 6.0, "drive_mode": "D"}),
    (8.0, {"throttle_pct": 100.0, "brake_pct": 0.0, "road_grade_pct": 0.0, "drive_mode": "D"}),
    (6.0, {"throttle_pct": 0.0, "brake_pct": 55.0, "road_grade_pct": 0.0, "drive_mode": "D"}),
)
_DRIVE_CYCLE_DURATION = sum(phase[0] for phase in _DRIVE_CYCLE_PHASES)

_PRESET_CONTROLS = {
    "idle": {"throttle_pct": 0.0, "brake_pct": 0.0, "road_grade_pct": 0.0, "drive_mode": "D"},
    "city": {"throttle_pct": 28.0, "brake_pct": 0.0, "road_grade_pct": 0.0, "drive_mode": "D"},
    "highway": {"throttle_pct": 38.0, "brake_pct": 0.0, "road_grade_pct": 0.0, "drive_mode": "D"},
    "hill_climb": {"throttle_pct": 58.0, "brake_pct": 0.0, "road_grade_pct": 6.0, "drive_mode": "D"},
    "wot": {"throttle_pct": 100.0, "brake_pct": 0.0, "road_grade_pct": 0.0, "drive_mode": "D"},
}


def _clamp(value: float, lo: float, hi: float) -> float:
    return min(max(float(value), lo), hi)


def _as_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _interp_1d(xs, ys, x: float) -> float:
    if not xs or not ys:
        return 0.0
    n = min(len(xs), len(ys))
    x = float(x)
    x0 = _as_float(xs[0])
    y0 = _as_float(ys[0])
    if x <= x0:
        return y0
    x_last = _as_float(xs[n - 1])
    y_last = _as_float(ys[n - 1])
    if x >= x_last:
        return y_last
    for idx in range(n - 1):
        xa = _as_float(xs[idx])
        xb = _as_float(xs[idx + 1])
        ya = _as_float(ys[idx])
        yb = _as_float(ys[idx + 1])
        if xa <= x <= xb:
            if abs(xb - xa) < 1e-12:
                return ya
            t = (x - xa) / (xb - xa)
            return ya + t * (yb - ya)
    return y_last


def _map_block(cal: dict, key: str) -> dict:
    block = ((cal or {}).get("maps") or {}).get(key) or {}
    return block if isinstance(block, dict) else {}


def _map_x_values(cal: dict, definitions: dict, key: str) -> list:
    spec = ((definitions or {}).get("maps") or {}).get(key) or {}
    block = _map_block(cal, key)
    for source in (spec.get("x_values"), block.get("x_values")):
        if isinstance(source, list) and source:
            return list(source)
    return list((definitions or {}).get("throttle_breakpoints") or [0, 15, 30, 50, 70, 85, 100])


def _map_row(cal: dict, key: str, row_name: str) -> list:
    rows = _map_block(cal, key).get("rows") or {}
    values = rows.get(row_name)
    return list(values) if isinstance(values, list) else []


def _interp_map_row(cal: dict, definitions: dict, key: str, row_name: str, x: float) -> float:
    return _interp_1d(_map_x_values(cal, definitions, key), _map_row(cal, key, row_name), x)


def _blend_load_rows(cal: dict, definitions: dict, key: str, rpm: float, load_pct: float,
                     rows_by_load: tuple) -> float:
    """Interpolate a load-binned RPM map. rows_by_load is ((load, row_name), ...)."""
    samples = []
    for load, row_name in rows_by_load:
        samples.append((float(load), _interp_map_row(cal, definitions, key, row_name, rpm)))
    if not samples:
        return 0.0
    load_pct = float(load_pct)
    if load_pct <= samples[0][0]:
        return samples[0][1]
    if load_pct >= samples[-1][0]:
        return samples[-1][1]
    for idx in range(len(samples) - 1):
        la, va = samples[idx]
        lb, vb = samples[idx + 1]
        if la <= load_pct <= lb:
            if abs(lb - la) < 1e-12:
                return va
            t = (load_pct - la) / (lb - la)
            return va + t * (vb - va)
    return samples[-1][1]


def _limiter_from_cal(cal: dict, key: str, default: float) -> float:
    limiters = (cal or {}).get("limiters") or {}
    value = vt._limiter_value(limiters.get(key))
    return float(value) if value is not None else float(default)


def _engine_torque_lbft(rpm: float) -> float:
    return _interp_1d(_TORQUE_CURVE_RPM, _TORQUE_CURVE_LBFT, rpm)


class FJDriveSimulator:
    """Longitudinal FJ Cruiser model whose every step reads the live virtual ECU."""

    def __init__(self, ecu: vt.VirtualFJEcu):
        if ecu is None:
            raise ValueError("FJDriveSimulator requires a VirtualFJEcu instance.")
        self.ecu = ecu
        self.throttle_pct = 0.0
        self.brake_pct = 0.0
        self.drive_mode = "D"
        self.road_grade_pct = 0.0
        self.payload_lbs = 0.0
        self.preset_mode = "manual"
        self._cycle_time = 0.0
        self._recording = False
        self._recording_buffer: list[dict] = []
        self._loaded_recording: dict | None = None
        self.last_state: dict | None = None
        self.reset()

    # -- controls -------------------------------------------------------------
    def set_throttle_pct(self, value: float) -> None:
        self.throttle_pct = _clamp(value, 0.0, 100.0)

    def set_brake_pct(self, value: float) -> None:
        self.brake_pct = _clamp(value, 0.0, 100.0)

    def set_drive_mode(self, mode: str) -> None:
        text = str(mode or "D").strip().upper()
        self.drive_mode = text if text in DRIVE_MODES else "D"

    def set_road_grade_pct(self, value: float) -> None:
        self.road_grade_pct = _clamp(value, -10.0, 15.0)

    def set_payload_lbs(self, value: float) -> None:
        self.payload_lbs = _clamp(value, 0.0, 1500.0)

    def set_preset_mode(self, name: str) -> None:
        text = str(name or "manual").strip().lower()
        self.preset_mode = text if text in PRESET_MODES else "manual"

    def apply_preset(self, name: str) -> None:
        key = str(name or "manual").strip().lower()
        if key not in PRESET_MODES:
            raise ValueError(f"Unknown preset {name!r}. Expected one of {PRESET_MODES}.")
        self.preset_mode = key
        if key == "manual":
            return
        if key == "drive_cycle":
            self._cycle_time = 0.0
            self._apply_cycle_controls(0.0)
            return
        controls = _PRESET_CONTROLS[key]
        self.throttle_pct = float(controls["throttle_pct"])
        self.brake_pct = float(controls["brake_pct"])
        self.road_grade_pct = float(controls["road_grade_pct"])
        self.drive_mode = str(controls["drive_mode"])

    def reset(self) -> None:
        idle = self._idle_target_rpm(self._current_cal(), coolant_f=190.0)
        self.speed_mph = 0.0
        self.rpm = float(idle)
        self.gear = 1
        self.tcc_locked = False
        self.sim_time = 0.0
        self.coolant_f = 190.0
        self.atf_pan_f = 172.0
        self.atf_tqc_f = 182.0
        self.shift_log: list[dict] = []
        self.history: list[dict] = []
        self._shift_cooldown = 0.0
        self._cycle_time = 0.0
        self.speed_limiter_active = False
        self.rev_limiter_active = False
        self.last_state = None

    # -- calibration helpers --------------------------------------------------
    def _current_cal(self) -> dict:
        cal = getattr(self.ecu, "current_calibration", None)
        return cal if isinstance(cal, dict) else {}

    def _definitions(self) -> dict:
        defs = getattr(self.ecu, "definitions", None)
        return defs if isinstance(defs, dict) else {}

    def _drivetrain(self, cal: dict) -> dict:
        dt = (cal or {}).get("drivetrain") or {}
        tire_size = str(dt.get("tire_size") or "295/75R17")
        try:
            dia = float(dt["tire_diameter_in"]) if dt.get("tire_diameter_in") is not None else vt.parse_tire_diameter_in(tire_size)
        except (TypeError, ValueError, KeyError):
            dia = DEFAULT_TIRE_DIAMETER_IN
        try:
            fd = float(dt.get("final_drive_ratio", DEFAULT_FINAL_DRIVE))
        except (TypeError, ValueError):
            fd = DEFAULT_FINAL_DRIVE
        if dia <= 0:
            dia = DEFAULT_TIRE_DIAMETER_IN
        if fd <= 0:
            fd = DEFAULT_FINAL_DRIVE
        stock_dt = ((self.ecu.stock_calibration or {}).get("drivetrain") or {}) if self.ecu is not None else {}
        stock_dia = _as_float(stock_dt.get("tire_diameter_in"), STOCK_TIRE_DIAMETER_IN) or STOCK_TIRE_DIAMETER_IN
        stock_fd = _as_float(stock_dt.get("final_drive_ratio"), STOCK_FINAL_DRIVE) or STOCK_FINAL_DRIVE
        metrics = vt.compute_drivetrain_metrics(
            tire_size=tire_size,
            tire_diameter_in=dia,
            final_drive_ratio=fd,
            stock_diameter_in=stock_dia,
            stock_final_drive=stock_fd,
        )
        wheel_circ_in = math.pi * dia
        metrics["wheel_circumference_in"] = wheel_circ_in
        metrics["wheel_circumference_m"] = wheel_circ_in * 0.0254
        metrics["wheel_radius_m"] = (dia / 2.0) * 0.0254
        return metrics

    def _idle_target_rpm(self, cal: dict, coolant_f: float | None = None) -> float:
        coolant = self.coolant_f if coolant_f is None else float(coolant_f)
        row = "Park / Neutral Target" if self.drive_mode in ("P", "N") else "In-Gear (Drive) Target"
        idle = _interp_map_row(cal, self._definitions(), "idle_control", row, coolant)
        if idle <= 0:
            idle = 680.0 if self.drive_mode in ("P", "N") else 600.0
        return idle

    def _requested_torque_pct(self, cal: dict, pedal_pct: float, rpm: float) -> float:
        defs = self._definitions()
        low = _interp_map_row(cal, defs, "throttle_torque", "Low RPM (<2000)", pedal_pct)
        mid = _interp_map_row(cal, defs, "throttle_torque", "Mid RPM (2000-3500)", pedal_pct)
        high = _interp_map_row(cal, defs, "throttle_torque", "High RPM (>3500)", pedal_pct)
        if rpm <= 2000.0:
            return _clamp(low, 0.0, 100.0)
        if rpm < 3500.0:
            t = (rpm - 2000.0) / 1500.0
            return _clamp(low + t * (mid - low), 0.0, 100.0)
        t = _clamp((rpm - 3500.0) / 800.0, 0.0, 1.0)
        return _clamp(mid + t * (high - mid), 0.0, 100.0)

    def _gear_ratio(self, gear: int) -> float:
        if gear == -1:
            return A750F_REVERSE_RATIO
        if 1 <= gear <= 5:
            return A750F_GEAR_RATIOS[gear - 1]
        return 0.0

    def _max_gear(self) -> int:
        return int(MODE_MAX_GEAR.get(self.drive_mode, 5))

    def _clamp_controls(self) -> None:
        self.throttle_pct = _clamp(self.throttle_pct, 0.0, 100.0)
        self.brake_pct = _clamp(self.brake_pct, 0.0, 100.0)
        self.road_grade_pct = _clamp(self.road_grade_pct, -10.0, 15.0)
        self.payload_lbs = _clamp(self.payload_lbs, 0.0, 1500.0)
        mode = str(self.drive_mode or "D").strip().upper()
        self.drive_mode = mode if mode in DRIVE_MODES else "D"
        preset = str(self.preset_mode or "manual").strip().lower()
        self.preset_mode = preset if preset in PRESET_MODES else "manual"

    def _apply_cycle_controls(self, cycle_time: float) -> None:
        t = cycle_time % _DRIVE_CYCLE_DURATION
        elapsed = 0.0
        chosen = _DRIVE_CYCLE_PHASES[-1][1]
        for duration, controls in _DRIVE_CYCLE_PHASES:
            elapsed += duration
            if t < elapsed:
                chosen = controls
                break
        self.throttle_pct = float(chosen["throttle_pct"])
        self.brake_pct = float(chosen["brake_pct"])
        self.road_grade_pct = float(chosen["road_grade_pct"])
        self.drive_mode = str(chosen["drive_mode"])

    def _record_shift(self, from_gear: int, to_gear: int) -> None:
        self.shift_log.append({
            "time": round(self.sim_time, 2),
            "from_gear": int(from_gear),
            "to_gear": int(to_gear),
            "speed_mph": round(self.speed_mph, 2),
            "rpm": round(self.rpm, 1),
            "throttle_pct": round(self.throttle_pct, 1),
        })
        self.tcc_locked = False
        self._shift_cooldown = SHIFT_COOLDOWN_S

    def _evaluate_shifts(self, cal: dict) -> None:
        max_gear = self._max_gear()
        if max_gear <= 0:
            self.gear = max_gear
            self.tcc_locked = False
            return
        if self.gear < 1 or self.gear > 5:
            self.gear = 1
        if self.gear > max_gear:
            self._record_shift(self.gear, max_gear)
            self.gear = max_gear
            return
        if self._shift_cooldown > 0:
            return
        defs = self._definitions()
        throttle = self.throttle_pct
        speed = self.speed_mph
        if self.gear < max_gear:
            row = f"{self.gear}-{self.gear + 1}"
            up_at = _interp_map_row(cal, defs, "shift_upshift", row, throttle)
            if up_at > 0 and speed >= up_at:
                self._record_shift(self.gear, self.gear + 1)
                self.gear += 1
                return
        if self.gear > 1:
            row = f"{self.gear}-{self.gear - 1}"
            down_at = _interp_map_row(cal, defs, "shift_downshift", row, throttle)
            if down_at > 0 and speed <= down_at:
                self._record_shift(self.gear, self.gear - 1)
                self.gear -= 1

    def _redline_upshift(self, rev_limiter: float) -> None:
        """If the current gear is held into the rev limiter, upshift so the pull can continue."""
        max_gear = self._max_gear()
        if max_gear <= 0 or self.gear < 1 or self.gear >= max_gear:
            return
        if self._shift_cooldown > 0:
            return
        if self.rpm >= rev_limiter:
            self._record_shift(self.gear, self.gear + 1)
            self.gear += 1

    def _evaluate_tcc(self, cal: dict) -> None:
        if self.gear not in (3, 4, 5) or self._max_gear() <= 0:
            self.tcc_locked = False
            return
        defs = self._definitions()
        apply_row = {3: "3rd Apply", 4: "4th Apply", 5: "5th Apply"}[self.gear]
        release_row = {3: "3rd Release", 4: "4th Release", 5: "5th Release"}[self.gear]
        apply_at = _interp_map_row(cal, defs, "tcc_lockup", apply_row, self.throttle_pct)
        release_at = _interp_map_row(cal, defs, "tcc_lockup", release_row, self.throttle_pct)
        if self.tcc_locked:
            if self.speed_mph <= release_at or self.brake_pct > 8.0:
                self.tcc_locked = False
        elif self.speed_mph >= apply_at and self.brake_pct < 4.0:
            self.tcc_locked = True

    def _mechanical_rpm(self, metrics: dict, gear: int) -> float:
        ratio = self._gear_ratio(gear)
        if ratio <= 0 or self.speed_mph <= 0:
            return 0.0
        wheel_rpm = self.speed_mph * float(metrics["revs_per_mile"]) / 60.0
        return wheel_rpm * ratio * float(metrics["final_drive_ratio"])

    def _compute_rpm(self, cal: dict, metrics: dict, rev_limiter: float) -> float:
        idle = self._idle_target_rpm(cal)
        max_gear = self._max_gear()
        if max_gear == 0 or self.speed_mph < 0.4:
            rpm = idle + (self.throttle_pct * 8.0 if max_gear == 0 else self.throttle_pct * 4.0)
            if max_gear > 0 and self.throttle_pct > 2.0 and self.speed_mph < 0.4:
                rpm = max(rpm, idle + 180.0 + self.throttle_pct * 6.0)
            return _clamp(rpm, idle * 0.92, rev_limiter + 150.0)
        mech = self._mechanical_rpm(metrics, self.gear if self.gear != 0 else 1)
        if self.tcc_locked:
            rpm = mech
        else:
            slip = (220.0 + self.throttle_pct * 7.5) * _clamp(1.0 - (self.speed_mph / 45.0), 0.12, 1.0)
            rpm = mech + slip
        rpm = max(rpm, idle * 0.95)
        return _clamp(rpm, 400.0, rev_limiter + 150.0)

    def _knock_retard(self, cal: dict, rpm: float, load_pct: float, commanded_timing: float) -> float:
        max_retard = _interp_map_row(cal, self._definitions(), "knock_correction", "Max Knock Retard", rpm)
        if max_retard <= 0:
            max_retard = 8.0
        knock = 0.0
        if load_pct >= 70.0 and commanded_timing >= 18.0:
            knock += 0.8 + (load_pct - 70.0) * 0.04
        if self.road_grade_pct >= 4.0 and load_pct >= 50.0:
            knock += 0.6 + (self.road_grade_pct - 4.0) * 0.15
        if commanded_timing >= 28.0 and load_pct >= 55.0:
            knock += (commanded_timing - 28.0) * 0.12
        return _clamp(knock, 0.0, max_retard)

    def _update_thermals(self, dt: float, load_pct: float) -> None:
        coolant_target = 188.0 + load_pct * 0.14 + max(0.0, self.road_grade_pct) * 0.25
        self.coolant_f += (coolant_target - self.coolant_f) * min(1.0, 0.035 * (dt / 0.1))
        slip = 0.0 if self.tcc_locked else (0.35 + self.throttle_pct / 180.0)
        hill = max(0.0, self.road_grade_pct) * 0.12
        pan_target = 170.0 + load_pct * 0.18 + slip * 22.0 + hill * 18.0 + (8.0 if not self.tcc_locked else 0.0)
        tqc_target = pan_target + 8.0 + slip * 16.0 + hill * 10.0
        rate = 0.045 * (dt / 0.1)
        if not self.tcc_locked:
            rate *= 1.35
        if self.road_grade_pct >= 4.0:
            rate *= 1.25
        self.atf_pan_f += (pan_target - self.atf_pan_f) * min(1.0, rate)
        self.atf_tqc_f += (tqc_target - self.atf_tqc_f) * min(1.0, rate * 1.15)

    def _line_pressure_offset(self, cal: dict) -> float:
        gear = self.gear
        if gear <= 1:
            row = "1-2"
        elif gear == 2:
            row = "2-3"
        elif gear == 3:
            row = "3-4"
        else:
            row = "4-5"
        return _interp_map_row(cal, self._definitions(), "line_pressure", row, self.throttle_pct)

    # -- main step ------------------------------------------------------------
    def step(self, dt: float = 0.1) -> dict:
        dt = max(0.001, float(dt))
        cal = self._current_cal()
        defs = self._definitions()
        if self.preset_mode == "drive_cycle":
            self._apply_cycle_controls(self._cycle_time)
            self._cycle_time += dt
        self._clamp_controls()
        if self._shift_cooldown > 0:
            self._shift_cooldown = max(0.0, self._shift_cooldown - dt)

        metrics = self._drivetrain(cal)
        rev_limiter = _limiter_from_cal(cal, "rev_limiter_rpm", 5600.0)
        speed_limiter = _limiter_from_cal(cal, "speed_limiter_mph", 112.0)

        requested_torque_pct = self._requested_torque_pct(cal, self.throttle_pct, self.rpm)
        engine_load_pct = _clamp(requested_torque_pct, 0.0, 100.0)

        commanded_timing = _blend_load_rows(
            cal, defs, "ignition_timing", self.rpm, engine_load_pct,
            ((25.0, "Low Load (25%)"), (50.0, "Mid Load (50%)"),
             (80.0, "High Load (80%)"), (100.0, "WOT (100% Load)")),
        )
        knock_retard_deg = self._knock_retard(cal, self.rpm, engine_load_pct, commanded_timing)
        spark_timing_deg = commanded_timing - knock_retard_deg

        target_lambda = _blend_load_rows(
            cal, defs, "fuel_afr", self.rpm, engine_load_pct,
            ((25.0, "Cruise (25% Load)"), (50.0, "Part Load (50%)"),
             (80.0, "High Load (80%)"), (100.0, "WOT (100% Load)")),
        )
        if self.coolant_f < 160.0:
            enrich_pct = _interp_map_row(
                cal, defs, "cold_start_enrichment", "Post-Start Enrichment", self.coolant_f
            )
            target_lambda = target_lambda / (1.0 + max(0.0, enrich_pct) / 100.0)
        target_lambda = _clamp(target_lambda, 0.70, 1.20)
        afr = round(target_lambda * 14.7, 2)

        vvt_intake_part = _interp_map_row(cal, defs, "vvt_cam_timing", "Intake Cam Advance (Part Load)", self.rpm)
        vvt_intake_wot = _interp_map_row(cal, defs, "vvt_cam_timing", "Intake Cam Advance (WOT)", self.rpm)
        vvt_exhaust_part = _interp_map_row(cal, defs, "vvt_cam_timing", "Exhaust Cam Retard (Part Load)", self.rpm)
        vvt_exhaust_wot = _interp_map_row(cal, defs, "vvt_cam_timing", "Exhaust Cam Retard (WOT)", self.rpm)
        load_t = _clamp(engine_load_pct / 100.0, 0.0, 1.0)
        vvt_intake_deg = vvt_intake_part + load_t * (vvt_intake_wot - vvt_intake_part)
        vvt_exhaust_deg = vvt_exhaust_part + load_t * (vvt_exhaust_wot - vvt_exhaust_part)
        line_pressure_offset_pct = self._line_pressure_offset(cal)

        peak = _engine_torque_lbft(self.rpm)
        spark_mod = 1.0 + _clamp((spark_timing_deg - 18.0) * 0.004, -0.08, 0.06)
        afr_mod = 1.0 - abs(target_lambda - 0.88) * 0.18
        afr_mod = _clamp(afr_mod, 0.88, 1.03)
        engine_torque_lbft = peak * (requested_torque_pct / 100.0) * spark_mod * afr_mod

        max_gear = self._max_gear()
        in_gear = max_gear != 0
        self.speed_limiter_active = bool(in_gear and self.speed_mph >= speed_limiter)
        self.rev_limiter_active = bool(self.rpm >= rev_limiter)
        if self.speed_limiter_active or self.rev_limiter_active:
            engine_torque_lbft = 0.0

        mass_kg = (CURB_WEIGHT_LBS + self.payload_lbs) * LBS_TO_KG
        speed_mps = max(0.0, self.speed_mph) * MPH_TO_MPS
        wheel_radius = max(0.05, float(metrics["wheel_radius_m"]))
        gear_ratio = self._gear_ratio(self.gear if in_gear else 0)
        converter_mult = 1.0
        if in_gear and not self.tcc_locked:
            converter_mult = 1.0 + 0.55 * _clamp(1.0 - (self.speed_mph / 18.0), 0.0, 1.0)
        wheel_torque_nm = 0.0
        if in_gear and gear_ratio > 0:
            wheel_torque_nm = (
                engine_torque_lbft * LBFT_TO_NM * gear_ratio
                * float(metrics["final_drive_ratio"]) * DRIVETRAIN_EFFICIENCY * converter_mult
            )
            if self.drive_mode == "R":
                wheel_torque_nm = abs(wheel_torque_nm)
        drive_force = wheel_torque_nm / wheel_radius
        aero = 0.5 * AIR_DENSITY * DRAG_COEFF * FRONTAL_AREA_M2 * speed_mps * speed_mps
        rolling = ROLLING_RESISTANCE * mass_kg * GRAVITY if self.speed_mph > 0.05 else 0.0
        grade_force = mass_kg * GRAVITY * (self.road_grade_pct / 100.0)
        brake_force = (self.brake_pct / 100.0) * mass_kg * MAX_BRAKE_DECEL_MPS2
        if self.drive_mode == "P":
            brake_force = max(brake_force, mass_kg * 2.4)
            drive_force = 0.0
        if not in_gear:
            drive_force = 0.0
        resist = aero + rolling + brake_force
        if self.speed_mph > 0.05:
            net_force = drive_force - resist - grade_force
        else:
            # At rest, grade and brakes hold the vehicle unless drive force overcomes them.
            hold = grade_force + brake_force + (rolling if rolling else ROLLING_RESISTANCE * mass_kg * GRAVITY * 0.4)
            net_force = drive_force - hold
            if net_force < 0:
                net_force = 0.0
        accel = net_force / max(mass_kg, 1.0)
        speed_mps = max(0.0, speed_mps + accel * dt)
        self.speed_mph = speed_mps / MPH_TO_MPS
        if self.speed_limiter_active and self.speed_mph > speed_limiter:
            self.speed_mph = speed_limiter

        self._evaluate_shifts(cal)
        self._evaluate_tcc(cal)
        self.rpm = self._compute_rpm(cal, metrics, rev_limiter)
        if self.rpm >= rev_limiter:
            self.rev_limiter_active = True
            self._redline_upshift(rev_limiter)
            if self.gear >= 1:
                self.rpm = self._compute_rpm(cal, metrics, rev_limiter)
                if self.rpm >= rev_limiter:
                    self.rev_limiter_active = True
        self._update_thermals(dt, engine_load_pct)
        self.sim_time += dt

        true_speed = self.speed_mph
        indicated = true_speed * float(metrics["speedo_correction_factor"])
        checksum = self.ecu.checksum(cal) if hasattr(self.ecu, "checksum") else ""
        revision = int(getattr(self.ecu, "revision", 0) or 0)

        state = {
            "sim_time": round(self.sim_time, 3),
            "dt": dt,
            "speed_mph": round(true_speed, 3),
            "true_speed_mph": round(true_speed, 3),
            "indicated_speed_mph": round(indicated, 3),
            "rpm": round(self.rpm, 1),
            "gear": int(self.gear),
            "tcc_locked": bool(self.tcc_locked),
            "throttle_pct": round(self.throttle_pct, 2),
            "brake_pct": round(self.brake_pct, 2),
            "drive_mode": self.drive_mode,
            "road_grade_pct": round(self.road_grade_pct, 2),
            "payload_lbs": round(self.payload_lbs, 1),
            "preset_mode": self.preset_mode,
            "requested_torque_pct": round(requested_torque_pct, 2),
            "engine_torque_lbft": round(engine_torque_lbft, 2),
            "engine_load_pct": round(engine_load_pct, 2),
            "target_lambda": round(target_lambda, 3),
            "afr": afr,
            "spark_timing_deg": round(spark_timing_deg, 2),
            "knock_retard_deg": round(knock_retard_deg, 2),
            "vvt_intake_deg": round(vvt_intake_deg, 2),
            "vvt_exhaust_deg": round(vvt_exhaust_deg, 2),
            "line_pressure_offset_pct": round(line_pressure_offset_pct, 2),
            "coolant_f": round(self.coolant_f, 2),
            "atf_pan_f": round(self.atf_pan_f, 2),
            "atf_tqc_f": round(self.atf_tqc_f, 2),
            "speed_limiter_active": bool(self.speed_limiter_active),
            "rev_limiter_active": bool(self.rev_limiter_active),
            "speed_limiter_mph": speed_limiter,
            "rev_limiter_rpm": rev_limiter,
            "tire_size": metrics.get("tire_size"),
            "tire_diameter_in": float(metrics["tire_diameter_in"]),
            "final_drive_ratio": float(metrics["final_drive_ratio"]),
            "wheel_circumference_in": round(float(metrics["wheel_circumference_in"]), 3),
            "revs_per_mile": float(metrics["revs_per_mile"]),
            "speedo_correction_factor": float(metrics["speedo_correction_factor"]),
            "tune_revision": revision,
            "tune_checksum": checksum,
            "shift_log": copy.deepcopy(self.shift_log[-20:]),
        }
        self.history.append({
            "t": state["sim_time"],
            "rpm": state["rpm"],
            "speed_mph": state["true_speed_mph"],
            "throttle_pct": state["throttle_pct"],
            "gear": state["gear"],
        })
        if len(self.history) > HISTORY_LEN:
            self.history = self.history[-HISTORY_LEN:]
        self.last_state = state
        if self._recording:
            self._recording_buffer.append(copy.deepcopy(state))
        return state

    def to_obd_snapshot(self, state: dict | None = None) -> dict:
        snap_state = state if isinstance(state, dict) else (self.last_state or {})
        return {
            0x0C: snap_state.get("rpm", self.rpm),
            0x0D: snap_state.get("true_speed_mph", self.speed_mph),
            0x11: snap_state.get("throttle_pct", self.throttle_pct),
            0x04: snap_state.get("engine_load_pct", 0.0),
            0x05: snap_state.get("coolant_f", self.coolant_f),
            0x0E: snap_state.get("spark_timing_deg", 0.0),
            0x24: snap_state.get("target_lambda", 1.0),
            "FJ_ATF_PAN_T": snap_state.get("atf_pan_f", self.atf_pan_f),
            "FJ_ATF_TQC_T": snap_state.get("atf_tqc_f", self.atf_tqc_f),
            "FJ_GEAR": snap_state.get("gear", self.gear),
            "FJ_TQC_LOCKUP": 1 if snap_state.get("tcc_locked", self.tcc_locked) else 0,
        }

    # -- record / playback ----------------------------------------------------
    def start_recording(self) -> None:
        self._recording = True
        self._recording_buffer = []

    def stop_recording(self) -> list[dict]:
        self._recording = False
        return list(self._recording_buffer)

    def save_recording(self, path) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        cal = self._current_cal()
        metrics = self._drivetrain(cal)
        payload = {
            "format": RECORDING_FORMAT,
            "tune_checksum": self.ecu.checksum(cal) if hasattr(self.ecu, "checksum") else "",
            "tune_revision": int(getattr(self.ecu, "revision", 0) or 0),
            "drivetrain": {
                "tire_size": metrics.get("tire_size"),
                "tire_diameter_in": float(metrics["tire_diameter_in"]),
                "final_drive_ratio": float(metrics["final_drive_ratio"]),
                "revs_per_mile": float(metrics["revs_per_mile"]),
                "speedo_correction_factor": float(metrics["speedo_correction_factor"]),
            },
            "samples": copy.deepcopy(self._recording_buffer),
        }
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        return out

    def load_recording(self, path) -> dict:
        src = Path(path)
        with open(src, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("Recording must be a JSON object.")
        if data.get("format") != RECORDING_FORMAT:
            raise ValueError(
                f"Unsupported recording format {data.get('format')!r}; "
                f"expected {RECORDING_FORMAT}."
            )
        samples = data.get("samples")
        if not isinstance(samples, list):
            raise ValueError("Recording is missing a samples list.")
        self._loaded_recording = data
        return data
