"""Read-only transmission Shift Log for the 2012 Toyota FJ Cruiser (A750F 5-speed automatic).

The logger polls a small set of readings as fast as the link allows:

  Mode 01   0C rpm, 0D vehicle speed, 11 throttle, 49 accelerator pedal (if supported),
            04 engine load
  Mode 21   21 85 gear + torque converter lock-up (Toyota enhanced, header 7E0)
            21 82 ATF pan temperature (Toyota enhanced, header 7E0)

Nothing is written to the vehicle: no adaptation resets, no coding, no reprogramming.

Shift detection uses a change in the gear PID (21 85). If that PID does not answer,
the gear is inferred from the RPM / vehicle-speed ratio, with hysteresis and debounce.
Upshifts, downshifts, lock-up engage and lock-up release are all logged.
"""

import csv
import json
import math
import os
import time
from datetime import datetime

from fj_obd import ENH_ATF_PAN, ENH_GEAR, ENH_LOCKUP
from xj_protocol import LinkError

KMH_PER_MPH = 1.609344

PID_RPM = 0x0C
PID_SPEED = 0x0D
PID_THROTTLE = 0x11
PID_PEDAL = 0x49
PID_LOAD = 0x04

# Engine rpm per mph of road speed for each A750F gear.
# A750F ratios 3.520 / 2.042 / 1.400 / 1.000 / 0.716, FJ Cruiser axle about 3.73,
# P265/70R17 tyres. Used only to infer the gear when the gear PID is not supported.
GEAR_RPM_PER_MPH = {1: 138.0, 2: 80.0, 3: 55.0, 4: 39.3, 5: 28.1}
MIN_INFER_MPH = 4.0
AFTER_DELAY_S = 1.0

THROTTLE_BANDS = (("light", 0.0, 20.0), ("medium", 20.0, 45.0), ("heavy", 45.0, 1000.0))

EVENT_FIELDS = [
    "n", "time", "elapsed_s", "event", "from_gear", "to_gear",
    "rpm_before", "rpm_after", "mph", "kmh", "throttle_pct", "pedal_pct",
    "load_pct", "atf_f", "lockup", "throttle_band", "gear_source",
]

SUMMARY_FIELDS = ["shift", "type", "throttle_band", "count", "rpm_avg", "rpm_min", "rpm_max",
                  "mph_avg", "mph_min", "mph_max"]


def throttle_band(throttle):
    if throttle is None:
        return "unknown"
    for name, lo, hi in THROTTLE_BANDS:
        if lo <= throttle < hi:
            return name
    return "heavy"


def _bounds():
    gears = sorted(GEAR_RPM_PER_MPH)
    return {(a, b): math.sqrt(GEAR_RPM_PER_MPH[a] * GEAR_RPM_PER_MPH[b]) for a, b in zip(gears, gears[1:])}


def gear_from_ratio(rpm, mph, current=None, hysteresis=0.06):
    """Guess the gear from rpm / mph.

    Picks the gear whose typical ratio is nearest (log scale). If a gear is already
    held, it only changes once the ratio has crossed the boundary to the next gear
    by 'hysteresis', which stops flicker when the ratio sits near a boundary.
    Returns 'current' when the vehicle is too slow to tell.
    """
    if rpm is None or mph is None or mph < MIN_INFER_MPH or rpm < 400:
        return current
    ratio = rpm / mph
    gears = sorted(GEAR_RPM_PER_MPH)
    best = min(gears, key=lambda g: abs(math.log(ratio / GEAR_RPM_PER_MPH[g])))
    if current is None or current not in GEAR_RPM_PER_MPH or best == current:
        return best
    bounds = _bounds()
    step = 1 if best > current else -1
    g = current
    while g != best:
        nxt = g + step
        edge = bounds.get((min(g, nxt), max(g, nxt)))
        if edge is None:
            break
        if step > 0 and ratio < edge * (1 - hysteresis):
            g = nxt
        elif step < 0 and ratio > edge * (1 + hysteresis):
            g = nxt
        else:
            break
    return g


class ShiftDetector:
    """Turns a stream of samples into shift and lock-up events."""

    def __init__(self, debounce=2, infer_debounce=3):
        self.debounce = debounce
        self.infer_debounce = infer_debounce
        self.reset()

    def reset(self):
        self.gear = None
        self.cand = None
        self.cand_count = 0
        self.cand_first = None
        self.lockup = None
        self.lock_cand = None
        self.lock_count = 0
        self.lock_first = None
        self.prev = None
        self.source = None
        self.pending = []

    def feed(self, s):
        """s: dict with t, time, rpm, mph, throttle, pedal, load, atf, gear, lockup, gear_source."""
        events = []
        src = s.get("gear_source") or self.source
        self.source = src
        if src == "inferred":
            g = gear_from_ratio(s.get("rpm"), s.get("mph"), self.gear)
            need = self.infer_debounce
        else:
            g = s.get("gear")
            need = self.debounce
        if g is not None and 1 <= g <= 8:
            g = int(g)
            if self.gear is None:
                if self.cand == g:
                    self.cand_count += 1
                else:
                    self.cand, self.cand_count = g, 1
                if self.cand_count >= need:
                    self.gear = g
                    self.cand = None
            elif g == self.gear:
                self.cand = None
                self.cand_count = 0
            else:
                if self.cand == g:
                    self.cand_count += 1
                else:
                    self.cand, self.cand_count = g, 1
                    self.cand_first = (self.prev, s)
                if self.cand_count >= need:
                    before, at = self.cand_first
                    before = before or at
                    events.append(self._shift_event(self.gear, g, before, at, s, src))
                    self.gear = g
                    self.cand = None
                    self.cand_count = 0
        lk = s.get("lockup")
        if lk is not None:
            lk = bool(lk)
            if self.lockup is None:
                self.lockup = lk
            elif lk == self.lockup:
                self.lock_cand = None
                self.lock_count = 0
            else:
                if self.lock_cand == lk:
                    self.lock_count += 1
                else:
                    self.lock_cand, self.lock_count = lk, 1
                    self.lock_first = (self.prev, s)
                if self.lock_count >= self.debounce:
                    before, at = self.lock_first
                    before = before or at
                    events.append(self._lock_event(lk, before, at, s, src))
                    self.lockup = lk
                    self.lock_cand = None
                    self.lock_count = 0
        # "RPM after" is taken once the shift has finished (about AFTER_DELAY_S later),
        # not on the first sample in the new gear while the engine speed is still changing.
        for e in events:
            e["_after_due"] = s.get("t", 0.0) + AFTER_DELAY_S
            self.pending.append(e)
        done = []
        still = []
        # If another shift or lock-up change has started, finish the waiting events with
        # the last sample before that change, so their "rpm after" is not taken mid-shift.
        changing = (self.cand is not None and self.gear is not None) or self.lock_cand is not None
        for e in self.pending:
            if e in events:
                still.append(e)
                continue
            if changing and self.prev is not None and self.prev is not s:
                if self.prev.get("rpm") is not None:
                    e["rpm_after"] = self.prev.get("rpm")
                e.pop("_after_due", None)
                done.append(e)
            elif s.get("t", 0.0) >= e["_after_due"]:
                if s.get("rpm") is not None:
                    e["rpm_after"] = s.get("rpm")
                e.pop("_after_due", None)
                done.append(e)
            else:
                still.append(e)
        self.pending = still
        self.prev = s
        return done

    def flush(self):
        """Return events still waiting for their 'rpm after' sample (end of a run)."""
        out = self.pending
        self.pending = []
        for e in out:
            e.pop("_after_due", None)
        return out

    @staticmethod
    def _base(kind, before, at, after, src):
        mph = at.get("mph")
        thr = before.get("throttle")
        return {
            "time": at.get("time"),
            "elapsed_s": round(at.get("t", 0.0), 2),
            "event": kind,
            "rpm_before": before.get("rpm"),
            "rpm_after": after.get("rpm"),
            "mph": mph,
            "kmh": round(mph * KMH_PER_MPH, 1) if mph is not None else None,
            "throttle_pct": thr,
            "pedal_pct": before.get("pedal"),
            "load_pct": before.get("load"),
            "atf_f": at.get("atf"),
            "throttle_band": throttle_band(thr),
            "gear_source": src or "",
        }

    def _shift_event(self, frm, to, before, at, after, src):
        e = self._base("upshift" if to > frm else "downshift", before, at, after, src)
        e["from_gear"] = frm
        e["to_gear"] = to
        lk = at.get("lockup")
        e["lockup"] = "" if lk is None else ("locked" if lk else "open")
        return e

    def _lock_event(self, lk, before, at, after, src):
        e = self._base("lockup_engage" if lk else "lockup_release", before, at, after, src)
        g = self.gear if self.gear is not None else at.get("gear")
        e["from_gear"] = g
        e["to_gear"] = g
        e["lockup"] = "locked" if lk else "open"
        return e


def summarize(events):
    """Group shifts by shift (1->2, ...) and throttle band: count, avg/min/max RPM and mph."""
    groups = {}
    for e in events:
        if e["event"] not in ("upshift", "downshift"):
            continue
        key = (e["from_gear"], e["to_gear"], e.get("throttle_band", "unknown"))
        groups.setdefault(key, []).append(e)
    order = {b[0]: i for i, b in enumerate(THROTTLE_BANDS)}
    rows = []
    for (frm, to, band), evs in sorted(groups.items(), key=lambda kv: (kv[0][0] or 0, kv[0][1] or 0,
                                                                        order.get(kv[0][2], 9))):
        rpms = [e["rpm_before"] for e in evs if e.get("rpm_before") is not None]
        mphs = [e["mph"] for e in evs if e.get("mph") is not None]

        def st(vals):
            if not vals:
                return (None, None, None)
            return (round(sum(vals) / len(vals)), min(vals), max(vals))
        ra, rn, rx = st(rpms)
        ma, mn, mx = st(mphs)
        rows.append({
            "shift": f"{frm}->{to}", "type": "upshift" if to > frm else "downshift",
            "throttle_band": band, "count": len(evs),
            "rpm_avg": ra, "rpm_min": rn, "rpm_max": rx,
            "mph_avg": ma, "mph_min": mn, "mph_max": mx,
        })
    return rows


def event_label(e):
    return {
        "upshift": "Upshift", "downshift": "Downshift",
        "lockup_engage": "Lock-up on", "lockup_release": "Lock-up off",
    }.get(e["event"], e["event"])


def _v(x, suffix=""):
    return "-" if x is None or x == "" else f"{x}{suffix}"


def format_event(e):
    if e["event"] in ("upshift", "downshift"):
        g = f"{e['from_gear']}->{e['to_gear']}"
    else:
        g = f"gear {_v(e['from_gear'])}"
    return (f"[{e['elapsed_s']:7.2f}s] {event_label(e):<11} {g:<7} "
            f"rpm {_v(e['rpm_before'])}->{_v(e['rpm_after'])}  {_v(e['mph'])} mph / {_v(e['kmh'])} km/h  "
            f"thr {_v(e['throttle_pct'], '%')}  pedal {_v(e['pedal_pct'], '%')}  load {_v(e['load_pct'], '%')}  "
            f"ATF {_v(e['atf_f'], 'F')}  lock-up {e['lockup'] or '-'}")


def format_summary(rows):
    if not rows:
        return "No shifts logged."
    out = [f"{'Shift':<6} {'Type':<9} {'Throttle':<8} {'N':>3}  {'RPM avg/min/max':<17} mph avg/min/max"]
    for r in rows:
        rpm = f"{_v(r['rpm_avg'])}/{_v(r['rpm_min'])}/{_v(r['rpm_max'])}"
        mph = f"{_v(r['mph_avg'])}/{_v(r['mph_min'])}/{_v(r['mph_max'])}"
        out.append(f"{r['shift']:<6} {r['type']:<9} {r['throttle_band']:<8} {r['count']:>3}  {rpm:<17} {mph}")
    return "\n".join(out)


class ShiftLog:
    """Collected events plus export."""

    def __init__(self):
        self.events = []
        self.gear_source = None
        self.started_at = None
        self.source_file = None

    def add(self, evs):
        for e in evs:
            e = dict(e)
            e["n"] = len(self.events) + 1
            self.events.append(e)

    def clear(self):
        self.events = []

    def summary(self):
        return summarize(self.events)

    def as_dict(self):
        d = {
            "vehicle": "2012 Toyota FJ Cruiser (1GR-FE, A750F 5-speed automatic)",
            "read_only": True,
            "note": "Read-only log. Changing shift points needs ECU reprogramming, which this app does not do.",
            "gear_source": self.gear_source,
            "started_at": self.started_at,
            "events": self.events,
            "summary": self.summary(),
        }
        if self.source_file:
            d["source_file"] = self.source_file
        return d

    def export(self, path):
        """Write CSV or JSON by extension; a path without extension writes both. Returns written paths."""
        root, ext = os.path.splitext(path)
        ext = ext.lower()
        folder = os.path.dirname(os.path.abspath(path))
        os.makedirs(folder, exist_ok=True)
        written = []
        if ext == ".json" or not ext:
            p = path if ext else root + ".json"
            with open(p, "w", encoding="utf-8") as f:
                json.dump(self.as_dict(), f, indent=2)
            written.append(p)
        if ext == ".csv" or not ext:
            p = path if ext else root + ".csv"
            with open(p, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(EVENT_FIELDS)
                for e in self.events:
                    w.writerow(["" if e.get(k) is None else e.get(k) for k in EVENT_FIELDS])
                w.writerow([])
                w.writerow(["summary"])
                w.writerow(SUMMARY_FIELDS)
                for r in self.summary():
                    w.writerow(["" if r[c] is None else r[c] for c in SUMMARY_FIELDS])
            written.append(p)
        if not written:
            raise ValueError("Export path must end in .csv or .json")
        return written


class ShiftSampler:
    """Reads the small shift-log PID set from an FJ link, one sample at a time."""

    def __init__(self, link):
        self.link = link
        self.t0 = time.monotonic()
        self.use_gear_pid = True
        self.gear_failures = 0
        self.use_pedal = link.is_pid_supported(PID_PEDAL) if hasattr(link, "is_pid_supported") else False
        self.use_atf = True
        self._atf = None
        self._atf_t = -1e9

    @property
    def gear_source(self):
        return "pid" if self.use_gear_pid else "inferred"

    def _read(self, pid):
        try:
            return self.link.read_param(pid)
        except LinkError:
            return None

    def sample(self):
        now = time.monotonic()
        s = {
            "t": now - self.t0,
            "time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "rpm": self._read(PID_RPM),
            "mph": self._read(PID_SPEED),
            "throttle": self._read(PID_THROTTLE),
            "load": self._read(PID_LOAD),
        }
        s["pedal"] = self._read(PID_PEDAL) if self.use_pedal else None
        gear = lock = None
        if self.use_gear_pid:
            try:
                gear, lock = self.link.read_gear_lockup()
                self.gear_failures = 0
            except (LinkError, AttributeError):
                self.gear_failures += 1
                if self.gear_failures >= 3:
                    self.use_gear_pid = False
        s["gear"] = gear
        s["lockup"] = lock
        s["gear_source"] = self.gear_source
        # ATF temperature changes slowly; read it about once a second to keep the loop fast.
        if self.use_atf and now - self._atf_t >= 1.0:
            try:
                self._atf = self.link.read_enhanced(ENH_ATF_PAN)
            except LinkError:
                self.use_atf = False
                self._atf = None
            self._atf_t = now
        s["atf"] = self._atf
        return s


def sample_from_frame(frame):
    """Turn a recorded session frame (JSONL) into a shift-log sample."""
    v = frame.get("values", {})

    def num(k):
        x = v.get(k)
        try:
            return float(x) if x not in (None, "") else None
        except (TypeError, ValueError):
            return None
    gear = num(ENH_GEAR)
    lock = num(ENH_LOCKUP)
    t = frame.get("elapsed_s", 0.0)
    return {
        "t": t,
        "time": f"{t:.2f}s",
        "rpm": num("0C"), "mph": num("0D"), "throttle": num("11"),
        "pedal": num("49"), "load": num("04"),
        "gear": int(gear) if gear is not None else None,
        "lockup": None if lock is None else bool(lock),
        "atf": num(ENH_ATF_PAN),
        "gear_source": "pid" if gear is not None else "inferred",
    }


def analyze_recording(path):
    """Run shift detection over a recorded session JSONL. Returns a ShiftLog."""
    from pro_obd import SessionPlayer
    pl = SessionPlayer(path)
    log = ShiftLog()
    log.started_at = pl.started_at
    log.source_file = path
    det = ShiftDetector()
    sources = set()
    for i in range(len(pl)):
        s = sample_from_frame(pl.frame(i))
        sources.add(s["gear_source"])
        log.add(det.feed(s))
    log.add(det.flush())
    log.gear_source = "pid" if sources == {"pid"} else ("inferred" if sources == {"inferred"} else "mixed")
    return log


def run_shift_log(link, seconds=None, on_event=print, on_info=print):
    """Poll until 'seconds' pass (or Ctrl+C) and return the ShiftLog."""
    sampler = ShiftSampler(link)
    det = ShiftDetector()
    log = ShiftLog()
    log.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    end = time.monotonic() + seconds if seconds else None
    announced = None
    samples = 0
    try:
        while end is None or time.monotonic() < end:
            s = sampler.sample()
            samples += 1
            if sampler.gear_source != announced:
                announced = sampler.gear_source
                on_info("Gear source: " + ("Toyota enhanced gear PID (21 85)" if announced == "pid"
                                           else "inferred from RPM / vehicle speed (gear PID not answering)"))
            evs = det.feed(s)
            if evs:
                start = len(log.events)
                log.add(evs)
                for e in log.events[start:]:
                    on_event(format_event(e))
    except KeyboardInterrupt:
        pass
    tail = det.flush()
    if tail:
        start = len(log.events)
        log.add(tail)
        for e in log.events[start:]:
            on_event(format_event(e))
    log.gear_source = sampler.gear_source
    log.samples = samples
    return log


def run_shift_log_cli(port, adapter, seconds, export, can_clock=8, playback=None):
    from fj_obd import open_link
    if playback:
        if not os.path.exists(playback):
            print(f"Recording not found: {playback}")
            return 1
        log = analyze_recording(playback)
        print(f"Shift log from recording {playback} ({len(log.events)} events, gear source: {log.gear_source})")
    else:
        link = open_link(port, adapter, print, can_clock)
        try:
            print("Shift Log (read-only): logging shifts and lock-up"
                  + (f" for {seconds:g} s" if seconds else " until Ctrl+C") + "...", flush=True)
            log = run_shift_log(link, seconds)
        finally:
            link.close()
    counts = {}
    for e in log.events:
        counts[e["event"]] = counts.get(e["event"], 0) + 1
    print(f"\n{len(log.events)} events: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none")
          + f"  (gear source: {log.gear_source})")
    print(format_summary(log.summary()))
    if export:
        for p in log.export(export):
            print(f"Exported: {p}")
    return 0
