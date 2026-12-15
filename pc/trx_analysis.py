"""TRX data buffer and lean-under-boost heuristic detector.

Pure Python, no tkinter import. All constants are module-level and documented.
The detector is a HEURISTIC FLAG, not a tuner's diagnosis. Use a proper datalogger
and tuning software (e.g. HP Tuners, EFI Live) to verify any finding. This vehicle
is tuned to ~770 hp; thresholds are conservative by design.

Rule summary
------------
Under-boost condition: boost >= BOOST_MIN_PSI  OR  engine load >= LOAD_HIGH_PCT

  Rule A – combined trim lean:  STFT + LTFT on either bank >= LEAN_TRIM_PCT
  Rule B – O2 reads lean:       lambda > LAMBDA_LEAN (wideband) or
                                 narrowband voltage < O2V_LEAN (if wideband absent)
  Rule C – timing pull:         timing_advance dropped >= TIMING_PULL_DEG below
                                 the recent rolling-max while under boost

A rule must persist for >= LEAN_MIN_SECONDS to count.
Events closer than DEBOUNCE_SECONDS are merged.
Severity: 1 rule = "watch", 2+ rules = "warning".
"""

import collections
import time

# ---------------------------------------------------------------------------
# Thresholds — tune these to match the actual calibration.
# ---------------------------------------------------------------------------

# Minimum boost (psi) to be "under boost". This is MAP - baro, computed by
# the link layer. Conservative: a mild stab that isn't a full pull.
BOOST_MIN_PSI = 5.0

# Engine load percent that also qualifies as "under boost" (belt-driven
# supercharger produces positive MAP even at light throttle).
LOAD_HIGH_PCT = 70.0

# Combined STFT + LTFT on either bank that is considered lean.
# Stock closed-loop trims hover near 0; a tuned car may run slightly rich.
# +15 % is a meaningful lean excursion regardless of base tune.
LEAN_TRIM_PCT = 15.0

# Lambda above this is lean. SAE PID 24/26 is equivalence ratio (1.0 = stoich).
# A well-tuned pull on a supercharged engine runs 0.80–0.88 lambda. 1.0
# under boost is alarming; 0.95 is conservative enough for a first alert.
LAMBDA_LEAN = 0.95

# Narrowband voltage threshold (V). Below 0.45 V is lean on a standard
# narrow-band O2 sensor. Only used when wideband PIDs are absent/zero.
O2V_LEAN = 0.45

# Degrees of timing retard from the recent rolling-max that suggests knock
# retard. 5 ° is a noticeable pull; small transients stay below this.
TIMING_PULL_DEG = 5.0

# Rolling window (seconds) over which the timing max is tracked.
TIMING_WINDOW_S = 10.0

# Minimum consecutive seconds a rule must fire before it counts as an event.
LEAN_MIN_SECONDS = 0.5

# Events whose gaps are smaller than this (seconds) are merged into one.
DEBOUNCE_SECONDS = 2.0

# How many seconds of data the rolling buffer keeps (60 s for the live graph).
BUFFER_SECONDS = 60.0

# Graph decimation: at most this many points per trace in a 60-s window.
# Redraw skips intermediate points when the buffer has more than this.
GRAPH_MAX_POINTS = 300


# ---------------------------------------------------------------------------
# Rolling buffer
# ---------------------------------------------------------------------------

class RollingBuffer:
    """Keeps the last BUFFER_SECONDS seconds of decoded rows.

    Each row is a dict: ``{pid: value_or_None, ...}`` plus a ``'ts'`` key
    (monotonic seconds). Missing or non-numeric values are stored as None.
    """

    def __init__(self, window_s=BUFFER_SECONDS):
        self.window_s = window_s
        self._rows = collections.deque()

    def add(self, row: dict):
        """Append a new row (must include 'ts'). Trims old entries."""
        self._rows.append(row)
        cutoff = row["ts"] - self.window_s
        while self._rows and self._rows[0]["ts"] < cutoff:
            self._rows.popleft()

    def rows(self):
        """Return a list snapshot (oldest first)."""
        return list(self._rows)

    def __len__(self):
        return len(self._rows)

    def clear(self):
        self._rows.clear()


# ---------------------------------------------------------------------------
# Lean-under-boost detector
# ---------------------------------------------------------------------------

class LeanEvent:
    """One detected lean-under-boost interval."""

    def __init__(self, start_ts, end_ts, rules, peak_boost, peak_rpm,
                 trim_b1, trim_b2, lambda1, lambda2, timing_drop):
        self.start_ts = start_ts
        self.end_ts = end_ts
        self.rules = frozenset(rules)       # e.g. {'A', 'B'}
        self.peak_boost = peak_boost
        self.peak_rpm = peak_rpm
        self.trim_b1 = trim_b1             # (stft, ltft) at peak
        self.trim_b2 = trim_b2
        self.lambda1 = lambda1             # worst (highest) lambda seen
        self.lambda2 = lambda2
        self.timing_drop = timing_drop     # max drop from rolling-max (deg)

    @property
    def duration_s(self):
        return self.end_ts - self.start_ts

    @property
    def severity(self):
        return "warning" if len(self.rules) >= 2 else "watch"

    def __repr__(self):
        return (f"LeanEvent(t={self.start_ts:.1f}-{self.end_ts:.1f}s "
                f"rules={sorted(self.rules)} {self.severity} "
                f"boost={self.peak_boost:.1f}psi rpm={self.peak_rpm:.0f})")


def _safe(d, key):
    """Return float or None."""
    v = d.get(key)
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class LeanDetector:
    """Stateful detector: call feed() with each new row.

    Keeps a small running state for the timing-max window and debounce.
    After a drive, call events() to get the final merged list.
    """

    def __init__(self):
        self._timing_window = collections.deque()   # (ts, timing_deg)
        self._active_rules: set = set()
        self._rule_start: dict = {}                 # rule -> ts when it first fired
        self._event_start: float | None = None
        self._pending_events: list = []             # LeanEvents before merge
        self._events: list = []                     # merged final events

        # Accumulators while an event is in progress
        self._peak_boost = 0.0
        self._peak_rpm = 0.0
        self._worst_lam1 = None
        self._worst_lam2 = None
        self._worst_trim_b1 = (0.0, 0.0)
        self._worst_trim_b2 = (0.0, 0.0)
        self._max_timing_drop = 0.0

    # --- public API ---------------------------------------------------------

    def feed(self, row: dict) -> set:
        """Update state from one row. Returns the set of currently active rules (may be empty)."""
        ts = row.get("ts", time.monotonic())

        boost = _safe(row, "boost")
        load = _safe(row, "load")
        stft1 = _safe(row, "stft1")
        ltft1 = _safe(row, "ltft1")
        stft2 = _safe(row, "stft2")
        ltft2 = _safe(row, "ltft2")
        lam1 = _safe(row, "lam1")
        lam2 = _safe(row, "lam2")
        o2v1 = _safe(row, "o2v1")
        o2v2 = _safe(row, "o2v2")
        timing = _safe(row, "timing")

        # Under-boost condition
        under_boost = False
        if boost is not None and boost >= BOOST_MIN_PSI:
            under_boost = True
        elif load is not None and load >= LOAD_HIGH_PCT:
            under_boost = True

        # Update timing rolling-max window
        if timing is not None:
            self._timing_window.append((ts, timing))
        cutoff = ts - TIMING_WINDOW_S
        while self._timing_window and self._timing_window[0][0] < cutoff:
            self._timing_window.popleft()

        # Evaluate rules
        firing = set()

        if under_boost:
            # Rule A: combined trim lean on either bank
            if stft1 is not None and ltft1 is not None:
                if stft1 + ltft1 >= LEAN_TRIM_PCT:
                    firing.add("A")
            if stft2 is not None and ltft2 is not None:
                if stft2 + ltft2 >= LEAN_TRIM_PCT:
                    firing.add("A")

            # Rule B: O2 lean
            # Prefer wideband lambda (PID 24/26).  Fall back to narrowband voltage.
            o2_lean = False
            if lam1 is not None and lam1 > 0:
                o2_lean = lam1 > LAMBDA_LEAN
            elif lam2 is not None and lam2 > 0:
                o2_lean = lam2 > LAMBDA_LEAN
            elif o2v1 is not None:
                o2_lean = o2v1 < O2V_LEAN
            elif o2v2 is not None:
                o2_lean = o2v2 < O2V_LEAN
            if o2_lean:
                firing.add("B")

            # Rule C: timing pull (knock-retard proxy)
            if self._timing_window and timing is not None:
                t_max = max(v for _, v in self._timing_window)
                drop = t_max - timing
                if drop >= TIMING_PULL_DEG:
                    firing.add("C")

        # Debounce: a rule counts only after LEAN_MIN_SECONDS of continuous firing
        confirmed = set()
        for r in firing:
            if r not in self._rule_start:
                self._rule_start[r] = ts
            elif ts - self._rule_start[r] >= LEAN_MIN_SECONDS:
                confirmed.add(r)
        # Clear rule clocks for rules no longer firing
        for r in list(self._rule_start):
            if r not in firing:
                del self._rule_start[r]

        # Accumulate event data
        if confirmed:
            rpm = _safe(row, "rpm") or 0.0
            if self._event_start is None:
                self._event_start = ts
                self._peak_boost = 0.0
                self._peak_rpm = 0.0
                self._worst_lam1 = None
                self._worst_lam2 = None
                self._worst_trim_b1 = (stft1 or 0.0, ltft1 or 0.0)
                self._worst_trim_b2 = (stft2 or 0.0, ltft2 or 0.0)
                self._max_timing_drop = 0.0

            if boost is not None and boost > self._peak_boost:
                self._peak_boost = boost
            if rpm > self._peak_rpm:
                self._peak_rpm = rpm
            if lam1 is not None and (self._worst_lam1 is None or lam1 > self._worst_lam1):
                self._worst_lam1 = lam1
            if lam2 is not None and (self._worst_lam2 is None or lam2 > self._worst_lam2):
                self._worst_lam2 = lam2
            if stft1 is not None and ltft1 is not None:
                comb1 = stft1 + ltft1
                if comb1 > sum(self._worst_trim_b1):
                    self._worst_trim_b1 = (stft1, ltft1)
            if stft2 is not None and ltft2 is not None:
                comb2 = stft2 + ltft2
                if comb2 > sum(self._worst_trim_b2):
                    self._worst_trim_b2 = (stft2, ltft2)
            if self._timing_window and timing is not None:
                t_max = max(v for _, v in self._timing_window)
                drop = t_max - timing
                if drop > self._max_timing_drop:
                    self._max_timing_drop = drop

            self._active_rules = confirmed | self._active_rules
        else:
            # Rules stopped — close the event if one was open
            if self._event_start is not None:
                evt = LeanEvent(
                    start_ts=self._event_start,
                    end_ts=ts,
                    rules=self._active_rules,
                    peak_boost=self._peak_boost,
                    peak_rpm=self._peak_rpm,
                    trim_b1=self._worst_trim_b1,
                    trim_b2=self._worst_trim_b2,
                    lambda1=self._worst_lam1,
                    lambda2=self._worst_lam2,
                    timing_drop=self._max_timing_drop,
                )
                self._pending_events.append(evt)
                self._events = _merge_events(self._pending_events)
                self._event_start = None
                self._active_rules = set()

        return confirmed

    def flush(self, ts=None):
        """Close any open event at ts (call at end of data)."""
        if self._event_start is not None:
            ts = ts or time.monotonic()
            evt = LeanEvent(
                start_ts=self._event_start,
                end_ts=ts,
                rules=self._active_rules,
                peak_boost=self._peak_boost,
                peak_rpm=self._peak_rpm,
                trim_b1=self._worst_trim_b1,
                trim_b2=self._worst_trim_b2,
                lambda1=self._worst_lam1,
                lambda2=self._worst_lam2,
                timing_drop=self._max_timing_drop,
            )
            self._pending_events.append(evt)
            self._events = _merge_events(self._pending_events)
            self._event_start = None
            self._active_rules = set()

    def events(self) -> list:
        """Return merged LeanEvent list (read-only snapshot)."""
        return list(self._events)

    @property
    def active_rules(self) -> frozenset:
        """Rules currently firing (live use)."""
        return frozenset(self._active_rules)


def _merge_events(events):
    """Merge events that are closer than DEBOUNCE_SECONDS gap."""
    if not events:
        return []
    merged = [events[0]]
    for evt in events[1:]:
        prev = merged[-1]
        if evt.start_ts - prev.end_ts <= DEBOUNCE_SECONDS:
            # Merge: extend the previous event's end and union rules/peaks
            merged[-1] = LeanEvent(
                start_ts=prev.start_ts,
                end_ts=evt.end_ts,
                rules=prev.rules | evt.rules,
                peak_boost=max(prev.peak_boost, evt.peak_boost),
                peak_rpm=max(prev.peak_rpm, evt.peak_rpm),
                trim_b1=max(prev.trim_b1, evt.trim_b1, key=sum),
                trim_b2=max(prev.trim_b2, evt.trim_b2, key=sum),
                lambda1=_max_opt(prev.lambda1, evt.lambda1),
                lambda2=_max_opt(prev.lambda2, evt.lambda2),
                timing_drop=max(prev.timing_drop, evt.timing_drop),
            )
        else:
            merged.append(evt)
    return merged


def _max_opt(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


# ---------------------------------------------------------------------------
# CSV-row adapter: convert a CSV row dict (string values) into the internal
# format used by LeanDetector and the buffer.
# ---------------------------------------------------------------------------

# Maps internal keys to the CSV column headers written by CsvLog
_CSV_COL = {
    "boost":  "Boost (MAP - baro) (psi)",
    "load":   "Engine load (%)",
    "stft1":  "Short-term fuel trim bank 1 (%)",
    "ltft1":  "Long-term fuel trim bank 1 (%)",
    "stft2":  "Short-term fuel trim bank 2 (%)",
    "ltft2":  "Long-term fuel trim bank 2 (%)",
    "lam1":   "O2 bank 1 sensor 1 (lambda)",
    "lam2":   "O2 bank 2 sensor 1 (lambda)",
    "o2v1":   "O2 bank 1 sensor 1 (V)",
    "o2v2":   "O2 bank 2 sensor 1 (V)",
    "timing": "Timing advance (deg)",
    "rpm":    "Engine speed (rpm)",
}


def csv_row_to_internal(row: dict, ts_offset: float = 0.0) -> dict:
    """Convert one CSV DictReader row to the internal dict format.

    ``elapsed_s`` is used as the timestamp (ts_offset added to it).
    """
    out: dict = {}
    try:
        out["ts"] = float(row["elapsed_s"]) + ts_offset
    except (KeyError, ValueError):
        out["ts"] = ts_offset
    for key, col in _CSV_COL.items():
        v = row.get(col, "")
        try:
            out[key] = float(v) if v != "" else None
        except (TypeError, ValueError):
            out[key] = None
    return out


def live_row_to_internal(values: dict, ts: float) -> dict:
    """Convert a {pid: value} poll result (from Worker.poll_once) to internal format."""
    # PID constants as used in trx_obd
    BOOST_PID = 0x100
    out = {
        "ts":     ts,
        "boost":  _safe(values, BOOST_PID),
        "load":   _safe(values, 0x04),
        "stft1":  _safe(values, 0x06),
        "ltft1":  _safe(values, 0x07),
        "stft2":  _safe(values, 0x08),
        "ltft2":  _safe(values, 0x09),
        "lam1":   _safe(values, 0x24),
        "lam2":   _safe(values, 0x26),
        "o2v1":   _safe(values, 0x14),
        "o2v2":   _safe(values, 0x16),
        "timing": _safe(values, 0x0E),
        "rpm":    _safe(values, 0x0C),
    }
    return out


# ---------------------------------------------------------------------------
# Convenience: run the detector over a full list of internal rows
# ---------------------------------------------------------------------------

def detect_events(rows: list) -> list:
    """Run LeanDetector over a pre-converted row list. Returns merged LeanEvent list."""
    det = LeanDetector()
    for row in rows:
        det.feed(row)
    if rows:
        det.flush(rows[-1]["ts"])
    return det.events()


# ---------------------------------------------------------------------------
# Decimation helper for the graph
# ---------------------------------------------------------------------------

def decimate(pairs: list, max_points: int = GRAPH_MAX_POINTS) -> list:
    """Thin (ts, value_or_None) pairs to at most max_points, preserving shape.

    None gaps are preserved: a None forces a break point that is always kept.
    When downsampling, every nth point is kept, with the first and last always
    included.
    """
    if len(pairs) <= max_points:
        return pairs
    # Keep indices: 0, last, and every stride-th in between.
    # Also keep the row before/after a None so gaps render correctly.
    keep = {0, len(pairs) - 1}
    stride = max(1, len(pairs) // max_points)
    keep.update(range(0, len(pairs), stride))
    for i, (_, v) in enumerate(pairs):
        if v is None:
            keep.add(max(0, i - 1))
            keep.add(i)
            keep.add(min(len(pairs) - 1, i + 1))
    return [pairs[i] for i in sorted(keep)]
