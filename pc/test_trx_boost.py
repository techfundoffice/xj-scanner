"""Tests for the lean-under-boost heuristic (trx_analysis.py).

Pytest-compatible. No external dependencies beyond the stdlib and the
existing project modules.

Coverage:
  - RollingBuffer: window trimming
  - Each rule fires when thresholds are met, stays silent when not
  - Debounce / LEAN_MIN_SECONDS: short blips don't count
  - Event merge: nearby events collapse; distant ones stay separate
  - Missing data (None values) don't crash or false-fire
  - Demo sim: at least 1 flagged event over a full 90-s loop; no event
    during the normal-pull phase (phase 0–10 s)
  - detect_events convenience wrapper
  - drive_report lean section is present on a generated demo CSV
"""

import csv
import io
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from trx_analysis import (
    BOOST_MIN_PSI,
    DEBOUNCE_SECONDS,
    LAMBDA_LEAN,
    LEAN_MIN_SECONDS,
    LEAN_TRIM_PCT,
    LOAD_HIGH_PCT,
    TIMING_PULL_DEG,
    TIMING_WINDOW_S,
    LeanDetector,
    LeanEvent,
    RollingBuffer,
    csv_row_to_internal,
    detect_events,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _row(ts, boost=None, load=None,
         stft1=None, ltft1=None, stft2=None, ltft2=None,
         lam1=None, lam2=None, o2v1=None, o2v2=None,
         timing=None, rpm=None):
    """Build a minimal internal row dict."""
    return {
        "ts": ts,
        "boost": boost,
        "load": load,
        "stft1": stft1,
        "ltft1": ltft1,
        "stft2": stft2,
        "ltft2": ltft2,
        "lam1": lam1,
        "lam2": lam2,
        "o2v1": o2v1,
        "o2v2": o2v2,
        "timing": timing,
        "rpm": rpm,
    }


def _feed_rows(rows):
    """Feed rows through LeanDetector and return (detector, events_after_flush)."""
    det = LeanDetector()
    for row in rows:
        det.feed(row)
    if rows:
        det.flush(rows[-1]["ts"])
    return det, det.events()


# ---------------------------------------------------------------------------
# RollingBuffer
# ---------------------------------------------------------------------------

class TestRollingBuffer:
    def test_adds_rows(self):
        buf = RollingBuffer(window_s=10.0)
        buf.add({"ts": 0.0, "v": 1})
        buf.add({"ts": 1.0, "v": 2})
        assert len(buf) == 2

    def test_trims_old_rows(self):
        buf = RollingBuffer(window_s=5.0)
        for t in range(10):
            buf.add({"ts": float(t)})
        # Last ts=9, cutoff=4. Rows with ts < 4 are dropped → ts=4..9 (6 rows).
        rows = buf.rows()
        assert all(r["ts"] >= 4.0 for r in rows)
        assert len(rows) == 6

    def test_rows_returns_snapshot(self):
        buf = RollingBuffer()
        buf.add({"ts": 1.0})
        snap = buf.rows()
        buf.add({"ts": 2.0})
        assert len(snap) == 1   # snapshot not mutated


# ---------------------------------------------------------------------------
# Rule A: combined trim
# ---------------------------------------------------------------------------

class TestRuleA:
    def _lean_rows(self, n, start_ts=0.0):
        """n rows where stft1+ltft1 >= LEAN_TRIM_PCT under boost."""
        rows = []
        for i in range(n):
            rows.append(_row(
                ts=start_ts + i * 0.2,
                boost=BOOST_MIN_PSI + 2,
                stft1=LEAN_TRIM_PCT / 2 + 1,
                ltft1=LEAN_TRIM_PCT / 2 + 1,
            ))
        return rows

    def test_rule_a_fires_bank1(self):
        rows = self._lean_rows(20)
        _, events = _feed_rows(rows)
        assert events, "Rule A should detect a lean event on bank 1"
        assert "A" in events[0].rules

    def test_rule_a_fires_bank2(self):
        """Bank 2 trim alone should trigger rule A."""
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=BOOST_MIN_PSI + 2,
                stft1=0.0, ltft1=0.0,  # bank 1 fine
                stft2=LEAN_TRIM_PCT / 2 + 1,
                ltft2=LEAN_TRIM_PCT / 2 + 1,
            ))
        _, events = _feed_rows(rows)
        assert events
        assert "A" in events[0].rules

    def test_rule_a_silent_when_trim_ok(self):
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=BOOST_MIN_PSI + 2,
                stft1=1.0, ltft1=1.0,  # combined 2 %, well below threshold
            ))
        _, events = _feed_rows(rows)
        assert not events

    def test_rule_a_silent_when_not_under_boost(self):
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=BOOST_MIN_PSI - 2,   # below threshold
                load=LOAD_HIGH_PCT - 10,    # also below
                stft1=LEAN_TRIM_PCT / 2 + 1,
                ltft1=LEAN_TRIM_PCT / 2 + 1,
            ))
        _, events = _feed_rows(rows)
        assert not events

    def test_rule_a_uses_load_fallback(self):
        """High engine load with no boost PID should still count as under boost."""
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=None,
                load=LOAD_HIGH_PCT + 5,
                stft1=LEAN_TRIM_PCT / 2 + 1,
                ltft1=LEAN_TRIM_PCT / 2 + 1,
            ))
        _, events = _feed_rows(rows)
        assert events


# ---------------------------------------------------------------------------
# Rule B: lambda
# ---------------------------------------------------------------------------

class TestRuleB:
    def test_rule_b_fires_lambda1(self):
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=BOOST_MIN_PSI + 2,
                lam1=LAMBDA_LEAN + 0.05,
            ))
        _, events = _feed_rows(rows)
        assert events
        assert "B" in events[0].rules

    def test_rule_b_fires_lambda2_fallback(self):
        """If lam1 is None but lam2 is lean, rule B should fire."""
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=BOOST_MIN_PSI + 2,
                lam1=None,
                lam2=LAMBDA_LEAN + 0.05,
            ))
        _, events = _feed_rows(rows)
        assert events
        assert "B" in events[0].rules

    def test_rule_b_fires_narrowband_fallback(self):
        """If no wideband PIDs, o2v1 below O2V_LEAN should trigger rule B."""
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=BOOST_MIN_PSI + 2,
                lam1=None, lam2=None,
                o2v1=0.10,  # well below 0.45 V lean threshold
            ))
        _, events = _feed_rows(rows)
        assert events
        assert "B" in events[0].rules

    def test_rule_b_silent_when_lambda_rich(self):
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=BOOST_MIN_PSI + 2,
                lam1=0.88,  # nicely rich
            ))
        _, events = _feed_rows(rows)
        # Rule B should not fire; other rules may or may not
        for evt in events:
            assert "B" not in evt.rules


# ---------------------------------------------------------------------------
# Rule C: timing pull
# ---------------------------------------------------------------------------

class TestRuleC:
    def test_rule_c_fires_on_timing_drop(self):
        rows = []
        base_timing = 24.0
        # Establish a rolling-max baseline under boost
        for i in range(10):
            rows.append(_row(ts=i * 0.5, boost=BOOST_MIN_PSI + 2, timing=base_timing))
        # Drop timing well below threshold
        dropped = base_timing - TIMING_PULL_DEG - 2
        for i in range(10, 30):
            rows.append(_row(ts=i * 0.5, boost=BOOST_MIN_PSI + 2, timing=dropped))
        _, events = _feed_rows(rows)
        assert events
        assert "C" in events[0].rules

    def test_rule_c_silent_on_small_drop(self):
        rows = []
        for i in range(20):
            rows.append(_row(ts=i * 0.5, boost=BOOST_MIN_PSI + 2, timing=24.0))
        # Drop by less than the threshold
        for i in range(20, 40):
            rows.append(_row(ts=i * 0.5, boost=BOOST_MIN_PSI + 2,
                             timing=24.0 - (TIMING_PULL_DEG - 1)))
        _, events = _feed_rows(rows)
        for evt in events:
            assert "C" not in evt.rules

    def test_rule_c_silent_outside_timing_window(self):
        """A timing high set long ago should not count against the current max."""
        rows = []
        # High timing event, then long gap so it falls out of the window
        rows.append(_row(ts=0.0, boost=BOOST_MIN_PSI + 2, timing=30.0))
        # Gap > TIMING_WINDOW_S
        gap_start = TIMING_WINDOW_S + 1
        for i in range(20):
            rows.append(_row(
                ts=gap_start + i * 0.2,
                boost=BOOST_MIN_PSI + 2,
                timing=24.0,  # 6 deg below 30, BUT old row is out of window
            ))
        _, events = _feed_rows(rows)
        # C must not fire here: the 30-deg row is gone from the window
        for evt in events:
            assert "C" not in evt.rules


# ---------------------------------------------------------------------------
# Debounce / min-duration
# ---------------------------------------------------------------------------

class TestDebounce:
    def test_short_blip_ignored(self):
        """A single lean row shouldn't create an event (below LEAN_MIN_SECONDS)."""
        row = _row(ts=0.0, boost=BOOST_MIN_PSI + 2,
                   stft1=LEAN_TRIM_PCT / 2 + 1, ltft1=LEAN_TRIM_PCT / 2 + 1,
                   lam1=LAMBDA_LEAN + 0.1)
        det = LeanDetector()
        active = det.feed(row)
        # Single sample hasn't persisted for LEAN_MIN_SECONDS yet
        assert not active

    def test_sustained_fires(self):
        """Rows sustained > LEAN_MIN_SECONDS should produce a confirmed rule."""
        step = LEAN_MIN_SECONDS / 5
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * step,
                boost=BOOST_MIN_PSI + 2,
                stft1=LEAN_TRIM_PCT / 2 + 1,
                ltft1=LEAN_TRIM_PCT / 2 + 1,
            ))
        det = LeanDetector()
        confirmed_ever = set()
        for row in rows:
            confirmed_ever |= det.feed(row)
        assert "A" in confirmed_ever


# ---------------------------------------------------------------------------
# Merge / debounce gap
# ---------------------------------------------------------------------------

class TestMerge:
    def _event_block(self, t_start, n=15, step=0.2):
        rows = []
        for i in range(n):
            rows.append(_row(
                ts=t_start + i * step,
                boost=BOOST_MIN_PSI + 2,
                stft1=LEAN_TRIM_PCT / 2 + 1,
                ltft1=LEAN_TRIM_PCT / 2 + 1,
            ))
        return rows

    def test_nearby_events_merge(self):
        """Two events separated by < DEBOUNCE_SECONDS should merge into one."""
        # First block: 0–3 s
        rows1 = self._event_block(t_start=0.0, n=20, step=0.15)
        # Gap < DEBOUNCE_SECONDS
        gap = DEBOUNCE_SECONDS / 2
        t2 = rows1[-1]["ts"] + gap
        rows2 = self._event_block(t_start=t2, n=20, step=0.15)
        _, events = _feed_rows(rows1 + rows2)
        assert len(events) == 1

    def test_distant_events_separate(self):
        """Two events separated by > DEBOUNCE_SECONDS should stay separate."""
        rows1 = self._event_block(t_start=0.0, n=20, step=0.15)
        t1_end = rows1[-1]["ts"]
        # Insert neutral (non-lean) rows across the gap so the first event closes.
        gap = DEBOUNCE_SECONDS + 2
        neutral = [
            _row(ts=t1_end + 0.1 + i * 0.2)
            for i in range(int(gap / 0.2) + 3)
        ]
        t2 = neutral[-1]["ts"] + 0.1
        rows2 = self._event_block(t_start=t2, n=20, step=0.15)
        _, events = _feed_rows(rows1 + neutral + rows2)
        assert len(events) == 2


# ---------------------------------------------------------------------------
# Missing / None data
# ---------------------------------------------------------------------------

class TestMissingData:
    def test_all_none_no_crash(self):
        rows = [_row(ts=float(i)) for i in range(20)]
        det = LeanDetector()
        for row in rows:
            det.feed(row)  # should not raise

    def test_missing_boost_uses_load(self):
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=None,
                load=LOAD_HIGH_PCT + 5,
                stft1=LEAN_TRIM_PCT / 2 + 1,
                ltft1=LEAN_TRIM_PCT / 2 + 1,
            ))
        _, events = _feed_rows(rows)
        assert events

    def test_no_lambda_no_b_rule(self):
        """If all O2 PIDs are None, rule B should not fire."""
        rows = []
        for i in range(20):
            rows.append(_row(
                ts=i * 0.2,
                boost=BOOST_MIN_PSI + 2,
                lam1=None, lam2=None, o2v1=None, o2v2=None,
                stft1=1.0, ltft1=1.0,
            ))
        _, events = _feed_rows(rows)
        for evt in events:
            assert "B" not in evt.rules


# ---------------------------------------------------------------------------
# Demo sim: integrate with TruckModel
# ---------------------------------------------------------------------------

class TestDemoSim:
    def _run_loop(self, duration_s=120.0, step_s=0.2):
        """Synthetic run through TruckModel.scene_at() at fixed time steps."""
        from trx_obd import TruckModel
        model = TruckModel()

        from trx_analysis import (
            BUFFER_SECONDS, LeanDetector, RollingBuffer, csv_row_to_internal,
        )

        rows = []
        t = 0.0
        while t < duration_s:
            scene = model.scene_at(t)
            # Map scene keys to internal format
            row = {
                "ts":     t,
                "boost":  scene.get("boost"),
                "load":   scene.get("load"),
                "stft1":  scene.get("stft1"),
                "ltft1":  scene.get("ltft1"),
                "stft2":  scene.get("stft2"),
                "ltft2":  scene.get("ltft2"),
                "lam1":   scene.get("lambda1"),
                "lam2":   scene.get("lambda2"),
                "o2v1":   scene.get("o2v1"),
                "o2v2":   scene.get("o2v2"),
                "timing": scene.get("timing"),
                "rpm":    scene.get("rpm"),
            }
            rows.append(row)
            t += step_s
        return rows

    def test_demo_yields_at_least_one_event_over_full_loop(self):
        """A 120-s run covering the lean-excursion window must produce >= 1 event."""
        rows = self._run_loop(duration_s=120.0)
        events = detect_events(rows)
        assert len(events) >= 1, (
            f"Expected at least 1 lean event over 120 s demo loop; got {len(events)}"
        )

    def test_demo_normal_pull_phase_no_event(self):
        """Phase 0–10 s is the healthy first pull — no event should fire there."""
        rows = self._run_loop(duration_s=10.0)
        events = detect_events(rows)
        assert len(events) == 0, (
            f"Normal first pull (0–10 s) should produce no events; got {events}"
        )

    def test_lean_excursion_in_second_pull(self):
        """Phase 30–60 s contains the lean excursion; it must produce at least 1 event."""
        rows = self._run_loop(duration_s=60.0)
        # Only keep rows in the second-pull window (phase 35–50 s in the 90-s loop)
        excursion_rows = [r for r in rows if 35.0 <= r["ts"] <= 55.0]
        events = detect_events(excursion_rows)
        assert len(events) >= 1, (
            f"Lean excursion window (35–55 s) produced no events; got {events}"
        )

    def test_event_has_multiple_rules(self):
        """The lean excursion is designed so at least 2 rules fire → severity=warning."""
        rows = self._run_loop(duration_s=90.0)
        events = detect_events(rows)
        multi = [e for e in events if len(e.rules) >= 2]
        assert multi, (
            f"Expected at least one warning-level event (2+ rules); got {events}"
        )
        assert all(e.severity == "warning" for e in multi)


# ---------------------------------------------------------------------------
# drive_report lean section
# ---------------------------------------------------------------------------

class TestDriveReportSection:
    def test_report_has_lean_section_on_demo_csv(self):
        """drive_report.py on a TRX demo CSV must contain the lean-flags section header."""
        # Find (or create) a recent TRX log
        log_dir = os.path.join(HERE, "logs")
        trx_logs = sorted(
            [os.path.join(log_dir, n) for n in os.listdir(log_dir)
             if n.startswith("trx_") and n.endswith(".csv")],
            key=os.path.getmtime,
            reverse=True,
        )
        if not trx_logs:
            # Generate one with a short demo run
            gen = subprocess.run(
                [sys.executable, os.path.join(HERE, "xj_scan.py"),
                 "--vehicle", "trx", "--cli", "DEMO", "--seconds", "10"],
                cwd=HERE, capture_output=True, text=True
            )
            assert gen.returncode == 0, gen.stderr
            trx_logs = sorted(
                [os.path.join(log_dir, n) for n in os.listdir(log_dir)
                 if n.startswith("trx_") and n.endswith(".csv")],
                key=os.path.getmtime,
                reverse=True,
            )
        assert trx_logs, "No TRX log found and generation failed"
        csv_path = trx_logs[0]

        tools_dir = os.path.join(HERE, "..", "tools")
        result = subprocess.run(
            [sys.executable, os.path.join(tools_dir, "drive_report.py"), csv_path],
            capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr + result.stdout
        assert "LEAN-UNDER-BOOST HEURISTIC FLAGS" in result.stdout, (
            "drive_report.py output missing lean-flags section"
        )
        assert "HEURISTIC FLAG" in result.stdout

    def test_xj_report_unaffected(self):
        """drive_report.py on an XJ CSV must not include the lean-flags section."""
        # Find or generate an XJ log
        log_dir = os.path.join(HERE, "logs")
        xj_logs = sorted(
            [os.path.join(log_dir, n) for n in os.listdir(log_dir)
             if n.startswith("xj_") and n.endswith(".csv")],
            key=os.path.getmtime,
            reverse=True,
        )
        if not xj_logs:
            gen = subprocess.run(
                [sys.executable, os.path.join(HERE, "xj_scan.py"),
                 "--cli", "DEMO", "--seconds", "5"],
                cwd=HERE, capture_output=True, text=True
            )
            assert gen.returncode == 0, gen.stderr
            xj_logs = sorted(
                [os.path.join(log_dir, n) for n in os.listdir(log_dir)
                 if n.startswith("xj_") and n.endswith(".csv")],
                key=os.path.getmtime,
                reverse=True,
            )
        if not xj_logs:
            pytest.skip("No XJ log available")
        csv_path = xj_logs[0]

        tools_dir = os.path.join(HERE, "..", "tools")
        result = subprocess.run(
            [sys.executable, os.path.join(tools_dir, "drive_report.py"), csv_path],
            capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr + result.stdout
        assert "LEAN-UNDER-BOOST HEURISTIC FLAGS" not in result.stdout, (
            "XJ drive_report.py should not include the lean-flags section"
        )
