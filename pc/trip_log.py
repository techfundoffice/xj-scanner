"""Trip logger: integrate live OBD samples into distance, idle time, and MPG.

Read-only with respect to the vehicle. Samples are the live "values" dict
keyed by PID (ints, or hex strings such as "0D" from a SessionRecorder log).
"""

from __future__ import annotations

import csv
import json
import os
import time
import uuid

from fj_plus_store import load_json, now_iso, save_json, store_path

STORE_NAME = "trips.json"

PID_SPEED = 0x0D
PID_RPM = 0x0C
PID_MAF = 0x10
PID_FUEL_RATE = 0x5E
PID_FUEL_LEVEL = 0x2F
PID_LAMBDA_B1 = 0x24
PID_LAMBDA_B2 = 0x28

STOICH_AFR = 14.7
GASOLINE_G_PER_L = 745.0
LITERS_PER_GAL = 3.785
IDLE_SPEED_MPH = 1.0
IDLE_RPM = 300.0

METHOD_FUEL_RATE = "Fuel rate PID 0x5E"
METHOD_MAF = "MAF estimate (stoich 14.7:1, gasoline 745 g/L)"
METHOD_NONE = "unavailable"


def _path():
    return store_path(STORE_NAME)


def _as_float(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def pid_value(values, pid):
    """Read a PID from a live values dict (int keys) or a JSONL frame (hex string keys)."""
    if not values:
        return None
    if pid in values:
        return _as_float(values[pid])
    if isinstance(pid, int):
        for key in (f"{pid:02X}", f"{pid:02x}", str(pid), f"0x{pid:02X}", f"0x{pid:02x}"):
            if key in values:
                return _as_float(values[key])
    return None


def _lambda_of(values):
    a = pid_value(values, PID_LAMBDA_B1)
    b = pid_value(values, PID_LAMBDA_B2)
    nums = [x for x in (a, b) if x is not None and x > 0]
    if not nums:
        return 1.0
    return sum(nums) / len(nums)


class TripRecorder:
    """Accumulate live samples and produce a trip summary on stop()."""

    def __init__(self):
        self._reset()

    def _reset(self):
        self.recording = False
        self.samples = []
        self.t0 = None
        self.start_iso = None
        self.end_iso = None

    def start(self, started_at=None):
        self._reset()
        self.recording = True
        self.t0 = time.monotonic()
        self.start_iso = started_at or now_iso()
        return self

    def add_sample(self, values, t=None):
        if not self.recording:
            return
        if t is None:
            t = time.monotonic() - (self.t0 or time.monotonic())
        sample = {
            "t": float(t),
            "speed": pid_value(values, PID_SPEED),
            "rpm": pid_value(values, PID_RPM),
            "maf": pid_value(values, PID_MAF),
            "fuel_rate": pid_value(values, PID_FUEL_RATE),
            "lambda": _lambda_of(values),
            "fuel_level": pid_value(values, PID_FUEL_LEVEL),
        }
        self.samples.append(sample)

    def snapshot(self):
        """Live readout of the in-progress trip (does not stop recording)."""
        return summarize_samples(self.samples, start=self.start_iso, end=now_iso() if self.recording else self.end_iso)

    def stop(self, ended_at=None):
        self.recording = False
        self.end_iso = ended_at or now_iso()
        trip = summarize_samples(self.samples, start=self.start_iso, end=self.end_iso)
        trip["id"] = uuid.uuid4().hex[:12]
        return trip


def summarize_samples(samples, start=None, end=None):
    """Compute trip stats from a list of normalized samples or raw value dicts.

    Each sample may be a recorder sample ({t, speed, rpm, ...}) or a values dict
    plus a separate time; this function expects recorder-style samples.
    """
    distance = 0.0
    idle_s = 0.0
    fuel_rate_l = 0.0
    fuel_maf_g = 0.0
    saw_fuel_rate = False
    saw_maf = False
    max_speed = None
    max_rpm = None
    speed_sum = 0.0
    speed_n = 0

    prev = None
    for sample in samples:
        speed = sample.get("speed")
        rpm = sample.get("rpm")
        if speed is not None:
            max_speed = speed if max_speed is None else max(max_speed, speed)
            speed_sum += speed
            speed_n += 1
        if rpm is not None:
            max_rpm = rpm if max_rpm is None else max(max_rpm, rpm)
        if sample.get("fuel_rate") is not None:
            saw_fuel_rate = True
        if sample.get("maf") is not None:
            saw_maf = True

        if prev is not None:
            dt = float(sample["t"]) - float(prev["t"])
            if dt > 0:
                s0 = prev.get("speed")
                s1 = sample.get("speed")
                if s0 is not None and s1 is not None:
                    distance += ((s0 + s1) / 2.0) * (dt / 3600.0)
                elif s0 is not None:
                    distance += s0 * (dt / 3600.0)
                elif s1 is not None:
                    distance += s1 * (dt / 3600.0)

                idle0 = _is_idle(prev)
                idle1 = _is_idle(sample)
                if idle0 and idle1:
                    idle_s += dt
                elif idle0 or idle1:
                    idle_s += dt / 2.0

                fr0 = prev.get("fuel_rate")
                fr1 = sample.get("fuel_rate")
                if fr0 is not None or fr1 is not None:
                    a = fr0 if fr0 is not None else fr1
                    b = fr1 if fr1 is not None else fr0
                    fuel_rate_l += ((a + b) / 2.0) * (dt / 3600.0)

                maf0 = prev.get("maf")
                maf1 = sample.get("maf")
                if maf0 is not None or maf1 is not None:
                    lam0 = prev.get("lambda") or 1.0
                    lam1 = sample.get("lambda") or 1.0
                    g0 = (maf0 / STOICH_AFR / lam0) if maf0 is not None else None
                    g1 = (maf1 / STOICH_AFR / lam1) if maf1 is not None else None
                    if g0 is None:
                        g0 = g1
                    if g1 is None:
                        g1 = g0
                    fuel_maf_g += ((g0 + g1) / 2.0) * dt
        prev = sample

    if samples:
        duration_s = max(0.0, float(samples[-1]["t"]) - float(samples[0]["t"]))
    else:
        duration_s = 0.0

    avg_speed = (distance / (duration_s / 3600.0)) if duration_s > 0 else (speed_sum / speed_n if speed_n else 0.0)

    fuel_gal = None
    mpg = None
    method = METHOD_NONE
    if saw_fuel_rate:
        fuel_gal = fuel_rate_l / LITERS_PER_GAL
        method = METHOD_FUEL_RATE
    elif saw_maf:
        fuel_gal = (fuel_maf_g / GASOLINE_G_PER_L) / LITERS_PER_GAL
        method = METHOD_MAF
    if fuel_gal is not None and fuel_gal > 0 and distance > 0:
        mpg = distance / fuel_gal
    elif fuel_gal is not None and fuel_gal == 0:
        mpg = None

    fuel_levels = [s.get("fuel_level") for s in samples if s.get("fuel_level") is not None]

    return {
        "start": start,
        "end": end,
        "duration_s": round(duration_s, 3),
        "distance_mi": round(distance, 4),
        "idle_s": round(idle_s, 3),
        "avg_speed_mph": round(avg_speed, 3) if avg_speed is not None else None,
        "max_speed_mph": None if max_speed is None else round(max_speed, 3),
        "max_rpm": None if max_rpm is None else round(max_rpm, 1),
        "sample_count": len(samples),
        "fuel_gal": None if fuel_gal is None else round(fuel_gal, 5),
        "mpg": None if mpg is None else round(mpg, 3),
        "fuel_method": method,
        "fuel_level_start": fuel_levels[0] if fuel_levels else None,
        "fuel_level_end": fuel_levels[-1] if fuel_levels else None,
    }


def _is_idle(sample):
    speed = sample.get("speed")
    rpm = sample.get("rpm")
    if speed is None or rpm is None:
        return False
    return speed < IDLE_SPEED_MPH and rpm > IDLE_RPM


def load_trips():
    data = load_json(_path(), [])
    if isinstance(data, dict) and isinstance(data.get("trips"), list):
        return list(data["trips"])
    if isinstance(data, list):
        return data
    return []


def save_trips(trips):
    save_json(_path(), list(trips))
    return trips


def list_trips():
    trips = load_trips()
    trips.sort(key=lambda t: str(t.get("start") or ""), reverse=True)
    return trips


def save_trip(trip):
    trips = load_trips()
    if not trip.get("id"):
        trip = dict(trip)
        trip["id"] = uuid.uuid4().hex[:12]
    trips.append(trip)
    save_trips(trips)
    return trip


def delete_trip(trip_id):
    trips = load_trips()
    kept = [t for t in trips if t.get("id") != trip_id]
    save_trips(kept)
    return len(kept) != len(trips)


def last_trip():
    trips = list_trips()
    return trips[0] if trips else None


_EXPORT_FIELDS = [
    "id", "start", "end", "duration_s", "distance_mi", "avg_speed_mph", "idle_s",
    "fuel_gal", "mpg", "fuel_method", "max_speed_mph", "max_rpm", "sample_count",
]


def export_csv(path):
    trips = list_trips()
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=_EXPORT_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for trip in trips:
            writer.writerow({k: trip.get(k, "") for k in _EXPORT_FIELDS})
    return path


def export_json(path):
    trips = list_trips()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(trips, fh, indent=2)
        fh.write("\n")
    return path


def trip_from_session_jsonl(path):
    """Compute a trip from a SessionRecorder .jsonl log (via pro_obd.SessionPlayer)."""
    from pro_obd import SessionPlayer

    player = SessionPlayer(path)
    rec = TripRecorder()
    rec.start(started_at=player.started_at or now_iso())
    for frame in player.frames:
        rec.add_sample(frame.get("values") or {}, t=frame.get("elapsed_s", 0.0))
    trip = rec.stop(ended_at=player.started_at or now_iso())
    trip["source"] = os.path.abspath(path)
    trip["vehicle"] = player.vehicle
    return trip
