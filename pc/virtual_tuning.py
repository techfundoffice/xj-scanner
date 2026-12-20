"""Virtual tuning tool for the 2012 Toyota FJ Cruiser (1GR-FE / A750F).

SIMULATION ONLY. Edits apply to an in-memory virtual ECU. This module never
opens a serial port and never writes calibration bytes to a real vehicle ECU.
Applying a tune to a real vehicle requires flash reprogramming with verified
calibration data; no real-ECU flash backend is configured.

Python 3.9+, stdlib only (plus local xj-scanner modules for reference/manuals).
"""

from __future__ import annotations

import copy
import getpass
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

VIRTUAL_BANNER = (
    "VIRTUAL TUNING TOOL — SIMULATION ONLY. Edits apply to the virtual ECU, "
    "not a real vehicle. Applying a calibration to a real vehicle requires "
    "flash reprogramming with verified calibration data. No real-ECU flash "
    "backend is configured."
)
NO_REAL_BACKEND_MSG = (
    "No verified in-app flash backend for this ECU. Real 2010-2014 FJ Cruiser "
    "PCM/TCM flashing requires VF Tuner (OVTune) WiFlash with a verified Primary "
    "Calibration ID (HP Tuners does not support the 2010+ FJ PCM). Refusing to "
    "send any raw calibration writes over the serial/OBD link — virtual tuning only."
)
EXPERIMENTAL_BANNER = (
    "EXPERIMENTAL TEST VEHICLE MODE (UNLOCKED) — All virtual calibration blocks "
    "are unlocked for editing against the in-memory Virtual 1GR-FE/A750F ECU. "
    "No writes are sent to a real truck; real-ECU flashing stays gated and "
    "requires VF Tuner (OVTune) WiFlash with a verified Primary Calibration ID."
)
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "xj-scanner" / "tuning.json"

PBKDF2_ITERATIONS = 200_000
PBKDF2_SALT_BYTES = 16
MIN_PASSWORD_LEN = 4
CALIBRATION_ID = "VIRT-1GRFE-A750F-001"
PROFILE_FORMAT = "xj-scanner-fj-virtual-tune-v1"

_HERE = Path(__file__).resolve().parent
_DEFINITIONS_CACHE: dict | None = None

UPSHIFT_ROWS = ("1-2", "2-3", "3-4", "4-5")
DOWNSHIFT_ROWS = ("2-1", "3-2", "4-3", "5-4")
DOWNSHIFT_FOR_UPSHIFT = {"1-2": "2-1", "2-3": "3-2", "3-4": "4-3", "4-5": "5-4"}
TCC_PAIRS = (("3rd Apply", "3rd Release"), ("4th Apply", "4th Release"), ("5th Apply", "5th Release"))
MAP_KEYS = (
    "shift_upshift",
    "shift_downshift",
    "tcc_lockup",
    "line_pressure",
    "throttle_torque",
    "fuel_afr",
    "ignition_timing",
    "vvt_cam_timing",
    "idle_control",
    "cold_start_enrichment",
    "knock_correction",
    "vsc_atrac",
)
MONOTONIC_MAP_KEYS = ("shift_upshift", "shift_downshift", "tcc_lockup", "throttle_torque")
LIMITER_KEYS = ("rev_limiter_rpm", "speed_limiter_mph")
DRIVETRAIN_KEYS = ("tire_size", "tire_diameter_in", "final_drive_ratio", "primary_calibration_id")
TIRE_DIAMETER_MIN_IN = 26.0
TIRE_DIAMETER_MAX_IN = 42.0
FINAL_DRIVE_MIN = 3.0
FINAL_DRIVE_MAX = 5.38
DEFAULT_STOCK_FINAL_DRIVE = 3.73
DEFAULT_X_VALUES_LEN = 7
UNVERIFIED_CAL_ID = "VIRT-UNVERIFIED"
LINE_PRESSURE_TIRE_OFFSET = 3.0
TIRE_GROWTH_PRESSURE_THRESHOLD_PCT = 3.0

_METRIC_TIRE_RE = re.compile(
    r"^(?:P|LT|ST|T)?\s*(\d{2,3})\s*/\s*(\d{2,3})\s*[RrZz]\s*(\d{2}(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)
_FLOTATION_TIRE_RE = re.compile(
    r"^(?:P|LT|ST)?\s*(\d+(?:\.\d+)?)\s*[xX×]\s*(\d+(?:\.\d+)?)"
    r"(?:\s*[RrZz/-]\s*(\d+(?:\.\d+)?))?\s*$",
    re.IGNORECASE,
)
_INCH_TIRE_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*(?:in|inch|inches|\")?\s*$",
    re.IGNORECASE,
)


class TuningError(Exception):
    """Base error for virtual tuning operations."""


class TuningLockedError(TuningError):
    """Raised when a tuning action requires an unlocked password session."""


class TuningValidationError(TuningError):
    """Raised when a calibration or password fails validation."""


class RealEcuBlockedError(TuningError):
    """Raised when a real-vehicle flash is attempted with no verified backend."""


def _tuning_maps_candidates() -> list[Path]:
    """Repo checkout: pc/reference/. Installed: the reference package directory."""
    candidates = [_HERE / "reference" / "fj_tuning_maps.json"]
    try:
        import reference as _reference_pkg  # installed package layout
        pkg_file = getattr(_reference_pkg, "__file__", None)
        if pkg_file:
            candidates.append(Path(pkg_file).resolve().parent / "fj_tuning_maps.json")
        pkg_path = getattr(_reference_pkg, "__path__", None)
        if pkg_path:
            for entry in pkg_path:
                candidates.append(Path(entry) / "fj_tuning_maps.json")
    except Exception:
        pass
    # Deduplicate while preserving order.
    seen = set()
    unique = []
    for path in candidates:
        key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def load_tuning_definitions() -> dict:
    """Load pc/reference/fj_tuning_maps.json from the repo or installed package."""
    global _DEFINITIONS_CACHE
    if _DEFINITIONS_CACHE is not None:
        return copy.deepcopy(_DEFINITIONS_CACHE)
    last_error = None
    for path in _tuning_maps_candidates():
        if not path.is_file():
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            last_error = exc
            continue
        if not isinstance(data, dict) or not data.get("maps") or not data.get("limiters"):
            raise TuningError(f"Invalid tuning definitions in {path}")
        _DEFINITIONS_CACHE = data
        return copy.deepcopy(data)
    detail = f" ({last_error})" if last_error else ""
    raise TuningError(
        "Could not load fj_tuning_maps.json from pc/reference/ or the installed "
        f"reference package{detail}."
    )


def _canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _limiter_value(entry) -> float | None:
    if isinstance(entry, dict):
        if "value" in entry:
            try:
                return float(entry["value"])
            except (TypeError, ValueError):
                return None
        if "stock" in entry:
            try:
                return float(entry["stock"])
            except (TypeError, ValueError):
                return None
        return None
    try:
        return float(entry)
    except (TypeError, ValueError):
        return None


def _stock_drivetrain_from_definitions(definitions: dict) -> dict:
    spec = definitions.get("drivetrain") or {}
    return {
        "tire_size": spec.get("stock_tire_size") or "265/70R17",
        "tire_diameter_in": float(spec.get("stock_tire_diameter_in") or 31.61),
        "final_drive_ratio": float(spec.get("stock_final_drive") or DEFAULT_STOCK_FINAL_DRIVE),
        "primary_calibration_id": str(spec.get("primary_calibration_id") or ""),
    }


def _default_profile_drivetrain_from_definitions(definitions: dict) -> dict:
    spec = definitions.get("drivetrain") or {}
    return {
        "tire_size": spec.get("default_tire_size") or "295/75R17",
        "tire_diameter_in": float(spec.get("default_tire_diameter_in") or 34.42),
        "final_drive_ratio": float(spec.get("default_final_drive") or DEFAULT_STOCK_FINAL_DRIVE),
        "primary_calibration_id": str(spec.get("primary_calibration_id") or ""),
    }


def _stock_calibration_from_definitions(definitions: dict) -> dict:
    maps = copy.deepcopy(definitions.get("maps") or {})
    limiters = copy.deepcopy(definitions.get("limiters") or {})
    for key, entry in list(limiters.items()):
        if isinstance(entry, dict) and "value" not in entry and "stock" in entry:
            entry["value"] = entry["stock"]
    return {
        "maps": maps,
        "limiters": limiters,
        "drivetrain": _stock_drivetrain_from_definitions(definitions),
    }


def parse_tire_diameter_in(tire_size: str) -> float:
    """Parse a tire size string into overall diameter in inches.

    Metric sizes such as ``295/75R17``, ``P265/70R17``, or ``LT295/75R17`` use
    ``round((2 * width_mm * (aspect/100) / 25.4) + rim_in, 2)``. Numeric inches
    (``34.4``) and flotation sizes (``35x12.50R17``) return the diameter.
    """
    if not isinstance(tire_size, str):
        raise ValueError(f"Unparseable tire size: {tire_size!r}")
    text = tire_size.strip()
    if not text:
        raise ValueError("Unparseable tire size: empty string")

    metric = _METRIC_TIRE_RE.match(text)
    if metric:
        width_mm = float(metric.group(1))
        aspect = float(metric.group(2))
        rim_in = float(metric.group(3))
        diameter = (2.0 * width_mm * (aspect / 100.0) / 25.4) + rim_in
        return round(diameter, 2)

    flotation = _FLOTATION_TIRE_RE.match(text)
    if flotation:
        return round(float(flotation.group(1)), 2)

    inches = _INCH_TIRE_RE.match(text)
    if inches:
        return round(float(inches.group(1)), 2)

    raise ValueError(f"Unparseable tire size: {tire_size!r}")


def compute_drivetrain_metrics(
    tire_size: str = "295/75R17",
    tire_diameter_in: float | None = None,
    final_drive_ratio: float = 3.73,
    stock_diameter_in: float = 31.61,
    stock_final_drive: float = 3.73,
) -> dict:
    """Compute tire, speedometer, and effective-gearing metrics versus stock."""
    dia = float(tire_diameter_in) if tire_diameter_in is not None else parse_tire_diameter_in(tire_size)
    stock_dia = float(stock_diameter_in)
    fd = float(final_drive_ratio)
    stock_fd = float(stock_final_drive)
    if dia <= 0 or stock_dia <= 0:
        raise ValueError("Tire diameter must be positive.")
    if fd <= 0 or stock_fd <= 0:
        raise ValueError("Final drive ratio must be positive.")

    diameter_pct_change = round(((dia - stock_dia) / stock_dia) * 100.0, 2)
    revs_per_mile = round(63360.0 / (math.pi * dia), 1)
    stock_revs_per_mile = round(63360.0 / (math.pi * stock_dia), 1)
    speedo_correction_factor = round((stock_dia / dia) * (fd / stock_fd), 4)
    effective_final_drive = round(fd * (stock_dia / dia), 3)
    indicated_60_actual_mph = round(60.0 / speedo_correction_factor, 1)
    shift_scale_factor = round(1.0 / speedo_correction_factor, 4)
    return {
        "tire_size": tire_size,
        "tire_diameter_in": dia,
        "stock_diameter_in": stock_dia,
        "diameter_pct_change": diameter_pct_change,
        "revs_per_mile": revs_per_mile,
        "stock_revs_per_mile": stock_revs_per_mile,
        "speedo_correction_factor": speedo_correction_factor,
        "effective_final_drive": effective_final_drive,
        "indicated_60_actual_mph": indicated_60_actual_mph,
        "shift_scale_factor": shift_scale_factor,
        "final_drive_ratio": fd,
        "stock_final_drive": stock_fd,
    }


def _round_half_mph(value: float) -> float:
    return round(float(value) * 2.0) / 2.0


def _clamp(value: float, lo: float, hi: float) -> float:
    return min(max(value, lo), hi)


def _map_bounds(definitions: dict, map_key: str, fallback_lo: float, fallback_hi: float) -> tuple[float, float]:
    spec = ((definitions or {}).get("maps") or {}).get(map_key) or {}
    try:
        lo = float(spec.get("min", fallback_lo))
    except (TypeError, ValueError):
        lo = fallback_lo
    try:
        hi = float(spec.get("max", fallback_hi))
    except (TypeError, ValueError):
        hi = fallback_hi
    return lo, hi


def _scale_speed_rows(rows: dict, scale: float, lo: float, hi: float) -> dict:
    scaled = {}
    for row_name, values in (rows or {}).items():
        if not isinstance(values, list):
            scaled[row_name] = values
            continue
        out = []
        for raw in values:
            try:
                val = float(raw)
            except (TypeError, ValueError):
                out.append(raw)
                continue
            out.append(_clamp(_round_half_mph(val * scale), lo, hi))
        scaled[row_name] = out
    return scaled


def _enforce_pair_hysteresis(lead_vals: list, trail_vals: list, lead_lo: float, lead_hi: float,
                             trail_lo: float, trail_hi: float) -> None:
    """Keep trail strictly below lead after scaling/rounding, in 0.5 mph steps."""
    n = min(len(lead_vals), len(trail_vals))
    for idx in range(n):
        try:
            lead = float(lead_vals[idx])
            trail = float(trail_vals[idx])
        except (TypeError, ValueError):
            continue
        if trail < lead:
            continue
        lowered = _clamp(_round_half_mph(lead - 0.5), trail_lo, trail_hi)
        if lowered < lead:
            trail_vals[idx] = lowered
            continue
        raised = _clamp(_round_half_mph(trail + 0.5), lead_lo, lead_hi)
        if trail < raised:
            lead_vals[idx] = raised
            continue
        # Last resort: separate by the smallest representable gap inside bounds.
        trail_vals[idx] = _clamp(lead - 0.5, trail_lo, trail_hi)
        if not (float(trail_vals[idx]) < float(lead_vals[idx])):
            lead_vals[idx] = _clamp(float(trail_vals[idx]) + 0.5, lead_lo, lead_hi)


def recommend_tire_shift_adjustments(
    calibration: dict,
    definitions: dict | None = None,
) -> tuple[dict, str]:
    """Scale shift/TCC speeds for the calibration tire size versus stock gearing."""
    defs = definitions if definitions is not None else load_tuning_definitions()
    adjusted = copy.deepcopy(calibration or {})
    maps = copy.deepcopy(adjusted.get("maps") or {})
    drivetrain = dict(adjusted.get("drivetrain") or {})
    stock_dt = _stock_drivetrain_from_definitions(defs)
    default_dt = _default_profile_drivetrain_from_definitions(defs)

    tire_size = str(drivetrain.get("tire_size") or default_dt["tire_size"])
    try:
        dia = float(drivetrain["tire_diameter_in"]) if drivetrain.get("tire_diameter_in") is not None else parse_tire_diameter_in(tire_size)
    except (TypeError, ValueError, KeyError):
        dia = float(default_dt["tire_diameter_in"])
        tire_size = default_dt["tire_size"]
    try:
        fd = float(drivetrain.get("final_drive_ratio", default_dt["final_drive_ratio"]))
    except (TypeError, ValueError):
        fd = float(default_dt["final_drive_ratio"])

    metrics = compute_drivetrain_metrics(
        tire_size=tire_size,
        tire_diameter_in=dia,
        final_drive_ratio=fd,
        stock_diameter_in=float(stock_dt["tire_diameter_in"]),
        stock_final_drive=float(stock_dt["final_drive_ratio"]),
    )
    scale = float(metrics["shift_scale_factor"])

    up_lo, up_hi = _map_bounds(defs, "shift_upshift", 5.0, 120.0)
    down_lo, down_hi = _map_bounds(defs, "shift_downshift", 3.0, 115.0)
    tcc_lo, tcc_hi = _map_bounds(defs, "tcc_lockup", 15.0, 115.0)
    lp_lo, lp_hi = _map_bounds(defs, "line_pressure", -20.0, 35.0)

    if isinstance(maps.get("shift_upshift"), dict):
        maps["shift_upshift"]["rows"] = _scale_speed_rows(
            (maps.get("shift_upshift") or {}).get("rows") or {}, scale, up_lo, up_hi
        )
    if isinstance(maps.get("shift_downshift"), dict):
        maps["shift_downshift"]["rows"] = _scale_speed_rows(
            (maps.get("shift_downshift") or {}).get("rows") or {}, scale, down_lo, down_hi
        )
    if isinstance(maps.get("tcc_lockup"), dict):
        maps["tcc_lockup"]["rows"] = _scale_speed_rows(
            (maps.get("tcc_lockup") or {}).get("rows") or {}, scale, tcc_lo, tcc_hi
        )

    up_rows = ((maps.get("shift_upshift") or {}).get("rows") or {})
    down_rows = ((maps.get("shift_downshift") or {}).get("rows") or {})
    for up_name, down_name in DOWNSHIFT_FOR_UPSHIFT.items():
        up_vals = up_rows.get(up_name)
        down_vals = down_rows.get(down_name)
        if isinstance(up_vals, list) and isinstance(down_vals, list):
            _enforce_pair_hysteresis(up_vals, down_vals, up_lo, up_hi, down_lo, down_hi)

    tcc_rows = ((maps.get("tcc_lockup") or {}).get("rows") or {})
    for apply_name, release_name in TCC_PAIRS:
        apply_vals = tcc_rows.get(apply_name)
        release_vals = tcc_rows.get(release_name)
        if isinstance(apply_vals, list) and isinstance(release_vals, list):
            _enforce_pair_hysteresis(apply_vals, release_vals, tcc_lo, tcc_hi, tcc_lo, tcc_hi)

    pressure_applied = False
    diameter_growth_pct = float(metrics["diameter_pct_change"])
    effective_fd = float(metrics["effective_final_drive"])
    stock_fd = float(stock_dt["final_drive_ratio"])
    if (
        diameter_growth_pct > TIRE_GROWTH_PRESSURE_THRESHOLD_PCT
        and effective_fd < stock_fd
        and isinstance(maps.get("line_pressure"), dict)
    ):
        lp_rows = (maps.get("line_pressure") or {}).get("rows") or {}
        for row_name, values in list(lp_rows.items()):
            if not isinstance(values, list):
                continue
            bumped = []
            for raw in values:
                try:
                    bumped.append(_clamp(float(raw) + LINE_PRESSURE_TIRE_OFFSET, lp_lo, lp_hi))
                except (TypeError, ValueError):
                    bumped.append(raw)
            lp_rows[row_name] = bumped
        maps["line_pressure"]["rows"] = lp_rows
        pressure_applied = True

    drivetrain["tire_size"] = tire_size
    drivetrain["tire_diameter_in"] = dia
    drivetrain["final_drive_ratio"] = fd
    if "primary_calibration_id" not in drivetrain:
        drivetrain["primary_calibration_id"] = str(stock_dt.get("primary_calibration_id") or "")
    adjusted["maps"] = maps
    adjusted["drivetrain"] = drivetrain
    if "limiters" not in adjusted:
        adjusted["limiters"] = copy.deepcopy((calibration or {}).get("limiters") or {})

    pct = float(metrics["diameter_pct_change"])
    pct_text = f"{pct:+.2f}%"
    pressure_note = (
        f" Added a +{LINE_PRESSURE_TIRE_OFFSET:.1f}% line-pressure firmness offset "
        "(clamped to the map max) because the tire is more than 3% taller than stock "
        "and the effective final drive is numerically lower than stock."
        if pressure_applied
        else " Line-pressure firmness was left unchanged."
    )
    summary = (
        f"Tire {tire_size} ({dia:.2f} in) is {pct_text} versus stock "
        f"{stock_dt['tire_size']} ({float(stock_dt['tire_diameter_in']):.2f} in). "
        f"Speedometer correction factor {metrics['speedo_correction_factor']:.4f}; "
        f"effective final drive {metrics['effective_final_drive']:.3f} "
        f"(axle {fd:.3f}). Shift, downshift, and TCC lock-up speeds were scaled by "
        f"{metrics['shift_scale_factor']:.4f}, clamped to each map's min/max, and "
        f"rounded to 0.5 mph while preserving downshift < upshift and TCC release < apply."
        f"{pressure_note}"
    )
    return adjusted, summary


class TuningAuth:
    """Password gate for virtual tuning. Stores only a PBKDF2 hash, never plaintext."""

    def __init__(self, config_path: Path | None = None, experimental_mode: bool = True):
        self.config_path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
        self._unlocked = False
        self._experimental_mode = bool(experimental_mode)

    @property
    def experimental_mode(self) -> bool:
        return bool(self._experimental_mode)

    @experimental_mode.setter
    def experimental_mode(self, value: bool) -> None:
        self._experimental_mode = bool(value)

    def _read_record(self) -> dict | None:
        if not self.config_path.is_file():
            return None
        try:
            with open(self.config_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        if data.get("algorithm") != "pbkdf2_sha256":
            return None
        if not data.get("salt") or not data.get("hash"):
            return None
        return data

    def is_password_set(self) -> bool:
        return self._read_record() is not None

    @property
    def is_unlocked(self) -> bool:
        if self._experimental_mode:
            return True
        return bool(self._unlocked)

    def _derive(self, password: str, salt: bytes, iterations: int) -> bytes:
        return hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            int(iterations),
        )

    def set_password(self, password: str) -> None:
        if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
            raise TuningValidationError(
                f"Tuning password must be at least {MIN_PASSWORD_LEN} characters."
            )
        salt = secrets.token_bytes(PBKDF2_SALT_BYTES)
        digest = self._derive(password, salt, PBKDF2_ITERATIONS)
        record = {
            "algorithm": "pbkdf2_sha256",
            "iterations": PBKDF2_ITERATIONS,
            "salt": salt.hex(),
            "hash": digest.hex(),
        }
        parent = self.config_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        _chmod(parent, 0o700)
        tmp_path = self.config_path.with_suffix(self.config_path.suffix + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=2)
            fh.write("\n")
        _chmod(tmp_path, 0o600)
        os.replace(tmp_path, self.config_path)
        _chmod(self.config_path, 0o600)
        self._unlocked = True

    def unlock(self, password: str) -> bool:
        record = self._read_record()
        if record is None:
            self._unlocked = False
            return False
        if not isinstance(password, str):
            self._unlocked = False
            return False
        try:
            salt = bytes.fromhex(str(record["salt"]))
            expected = bytes.fromhex(str(record["hash"]))
            iterations = int(record.get("iterations") or PBKDF2_ITERATIONS)
        except (TypeError, ValueError):
            self._unlocked = False
            return False
        actual = self._derive(password, salt, iterations)
        ok = hmac.compare_digest(actual, expected)
        self._unlocked = bool(ok)
        return bool(ok)

    def lock(self) -> None:
        self._unlocked = False

    def require_unlocked(self) -> None:
        if not self.is_unlocked:
            raise TuningLockedError("Virtual tuning is locked. Unlock with the tuning password first.")


class VirtualFJEcu:
    """In-memory virtual FJ Cruiser ECU holding simulation-only calibration maps."""

    def __init__(self, definitions: dict | None = None):
        self.definitions = copy.deepcopy(definitions) if definitions is not None else load_tuning_definitions()
        stock = _stock_calibration_from_definitions(self.definitions)
        self.stock_calibration = copy.deepcopy(stock)
        self.current_calibration = self.default_profile_calibration()
        self.revision = 0
        self.last_applied_at: float | None = None
        self.calibration_id = CALIBRATION_ID

    def default_profile_calibration(self) -> dict:
        """Editable tune profile: stock maps/limiters with the user's default tire setup."""
        cal = copy.deepcopy(self.stock_calibration)
        cal["drivetrain"] = _default_profile_drivetrain_from_definitions(self.definitions)
        return cal

    def read_calibration(self) -> dict:
        return copy.deepcopy(self.current_calibration)

    def reset_to_stock(self) -> dict:
        self.current_calibration = copy.deepcopy(self.stock_calibration)
        return self.read_calibration()

    def _throttle_breakpoints(self) -> list:
        bps = self.definitions.get("throttle_breakpoints") or [0, 15, 30, 50, 70, 85, 100]
        return list(bps)

    def _map_x_values(self, map_key: str, spec: dict | None = None, block: dict | None = None) -> list:
        spec = spec or {}
        block = block or {}
        for source in (spec.get("x_values"), block.get("x_values")):
            if isinstance(source, list) and source:
                return list(source)
        return self._throttle_breakpoints()

    def validate_calibration(self, cal: dict) -> list[str]:
        errors: list[str] = []
        if not isinstance(cal, dict):
            return ["Calibration must be a dict."]
        maps = cal.get("maps")
        limiters = cal.get("limiters")
        if not isinstance(maps, dict):
            errors.append("Calibration is missing maps.")
            maps = {}
        if not isinstance(limiters, dict):
            errors.append("Calibration is missing limiters.")
            limiters = {}

        def_maps = self.definitions.get("maps") or {}
        map_x_len: dict[str, int] = {}

        for map_key in MAP_KEYS:
            spec = def_maps.get(map_key) or {}
            block = maps.get(map_key)
            if not isinstance(block, dict):
                errors.append(f"Missing map {map_key}.")
                continue
            rows = block.get("rows")
            if not isinstance(rows, dict):
                errors.append(f"Map {map_key} is missing rows.")
                continue
            x_values = self._map_x_values(map_key, spec, block)
            expected_len = len(x_values) if x_values else DEFAULT_X_VALUES_LEN
            map_x_len[map_key] = expected_len
            if expected_len != DEFAULT_X_VALUES_LEN:
                errors.append(
                    f"Map {map_key} x_values has {expected_len} breakpoints; expected {DEFAULT_X_VALUES_LEN}."
                )
            lo = float(spec.get("min", block.get("min", float("-inf"))))
            hi = float(spec.get("max", block.get("max", float("inf"))))
            expected_rows = list((spec.get("rows") or {}).keys()) or list(rows.keys())
            for row_name in expected_rows:
                values = rows.get(row_name)
                if not isinstance(values, list):
                    errors.append(f"{map_key}.{row_name} is missing or not a list.")
                    continue
                if len(values) != expected_len:
                    errors.append(
                        f"{map_key}.{row_name} has {len(values)} cells; expected {expected_len}."
                    )
                    continue
                numeric = []
                for idx, raw in enumerate(values):
                    try:
                        val = float(raw)
                    except (TypeError, ValueError):
                        errors.append(f"{map_key}.{row_name}[{idx}] is not numeric.")
                        numeric.append(None)
                        continue
                    numeric.append(val)
                    if val < lo or val > hi:
                        errors.append(
                            f"{map_key}.{row_name}[{idx}]={val} is outside [{lo}, {hi}]."
                        )
                if map_key in MONOTONIC_MAP_KEYS:
                    prev = None
                    for idx, val in enumerate(numeric):
                        if val is None:
                            continue
                        if prev is not None and val < prev:
                            errors.append(
                                f"{map_key}.{row_name} is not monotonic at x index {idx}."
                            )
                            break
                        prev = val

        up_rows = ((maps.get("shift_upshift") or {}).get("rows") or {})
        down_rows = ((maps.get("shift_downshift") or {}).get("rows") or {})
        up_len = map_x_len.get("shift_upshift", DEFAULT_X_VALUES_LEN)
        down_len = map_x_len.get("shift_downshift", DEFAULT_X_VALUES_LEN)
        for up_name, down_name in DOWNSHIFT_FOR_UPSHIFT.items():
            up_vals = up_rows.get(up_name)
            down_vals = down_rows.get(down_name)
            if not isinstance(up_vals, list) or not isinstance(down_vals, list):
                continue
            n = min(len(up_vals), len(down_vals), up_len, down_len)
            for idx in range(n):
                try:
                    up_v = float(up_vals[idx])
                    down_v = float(down_vals[idx])
                except (TypeError, ValueError):
                    continue
                if not (down_v < up_v):
                    errors.append(
                        f"Hysteresis: {down_name}[{idx}]={down_v} must be < {up_name}[{idx}]={up_v}."
                    )

        tcc_rows = ((maps.get("tcc_lockup") or {}).get("rows") or {})
        tcc_len = map_x_len.get("tcc_lockup", DEFAULT_X_VALUES_LEN)
        for apply_name, release_name in TCC_PAIRS:
            apply_vals = tcc_rows.get(apply_name)
            release_vals = tcc_rows.get(release_name)
            if not isinstance(apply_vals, list) or not isinstance(release_vals, list):
                continue
            n = min(len(apply_vals), len(release_vals), tcc_len)
            for idx in range(n):
                try:
                    apply_v = float(apply_vals[idx])
                    release_v = float(release_vals[idx])
                except (TypeError, ValueError):
                    continue
                if not (release_v < apply_v):
                    errors.append(
                        f"TCC hysteresis: {release_name}[{idx}]={release_v} must be < "
                        f"{apply_name}[{idx}]={apply_v}."
                    )

        def_limiters = self.definitions.get("limiters") or {}
        for key in LIMITER_KEYS:
            spec = def_limiters.get(key) or {}
            if key not in limiters:
                errors.append(f"Missing limiter {key}.")
                continue
            value = _limiter_value(limiters.get(key))
            if value is None:
                errors.append(f"Limiter {key} has no numeric value.")
                continue
            lo = float(spec.get("min", float("-inf")))
            hi = float(spec.get("max", float("inf")))
            if value < lo or value > hi:
                errors.append(f"Limiter {key}={value} is outside [{lo}, {hi}].")
            step = spec.get("step")
            if step:
                try:
                    step_f = float(step)
                    origin = float(spec.get("min", 0))
                    if step_f > 0 and abs(((value - origin) / step_f) - round((value - origin) / step_f)) > 1e-9:
                        errors.append(f"Limiter {key}={value} is not aligned to step {step_f}.")
                except (TypeError, ValueError, ZeroDivisionError):
                    pass

        drivetrain = cal.get("drivetrain")
        if drivetrain is not None:
            if not isinstance(drivetrain, dict):
                errors.append("Drivetrain must be a dict.")
            else:
                tire_size = drivetrain.get("tire_size")
                if tire_size is not None and not isinstance(tire_size, str):
                    errors.append("Drivetrain tire_size must be a string.")
                dia_raw = drivetrain.get("tire_diameter_in")
                if dia_raw is None:
                    errors.append("Drivetrain is missing tire_diameter_in.")
                else:
                    try:
                        dia = float(dia_raw)
                    except (TypeError, ValueError):
                        errors.append("Drivetrain tire_diameter_in is not numeric.")
                    else:
                        if dia < TIRE_DIAMETER_MIN_IN or dia > TIRE_DIAMETER_MAX_IN:
                            errors.append(
                                f"Drivetrain tire_diameter_in={dia} is outside "
                                f"[{TIRE_DIAMETER_MIN_IN}, {TIRE_DIAMETER_MAX_IN}]."
                            )
                fd_raw = drivetrain.get("final_drive_ratio")
                if fd_raw is None:
                    errors.append("Drivetrain is missing final_drive_ratio.")
                else:
                    try:
                        fd = float(fd_raw)
                    except (TypeError, ValueError):
                        errors.append("Drivetrain final_drive_ratio is not numeric.")
                    else:
                        if fd < FINAL_DRIVE_MIN or fd > FINAL_DRIVE_MAX:
                            errors.append(
                                f"Drivetrain final_drive_ratio={fd} is outside "
                                f"[{FINAL_DRIVE_MIN}, {FINAL_DRIVE_MAX}]."
                            )
                cal_id = drivetrain.get("primary_calibration_id", "")
                if not isinstance(cal_id, str):
                    errors.append("Drivetrain primary_calibration_id must be a string.")
        return errors

    def diff_calibrations(self, before: dict, after: dict) -> list[dict]:
        changes: list[dict] = []
        before_maps = (before or {}).get("maps") or {}
        after_maps = (after or {}).get("maps") or {}
        def_maps = self.definitions.get("maps") or {}
        map_keys = list(dict.fromkeys(list(before_maps.keys()) + list(after_maps.keys()) + list(MAP_KEYS)))
        for section in map_keys:
            b_block = before_maps.get(section) or {}
            a_block = after_maps.get(section) or {}
            spec = def_maps.get(section) or {}
            x_values = self._map_x_values(section, spec, a_block if isinstance(a_block, dict) else b_block)
            b_rows = (b_block.get("rows") or {}) if isinstance(b_block, dict) else {}
            a_rows = (a_block.get("rows") or {}) if isinstance(a_block, dict) else {}
            row_names = list(dict.fromkeys(list(b_rows.keys()) + list(a_rows.keys())))
            for row in row_names:
                b_vals = b_rows.get(row) if isinstance(b_rows.get(row), list) else []
                a_vals = a_rows.get(row) if isinstance(a_rows.get(row), list) else []
                n = max(len(b_vals), len(a_vals), len(x_values))
                for idx in range(n):
                    b_raw = b_vals[idx] if idx < len(b_vals) else None
                    a_raw = a_vals[idx] if idx < len(a_vals) else None
                    try:
                        b_num = None if b_raw is None else float(b_raw)
                    except (TypeError, ValueError):
                        b_num = b_raw
                    try:
                        a_num = None if a_raw is None else float(a_raw)
                    except (TypeError, ValueError):
                        a_num = a_raw
                    if b_num == a_num:
                        continue
                    throttle = x_values[idx] if idx < len(x_values) else idx
                    delta = None
                    if isinstance(b_num, (int, float)) and isinstance(a_num, (int, float)):
                        delta = a_num - b_num
                    changes.append({
                        "section": section,
                        "row": row,
                        "throttle": throttle,
                        "before": b_num,
                        "after": a_num,
                        "delta": delta,
                    })

        before_lim = (before or {}).get("limiters") or {}
        after_lim = (after or {}).get("limiters") or {}
        lim_keys = list(dict.fromkeys(list(before_lim.keys()) + list(after_lim.keys()) + list(LIMITER_KEYS)))
        for key in lim_keys:
            b_val = _limiter_value(before_lim.get(key)) if key in before_lim else None
            a_val = _limiter_value(after_lim.get(key)) if key in after_lim else None
            if b_val == a_val:
                continue
            delta = None
            if isinstance(b_val, (int, float)) and isinstance(a_val, (int, float)):
                delta = a_val - b_val
            changes.append({
                "section": "limiters",
                "row": key,
                "throttle": None,
                "before": b_val,
                "after": a_val,
                "delta": delta,
            })

        before_dt = (before or {}).get("drivetrain") or {}
        after_dt = (after or {}).get("drivetrain") or {}
        if not isinstance(before_dt, dict):
            before_dt = {}
        if not isinstance(after_dt, dict):
            after_dt = {}
        dt_keys = list(dict.fromkeys(list(before_dt.keys()) + list(after_dt.keys()) + list(DRIVETRAIN_KEYS)))
        for key in dt_keys:
            b_raw = before_dt.get(key) if key in before_dt else None
            a_raw = after_dt.get(key) if key in after_dt else None
            if key in ("tire_diameter_in", "final_drive_ratio"):
                try:
                    b_val = None if b_raw is None else float(b_raw)
                except (TypeError, ValueError):
                    b_val = b_raw
                try:
                    a_val = None if a_raw is None else float(a_raw)
                except (TypeError, ValueError):
                    a_val = a_raw
            else:
                b_val = b_raw
                a_val = a_raw
            if b_val == a_val:
                continue
            delta = None
            if isinstance(b_val, (int, float)) and isinstance(a_val, (int, float)):
                delta = a_val - b_val
            changes.append({
                "section": "drivetrain",
                "row": key,
                "throttle": None,
                "before": b_val,
                "after": a_val,
                "delta": delta,
            })
        return changes

    def checksum(self, cal: dict) -> str:
        payload = {
            "maps": (cal or {}).get("maps"),
            "limiters": (cal or {}).get("limiters"),
            "drivetrain": (cal or {}).get("drivetrain"),
        }
        return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()

    def export_profile(self, path, cal: dict, name: str = "FJ Custom Tune", notes: str = "") -> Path:
        errors = self.validate_calibration(cal)
        if errors:
            raise TuningValidationError("Cannot export invalid calibration: " + "; ".join(errors))
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        profile = {
            "format": PROFILE_FORMAT,
            "name": name,
            "notes": notes,
            "vehicle": self.definitions.get("vehicle"),
            "vehicle_id": self.definitions.get("vehicle_id", "fj"),
            "simulation_only": True,
            "disclaimer": self.definitions.get("disclaimer"),
            "calibration_id": self.calibration_id,
            "checksum": self.checksum(cal),
            "exported_at": time.time(),
            "calibration": {
                "maps": copy.deepcopy(cal.get("maps")),
                "limiters": copy.deepcopy(cal.get("limiters")),
                "drivetrain": copy.deepcopy(cal.get("drivetrain")),
            },
        }
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(profile, fh, indent=2)
            fh.write("\n")
        return out

    def import_profile(self, path) -> dict:
        src = Path(path)
        try:
            with open(src, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            raise TuningValidationError(f"Could not read profile {src}: {exc}") from exc
        if not isinstance(data, dict):
            raise TuningValidationError("Profile must be a JSON object.")
        calibration = data.get("calibration")
        if not isinstance(calibration, dict):
            # Allow a bare calibration dict with maps/limiters.
            if isinstance(data.get("maps"), dict) and isinstance(data.get("limiters"), dict):
                calibration = {"maps": data["maps"], "limiters": data["limiters"]}
                if isinstance(data.get("drivetrain"), dict):
                    calibration["drivetrain"] = data["drivetrain"]
            else:
                raise TuningValidationError("Profile is missing a calibration object.")
        if not isinstance(calibration.get("maps"), dict) or not isinstance(calibration.get("limiters"), dict):
            raise TuningValidationError("Profile calibration must contain maps and limiters.")
        if not isinstance(calibration.get("drivetrain"), dict):
            calibration = copy.deepcopy(calibration)
            calibration["drivetrain"] = copy.deepcopy(
                (self.stock_calibration or {}).get("drivetrain")
                or _stock_drivetrain_from_definitions(self.definitions)
            )
        errors = self.validate_calibration(calibration)
        if errors:
            raise TuningValidationError("Imported calibration is invalid: " + "; ".join(errors))
        expected = data.get("checksum")
        actual = self.checksum(calibration)
        if expected and expected != actual:
            raise TuningValidationError("Profile checksum does not match calibration contents.")
        return {
            "calibration": copy.deepcopy(calibration),
            "name": data.get("name") or "FJ Custom Tune",
            "notes": data.get("notes") or "",
            "checksum": actual,
            "vehicle_id": data.get("vehicle_id") or "fj",
            "simulation_only": True,
            "path": str(src),
        }

    def write_calibration(self, cal: dict) -> dict:
        """Replace the virtual ECU calibration. Used only by VirtualFlashBackend."""
        errors = self.validate_calibration(cal)
        if errors:
            raise TuningValidationError("Invalid calibration: " + "; ".join(errors))
        stored = {
            "maps": copy.deepcopy(cal.get("maps")),
            "limiters": copy.deepcopy(cal.get("limiters")),
            "drivetrain": copy.deepcopy(
                cal.get("drivetrain")
                or (self.stock_calibration or {}).get("drivetrain")
                or _stock_drivetrain_from_definitions(self.definitions)
            ),
        }
        self.current_calibration = stored
        self.revision += 1
        self.last_applied_at = time.time()
        return self.read_calibration()


@dataclass
class UdsStep:
    service: str
    request_hex: str
    response_hex: str
    status: str
    detail: str


@dataclass
class ProgrammingSessionResult:
    ok: bool
    backend: str
    port: str
    steps: list[UdsStep] = field(default_factory=list)
    verified: bool = False
    checksum_written: str = ""
    checksum_readback: str = ""
    revision: int = 0
    message: str = ""


class FlashBackend:
    """Abstract programming-session backend. Real hardware writes are not implemented."""

    name = "base"

    def flash_and_verify(self, calibration: dict, auth: TuningAuth) -> ProgrammingSessionResult:
        raise NotImplementedError

    def read_back(self) -> dict:
        raise NotImplementedError


def _hex_bytes(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def _virtual_security_key(seed: bytes) -> bytes:
    """Simulation-only seed/key transform. Not a Toyota factory algorithm."""
    digest = hashlib.sha256(b"XJ-SCANNER-VIRTUAL-FJ|" + seed).digest()
    return digest[:4]


class VirtualFlashBackend(FlashBackend):
    """Simulated UDS programming session against VirtualFJEcu. Never touches hardware."""

    name = "virtual"

    def __init__(self, ecu: VirtualFJEcu, port: str = "DEMO"):
        self.ecu = ecu
        self.port = port or "DEMO"

    def flash_and_verify(self, calibration: dict, auth: TuningAuth) -> ProgrammingSessionResult:
        auth.require_unlocked()
        errors = self.ecu.validate_calibration(calibration)
        if errors:
            raise TuningValidationError("Invalid calibration: " + "; ".join(errors))

        steps: list[UdsStep] = []
        written_checksum = self.ecu.checksum(calibration)

        drivetrain = calibration.get("drivetrain") if isinstance(calibration, dict) else None
        if not isinstance(drivetrain, dict):
            drivetrain = (self.ecu.current_calibration or {}).get("drivetrain") or {}
        primary_cal_id = ""
        if isinstance(drivetrain, dict):
            primary_cal_id = str(drivetrain.get("primary_calibration_id") or "").strip()
        logged_cal_id = primary_cal_id or UNVERIFIED_CAL_ID
        cal_id_bytes = logged_cal_id.encode("ascii", errors="replace")
        # 0. Read Primary Calibration ID (pre-flight VF Tuner vehicle-selector check)
        steps.append(UdsStep(
            service="ReadDataByIdentifier",
            request_hex="22 F1 81",
            response_hex="62 F1 81 " + _hex_bytes(cal_id_bytes),
            status="ok",
            detail=(
                f"Primary Calibration ID: {logged_cal_id}. Real flashing requires "
                "verifying the exact Primary Calibration ID on VF Tuner's vehicle "
                "selector before using VF Tuner WiFlash."
            ),
        ))

        # 1. DiagnosticSessionControl — Programming Session
        steps.append(UdsStep(
            service="DiagnosticSessionControl",
            request_hex="10 02",
            response_hex="50 02 00 32 01 F4",
            status="ok",
            detail="Entered programming session on the virtual ECU.",
        ))

        # 2. SecurityAccess — request seed, then send computed key
        seed = secrets.token_bytes(4)
        steps.append(UdsStep(
            service="SecurityAccess",
            request_hex="27 01",
            response_hex="67 01 " + _hex_bytes(seed),
            status="ok",
            detail="Virtual ECU returned a 4-byte seed.",
        ))
        key = _virtual_security_key(seed)
        steps.append(UdsStep(
            service="SecurityAccess",
            request_hex="27 02 " + _hex_bytes(key),
            response_hex="67 02",
            status="ok",
            detail="Virtual security access unlocked (simulation-only key).",
        ))

        # 3. Write / transfer calibration into the virtual ECU
        steps.append(UdsStep(
            service="WriteDataByIdentifier",
            request_hex="2E F1 90",
            response_hex="6E F1 90",
            status="ok",
            detail="Identified virtual calibration block F190.",
        ))
        steps.append(UdsStep(
            service="RequestDownload",
            request_hex="34 00 44",
            response_hex="74 20 00 80",
            status="ok",
            detail="Virtual download requested for calibration transfer.",
        ))
        payload_len = len(_canonical_json(calibration).encode("utf-8"))
        steps.append(UdsStep(
            service="TransferData",
            request_hex="36 01",
            response_hex="76 01",
            status="ok",
            detail=f"Transferred {payload_len} canonical JSON bytes to the virtual ECU.",
        ))
        steps.append(UdsStep(
            service="RequestTransferExit",
            request_hex="37",
            response_hex="77",
            status="ok",
            detail="Virtual calibration transfer complete.",
        ))
        self.ecu.write_calibration(calibration)

        # 4. Read-back verify
        readback = self.ecu.read_calibration()
        readback_checksum = self.ecu.checksum(readback)
        verified = hmac.compare_digest(written_checksum, readback_checksum)
        steps.append(UdsStep(
            service="ReadDataByIdentifier",
            request_hex="22 F1 90",
            response_hex="62 F1 90",
            status="ok" if verified else "fail",
            detail=(
                "Read-back checksum matches written calibration."
                if verified
                else "Read-back checksum mismatch."
            ),
        ))

        # 5. Return to default session
        steps.append(UdsStep(
            service="DiagnosticSessionControl",
            request_hex="10 01",
            response_hex="50 01",
            status="ok",
            detail="Returned virtual ECU to the default diagnostic session.",
        ))

        return ProgrammingSessionResult(
            ok=verified,
            backend=self.name,
            port=self.port,
            steps=steps,
            verified=verified,
            checksum_written=written_checksum,
            checksum_readback=readback_checksum,
            revision=self.ecu.revision,
            message=(
                "Virtual programming session completed and verified."
                if verified
                else "Virtual programming session failed read-back verification."
            ),
        )

    def read_back(self) -> dict:
        return self.ecu.read_calibration()


class RealLinkFlashBackend(FlashBackend):
    """Placeholder for a real serial/UDS link. Never opens the port or sends bytes.

    Real 2010-2014 FJ Cruiser PCM/TCM flashing requires VF Tuner (OVTune) WiFlash
    with a verified Primary Calibration ID. HP Tuners does not support the 2010+
    FJ PCM. This backend refuses every raw calibration write, including when
    Experimental Test Vehicle mode has unlocked the virtual editor.
    """

    name = "real-blocked"

    def __init__(self, port: str):
        self.port = port

    def flash_and_verify(self, calibration: dict, auth: TuningAuth) -> ProgrammingSessionResult:
        # Experimental mode may unlock virtual editing; it never authorizes a real write.
        if not getattr(auth, "experimental_mode", False):
            auth.require_unlocked()
        raise RealEcuBlockedError(f"{NO_REAL_BACKEND_MSG} (port: {self.port})")

    def read_back(self) -> dict:
        raise RealEcuBlockedError(f"{NO_REAL_BACKEND_MSG} (port: {self.port})")


def get_flash_backend(port: str | None, ecu: VirtualFJEcu) -> FlashBackend:
    if port is None or str(port).strip() == "" or str(port).upper().startswith("DEMO"):
        demo_port = "DEMO" if not port else str(port)
        return VirtualFlashBackend(ecu, port=demo_port)
    return RealLinkFlashBackend(str(port))


def _section_items(ref: dict, key: str) -> list:
    return list(((ref or {}).get("sections") or {}).get(key, {}).get("items") or [])


def _extract_reference_summary(ref: dict | None) -> dict:
    if not ref:
        return {}
    engine = []
    transmission = []
    for item in _section_items(ref, "engine_drivetrain"):
        label = str(item.get("label") or "")
        entry = {"label": label, "value": item.get("value"), "notes": item.get("notes")}
        lowered = label.lower()
        if "engine" in lowered or "displacement" in lowered or "horsepower" in lowered or "1gr" in lowered:
            engine.append(entry)
        if "transmission" in lowered or "a750" in lowered:
            transmission.append(entry)
    fluids = []
    for item in _section_items(ref, "fluids"):
        label = str(item.get("label") or "")
        lowered = label.lower()
        if "transmission" in lowered or "atf" in lowered or "engine oil" in lowered:
            fluids.append({"label": label, "value": item.get("value"), "notes": item.get("notes")})
    trans_dtcs = []
    for item in _section_items(ref, "dtcs"):
        blob = " ".join([
            str(item.get("code") or ""),
            str(item.get("meaning") or ""),
            " ".join(item.get("likely_causes") or []),
        ]).lower()
        code = str(item.get("code") or "")
        if (
            code.startswith("P07")
            or code.startswith("P27")
            or "transmission" in blob
            or "a750" in blob
            or "shift" in blob
            or "solenoid" in blob
            or "atf" in blob
        ):
            trans_dtcs.append({
                "code": code,
                "meaning": item.get("meaning"),
                "likely_causes": item.get("likely_causes"),
            })
    recalls = []
    for item in _section_items(ref, "recalls_tsbs"):
        recalls.append({
            "campaign": item.get("campaign"),
            "date": item.get("date"),
            "component": item.get("component"),
            "summary": item.get("summary"),
        })
    return {
        "vehicle": ref.get("vehicle"),
        "engine": engine,
        "transmission": transmission,
        "fluids": fluids,
        "transmission_dtcs": trans_dtcs,
        "recalls": recalls,
    }


def load_tuning_context(query: str = "", limit: int = 5) -> dict:
    """Unified 'Ingest All' context: maps, FJ reference specs, and optional manual hits."""
    definitions = load_tuning_definitions()
    reference_summary = {}
    try:
        import reference_data
        ref = reference_data.load_vehicle_reference("fj")
        reference_summary = _extract_reference_summary(ref)
    except Exception as exc:
        reference_summary = {"error": f"Reference data unavailable: {exc}"}

    manual_hits: list = []
    index_status = "ok"
    search_query = query.strip() if query else "A750F transmission shift"
    try:
        import manuals_index
        try:
            manual_hits = manuals_index.search(search_query, limit=limit) or []
            if not manual_hits:
                index_status = "ok (no hits)"
        except manuals_index.IndexError_ as exc:
            manual_hits = []
            index_status = str(exc)
        except Exception as exc:
            manual_hits = []
            index_status = f"Manuals index unavailable: {exc}"
    except Exception as exc:
        manual_hits = []
        index_status = f"Manuals index unavailable: {exc}"

    return {
        "disclaimer": definitions.get("disclaimer"),
        "vehicle": definitions.get("vehicle"),
        "simulation_only": True,
        "reference_summary": reference_summary,
        "enhanced_pids": copy.deepcopy(definitions.get("enhanced_pids") or []),
        "manual_hits": manual_hits,
        "index_status": index_status,
        "manual_search_topics": copy.deepcopy(definitions.get("manual_search_topics") or []),
        "query": search_query,
    }


def _resolve_password(password: str | None) -> str | None:
    if password:
        return password
    env = os.environ.get("XJ_TUNING_PASSWORD")
    if env:
        return env
    try:
        interactive = sys.stdin.isatty()
    except Exception:
        interactive = False
    if interactive:
        try:
            return getpass.getpass("Tuning password: ")
        except (EOFError, KeyboardInterrupt):
            return None
    return None


def _is_demo_port(port: str | None) -> bool:
    if port is None:
        return True
    text = str(port).strip()
    return text == "" or text.upper().startswith("DEMO")


def _print(json_mode: bool, payload, text: str) -> None:
    if json_mode:
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(text)


def _drivetrain_metrics_for_calibration(ecu: VirtualFJEcu, cal: dict) -> dict:
    stock_dt = (ecu.stock_calibration or {}).get("drivetrain") or _stock_drivetrain_from_definitions(ecu.definitions)
    drivetrain = cal.get("drivetrain") if isinstance(cal, dict) else None
    if not isinstance(drivetrain, dict):
        drivetrain = _default_profile_drivetrain_from_definitions(ecu.definitions)
    tire_size = str(drivetrain.get("tire_size") or stock_dt.get("tire_size") or "265/70R17")
    try:
        dia = float(drivetrain["tire_diameter_in"]) if drivetrain.get("tire_diameter_in") is not None else parse_tire_diameter_in(tire_size)
    except (TypeError, ValueError, KeyError):
        dia = parse_tire_diameter_in(tire_size)
    try:
        fd = float(drivetrain.get("final_drive_ratio", stock_dt.get("final_drive_ratio", DEFAULT_STOCK_FINAL_DRIVE)))
    except (TypeError, ValueError):
        fd = float(stock_dt.get("final_drive_ratio") or DEFAULT_STOCK_FINAL_DRIVE)
    return compute_drivetrain_metrics(
        tire_size=tire_size,
        tire_diameter_in=dia,
        final_drive_ratio=fd,
        stock_diameter_in=float(stock_dt.get("tire_diameter_in") or 31.61),
        stock_final_drive=float(stock_dt.get("final_drive_ratio") or DEFAULT_STOCK_FINAL_DRIVE),
    )


def _format_drivetrain_metrics(metrics: dict, drivetrain: dict | None = None) -> str:
    drivetrain = drivetrain or {}
    cal_id = str(drivetrain.get("primary_calibration_id") or "").strip() or UNVERIFIED_CAL_ID
    pct = float(metrics.get("diameter_pct_change") or 0.0)
    lines = [
        "Drivetrain / tire / speedometer:",
        f"  Tire size: {metrics.get('tire_size')} ({metrics.get('tire_diameter_in')} in)",
        f"  Stock diameter: {metrics.get('stock_diameter_in')} in",
        f"  Diameter change: {pct:+.2f}%",
        f"  Final drive: {metrics.get('final_drive_ratio')}",
        f"  Effective final drive: {metrics.get('effective_final_drive')}",
        f"  Revs/mile: {metrics.get('revs_per_mile')} (stock {metrics.get('stock_revs_per_mile')})",
        f"  Speedo correction factor: {metrics.get('speedo_correction_factor')}",
        f"  Indicated 60 mph actual: {metrics.get('indicated_60_actual_mph')} mph",
        f"  Shift scale factor: {metrics.get('shift_scale_factor')}",
        f"  Primary Calibration ID: {cal_id}",
    ]
    return "\n".join(lines)


def _format_calibration(ecu: VirtualFJEcu, cal: dict) -> str:
    lines = [
        VIRTUAL_BANNER,
        f"Vehicle: {ecu.definitions.get('vehicle')}",
        f"Calibration ID: {ecu.calibration_id}",
        f"Revision: {ecu.revision}",
        f"Checksum: {ecu.checksum(cal)}",
        "",
    ]
    maps = cal.get("maps") or {}
    def_maps = ecu.definitions.get("maps") or {}
    for key in MAP_KEYS:
        block = maps.get(key) or {}
        spec = def_maps.get(key) or {}
        x_values = ecu._map_x_values(key, spec, block if isinstance(block, dict) else {})
        x_label = (block.get("x_label") if isinstance(block, dict) else None) or spec.get("x_label") or "X"
        category = (block.get("category") if isinstance(block, dict) else None) or spec.get("category") or ""
        lines.append(block.get("label") or key)
        if category:
            lines.append(f"  Category: {category}")
        header = f"{x_label}: " + " ".join(f"{bp:>6}" for bp in x_values)
        lines.append(header)
        for row, values in (block.get("rows") or {}).items():
            cells = " ".join(f"{float(v):6.1f}" for v in values)
            lines.append(f"  {row:<32} {cells}")
        lines.append("")
    lines.append("Limiters:")
    for key, entry in (cal.get("limiters") or {}).items():
        if isinstance(entry, dict):
            lines.append(
                f"  {entry.get('label', key)}: {_limiter_value(entry)} {entry.get('unit', '')} "
                f"(stock {entry.get('stock')}, range {entry.get('min')}–{entry.get('max')})"
            )
        else:
            lines.append(f"  {key}: {entry}")
    lines.append("")
    drivetrain = cal.get("drivetrain") if isinstance(cal.get("drivetrain"), dict) else {}
    try:
        metrics = _drivetrain_metrics_for_calibration(ecu, cal)
        lines.append(_format_drivetrain_metrics(metrics, drivetrain))
    except (TypeError, ValueError) as exc:
        lines.append(f"Drivetrain / tire / speedometer: unavailable ({exc})")
    flash_meta = ecu.definitions.get("real_world_flash_backend") or {}
    if flash_meta:
        lines.append("")
        lines.append(
            "Real-world flash note: "
            + str(flash_meta.get("notes") or flash_meta.get("name") or "")
        )
    return "\n".join(lines).rstrip() + "\n"


def run_tuning_cli(
    actions: list[str],
    port: str | None = "DEMO",
    vehicle: str = "fj",
    json_mode: bool = False,
    password: str | None = None,
    config_path: Path | None = None,
    experimental_mode: bool = True,
    lock_password: bool = False,
) -> int:
    """CLI helper for virtual FJ tuning. Returns a process-style exit code."""
    vid = str(vehicle or "").strip().lower()
    if vid != "fj":
        msg = (
            f"Virtual tuning is only available for the 2012 Toyota FJ Cruiser "
            f"(--vehicle fj). Got {vehicle!r}."
        )
        _print(json_mode, {"ok": False, "error": msg}, msg)
        return 2

    action_list = list(actions or [])
    if action_list and str(action_list[0]).strip().lower() in ("--tuning", "tuning"):
        action_list = action_list[1:]
    if any(str(tok).strip().lower() in ("--lock-password", "lock-password") for tok in action_list):
        lock_password = True
        action_list = [
            tok for tok in action_list
            if str(tok).strip().lower() not in ("--lock-password", "lock-password")
        ]
    verb = (action_list[0] if action_list else "show").strip().lower()
    rest = action_list[1:]

    if lock_password:
        experimental_mode = False
    auth = TuningAuth(config_path=config_path, experimental_mode=experimental_mode)
    ecu = VirtualFJEcu()

    if not json_mode:
        print(VIRTUAL_BANNER)
        if auth.experimental_mode:
            print(EXPERIMENTAL_BANNER)

    try:
        if verb in ("show",):
            cal = ecu.read_calibration()
            try:
                metrics = _drivetrain_metrics_for_calibration(ecu, cal)
            except (TypeError, ValueError):
                metrics = {}
            payload = {
                "ok": True,
                "banner": VIRTUAL_BANNER,
                "experimental_mode": auth.experimental_mode,
                "experimental_banner": EXPERIMENTAL_BANNER if auth.experimental_mode else "",
                "vehicle": ecu.definitions.get("vehicle"),
                "calibration_id": ecu.calibration_id,
                "revision": ecu.revision,
                "checksum": ecu.checksum(cal),
                "unlocked": auth.is_unlocked,
                "password_set": auth.is_password_set(),
                "calibration": cal,
                "drivetrain_metrics": metrics,
            }
            if json_mode:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(_format_calibration(ecu, cal), end="")
            return 0

        if verb == "unlock":
            pw = _resolve_password(password)
            if not pw:
                msg = "Unlock requires a password (argument, XJ_TUNING_PASSWORD, or interactive prompt)."
                _print(json_mode, {"ok": False, "error": msg}, msg)
                return 2
            if not auth.is_password_set():
                try:
                    auth.set_password(pw)
                except TuningValidationError as exc:
                    _print(json_mode, {"ok": False, "error": str(exc)}, str(exc))
                    return 2
                msg = "Tuning password set and session unlocked."
                _print(json_mode, {"ok": True, "unlocked": True, "password_set": True, "message": msg}, msg)
                return 0
            if auth.unlock(pw):
                msg = "Virtual tuning session unlocked."
                _print(json_mode, {"ok": True, "unlocked": True, "message": msg}, msg)
                return 0
            msg = "Unlock failed: incorrect password."
            _print(json_mode, {"ok": False, "error": msg}, msg)
            return 1

        if verb == "export":
            if not rest:
                msg = "Usage: export PATH"
                _print(json_mode, {"ok": False, "error": msg}, msg)
                return 2
            path = ecu.export_profile(rest[0], ecu.read_calibration())
            msg = f"Exported virtual calibration to {path}"
            _print(json_mode, {"ok": True, "path": str(path), "message": msg}, msg)
            return 0

        if verb == "import":
            if not rest:
                msg = "Usage: import PATH"
                _print(json_mode, {"ok": False, "error": msg}, msg)
                return 2
            imported = ecu.import_profile(rest[0])
            # Import loads into the in-memory virtual ECU without a programming session.
            ecu.current_calibration = copy.deepcopy(imported["calibration"])
            msg = f"Imported profile {imported.get('name')!r} from {imported.get('path')}"
            payload = {"ok": True, "message": msg, "profile": {k: v for k, v in imported.items() if k != "calibration"},
                       "checksum": imported.get("checksum")}
            _print(json_mode, payload, msg)
            return 0

        if verb == "apply":
            if not rest:
                msg = "Usage: apply PATH"
                _print(json_mode, {"ok": False, "error": msg}, msg)
                return 2
            if not _is_demo_port(port):
                msg = f"{NO_REAL_BACKEND_MSG} (port: {port})"
                _print(json_mode, {"ok": False, "error": msg, "port": port}, msg)
                return 1
            if not auth.experimental_mode:
                pw = _resolve_password(password)
                if not pw:
                    msg = "Apply requires a password (argument, XJ_TUNING_PASSWORD, or interactive prompt)."
                    _print(json_mode, {"ok": False, "error": msg}, msg)
                    return 2
                if not auth.is_password_set():
                    msg = "No tuning password is set. Run unlock first."
                    _print(json_mode, {"ok": False, "error": msg}, msg)
                    return 2
                if not auth.unlock(pw):
                    msg = "Apply refused: incorrect password."
                    _print(json_mode, {"ok": False, "error": msg}, msg)
                    return 1
            imported = ecu.import_profile(rest[0])
            backend = get_flash_backend(port, ecu)
            result = backend.flash_and_verify(imported["calibration"], auth)
            payload = {
                "ok": result.ok,
                "backend": result.backend,
                "port": result.port,
                "verified": result.verified,
                "checksum_written": result.checksum_written,
                "checksum_readback": result.checksum_readback,
                "revision": result.revision,
                "message": result.message,
                "steps": [asdict(step) for step in result.steps],
            }
            if json_mode:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(result.message)
                for step in result.steps:
                    print(f"  {step.request_hex:<20} -> {step.response_hex:<24} [{step.status}] {step.detail}")
                print(f"Revision {result.revision}; checksum {result.checksum_readback}")
            return 0 if result.ok else 1

        if verb in ("recommend-tires", "recommend_tires"):
            cal = ecu.read_calibration()
            working = copy.deepcopy(cal)
            drivetrain = dict(working.get("drivetrain") or {})
            default_dt = _default_profile_drivetrain_from_definitions(ecu.definitions)
            tire_arg = " ".join(rest).strip()
            if tire_arg:
                try:
                    dia = parse_tire_diameter_in(tire_arg)
                except ValueError as exc:
                    _print(json_mode, {"ok": False, "error": str(exc)}, str(exc))
                    return 2
                drivetrain["tire_size"] = tire_arg
                drivetrain["tire_diameter_in"] = dia
            else:
                drivetrain["tire_size"] = drivetrain.get("tire_size") or default_dt["tire_size"]
                if drivetrain.get("tire_diameter_in") is None:
                    drivetrain["tire_diameter_in"] = default_dt["tire_diameter_in"]
                # If the current profile is still on the stock tire, recommend for 295/75R17.
                stock_dt = (ecu.stock_calibration or {}).get("drivetrain") or {}
                current_size = str(drivetrain.get("tire_size") or "")
                stock_size = str(stock_dt.get("tire_size") or "265/70R17")
                if current_size == stock_size:
                    drivetrain["tire_size"] = default_dt["tire_size"]
                    drivetrain["tire_diameter_in"] = default_dt["tire_diameter_in"]
            if drivetrain.get("final_drive_ratio") is None:
                drivetrain["final_drive_ratio"] = default_dt["final_drive_ratio"]
            if "primary_calibration_id" not in drivetrain:
                drivetrain["primary_calibration_id"] = default_dt.get("primary_calibration_id") or ""
            working["drivetrain"] = drivetrain
            adjusted, summary = recommend_tire_shift_adjustments(working, ecu.definitions)
            metrics = _drivetrain_metrics_for_calibration(ecu, adjusted)
            payload = {
                "ok": True,
                "summary": summary,
                "metrics": metrics,
                "calibration": adjusted,
            }
            if json_mode:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(summary)
                print("")
                print(_format_drivetrain_metrics(metrics, adjusted.get("drivetrain") or {}))
                print("")
                print(_format_calibration(ecu, adjusted), end="")
            return 0

        if verb == "context":
            query = " ".join(rest).strip()
            ctx = load_tuning_context(query=query)
            if json_mode:
                print(json.dumps(ctx, indent=2, default=str))
            else:
                print(f"Vehicle: {ctx.get('vehicle')}")
                print(ctx.get("disclaimer") or "")
                print(f"Index: {ctx.get('index_status')}")
                summary = ctx.get("reference_summary") or {}
                for item in summary.get("engine") or []:
                    print(f"  Engine: {item.get('label')}: {item.get('value')}")
                for item in summary.get("transmission") or []:
                    print(f"  Transmission: {item.get('label')}: {item.get('value')}")
                hits = ctx.get("manual_hits") or []
                print(f"Manual hits: {len(hits)}")
                for hit in hits:
                    print(f"  - {hit.get('title')} p.{hit.get('page')}")
            return 0

        msg = (
            f"Unknown tuning action {verb!r}. "
            "Supported: show, unlock, export PATH, import PATH, apply PATH, "
            "recommend-tires [TIRE], context [query...]. "
            "Use --lock-password to require the tuning password."
        )
        _print(json_mode, {"ok": False, "error": msg}, msg)
        return 2

    except RealEcuBlockedError as exc:
        _print(json_mode, {"ok": False, "error": str(exc)}, str(exc))
        return 1
    except TuningLockedError as exc:
        _print(json_mode, {"ok": False, "error": str(exc)}, str(exc))
        return 1
    except TuningValidationError as exc:
        _print(json_mode, {"ok": False, "error": str(exc)}, str(exc))
        return 1
    except TuningError as exc:
        _print(json_mode, {"ok": False, "error": str(exc)}, str(exc))
        return 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    json_mode = False
    port = "DEMO"
    vehicle = "fj"
    password = None
    config_path = None
    lock_password = False
    experimental_mode = True
    actions: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ("--json",):
            json_mode = True
        elif tok in ("--port",) and i + 1 < len(args):
            i += 1
            port = args[i]
        elif tok in ("--vehicle",) and i + 1 < len(args):
            i += 1
            vehicle = args[i]
        elif tok in ("--password",) and i + 1 < len(args):
            i += 1
            password = args[i]
        elif tok in ("--config",) and i + 1 < len(args):
            i += 1
            config_path = Path(args[i])
        elif tok in ("--lock-password",):
            lock_password = True
            experimental_mode = False
        elif tok in ("--experimental", "--experimental-mode"):
            experimental_mode = True
            lock_password = False
        elif tok in ("-h", "--help"):
            print(
                "Usage: python pc/virtual_tuning.py [--json] [--port DEMO] [--vehicle fj] "
                "[--lock-password] "
                "[show|unlock|export PATH|import PATH|apply PATH|recommend-tires [TIRE]|context QUERY...]"
            )
            print(VIRTUAL_BANNER)
            print(EXPERIMENTAL_BANNER)
            return 0
        else:
            actions.append(tok)
        i += 1
    return run_tuning_cli(
        actions,
        port=port,
        vehicle=vehicle,
        json_mode=json_mode,
        password=password,
        config_path=config_path,
        experimental_mode=experimental_mode,
        lock_password=lock_password,
    )


if __name__ == "__main__":
    sys.exit(main())
