"""Checks for the read-only FJ Cruiser Shift Log. No adapter and no vehicle.

    .venv/bin/python pc/test_shift_log.py
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import shift_log  # noqa: E402
from fj_obd import FJ_ENHANCED_COMMANDS, FJ_READ_SERVICES, open_link  # noqa: E402
from xj_protocol import LinkError  # noqa: E402

PY = sys.executable


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)


def sample(t, rpm, mph, gear, lockup=False, throttle=15.0, source="pid"):
    return {"t": t, "time": f"{t:.2f}s", "rpm": rpm, "mph": mph, "throttle": throttle,
            "pedal": throttle, "load": 30.0, "atf": 170.0, "gear": gear,
            "lockup": lockup, "gear_source": source}


def run(det, samples):
    out = []
    for s in samples:
        out += det.feed(s)
    out += det.flush()
    return out


def test_pid_shifts_and_lockup():
    det = shift_log.ShiftDetector()
    seq = []
    t = 0.0
    for gear, rpm in ((1, 1600), (2, 1200), (3, 1400), (2, 1900)):
        for _ in range(6):
            seq.append(sample(t, rpm, 20, gear, lockup=(gear == 3)))
            t += 0.1
    evs = run(det, seq)
    kinds = [(e["event"], e["from_gear"], e["to_gear"]) for e in evs]
    check(("upshift", 1, 2) in kinds, f"1->2 upshift missing: {kinds}")
    check(("upshift", 2, 3) in kinds, f"2->3 upshift missing: {kinds}")
    check(("downshift", 3, 2) in kinds, f"3->2 downshift missing: {kinds}")
    check(("lockup_engage", 3, 3) in kinds, f"lock-up engage missing: {kinds}")
    check(("lockup_release", 2, 2) in kinds, f"lock-up release missing: {kinds}")
    up = next(e for e in evs if e["event"] == "upshift" and e["from_gear"] == 1)
    check(up["rpm_before"] == 1600, f"rpm_before {up['rpm_before']}")
    check(up["rpm_after"] == 1200, f"rpm_after {up['rpm_after']}")
    check(up["kmh"] == round(20 * 1.609344, 1), "km/h conversion")
    check(up["throttle_band"] == "light", f"band {up['throttle_band']}")
    for e in evs:
        for key in ("time", "elapsed_s", "rpm_before", "rpm_after", "mph", "kmh", "throttle_pct",
                    "pedal_pct", "load_pct", "atf_f", "lockup"):
            check(key in e, f"event missing {key}")


def test_debounce_ignores_glitch():
    det = shift_log.ShiftDetector()
    seq = [sample(i * 0.1, 1500, 20, 2) for i in range(5)]
    seq.append(sample(0.5, 1500, 20, 3))  # one bad reading
    seq += [sample(0.6 + i * 0.1, 1500, 20, 2) for i in range(5)]
    evs = run(det, seq)
    check(not evs, f"single-sample glitch should not count as a shift: {evs}")


def test_inferred_gear():
    check(shift_log.gear_from_ratio(1380, 10) == 1, "ratio 138 -> gear 1")
    check(shift_log.gear_from_ratio(1600, 20) == 2, "ratio 80 -> gear 2")
    check(shift_log.gear_from_ratio(1650, 30) == 3, "ratio 55 -> gear 3")
    check(shift_log.gear_from_ratio(1572, 40) == 4, "ratio 39 -> gear 4")
    check(shift_log.gear_from_ratio(1405, 50) == 5, "ratio 28 -> gear 5")
    # hysteresis: a ratio just past the 2/3 boundary keeps gear 2
    edge = (80.0 * 55.0) ** 0.5
    check(shift_log.gear_from_ratio((edge - 1) * 30, 30, current=2) == 2, "hysteresis should hold gear 2")
    check(shift_log.gear_from_ratio(50 * 30, 30, current=2) == 3, "clear 3rd ratio should give gear 3")
    det = shift_log.ShiftDetector()
    seq = []
    t = 0.0
    for rpm, mph in ((1500, 11), (1700, 21), (1800, 33)):
        for _ in range(8):
            seq.append(sample(t, rpm, mph, None, lockup=None, source="inferred"))
            t += 0.1
    evs = run(det, seq)
    kinds = [(e["event"], e["from_gear"], e["to_gear"]) for e in evs]
    check(kinds == [("upshift", 1, 2), ("upshift", 2, 3)], f"inferred shifts wrong: {kinds}")
    check(all(e["gear_source"] == "inferred" for e in evs), "gear_source inferred")


def test_summary_bands_and_export():
    log = shift_log.ShiftLog()
    det = shift_log.ShiftDetector()
    seq = []
    t = 0.0
    for thr in (10.0, 30.0, 60.0):
        for gear, rpm in ((2, 1800), (3, 1500), (2, 1800)):
            for _ in range(15):
                seq.append(sample(t, rpm + thr, 22, gear, throttle=thr))
                t += 0.1
    log.add(run(det, seq))
    rows = log.summary()
    bands = {(r["shift"], r["throttle_band"]) for r in rows}
    check(("2->3", "light") in bands and ("2->3", "medium") in bands and ("2->3", "heavy") in bands,
          f"bands missing: {bands}")
    check(any(r["shift"] == "3->2" and r["type"] == "downshift" for r in rows), "downshift summary missing")
    with tempfile.TemporaryDirectory() as d:
        written = log.export(os.path.join(d, "shifts"))
        check(len(written) == 2, "no-extension export writes csv and json")
        data = json.load(open(os.path.join(d, "shifts.json"), encoding="utf-8"))
        check(data["read_only"] is True and len(data["events"]) == len(log.events), "json export content")
        text = open(os.path.join(d, "shifts.csv"), encoding="utf-8").read()
        check(text.startswith(",".join(shift_log.EVENT_FIELDS)), "csv header")
        check("summary" in text, "csv summary section")


class SpyTransport:
    def __init__(self, inner):
        self.inner = inner
        self.sent = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def request(self, payload, *a, **k):
        self.sent.append(bytes(payload))
        return self.inner.request(payload, *a, **k)


def test_demo_logging_is_read_only():
    link = open_link("DEMO", "elm", lambda s: None)
    spy = SpyTransport(link.transport)
    link.transport = spy
    try:
        log = shift_log.run_shift_log(link, 80, on_event=lambda s: None, on_info=lambda s: None)
    finally:
        link.close()
    check(log.gear_source == "pid", f"DEMO gear should come from the PID, got {log.gear_source}")
    shifts = [e for e in log.events if e["event"] in ("upshift", "downshift")]
    ups = {(e["from_gear"], e["to_gear"]) for e in shifts if e["event"] == "upshift"}
    downs = [e for e in shifts if e["event"] == "downshift"]
    check({(1, 2), (2, 3), (3, 4), (4, 5)} <= ups, f"DEMO upshifts missing: {ups}")
    check(len(downs) >= 3, f"DEMO downshifts missing: {len(downs)}")
    check(any(e["event"] == "lockup_engage" for e in log.events), "DEMO lock-up engage missing")
    check(any(e["event"] == "lockup_release" for e in log.events), "DEMO lock-up release missing")
    check(any(e.get("pedal_pct") is not None for e in shifts), "accelerator pedal should be logged in DEMO")
    check(log.samples / 80 > 6, f"polling too slow: {log.samples} samples in 80 s")
    for p in spy.sent:
        check(p[0] in FJ_READ_SERVICES and p[0] != 0x04, f"non-read service sent: {p.hex()}")
        if p[0] == 0x21:
            check(p in FJ_ENHANCED_COMMANDS, f"unexpected enhanced command: {p.hex()}")
    allowed_mode01 = {0x00, 0x20, 0x40, 0x0C, 0x0D, 0x11, 0x49, 0x04}
    for p in spy.sent:
        if p[0] == 0x01:
            check(p[1] in allowed_mode01, f"shift log polled an unneeded PID: {p.hex()}")


def test_fallback_when_gear_pid_missing():
    link = open_link("DEMO", "elm", lambda s: None)

    def fail():
        raise LinkError("NO DATA")
    link.read_gear_lockup = fail
    try:
        log = shift_log.run_shift_log(link, 80, on_event=lambda s: None, on_info=lambda s: None)
    finally:
        link.close()
    check(log.gear_source == "inferred", f"should fall back to inferred gear, got {log.gear_source}")
    ups = {(e["from_gear"], e["to_gear"]) for e in log.events if e["event"] == "upshift"}
    check({(1, 2), (2, 3), (3, 4), (4, 5)} <= ups, f"inferred DEMO upshifts missing: {ups}")
    check(sum(1 for e in log.events if e["event"] == "downshift") >= 3, "inferred DEMO downshifts missing")


def test_recording_playback():
    from pro_obd import SessionRecorder
    from fj_obd import FJ_ALL_BY_ID
    link = open_link("DEMO", "elm", lambda s: None)
    pids = [0x0C, 0x0D, 0x11, 0x04, "FJ_GEAR", "FJ_TQC_LOCKUP", "FJ_ATF_PAN_T"]
    with tempfile.TemporaryDirectory() as d:
        rec = SessionRecorder("fj", pids, FJ_ALL_BY_ID, out_dir=d)
        sampler = shift_log.ShiftSampler(link)
        try:
            import time
            end = time.monotonic() + 80
            while time.monotonic() < end:
                s = sampler.sample()
                rec.write({0x0C: s["rpm"], 0x0D: s["mph"], 0x11: s["throttle"], 0x04: s["load"],
                           "FJ_GEAR": s["gear"], "FJ_TQC_LOCKUP": s["lockup"], "FJ_ATF_PAN_T": s["atf"]})
        finally:
            rec.close()
            link.close()
        log = shift_log.analyze_recording(rec.jsonl_path)
    check(log.gear_source == "pid", "recording has the gear PID")
    ups = {(e["from_gear"], e["to_gear"]) for e in log.events if e["event"] == "upshift"}
    check({(1, 2), (2, 3), (3, 4)} <= ups, f"recording analysis missed upshifts: {ups}")


def test_cli():
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "cli-shifts")
        r = subprocess.run([PY, "xj_scan.py", "--cli", "DEMO", "--shift-log", "--seconds", "25", "--export", out],
                           cwd=HERE, capture_output=True, text=True, timeout=90)
        check(r.returncode == 0, f"CLI failed: {r.stderr}")
        check("Gear source: Toyota enhanced gear PID (21 85)" in r.stdout, f"CLI gear source: {r.stdout[-400:]}")
        check("Upshift" in r.stdout and "1->2" in r.stdout, "CLI should print shifts")
        check(os.path.exists(out + ".csv") and os.path.exists(out + ".json"), "CLI export files")
    r = subprocess.run([PY, "xj_scan.py", "--vehicle", "trx", "--cli", "DEMO", "--shift-log"],
                       cwd=HERE, capture_output=True, text=True, timeout=30)
    check(r.returncode != 0 and "FJ Cruiser" in (r.stderr + r.stdout), "TRX should refuse --shift-log")


def test_gui_tab_builds():
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as e:
        print(f"skip GUI test (no display): {e}")
        return
    import queue
    import threading
    from shift_ui import ShiftLogPanel

    class W:
        commands = queue.Queue()
    state = {"connected": True}
    panel = ShiftLogPanel(root, W(), state, lambda: "fj")
    panel.pack()
    det = shift_log.ShiftDetector()
    seq = []
    t = 0.0
    for gear in (1, 2, 3):
        for _ in range(15):
            seq.append(sample(t, 1700, 20, gear))
            t += 0.1
    panel.handle_events(run(det, seq))
    root.update()
    check(len(panel.events.get_children()) == 2, "GUI event rows")
    check(len(panel.summary.get_children()) == 2, "GUI summary rows")
    panel.on_start()
    check(W.commands.get_nowait() == ("shift_log", True), "Start sends shift_log command")
    panel.on_clear()
    check(not panel.events.get_children() and not panel.log.events, "Clear empties the log")
    panel.set_vehicle("trx")
    check(str(panel.start_btn["state"]) == "disabled", "Start disabled for non-FJ vehicles")
    root.destroy()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("ok")
